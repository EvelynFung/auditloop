import os, sys, tempfile
os.environ["AUDITLOOP_DB_URL"] = "sqlite:///./test_auditloop.db"
os.environ["AUDITLOOP_LLM_MOCK"] = "1"
os.environ["AUDITLOOP_UPLOAD_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest
from fastapi.testclient import TestClient

@pytest.fixture(scope="session")
def client():
    if os.path.exists("test_auditloop.db"):
        os.remove("test_auditloop.db")
    from app.main import app
    with TestClient(app) as c:
        yield c

@pytest.fixture(scope="session")
def tokens(client):
    a = client.post("/auth/register-org", json={"org_name": "Alpha AM", "email": "admin@alpha.hk", "password": "pw12345"}).json()
    b = client.post("/auth/register-org", json={"org_name": "Beta Sec", "email": "admin@beta.hk", "password": "pw12345"}).json()
    return {"a": a["token"], "b": b["token"], "a_org": a["org_id"], "b_org": b["org_id"]}

def auth(tok):
    return {"Authorization": f"Bearer {tok}"}
