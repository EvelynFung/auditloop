"""Deterministic rulebook engine. Rules live in YAML (per-vertical, per-org overridable).
Rule types: banned_phrases, required_disclosure, numeric_consistency. No LLM involved."""
import json
import os
import re
import yaml
from sqlalchemy.orm import Session
from .models import Document, Check
from . import config

def load_rulebook(name: str = "sfc_hk", org_id: int | None = None) -> dict:
    if org_id is not None:
        org_path = os.path.join(config.RULEBOOK_DIR, f"org_{org_id}.yaml")
        if os.path.exists(org_path):
            with open(org_path) as f:
                return yaml.safe_load(f)
    with open(os.path.join(config.RULEBOOK_DIR, f"{name}.yaml")) as f:
        return yaml.safe_load(f)

def _check_banned(rule, text):
    hits = [p for p in rule["phrases"] if re.search(re.escape(p), text, re.I)]
    return hits

def _check_disclosure(rule, text):
    trig = [t for t in rule["triggers"] if re.search(t, text, re.I)]
    if not trig:
        return None  # rule not triggered
    present = any(re.search(d, text, re.I) for d in rule["disclosures"])
    return {"triggered_by": trig, "disclosure_present": present}

def _check_numeric(text):
    """Percentage groups introduced by allocation-style phrasing should sum to ~100."""
    issues = []
    for m in re.finditer(r"(allocat\w+|breakdown|split|comprise[sd]?)[^.]*\.", text, re.I):
        sent = m.group(0)
        nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", sent)]
        if len(nums) >= 2 and abs(sum(nums) - 100.0) > 0.5:
            issues.append({"sentence": sent.strip()[:200], "sum": sum(nums)})
    return issues

def run_rulebook(db: Session, doc: Document, claim_map: dict) -> None:
    """claim_map: claim_id -> claim; rules run doc-wide, results attach to overlapping claims,
    or to a synthetic doc-level claim when nothing overlaps."""
    rb = load_rulebook(org_id=doc.org_id)
    text = doc.text or ""

    def attach(check_name, result, detail, span=None):
        target = None
        if span:
            for cid, c in claim_map.items():
                if c.char_start <= span[0] < c.char_end or span[0] <= c.char_start < span[1]:
                    target = cid
                    break
        if target is None and claim_map:
            target = next(iter(claim_map))
        if target is None:
            return
        db.add(Check(claim_id=target, check_name=check_name, result=result,
                     detail_json=json.dumps(detail), model_name="rulebook"))

    for rule in rb.get("rules", []):
        rtype = rule["type"]
        if rtype == "banned_phrases":
            for phrase in _check_banned(rule, text):
                i = text.lower().find(phrase.lower())
                attach(f"banned_phrase:{rule['name']}", "flag",
                       {"phrase": phrase, "rule": rule["name"]}, span=(i, i + len(phrase)))
        elif rtype == "required_disclosure":
            res = _check_disclosure(rule, text)
            if res is None:
                continue
            attach(f"required_disclosure:{rule['name']}",
                   "pass" if res["disclosure_present"] else "flag", res)
        elif rtype == "numeric_consistency":
            for issue in _check_numeric(text):
                i = text.find(issue["sentence"][:50])
                attach("numeric_consistency", "flag", issue, span=(max(i, 0), max(i, 0) + 50))
    db.flush()
