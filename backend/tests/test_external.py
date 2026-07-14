"""v2 acceptance: source tiers classify correctly; tier1-supported claims pass;
blog-only support flags as weakly_sourced; external stage only runs when requested."""
import json
from tests.conftest import auth
from app import config
from app import websearch

def test_tier_classification(client):
    cases = {
        "https://www.sfc.hk/en/circular.pdf": "tier1",
        "https://apps.sfc.hk/doc?x=1": "tier1",
        "https://www.hkma.gov.hk/eng/page": "tier1",
        "https://eur-lex.europa.eu/legal": "tier1",
        "https://www.reuters.com/article": "tier2",
        "https://someone.medium.com/post": "tier3",
        "https://myblog.substack.com/p/x": "tier3",
        "https://random-vendor-site.io/blog": "unknown",
    }
    for url, want in cases.items():
        assert websearch.classify_source(url) == want, url

def _upload_and_process(client, tok, name, body, external):
    r = client.post("/documents", files={"file": (name, body, "text/plain")}, headers=auth(tok))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process?external={'true' if external else 'false'}", headers=auth(tok))
    return client.get(f"/documents/{doc_id}", headers=auth(tok)).json()

def test_tier1_support_passes(client, tokens):
    config.SEARCH_PROVIDER = "mock"
    websearch.MOCK_RESULTS = [
        {"title": "SFC Circular on GenAI", "url": "https://www.sfc.hk/en/circ.pdf",
         "snippet": "The SFC circular requires licensed corporations to monitor generative AI output continuously with 90% coverage."},
    ]
    doc = _upload_and_process(client, tokens["a"], "ext1.txt",
        b"The SFC circular requires licensed corporations to monitor generative AI output continuously with 90% coverage.",
        external=True)
    ext = [c for cl in doc["claims"] for c in cl["checks"] if c["name"] == "external_evidence"]
    assert ext, "external check missing"
    assert any(c["result"] == "pass" and c["detail"]["best_source_tier"] == "tier1" for c in ext), ext

def test_blog_only_flags_weak(client, tokens):
    config.SEARCH_PROVIDER = "mock"
    websearch.MOCK_RESULTS = [
        {"title": "My hot take", "url": "https://guru.medium.com/ai-post",
         "snippet": "Project Nightjar raised 400 million dollars in funding during 2026 for compliance robots."},
    ]
    doc = _upload_and_process(client, tokens["a"], "ext2.txt",
        b"Project Nightjar raised 400 million dollars in funding during 2026 for compliance robots.",
        external=True)
    ext = [c for cl in doc["claims"] for c in cl["checks"] if c["name"] == "external_evidence"]
    assert any(c["result"] == "flag" and c["detail"]["label"] == "weakly_sourced" for c in ext), ext

def test_external_off_by_default(client, tokens):
    doc = _upload_and_process(client, tokens["a"], "ext3.txt",
        b"Fund returns of 7% were recorded in 2025 according to internal review.", external=False)
    ext = [c for cl in doc["claims"] for c in cl["checks"] if c["name"] == "external_evidence"]
    assert ext == []
