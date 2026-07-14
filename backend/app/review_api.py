"""Human decisions on flagged claims. A document is 'reviewed' when every flagged claim has a decision."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from .db import get_db
from .models import Claim, Check, Decision, Document, User
from .auth import current_user
from .audit import append_audit

router = APIRouter(prefix="/decisions", tags=["review"])

class DecisionIn(BaseModel):
    claim_id: int
    decision: str  # approve|reject|edit_required
    comment: str = ""

@router.post("")
def decide(body: DecisionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if body.decision not in ("approve", "reject", "edit_required"):
        raise HTTPException(422, "decision must be approve|reject|edit_required")
    claim = db.get(Claim, body.claim_id)
    if not claim or claim.document.org_id != user.org_id:
        raise HTTPException(404, "Claim not found")
    d = Decision(claim_id=claim.id, user_id=user.id, decision=body.decision, comment=body.comment)
    db.add(d); db.flush()
    append_audit(db, user.org_id, "human_decision",
                 {"claim_id": claim.id, "document_id": claim.document_id,
                  "decision": body.decision, "comment": body.comment, "by": user.email})
    # If every flagged claim on the document now has a decision, mark reviewed.
    doc = claim.document
    flagged = (db.query(Claim).join(Check).filter(Claim.document_id == doc.id, Check.result == "flag")
               .distinct().all())
    undecided = [c for c in flagged if not c.decisions]
    if doc.status == "ready" and not undecided:
        doc.status = "reviewed"
        append_audit(db, user.org_id, "document_reviewed", {"document_id": doc.id, "by": user.email})
    db.commit()
    return {"ok": True, "document_status": doc.status}
