"""Upload, list, process, and inspect documents (review + reference kinds)."""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, BackgroundTasks, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from .db import get_db, SessionLocal
from .models import Document, Claim, Check, Decision, User, Embedding
from .auth import current_user
from .audit import append_audit
from .ingest import extract_text, store_file, sha256
from .grounding import index_reference
from .pipeline import process_document
from . import config
import json, re, httpx

router = APIRouter(prefix="/documents", tags=["documents"])

def _run_pipeline(doc_id: int, external: bool = False):
    db = SessionLocal()
    try:
        process_document(db, doc_id, external=external)
    finally:
        db.close()

@router.post("")
async def upload(file: UploadFile = File(...), kind: str = Query("review"),
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    if kind not in ("review", "reference"):
        raise HTTPException(422, "kind must be review or reference")
    if kind == "reference" and user.role != "admin":
        raise HTTPException(403, "Only admins can upload reference documents")
    blob = await file.read()
    if len(blob) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds 10MB limit")
    sha = sha256(blob)
    dup = db.query(Document).filter(Document.org_id == user.org_id, Document.sha256 == sha).first()
    if dup:
        raise HTTPException(409, f"Duplicate of document {dup.id}")
    text = extract_text(file.filename, blob)
    store_file(user.org_id, sha, blob)
    doc = Document(org_id=user.org_id, filename=file.filename, sha256=sha, kind=kind,
                   text=text, uploaded_by=user.id, status="uploaded")
    db.add(doc); db.flush()
    append_audit(db, user.org_id, "document_uploaded",
                 {"document_id": doc.id, "filename": doc.filename, "sha256": sha, "kind": kind, "by": user.email})
    if kind == "reference":
        n = index_reference(db, doc)
        doc.status = "ready"
        append_audit(db, user.org_id, "reference_indexed", {"document_id": doc.id, "chunks": n})
    db.commit()
    return {"document_id": doc.id, "status": doc.status}

class FetchURL(BaseModel):
    url: str
    kind: str = "reference"

@router.post("/fetch-url")
def fetch_url(body: FetchURL, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Fetch a URL (PDF or webpage) and ingest it as a document. Free — no LLM used."""
    if body.kind not in ("review", "reference"):
        raise HTTPException(422, "kind must be review or reference")
    if body.kind == "reference" and user.role != "admin":
        raise HTTPException(403, "Only admins can upload reference documents")
    url = body.url.strip()
    if not url.startswith("http"):
        raise HTTPException(422, "URL must start with http:// or https://")

    # Download the page/PDF
    try:
        r = httpx.get(url, follow_redirects=True, timeout=30,
                      headers={"User-Agent": "Mozilla/5.0 (AuditLoop/0.1; research tool)"})
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Could not fetch URL: {e}")

    content_type = r.headers.get("content-type", "")
    raw = r.content

    # If it's HTML, render to PDF via weasyprint so pdfplumber can extract clean text
    if "html" in content_type or url.endswith(".html") or url.endswith(".htm"):
        try:
            from weasyprint import HTML
            pdf_bytes = HTML(string=r.text, base_url=url).write_pdf()
            raw = pdf_bytes
            filename = re.sub(r"[^\w\-.]", "_", url.split("/")[-1] or "webpage") + ".pdf"
        except Exception as e:
            raise HTTPException(500, f"HTML→PDF conversion failed: {e}. "
                                     "Try downloading the page as PDF manually and uploading it.")
    else:
        # Treat as PDF/txt directly
        filename = url.split("/")[-1].split("?")[0] or "fetched_doc.pdf"
        if not any(filename.endswith(x) for x in (".pdf", ".txt", ".docx")):
            filename += ".pdf"

    if len(raw) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"Fetched file is {len(raw)//1024}KB — exceeds 10MB limit. "
                                  "Try fetching a specific chapter or summary page instead.")

    sha = sha256(raw)
    dup = db.query(Document).filter(Document.org_id == user.org_id, Document.sha256 == sha).first()
    if dup:
        raise HTTPException(409, f"Already ingested as document #{dup.id}")

    text = extract_text(filename, raw)
    store_file(user.org_id, sha, raw)
    doc = Document(org_id=user.org_id, filename=filename, sha256=sha, kind=body.kind,
                   text=text, uploaded_by=user.id, status="uploaded")
    db.add(doc); db.flush()
    append_audit(db, user.org_id, "document_fetched",
                 {"document_id": doc.id, "url": url, "filename": filename,
                  "kind": body.kind, "by": user.email})
    if body.kind == "reference":
        n = index_reference(db, doc)
        doc.status = "ready"
        append_audit(db, user.org_id, "reference_indexed", {"document_id": doc.id, "chunks": n})
    db.commit()
    return {"document_id": doc.id, "filename": filename, "status": doc.status,
            "size_kb": round(len(raw) / 1024, 1)}

@router.post("/{doc_id}/process")
def process(doc_id: int, bg: BackgroundTasks, external: bool = Query(False),
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id, Document.org_id == user.org_id).first()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.kind != "review":
        raise HTTPException(422, "Only review documents can be processed")
    bg.add_task(_run_pipeline, doc.id, external)
    return {"document_id": doc.id, "status": "processing"}

@router.get("")
def list_docs(user: User = Depends(current_user), db: Session = Depends(get_db)):
    docs = (db.query(Document).filter(Document.org_id == user.org_id)
            .order_by(Document.created_at.desc()).all())
    out = []
    for d in docs:
        flags = (db.query(Check).join(Claim).filter(Claim.document_id == d.id, Check.result == "flag").count())
        out.append({"id": d.id, "filename": d.filename, "kind": d.kind, "status": d.status,
                    "flags": flags, "created_at": d.created_at.isoformat()})
    return out

@router.post("/{doc_id}/claims/{claim_id}/fetch-source")
def fetch_source(doc_id: int, claim_id: int,
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    """On-demand web search for a single soft-review claim. Bypasses the pre-search gate
    since the reviewer explicitly requested a source lookup."""
    from .websearch import external_check
    from .models import Claim
    claim = db.get(Claim, claim_id)
    if not claim or claim.document_id != doc_id or claim.document.org_id != user.org_id:
        raise HTTPException(404, "Claim not found")
    external_check(db, claim.document, [claim], skip_claim_ids=set(), force=True)
    append_audit(db, user.org_id, "on_demand_source_fetch",
                 {"claim_id": claim_id, "document_id": doc_id, "by": user.email})
    db.commit()
    return {"ok": True}

@router.post("/{doc_id}/claims/{claim_id}/suggest-rewrite")
def suggest_rewrite(doc_id: int, claim_id: int,
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    """On-demand LLM rewrite suggestion for a claim flagged by grounding.
    Uses the reference chunks already retrieved during grounding as context."""
    from .llm import call_llm, LLMError
    claim = db.get(Claim, claim_id)
    if not claim or claim.document_id != doc_id or claim.document.org_id != user.org_id:
        raise HTTPException(404, "Claim not found")
    grounding = (db.query(Check)
                 .filter(Check.claim_id == claim_id, Check.check_name == "grounding")
                 .first())
    if not grounding or grounding.result != "flag":
        raise HTTPException(404, "No grounding flag found for this claim")
    detail = json.loads(grounding.detail_json or "{}")
    verdict = detail.get("verdict", "NOT_FOUND")
    chunk_ids = detail.get("chunk_ids", [])
    ref_text = ""
    if chunk_ids:
        embs = db.query(Embedding).filter(Embedding.id.in_(chunk_ids)).all()
        ref_text = "\n\n".join(e.chunk_text[:600] for e in embs)
    system = (
        "You suggest a concise revised wording for a statement that was flagged during "
        "compliance review. Base your suggestion strictly on the reference excerpts provided. "
        "Return plain text only — no JSON, no preamble, no 'SUGGESTED REWRITE:' label. "
        "If you cannot make a specific suggestion from the evidence, say so in one sentence."
    )
    prompt = f"Original statement: {claim.text}\n\nVerdict: {verdict}"
    if ref_text:
        prompt += f"\n\nReference excerpts:\n{ref_text}"
    if detail.get("rationale"):
        prompt += f"\n\nRationale from check: {detail['rationale']}"
    try:
        suggestion = call_llm(db, "suggest_rewrite", system, prompt, expect_json=False)
        append_audit(db, user.org_id, "rewrite_suggested",
                     {"claim_id": claim_id, "document_id": doc_id, "verdict": verdict, "by": user.email})
        db.commit()
        return {"suggestion": suggestion.strip(), "verdict": verdict}
    except LLMError as e:
        raise HTTPException(503, f"Suggestion unavailable: {str(e)[:120]}")

@router.get("/{doc_id}")
def get_doc(doc_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id, Document.org_id == user.org_id).first()
    if not doc:
        raise HTTPException(404, "Document not found")
    claims = []
    for c in db.query(Claim).filter(Claim.document_id == doc.id).all():
        checks = [{"id": ch.id, "name": ch.check_name, "result": ch.result,
                   "detail": json.loads(ch.detail_json or "{}")} for ch in c.checks]
        decisions = [{"decision": dc.decision, "comment": dc.comment,
                      "at": dc.created_at.isoformat()} for dc in c.decisions]
        claims.append({"id": c.id, "text": c.text, "type": c.claim_type,
                       "start": c.char_start, "end": c.char_end,
                       "checks": checks, "decisions": decisions})
    return {"id": doc.id, "filename": doc.filename, "status": doc.status, "error": doc.error,
            "text": doc.text, "claims": claims}
