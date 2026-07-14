"""External evidence checker: live web search per claim + source-tier classification.

Providers (env AUDITLOOP_SEARCH): ddg (default, free, no key) | tavily (key) | mock (tests).
Judging routes through llm.py, so AUDITLOOP_LLM_MOCK=0 + ANTHROPIC_API_KEY upgrades it
to real Claude judging with no code change.
"""
import json
import re
import time
import yaml
from urllib.parse import urlparse
from sqlalchemy.orm import Session
from .models import Document, Check, Claim
from .llm import call_llm, LLMError
from . import config

# Injectable results for tests / offline demos: list of {title, url, snippet}
MOCK_RESULTS: list = []

JUDGE_SYSTEM = ("You judge whether a claim is supported by web search results. The snippets come from "
                "pages of varying reliability; judge only on content, the caller handles source quality. "
                "Return ONLY JSON: {\"verdict\": \"SUPPORTED\"|\"CONTRADICTED\"|\"NOT_FOUND\", "
                "\"chunk_ids\": [int], \"rationale\": \"one sentence\"}. "
                "SUPPORTED = a snippet states the same fact. CONTRADICTED = a snippet states an "
                "incompatible fact. NOT_FOUND = snippets neither support nor contradict.")

_tiers_cache = None

def _load_tiers() -> dict:
    global _tiers_cache
    if _tiers_cache is None:
        import os
        with open(os.path.join(config.RULEBOOK_DIR, "source_tiers.yaml")) as f:
            _tiers_cache = yaml.safe_load(f)
    return _tiers_cache

def classify_source(url: str) -> str:
    """Deterministic tier from domain suffix matching. Editable in source_tiers.yaml."""
    tiers = _load_tiers()
    domain = urlparse(url).netloc.lower().removeprefix("www.")
    for tier in ("tier1", "tier2", "tier3"):
        for pattern in tiers.get(tier, []):
            p = pattern.lower()
            if domain == p.lstrip(".") or domain.endswith(p if p.startswith(".") else "." + p) \
               or (not p.startswith(".") and domain == p):
                return tier
    return "unknown"

def search_web(query: str, max_results: int = 5) -> list[dict]:
    provider = config.SEARCH_PROVIDER
    if provider == "mock":
        return MOCK_RESULTS[:max_results]
    if provider == "tavily" and config.TAVILY_API_KEY:
        import httpx
        r = httpx.post("https://api.tavily.com/search", timeout=20,
                       json={"api_key": config.TAVILY_API_KEY, "query": query,
                             "max_results": max_results})
        r.raise_for_status()
        return [{"title": x.get("title", ""), "url": x.get("url", ""),
                 "snippet": x.get("content", "")[:500]} for x in r.json().get("results", [])]
    # default: DuckDuckGo, free, no key
    from ddgs import DDGS
    out = []
    with DDGS() as d:
        for x in d.text(query, max_results=max_results):
            out.append({"title": x.get("title", ""), "url": x.get("href", x.get("url", "")),
                        "snippet": (x.get("body", "") or "")[:500]})
    time.sleep(config.SEARCH_DELAY_S)  # be polite; avoid rate bans on free tier
    return out

def _query_from_claim(text: str) -> str:
    # First ~12 content words; strip markdown/bullets/quotes for a cleaner query.
    words = re.sub(r"[●\*\"'`|_]", " ", text).split()
    return " ".join(words[:12])

def external_check(db: Session, doc: Document, claims: list[Claim],
                   skip_claim_ids: set[int], force: bool = False) -> int:
    """Run web-evidence checks on claims not already supported internally.
    Returns number of claims checked. Hard-capped by MAX_EXTERNAL_CHECKS.
    force=True skips the should_web_search pre-search gate (used for on-demand fetch)."""
    from .triage import should_web_search
    checked = 0
    for claim in claims:
        if claim.id in skip_claim_ids:
            continue
        if checked >= config.MAX_EXTERNAL_CHECKS:
            db.add(Check(claim_id=claim.id, check_name="external_evidence", result="not_applicable",
                         detail_json=json.dumps({"reason": f"cap of {config.MAX_EXTERNAL_CHECKS} external checks reached"}),
                         model_name="none"))
            continue
        # Pre-search gate: skip LLM search cost for claims unlikely to be web-verifiable.
        if not force and not should_web_search(db, claim.text):
            db.add(Check(claim_id=claim.id, check_name="external_evidence", result="not_applicable",
                         detail_json=json.dumps({"label": "search_skipped",
                                                 "reason": "claim not likely web-verifiable (pre-search gate)"}),
                         model_name="claim_triage"))
            continue
        try:
            results = search_web(_query_from_claim(claim.text))
        except Exception as e:
            db.add(Check(claim_id=claim.id, check_name="external_evidence", result="error",
                         detail_json=json.dumps({"reason": f"search failed: {str(e)[:200]}"}),
                         model_name="none"))
            continue
        checked += 1
        sources = [{"title": r["title"][:120], "url": r["url"],
                    "domain": urlparse(r["url"]).netloc, "tier": classify_source(r["url"])}
                   for r in results if r.get("url")]
        if not sources:
            db.add(Check(claim_id=claim.id, check_name="external_evidence", result="flag",
                         detail_json=json.dumps({"verdict": "INSUFFICIENT", "sources": [],
                                                 "rationale": "No web results found for this claim."}),
                         model_name="search"))
            continue
        snippets_xml = "\n".join(f'<chunk id="{i}">{r["snippet"]}</chunk>'
                                 for i, r in enumerate(results) if r.get("snippet"))
        try:
            raw = call_llm(db, "external_judge", JUDGE_SYSTEM,
                           f"<claim>{claim.text}</claim>\n{snippets_xml}")
            data = json.loads(raw)
            verdict = data.get("verdict", "NOT_FOUND")
        except LLMError as e:
            data, verdict = {"rationale": f"judge unavailable: {str(e)[:150]}"}, "ERROR"
        except json.JSONDecodeError:
            data, verdict = {"rationale": "judge returned invalid JSON"}, "ERROR"
        # Combine judge verdict with source quality of the supporting snippets
        used_ids = data.get("chunk_ids", [])
        used_tiers = [sources[i]["tier"] for i in used_ids if 0 <= i < len(sources)]
        best = ("tier1" if "tier1" in used_tiers else
                "tier2" if "tier2" in used_tiers else
                "unknown" if "unknown" in used_tiers else
                "tier3" if used_tiers else "none")
        if verdict == "SUPPORTED" and best in ("tier1", "tier2"):
            result, label = "pass", f"supported_by_{best}"
        elif verdict == "SUPPORTED":
            result, label = "flag", "weakly_sourced"  # blogs/unknown only
        elif verdict == "CONTRADICTED":
            result, label = "flag", "contradicted_by_web"
        elif verdict == "ERROR":
            result, label = "error", "judge_error"
        else:
            result, label = "flag", "unverified"
        detail = {"verdict": verdict, "label": label, "best_source_tier": best,
                  "sources": sources[:5], "rationale": data.get("rationale", "")}
        db.add(Check(claim_id=claim.id, check_name="external_evidence", result=result,
                     detail_json=json.dumps(detail),
                     model_name="mock" if config.LLM_MOCK else config.LLM_MODEL))
    db.flush()
    return checked
