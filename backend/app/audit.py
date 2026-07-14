"""Hash-chained, append-only audit log. Core product differentiator.

hash = sha256(prev_hash + seq + event_type + canonical_json(payload) + timestamp_iso)
"""
import hashlib
import json
import datetime as dt
from sqlalchemy.orm import Session
from .models import AuditLog

GENESIS = "0" * 64

def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

def _compute(prev_hash: str, seq: int, event_type: str, payload_json: str, ts_iso: str) -> str:
    material = f"{prev_hash}|{seq}|{event_type}|{payload_json}|{ts_iso}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()

def append_audit(db: Session, org_id: int, event_type: str, payload: dict) -> AuditLog:
    last = (db.query(AuditLog).filter(AuditLog.org_id == org_id)
            .order_by(AuditLog.seq.desc()).first())
    seq = (last.seq + 1) if last else 1
    prev_hash = last.hash if last else GENESIS
    ts = dt.datetime.utcnow()
    payload_json = _canonical(payload)
    h = _compute(prev_hash, seq, event_type, payload_json, ts.isoformat())
    row = AuditLog(org_id=org_id, seq=seq, event_type=event_type,
                   payload_json=payload_json, prev_hash=prev_hash, hash=h, created_at=ts)
    db.add(row)
    db.flush()
    return row

def verify_chain(db: Session, org_id: int) -> dict:
    rows = (db.query(AuditLog).filter(AuditLog.org_id == org_id)
            .order_by(AuditLog.seq.asc()).all())
    prev = GENESIS
    for r in rows:
        if r.prev_hash != prev:
            return {"ok": False, "broken_at_seq": r.seq, "reason": "prev_hash mismatch"}
        expect = _compute(r.prev_hash, r.seq, r.event_type, r.payload_json, r.created_at.isoformat())
        if expect != r.hash:
            return {"ok": False, "broken_at_seq": r.seq, "reason": "hash mismatch"}
        prev = r.hash
    return {"ok": True, "length": len(rows)}
