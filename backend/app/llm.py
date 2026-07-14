"""Single LLM gateway. Every call is cost-logged. Mock mode for tests/offline dev."""
import json
import re
import time
import httpx
from sqlalchemy.orm import Session
from .models import LLMCall
from . import config

class LLMError(Exception):
    pass

def _log(db: Session, purpose: str, model: str, tin: int, tout: int):
    inp, outp = config.PRICING.get(model, (1.0, 5.0))
    cost = (tin / 1e6) * inp + (tout / 1e6) * outp
    db.add(LLMCall(purpose=purpose, model=model, tokens_in=tin, tokens_out=tout, cost_usd=cost))
    db.flush()
    return cost

def _mock_response(purpose: str, user: str) -> str:
    """Deterministic offline behavior so the pipeline runs end-to-end without an API key.
    claim_extraction: sentences containing digits/percent/superlatives become claims.
    grounding_judge: SUPPORTED if claim words largely appear in one chunk; CONTRADICTED if
    a chunk contains the claim's key content words plus an odd negation mismatch; else NOT_FOUND."""
    if purpose == "claim_extraction":
        m = re.search(r"<text>(.*?)</text>", user, re.S)
        text = m.group(1) if m else user
        claims, seen = [], set()
        for sent in re.split(r"(?<=[.!?])\s+", text):
            s = sent.strip()
            if len(s) < 15 or s.lower() in seen:
                continue
            if re.search(r"\d|%|\bguarantee|\bno risk|\bbest\b|\bhighest\b|\breturn", s, re.I):
                seen.add(s.lower())
                start = text.find(s)
                ctype = "numerical" if re.search(r"\d|%", s) else "performance"
                claims.append({"text": s, "claim_type": ctype,
                               "char_start": max(start, 0), "char_end": max(start, 0) + len(s)})
        return json.dumps(claims[: config.MAX_CLAIMS_PER_DOC])
    if purpose == "suggest_rewrite":
        m = re.search(r"Original statement: (.{0,100})", user)
        orig = (m.group(1).rstrip() if m else "this statement")[:70]
        return (f"Consider revising to add a specific citation or supporting evidence. "
                f"For example: \"{orig}\" could be strengthened by referencing the relevant "
                f"regulatory circular, published standard, or data source directly.")
    if purpose in ("grounding_judge", "external_judge"):
        cm = re.search(r"<claim>(.*?)</claim>", user, re.S)
        claim = (cm.group(1) if cm else "").lower()
        chunks = re.findall(r"<chunk id=\"(\d+)\">(.*?)</chunk>", user, re.S)
        words = set(re.findall(r"[a-z]{4,}", claim))
        neg = {"not", "no", "never", "without"}
        claim_neg = bool(set(re.findall(r"[a-z]+", claim)) & neg)
        best_id, best_overlap, best_chunk = None, 0.0, ""
        for cid, ctext in chunks:
            cw = set(re.findall(r"[a-z]{4,}", ctext.lower()))
            ov = len(words & cw) / max(len(words), 1)
            if ov > best_overlap:
                best_id, best_overlap, best_chunk = cid, ov, ctext.lower()
        if best_overlap >= 0.6:
            chunk_neg = bool(set(re.findall(r"[a-z]+", best_chunk)) & neg)
            verdict = "CONTRADICTED" if (claim_neg != chunk_neg) else "SUPPORTED"
            return json.dumps({"verdict": verdict, "chunk_ids": [int(best_id)],
                               "rationale": f"Mock judge: {best_overlap:.0%} content overlap with reference chunk."})
        return json.dumps({"verdict": "NOT_FOUND", "chunk_ids": [],
                           "rationale": "Mock judge: no reference chunk sufficiently matches this claim."})
    return "{}"

def _call_anthropic(system: str, user: str) -> tuple[str, int, int]:
    body = {"model": config.LLM_MODEL, "max_tokens": 8000, "system": system,
            "messages": [{"role": "user", "content": user}]}
    headers = {"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01",
               "content-type": "application/json"}
    r = httpx.post("https://api.anthropic.com/v1/messages", json=body, headers=headers, timeout=60)
    r.raise_for_status()
    data = r.json()
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    usage = data.get("usage", {})
    return text, usage.get("input_tokens", 0), usage.get("output_tokens", 0)

def _call_gemini(system: str, user: str) -> tuple[str, int, int]:
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{config.GEMINI_MODEL}:generateContent")
    headers = {"x-goog-api-key": config.GEMINI_API_KEY, "content-type": "application/json"}
    body = {"system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"maxOutputTokens": 8000}}
    r = httpx.post(url, json=body, headers=headers, timeout=60)
    r.raise_for_status()
    data = r.json()
    parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts)
    um = data.get("usageMetadata", {})
    return text, um.get("promptTokenCount", 0), um.get("candidatesTokenCount", 0)

def _active_model() -> str:
    return config.GEMINI_MODEL if config.LLM_PROVIDER == "gemini" else config.LLM_MODEL

def _repair_truncated_json_array(text: str) -> str | None:
    """Best-effort recovery for a JSON array cut off mid-object (common with output-length
    truncation): drop the incomplete trailing object and close the array. Returns None if
    no array structure is found."""
    text = text.strip()
    if not text.startswith("["):
        return None
    last_complete = text.rfind("},")
    if last_complete == -1:
        last_complete = text.rfind("}")
        if last_complete == -1:
            return None
        return text[:last_complete + 1] + "]"
    return text[:last_complete + 1] + "]"

def call_llm(db: Session, purpose: str, system: str, user: str, expect_json: bool = True) -> str:
    has_key = config.GEMINI_API_KEY if config.LLM_PROVIDER == "gemini" else config.ANTHROPIC_API_KEY
    if config.LLM_MOCK or not has_key:
        out = _mock_response(purpose, user)
        _log(db, purpose, "mock", len(user) // 4, len(out) // 4)
        return out
    call = _call_gemini if config.LLM_PROVIDER == "gemini" else _call_anthropic
    last_err, text = None, ""
    for attempt in range(4):
        try:
            text, tin, tout = call(system, user)
            _log(db, purpose, _active_model(), tin, tout)
            if config.LLM_DELAY_S > 0:
                time.sleep(config.LLM_DELAY_S)  # pace calls for free-tier rate limits
            if expect_json:
                cleaned = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.M).strip()
                json.loads(cleaned)  # validate
                return cleaned
            return text
        except (httpx.HTTPError, json.JSONDecodeError) as e:
            last_err = str(e)
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 429 or (status is not None and status >= 500):
                time.sleep(min(15 * (attempt + 1), 45))  # back off on rate limit / server error
            if isinstance(e, json.JSONDecodeError):
                repaired = _repair_truncated_json_array(text)
                if repaired:
                    try:
                        json.loads(repaired)
                        return repaired
                    except json.JSONDecodeError:
                        pass
                user = user + f"\n\nYour previous output was not valid JSON ({e}). Return ONLY valid JSON."
    raise LLMError(f"LLM call failed after retries ({config.LLM_PROVIDER}): {last_err}")

def month_cost(db: Session) -> float:
    import datetime as dt
    start = dt.datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = db.query(LLMCall).filter(LLMCall.created_at >= start).all()
    return sum(r.cost_usd for r in rows)
