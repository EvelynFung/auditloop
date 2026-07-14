"""v4 acceptance: reference upload admin-only; analytics admin-only and correct shape."""
from tests.conftest import auth

def test_reviewer_cannot_upload_reference(client, tokens):
    client.post("/auth/users", json={"email": "emp@alpha.hk", "password": "pw12345", "role": "reviewer"},
                headers=auth(tokens["a"]))
    tok = client.post("/auth/login", json={"email": "emp@alpha.hk", "password": "pw12345"}).json()["token"]
    r = client.post("/documents?kind=reference",
                    files={"file": ("ref.txt", b"internal policy text", "text/plain")}, headers=auth(tok))
    assert r.status_code == 403
    r2 = client.post("/documents", files={"file": ("mine.txt", b"My fund returned 8% in 2025.", "text/plain")},
                     headers=auth(tok))
    assert r2.status_code == 200  # employees can upload review docs

def test_analytics_admin_only(client, tokens):
    tok = client.post("/auth/login", json={"email": "emp@alpha.hk", "password": "pw12345"}).json()["token"]
    assert client.get("/orgs/analytics", headers=auth(tok)).status_code == 403
    r = client.get("/orgs/analytics", headers=auth(tokens["a"]))
    assert r.status_code == 200
    a = r.json()
    for key in ("documents_total", "flags_by_check", "decisions_by_type", "claims_total", "llm_cost_month_usd"):
        assert key in a
