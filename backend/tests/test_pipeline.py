"""Tasks 2.1/2.3/2.5/2.6/3.2 acceptance: ingestion formats, dedupe 409, grounding CONTRADICTED, report PDF."""
import io
from tests.conftest import auth

def _docx_bytes(text):
    import docx
    d = docx.Document(); d.add_paragraph(text)
    b = io.BytesIO(); d.save(b); return b.getvalue()

def test_docx_ingest_and_dedupe(client, tokens):
    blob = _docx_bytes("The fund returned 9% in 2025. Investment involves risk.")
    r1 = client.post("/documents", files={"file": ("f.docx", blob, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}, headers=auth(tokens["a"]))
    assert r1.status_code == 200
    r2 = client.post("/documents", files={"file": ("f.docx", blob, "application/octet-stream")}, headers=auth(tokens["a"]))
    assert r2.status_code == 409

def test_grounding_contradiction(client, tokens):
    ref = (b"Official fund factsheet: the Alpha Growth Fund management fee is not above 1% per annum. "
           b"The fund was launched in 2019 and invests in Asian equities.")
    client.post("/documents?kind=reference", files={"file": ("factsheet.txt", ref, "text/plain")}, headers=auth(tokens["b"]))
    claim_doc = b"The Alpha Growth Fund management fee is above 1% per annum for retail investors."
    r = client.post("/documents", files={"file": ("draft.txt", claim_doc, "text/plain")}, headers=auth(tokens["b"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["b"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["b"])).json()
    grounding = [c for cl in doc["claims"] for c in cl["checks"] if c["name"] == "grounding"]
    assert grounding, "grounding check missing"
    assert any(c["detail"].get("verdict") == "CONTRADICTED" for c in grounding), grounding

def test_decision_flow_and_report(client, tokens):
    blob = (b"Clients enjoy guaranteed returns of 15% with our flagship strategy. "
            b"The strategy allocation comprises 50% equities, 30% bonds and 25% cash.")
    r = client.post("/documents", files={"file": ("flow.txt", blob, "text/plain")}, headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc["status"] == "ready"
    flagged = [cl for cl in doc["claims"] if any(c["result"] == "flag" for c in cl["checks"])]
    for cl in flagged:
        r = client.post("/decisions", json={"claim_id": cl["id"], "decision": "reject",
                                            "comment": "Rewrite without absolute language"}, headers=auth(tokens["a"]))
        assert r.status_code == 200
    doc2 = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc2["status"] == "reviewed"
    rep = client.get(f"/documents/{doc_id}/report", headers=auth(tokens["a"]))
    assert rep.status_code == 200 and rep.content[:4] == b"%PDF" and len(rep.content) > 3000

def test_one_bad_chunk_does_not_kill_document(client, tokens, monkeypatch):
    """v5 fix: a single chunk that fails LLM extraction should not error the whole document
    as long as at least one other chunk succeeds."""
    from app import claims as claims_mod
    calls = {"n": 0}
    real_call_llm = claims_mod.call_llm
    def flaky(db, purpose, system, user, expect_json=True):
        calls["n"] += 1
        if purpose == "claim_extraction" and calls["n"] == 1:
            from app.llm import LLMError
            raise LLMError("simulated truncated response — chunk 1 fails")
        return real_call_llm(db, purpose, system, user, expect_json)
    monkeypatch.setattr(claims_mod, "call_llm", flaky)

    # Force two chunks by shrinking chunk size for this test
    from app import config as cfg
    old_words, old_overlap = cfg.CHUNK_WORDS, cfg.CHUNK_OVERLAP_WORDS
    cfg.CHUNK_WORDS, cfg.CHUNK_OVERLAP_WORDS = 8, 0
    try:
        long_doc = (b"Our fund returned 12% in 2025 with guaranteed returns. " * 4)
        r = client.post("/documents", files={"file": ("flaky.txt", long_doc, "text/plain")}, headers=auth(tokens["a"]))
        doc_id = r.json()["document_id"]
        client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
        doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    finally:
        cfg.CHUNK_WORDS, cfg.CHUNK_OVERLAP_WORDS = old_words, old_overlap

    assert doc["status"] == "ready", doc  # NOT "error" — this is the fix being verified
    assert len(doc["claims"]) > 0, "second chunk should still have produced claims"

def test_triage_general_trend_skips_grounding(client, tokens, monkeypatch):
    """Claims the triage LLM classifies as general_trend must receive a soft_review Check
    and must NOT receive a grounding Check — the expensive stage is bypassed entirely."""
    import json as _json
    from app import triage as triage_mod
    real = triage_mod.call_llm
    def override(db, purpose, system, user, expect_json=True):
        if purpose == "claim_triage":
            return _json.dumps({"category": "general_trend",
                                "rationale": "Mock: broad industry context, no source needed."})
        return real(db, purpose, system, user, expect_json)
    monkeypatch.setattr(triage_mod, "call_llm", override)
    # "best" keyword → extracted by mock extractor; no digits → goes through LLM triage path.
    blob = b"Industry best practices return better outcomes through human oversight."
    r = client.post("/documents", files={"file": ("triage_t1.txt", blob, "text/plain")},
                    headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc["status"] == "ready", doc
    for cl in doc["claims"]:
        triage_checks = [c for c in cl["checks"] if c["name"] == "triage"]
        grounding_checks = [c for c in cl["checks"] if c["name"] == "grounding"]
        assert triage_checks and triage_checks[0]["result"] == "soft_review", \
            f"expected soft_review triage result, got {triage_checks}"
        assert not grounding_checks, \
            f"general_trend claim must not receive a grounding check: {grounding_checks}"


def test_triage_failure_falls_back_to_factual(client, tokens, monkeypatch):
    """An LLM failure during triage must not kill the document. The failing claim gets
    an error Check but falls back to factual_specific — grounding still runs on it."""
    from app import triage as triage_mod
    from app.llm import LLMError
    real = triage_mod.call_llm
    def flaky(db, purpose, system, user, expect_json=True):
        if purpose == "claim_triage":
            raise LLMError("simulated triage 429")
        return real(db, purpose, system, user, expect_json)
    monkeypatch.setattr(triage_mod, "call_llm", flaky)
    blob = b"AI tools best return compliance value through human oversight practices."
    r = client.post("/documents", files={"file": ("triage_t2.txt", blob, "text/plain")},
                    headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc["status"] == "ready", f"triage failure must not kill the document: {doc}"
    for cl in doc["claims"]:
        triage_checks = [c for c in cl["checks"] if c["name"] == "triage"]
        assert triage_checks and triage_checks[0]["result"] == "error", \
            f"expected error triage result, got {triage_checks}"
        # Grounding still ran on the fallback-to-factual claim
        grounding_checks = [c for c in cl["checks"] if c["name"] == "grounding"]
        assert grounding_checks, "grounding must still run after triage failure fallback"


def test_soft_review_does_not_block_reviewed_status(client, tokens, monkeypatch):
    """A soft_review claim needs no decision. After deciding on every flagged claim,
    the document must reach 'reviewed' without touching the soft_review claim."""
    import json as _json
    from app import triage as triage_mod
    real = triage_mod.call_llm
    def override(db, purpose, system, user, expect_json=True):
        if purpose == "claim_triage":
            return _json.dumps({"category": "general_trend",
                                "rationale": "Mock: general context."})
        return real(db, purpose, system, user, expect_json)
    monkeypatch.setattr(triage_mod, "call_llm", override)
    # First sentence: "best" keyword, no digits → soft_review via monkeypatched triage.
    # Second sentence: "guaranteed returns" + "15%" → numerical fast-path + rulebook flag.
    blob = (b"Industry best practices return better value through oversight. "
            b"Clients enjoy guaranteed returns of 15% from our strategy.")
    r = client.post("/documents", files={"file": ("triage_t3.txt", blob, "text/plain")},
                    headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc["status"] == "ready", doc
    flagged = [cl for cl in doc["claims"] if any(c["result"] == "flag" for c in cl["checks"])]
    assert flagged, "expected at least one flagged claim from 'guaranteed returns 15%'"
    for cl in flagged:
        res = client.post("/decisions",
                          json={"claim_id": cl["id"], "decision": "reject", "comment": "test"},
                          headers=auth(tokens["a"]))
        assert res.status_code == 200
    doc2 = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc2["status"] == "reviewed", \
        f"soft_review claim must not block 'reviewed' transition, got {doc2['status']}"


def test_triage_document_meta_skipped(client, tokens, monkeypatch):
    """Claims the triage LLM classifies as document_meta (titles, section headers, outline
    sentences) must receive a soft_review Check and must NOT receive a grounding Check."""
    import json as _json
    from app import triage as triage_mod
    real = triage_mod.call_llm
    def override(db, purpose, system, user, expect_json=True):
        if purpose == "claim_triage":
            return _json.dumps({"category": "document_meta",
                                "rationale": "Mock: document title, not a checkable claim."})
        return real(db, purpose, system, user, expect_json)
    monkeypatch.setattr(triage_mod, "call_llm", override)
    # "best" triggers mock extraction; no digits → goes through LLM triage (not numerical fast-path)
    blob = b"AI Risk Assessment: A Best Practice Framework for Evaluating AI Systems."
    r = client.post("/documents", files={"file": ("meta_t1.txt", blob, "text/plain")},
                    headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc["status"] == "ready", doc
    for cl in doc["claims"]:
        triage_checks = [c for c in cl["checks"] if c["name"] == "triage"]
        grounding_checks = [c for c in cl["checks"] if c["name"] == "grounding"]
        assert triage_checks and triage_checks[0]["result"] == "soft_review", \
            f"expected soft_review for document_meta, got {triage_checks}"
        assert not grounding_checks, \
            f"document_meta claim must not receive a grounding check: {grounding_checks}"


def test_suggest_rewrite_endpoint(client, tokens):
    """suggest-rewrite returns a text suggestion for a claim with a grounding flag.
    A reference doc is uploaded so grounding runs; low-overlap claim → NOT_FOUND → flag."""
    ref = b"Alpha Beta Fund management fee is 1.25% per annum. Risk involves market volatility."
    client.post("/documents?kind=reference",
                files={"file": ("ref_sug.txt", ref, "text/plain")}, headers=auth(tokens["a"]))
    # Claim is unrelated to reference → grounding returns NOT_FOUND (flag); has % → mock extracts it
    body = b"AI governance frameworks require human oversight of 100% of automated decisions."
    r = client.post("/documents", files={"file": ("sug_t1.txt", body, "text/plain")},
                    headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    grounding_flag = next(
        (cl for cl in doc["claims"]
         if any(c["name"] == "grounding" and c["result"] == "flag" for c in cl["checks"])),
        None)
    assert grounding_flag is not None, "expected at least one grounding flag"
    r2 = client.post(f"/documents/{doc_id}/claims/{grounding_flag['id']}/suggest-rewrite",
                     headers=auth(tokens["a"]))
    assert r2.status_code == 200, r2.json()
    data = r2.json()
    assert "suggestion" in data and len(data["suggestion"]) > 10
    assert "verdict" in data


def test_grounding_judge_failure_does_not_kill_document(client, tokens, monkeypatch):
    """v6 fix: rate-limited/unavailable grounding judge produces per-claim 'error' checks,
    but the document still completes and is reviewable."""
    from app import grounding as g
    from app.llm import LLMError
    def dead_judge(db, purpose, system, user, expect_json=True):
        raise LLMError("simulated 429 rate limit from provider")
    monkeypatch.setattr(g, "call_llm", dead_judge)
    ref = b"Reference: the fund fee is 1% per annum. Investment involves risk."
    client.post("/documents?kind=reference", files={"file": ("r6.txt", ref, "text/plain")}, headers=auth(tokens["a"]))
    body = b"The fund fee is 2% per annum according to our latest projections."
    r = client.post("/documents", files={"file": ("v6.txt", body, "text/plain")}, headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc["status"] == "ready", doc
    grounding_checks = [c for cl in doc["claims"] for c in cl["checks"] if c["name"] == "grounding"]
    assert grounding_checks and all(c["result"] == "error" for c in grounding_checks)
