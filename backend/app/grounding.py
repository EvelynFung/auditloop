"""Grounding check vs org reference documents.
Retrieval: TF-IDF cosine similarity (deterministic, zero-cost, fine at pilot corpus sizes).
Judgment: LLM (or mock). Swap retrieval for hosted embeddings later without touching callers."""
import json
import re
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sqlalchemy.orm import Session
from .models import Document, Check, Embedding, Claim
from .llm import call_llm, LLMError
from . import config

JUDGE_SYSTEM = ("You judge whether a claim is supported by reference document excerpts from the same firm. "
                "Return ONLY JSON: {\"verdict\": \"SUPPORTED\"|\"CONTRADICTED\"|\"NOT_FOUND\", "
                "\"chunk_ids\": [int], \"rationale\": \"one sentence\"}. "
                "SUPPORTED = an excerpt states the same fact. CONTRADICTED = an excerpt states an "
                "incompatible fact. NOT_FOUND = the excerpts neither support nor contradict.")

def _chunk_ref(text: str):
    words = text.split()
    size = config.REF_CHUNK_TOKENS
    for i in range(0, max(len(words), 1), max(size - 50, 1)):
        chunk = " ".join(words[i:i + size]).strip()
        if chunk:
            yield chunk

def index_reference(db: Session, doc: Document) -> int:
    n = 0
    for i, chunk in enumerate(_chunk_ref(doc.text or "")):
        db.add(Embedding(org_id=doc.org_id, document_id=doc.id, chunk_index=i, chunk_text=chunk))
        n += 1
    db.flush()
    return n

def _retrieve(db: Session, org_id: int, query: str, k: int = 5):
    rows = db.query(Embedding).filter(Embedding.org_id == org_id).all()
    if not rows:
        return []
    corpus = [r.chunk_text for r in rows]
    vec = TfidfVectorizer(stop_words="english").fit(corpus + [query])
    sims = cosine_similarity(vec.transform([query]), vec.transform(corpus))[0]
    ranked = sorted(zip(rows, sims), key=lambda t: -t[1])[:k]
    return [(r, float(s)) for r, s in ranked if s > 0.02]

def ground_claims(db: Session, doc: Document, claims: list[Claim]) -> None:
    has_refs = db.query(Embedding).filter(Embedding.org_id == doc.org_id).count() > 0
    for claim in claims:
        if not has_refs:
            db.add(Check(claim_id=claim.id, check_name="grounding", result="not_applicable",
                         detail_json=json.dumps({"reason": "no reference documents uploaded"}),
                         model_name="none"))
            continue
        top = _retrieve(db, doc.org_id, claim.text)
        if not top:
            db.add(Check(claim_id=claim.id, check_name="grounding", result="flag",
                         detail_json=json.dumps({"verdict": "NOT_FOUND", "top_score": 0.0,
                                                 "rationale": "No reference passage is similar to this claim."}),
                         model_name="retrieval"))
            continue
        top_score = round(top[0][1], 3)
        chunks_xml = "\n".join(f'<chunk id="{r.id}">{r.chunk_text[:1200]}</chunk>' for r, _ in top)
        try:
            raw = call_llm(db, "grounding_judge", JUDGE_SYSTEM,
                           f"<claim>{claim.text}</claim>\n{chunks_xml}")
            data = json.loads(raw)
            verdict = data.get("verdict", "NOT_FOUND")
        except LLMError as e:
            data, verdict = {"verdict": "ERROR", "rationale": f"judge unavailable: {str(e)[:150]}"}, "ERROR"
        except json.JSONDecodeError:
            data, verdict = {"verdict": "ERROR", "rationale": "judge returned invalid JSON"}, "ERROR"
        data["top_score"] = top_score
        result = {"SUPPORTED": "pass", "CONTRADICTED": "flag", "NOT_FOUND": "flag"}.get(verdict, "error")
        db.add(Check(claim_id=claim.id, check_name="grounding", result=result,
                     detail_json=json.dumps(data), model_name=config.LLM_MODEL if not config.LLM_MOCK else "mock"))
    db.flush()
