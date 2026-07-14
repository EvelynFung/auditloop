"""Task 1.3 acceptance: 100-event chain verifies; tampering detected at exact seq; ORM update blocked."""
from sqlalchemy import text as sqltext
from tests.conftest import auth

def test_chain_append_verify_and_tamper(client, tokens):
    from app.db import SessionLocal
    from app.audit import append_audit, verify_chain
    from app.models import AuditLog
    db = SessionLocal()
    org_id = tokens["a_org"]
    base = db.query(AuditLog).filter(AuditLog.org_id == org_id).count()
    for i in range(100):
        append_audit(db, org_id, "test_event", {"i": i})
    db.commit()
    assert verify_chain(db, org_id)["ok"] is True

    # Tamper via raw SQL at seq = base+50 (bypassing ORM guard on purpose)
    target_seq = base + 50
    db.execute(sqltext("UPDATE audit_log SET payload_json='{\"i\":\"tampered\"}' WHERE org_id=:o AND seq=:s"),
               {"o": org_id, "s": target_seq})
    db.commit()
    res = verify_chain(db, org_id)
    assert res["ok"] is False and res["broken_at_seq"] == target_seq
    db.close()

def test_orm_update_blocked(client, tokens):
    import pytest
    from app.db import SessionLocal
    from app.models import AuditLog
    db = SessionLocal()
    row = db.query(AuditLog).filter(AuditLog.org_id == tokens["b_org"]).first()
    row.event_type = "hacked"
    with pytest.raises(Exception):
        db.commit()
    db.rollback(); db.close()
