"""Claim triage: classify each claim before the expensive pipeline stages run.

Two public functions:
  triage_claims()    — per-claim LLM classification (numerical fast-path is deterministic).
  should_web_search() — pre-search gate: LLM decides if a claim is worth searching.

Both follow the resilient-pipeline-stage pattern: LLM failures fall back to the
conservative option (factual_specific / True) so one bad call never kills the document.
"""
import json
import re
from sqlalchemy.orm import Session
from .models import Claim, Check
from .llm import call_llm, LLMError
from . import config

TRIAGE_SYSTEM = (
    "You classify individual claims from compliance and financial documents to decide "
    "whether they require evidence verification.\n\n"
    "Return ONLY JSON: {\"category\": \"<category>\", \"rationale\": \"<one sentence>\"}\n\n"
    "Categories:\n"
    "  document_meta      — structural or navigational text that describes the document "
    "itself rather than making a verifiable claim about the world. Includes: document "
    "titles (\"AI Tools Risk Assessment: Frameworks, Case Studies…\"), section headings "
    "(\"1. Introduction\", \"2. AI Risk Landscape\"), table-of-contents entries, scope or "
    "outline sentences (\"This document covers six things: the major global frameworks…\", "
    "\"Section 4 addresses this directly.\"), author biographical notes "
    "(\"During my time at HKSTP, I worked on…\"), acknowledgement lines, and disclaimer "
    "boilerplate. Does NOT require evidence verification.\n\n"
    "  general_trend      — widely-accepted background context describing how an industry, "
    "market, or technology broadly operates. No specific entity, figure, date, or event is "
    "asserted. Does NOT require verification.\n"
    "    Example: \"AI tools have moved into core business operations.\"\n"
    "    Example: \"Regulatory expectations around AI oversight have grown.\"\n\n"
    "  opinion_attributed — the author's own stated view, forecast, target, or rating where "
    "attribution is explicit in the sentence or its immediate context (\"we expect\", "
    "\"our view\", \"we initiate coverage\", \"we forecast\", \"management guided to\"). "
    "Does NOT require verification against external sources.\n\n"
    "  factual_specific   — a concrete, checkable assertion about a named entity, policy, "
    "regulation, event, or market condition. Includes what a named organisation does or "
    "said, what a regulation requires, or what occurred in a specific named period. "
    "Requires verification.\n\n"
    "  numerical          — contains a specific figure, percentage, currency amount, date, "
    "or named metric, regardless of framing. Always requires verification.\n\n"
    "When in doubt, classify as factual_specific — err toward verification, not away from it."
)

SEARCH_GATE_SYSTEM = (
    "A claim from a compliance document was not found in the firm's internal reference "
    "materials. Decide whether a web search would plausibly return useful evidence for or "
    "against this claim.\n\n"
    "Return ONLY JSON: {\"should_search\": true|false, \"reason\": \"<one sentence>\"}\n\n"
    "should_search: true  — the claim refers to a named regulation, regulator action, "
    "market index, public company metric, or named public event that a search engine "
    "would index.\n\n"
    "should_search: false — the claim is internal to the firm (\"our team has 45 "
    "professionals\"), a vague comparative without a named benchmark (\"the best in "
    "the market\"), or so general that no search result would specifically confirm or "
    "contradict it.\n\n"
    "When in doubt, classify as should_search: true — err toward checking."
)

VALID_CATEGORIES = {"document_meta", "general_trend", "opinion_attributed", "factual_specific", "numerical"}
SKIP_CATEGORIES = {"document_meta", "general_trend", "opinion_attributed"}

_NUMERICAL_RE = re.compile(r"\d|%|HK\$|\$|£|€|per cent", re.I)


def triage_claims(db: Session, doc, claims: list[Claim]) -> dict[int, str]:
    """Classify each claim. Returns dict[claim_id → category].

    Numerical claims are detected deterministically (no LLM call).
    Everything else uses one cheap LLM call per claim.
    On failure, falls back to factual_specific and writes an error Check row.
    Document is never failed by triage errors — caller proceeds with all claims.
    """
    results: dict[int, str] = {}
    model_name = "mock" if config.LLM_MOCK else config.LLM_MODEL

    for claim in claims:
        # Deterministic fast-path: any claim with a number always goes through full checks.
        if _NUMERICAL_RE.search(claim.text):
            db.add(Check(
                claim_id=claim.id, check_name="triage", result="pass",
                detail_json=json.dumps({
                    "category": "numerical",
                    "rationale": "Deterministic: claim contains numeric content and always requires verification.",
                }),
                model_name="rulebook",
            ))
            results[claim.id] = "numerical"
            continue

        # LLM path for non-numerical claims.
        try:
            raw = call_llm(db, "claim_triage", TRIAGE_SYSTEM, claim.text)
            data = json.loads(raw)
            category = data.get("category", "factual_specific")
            if category not in VALID_CATEGORIES:
                category = "factual_specific"
                data["category"] = category
        except LLMError as e:
            db.add(Check(
                claim_id=claim.id, check_name="triage", result="error",
                detail_json=json.dumps({"reason": f"triage unavailable: {str(e)[:150]}"}),
                model_name=model_name,
            ))
            results[claim.id] = "factual_specific"  # conservative: check it
            continue
        except json.JSONDecodeError:
            db.add(Check(
                claim_id=claim.id, check_name="triage", result="error",
                detail_json=json.dumps({"reason": "triage returned invalid JSON"}),
                model_name=model_name,
            ))
            results[claim.id] = "factual_specific"
            continue

        check_result = "soft_review" if category in SKIP_CATEGORIES else "pass"
        db.add(Check(
            claim_id=claim.id, check_name="triage", result=check_result,
            detail_json=json.dumps(data),
            model_name=model_name,
        ))
        results[claim.id] = category

    db.flush()
    return results


def should_web_search(db: Session, claim_text: str) -> bool:
    """Pre-search gate: ask LLM whether web search would plausibly help this claim.

    On any failure, returns True (conservative: rather check than skip).
    Does not write a Check row — the caller records the final external_evidence outcome.
    """
    try:
        raw = call_llm(db, "should_search", SEARCH_GATE_SYSTEM, claim_text)
        data = json.loads(raw)
        return bool(data.get("should_search", True))
    except (LLMError, json.JSONDecodeError):
        return True  # conservative fallback
