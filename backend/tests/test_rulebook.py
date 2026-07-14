"""Task 2.4 acceptance: banned phrase flagged; missing disclosure flagged; sums checked; YAML-driven."""
import json
from tests.conftest import auth

RISKY = (b"Our flagship fund delivered returns of 18% in 2025 with guaranteed returns for all clients. "
         b"The portfolio allocation comprises 40% equities, 35% bonds and 30% alternatives.")

def test_rulebook_flags(client, tokens):
    r = client.post("/documents", files={"file": ("risky.txt", RISKY, "text/plain")}, headers=auth(tokens["a"]))
    doc_id = r.json()["document_id"]
    client.post(f"/documents/{doc_id}/process", headers=auth(tokens["a"]))
    doc = client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).json()
    assert doc["status"] == "ready"
    names = [c["name"] for cl in doc["claims"] for c in cl["checks"]]
    results = {c["name"]: c["result"] for cl in doc["claims"] for c in cl["checks"]}
    assert any(n.startswith("banned_phrase:absolute_return_language") for n in names)
    assert results.get("required_disclosure:performance_risk_warning") == "flag"  # no risk warning present
    assert any(n == "numeric_consistency" for n in names)  # 40+35+30 = 105
