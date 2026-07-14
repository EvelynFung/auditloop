"""Orchestrates: extract claims -> triage -> rulebook -> grounding. Audits every stage."""
from sqlalchemy.orm import Session
from .models import Document, Claim
from .claims import extract_claims
from .rulebook import run_rulebook
from .grounding import ground_claims
from .triage import triage_claims, SKIP_CATEGORIES
from .audit import append_audit

def process_document(db: Session, doc_id: int, external: bool = False) -> None:
    doc = db.get(Document, doc_id)
    if not doc:
        return
    try:
        doc.status = "processing"
        db.commit()
        n, chunk_errors = extract_claims(db, doc)
        append_audit(db, doc.org_id, "claims_extracted",
                     {"document_id": doc.id, "count": n, "chunk_errors": chunk_errors[:5]})
        if n == 0 and chunk_errors:
            # every chunk failed — nothing to review, this is a real error
            raise RuntimeError(f"Claim extraction failed on all chunks: {chunk_errors[0]}")
        claims = db.query(Claim).filter(Claim.document_id == doc.id).all()
        claim_map = {c.id: c for c in claims}

        # Triage: classify each claim before the expensive checks.
        # general_trend and opinion_attributed get a soft_review result and skip grounding/external.
        triage_results = triage_claims(db, doc, claims)
        soft_ids = {cid for cid, cat in triage_results.items() if cat in SKIP_CATEGORIES}
        factual_claims = [c for c in claims if c.id not in soft_ids]
        append_audit(db, doc.org_id, "triage_completed",
                     {"document_id": doc.id, "soft_review_count": len(soft_ids),
                      "factual_count": len(factual_claims)})

        run_rulebook(db, doc, claim_map)
        append_audit(db, doc.org_id, "rulebook_completed", {"document_id": doc.id})
        ground_claims(db, doc, factual_claims)
        append_audit(db, doc.org_id, "grounding_completed", {"document_id": doc.id})
        if external:
            from .models import Check
            from .websearch import external_check
            supported = {ch.claim_id for ch in
                         db.query(Check).filter(Check.check_name == "grounding",
                                                Check.result == "pass").all()}
            n_ext = external_check(db, doc, claims, skip_claim_ids=supported | soft_ids)
            append_audit(db, doc.org_id, "external_check_completed",
                         {"document_id": doc.id, "claims_checked": n_ext})
        doc.status = "ready"
        append_audit(db, doc.org_id, "document_ready", {"document_id": doc.id})
        db.commit()
    except Exception as e:
        db.rollback()
        doc = db.get(Document, doc_id)
        doc.status = "error"
        doc.error = str(e)[:1000]
        append_audit(db, doc.org_id, "document_error", {"document_id": doc.id, "error": str(e)[:300]})
        db.commit()
