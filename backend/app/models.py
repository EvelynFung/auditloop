import datetime as dt
from sqlalchemy import (Column, Integer, String, Text, DateTime, ForeignKey, Float, event)
from sqlalchemy.orm import relationship
from .db import Base

def now():
    return dt.datetime.utcnow()

class Org(Base):
    __tablename__ = "orgs"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    created_at = Column(DateTime, default=now)

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    org_id = Column(Integer, ForeignKey("orgs.id"), nullable=False, index=True)
    email = Column(String(200), nullable=False, unique=True)
    password_hash = Column(String(200), nullable=False)
    role = Column(String(20), nullable=False, default="reviewer")  # admin|reviewer
    created_at = Column(DateTime, default=now)

class Document(Base):
    __tablename__ = "documents"
    id = Column(Integer, primary_key=True)
    org_id = Column(Integer, ForeignKey("orgs.id"), nullable=False, index=True)
    filename = Column(String(300), nullable=False)
    sha256 = Column(String(64), nullable=False, index=True)
    kind = Column(String(20), nullable=False, default="review")  # review|reference
    status = Column(String(20), nullable=False, default="uploaded")  # uploaded|processing|ready|reviewed|error
    error = Column(Text)
    text = Column(Text)
    uploaded_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=now)
    claims = relationship("Claim", back_populates="document")

class Claim(Base):
    __tablename__ = "claims"
    id = Column(Integer, primary_key=True)
    document_id = Column(Integer, ForeignKey("documents.id"), nullable=False, index=True)
    text = Column(Text, nullable=False)
    claim_type = Column(String(30), nullable=False, default="other")
    char_start = Column(Integer, nullable=False, default=0)
    char_end = Column(Integer, nullable=False, default=0)
    document = relationship("Document", back_populates="claims")
    checks = relationship("Check", back_populates="claim")
    decisions = relationship("Decision", back_populates="claim")

class Check(Base):
    __tablename__ = "checks"
    id = Column(Integer, primary_key=True)
    claim_id = Column(Integer, ForeignKey("claims.id"), nullable=False, index=True)
    check_name = Column(String(60), nullable=False)
    result = Column(String(20), nullable=False)  # pass|flag|error|not_applicable
    detail_json = Column(Text, default="{}")
    model_name = Column(String(60))
    created_at = Column(DateTime, default=now)
    claim = relationship("Claim", back_populates="checks")

class Decision(Base):
    __tablename__ = "decisions"
    id = Column(Integer, primary_key=True)
    claim_id = Column(Integer, ForeignKey("claims.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    decision = Column(String(20), nullable=False)  # approve|reject|edit_required
    comment = Column(Text, default="")
    created_at = Column(DateTime, default=now)
    claim = relationship("Claim", back_populates="decisions")

class AuditLog(Base):
    __tablename__ = "audit_log"
    id = Column(Integer, primary_key=True)
    org_id = Column(Integer, ForeignKey("orgs.id"), nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    event_type = Column(String(60), nullable=False)
    payload_json = Column(Text, nullable=False)
    prev_hash = Column(String(64), nullable=False)
    hash = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=now)

class LLMCall(Base):
    __tablename__ = "llm_calls"
    id = Column(Integer, primary_key=True)
    purpose = Column(String(60), nullable=False)
    model = Column(String(60), nullable=False)
    tokens_in = Column(Integer, default=0)
    tokens_out = Column(Integer, default=0)
    cost_usd = Column(Float, default=0.0)
    created_at = Column(DateTime, default=now)

class Embedding(Base):
    __tablename__ = "embeddings"
    id = Column(Integer, primary_key=True)
    org_id = Column(Integer, ForeignKey("orgs.id"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id"), nullable=False, index=True)
    chunk_index = Column(Integer, nullable=False)
    chunk_text = Column(Text, nullable=False)

# --- Immutability guard: audit_log rows can never be updated or deleted via ORM ---
@event.listens_for(AuditLog, "before_update")
def _no_update(mapper, connection, target):
    raise RuntimeError("audit_log rows are immutable (update blocked)")

@event.listens_for(AuditLog, "before_delete")
def _no_delete(mapper, connection, target):
    raise RuntimeError("audit_log rows are immutable (delete blocked)")
