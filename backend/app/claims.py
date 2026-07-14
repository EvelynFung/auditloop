"""Claim extraction: chunk document text, ask LLM for atomic checkable claims."""
import json
from sqlalchemy.orm import Session
from .models import Document, Claim
from .llm import call_llm, LLMError
from . import config

SYSTEM = ("You extract atomic, independently checkable factual claims from documents produced "
          "at a regulated financial firm. Skip opinions, hedged statements, greetings, and boilerplate. "
          "Return ONLY a JSON list of objects with keys: text (verbatim from the document), "
          "claim_type (numerical|performance|regulatory|entity|temporal|other), char_start, char_end. "
          "Keep the list to at most 12 claims for this chunk so the response stays well within the "
          "output length limit — completeness of the JSON matters more than claim count.")

def _chunks(text: str):
    words = text.split()
    step = config.CHUNK_WORDS - config.CHUNK_OVERLAP_WORDS
    if len(words) <= config.CHUNK_WORDS:
        yield text, 0
        return
    pos = 0
    for i in range(0, len(words), step):
        chunk_words = words[i:i + config.CHUNK_WORDS]
        chunk = " ".join(chunk_words)
        yield chunk, text.find(chunk_words[0], pos)
        pos += len(" ".join(words[i:i + step]))

def extract_claims(db: Session, doc: Document) -> tuple[int, list[str]]:
    """Returns (claims_added, chunk_errors). A failed chunk is skipped, not fatal —
    the document still processes with whatever claims were successfully extracted."""
    total = 0
    seen = set()
    errors: list[str] = []
    for chunk, offset in _chunks(doc.text or ""):
        try:
            raw = call_llm(db, "claim_extraction", SYSTEM, f"<text>{chunk}</text>")
        except LLMError as e:
            errors.append(str(e)[:200])
            continue
        try:
            items = json.loads(raw)
        except json.JSONDecodeError as e:
            errors.append(f"unparsable chunk response: {str(e)[:150]}")
            continue
        for it in items:
            if total >= config.MAX_CLAIMS_PER_DOC:
                return total, errors
            text = (it.get("text") or "").strip()
            if not text or text.lower() in seen:
                continue
            seen.add(text.lower())
            # Re-anchor offsets against the full document for reliable highlighting.
            start = (doc.text or "").find(text)
            if start < 0:
                start = max(0, int(it.get("char_start", 0)) + max(offset, 0))
            db.add(Claim(document_id=doc.id, text=text,
                         claim_type=it.get("claim_type", "other"),
                         char_start=start, char_end=start + len(text)))
            total += 1
    db.flush()
    return total, errors
