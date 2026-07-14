"""Task 1.4 acceptance: cross-org access returns 404; roles enforced."""
from tests.conftest import auth

def test_cross_org_isolation(client, tokens):
    r = client.post("/documents", files={"file": ("a.txt", b"Org A fund returned 12% last year. Investment involves risk.", "text/plain")},
                    headers=auth(tokens["a"]))
    assert r.status_code == 200, r.text
    doc_id = r.json()["document_id"]
    assert client.get(f"/documents/{doc_id}", headers=auth(tokens["a"])).status_code == 200
    assert client.get(f"/documents/{doc_id}", headers=auth(tokens["b"])).status_code == 404

def test_reviewer_cannot_create_users(client, tokens):
    client.post("/auth/users", json={"email": "rev@alpha.hk", "password": "pw12345", "role": "reviewer"},
                headers=auth(tokens["a"]))
    tok = client.post("/auth/login", json={"email": "rev@alpha.hk", "password": "pw12345"}).json()["token"]
    r = client.post("/auth/users", json={"email": "x@alpha.hk", "password": "pw12345"}, headers=auth(tok))
    assert r.status_code == 403
