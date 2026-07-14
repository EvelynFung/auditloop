"""Email+password auth, JWT sessions, org-scoped access, admin/reviewer roles."""
import datetime as dt
from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel, EmailStr
import bcrypt
from jose import jwt, JWTError
from sqlalchemy.orm import Session
from .db import get_db
from .models import Org, User
from .audit import append_audit
from . import config

router = APIRouter(prefix="/auth", tags=["auth"])
def _hash(p: str) -> str:
    return bcrypt.hashpw(p.encode()[:72], bcrypt.gensalt()).decode()

def _verify(p: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(p.encode()[:72], h.encode())
    except ValueError:
        return False

class RegisterOrg(BaseModel):
    org_name: str
    email: EmailStr
    password: str

class Login(BaseModel):
    email: EmailStr
    password: str

class CreateUser(BaseModel):
    email: EmailStr
    password: str
    role: str = "reviewer"

def make_token(user: User) -> str:
    exp = dt.datetime.utcnow() + dt.timedelta(minutes=config.JWT_EXPIRE_MINUTES)
    return jwt.encode({"sub": str(user.id), "org": user.org_id, "role": user.role, "exp": exp},
                      config.JWT_SECRET, algorithm=config.JWT_ALGO)

def current_user(authorization: str = Header(default=""), db: Session = Depends(get_db)) -> User:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing bearer token")
    try:
        data = jwt.decode(authorization[7:], config.JWT_SECRET, algorithms=[config.JWT_ALGO])
    except JWTError:
        raise HTTPException(401, "Invalid or expired token")
    user = db.get(User, int(data["sub"]))
    if not user:
        raise HTTPException(401, "Unknown user")
    return user

def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Admin role required")
    return user

@router.post("/register-org")
def register_org(body: RegisterOrg, db: Session = Depends(get_db)):
    if db.query(Org).filter(Org.name == body.org_name).first():
        raise HTTPException(409, "Org name already exists")
    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(409, "Email already registered")
    org = Org(name=body.org_name)
    db.add(org); db.flush()
    user = User(org_id=org.id, email=body.email, password_hash=_hash(body.password), role="admin")
    db.add(user); db.flush()
    append_audit(db, org.id, "org_registered", {"org": org.name, "admin": user.email})
    db.commit()
    return {"org_id": org.id, "token": make_token(user)}

@router.post("/login")
def login(body: Login, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == body.email).first()
    if not user or not _verify(body.password, user.password_hash):
        raise HTTPException(401, "Invalid credentials")
    return {"token": make_token(user), "role": user.role, "org_id": user.org_id}

@router.post("/users")
def create_user(body: CreateUser, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if body.role not in ("admin", "reviewer"):
        raise HTTPException(422, "role must be admin or reviewer")
    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(409, "Email already registered")
    user = User(org_id=admin.org_id, email=body.email, password_hash=_hash(body.password), role=body.role)
    db.add(user); db.flush()
    append_audit(db, admin.org_id, "user_created", {"email": user.email, "role": user.role, "by": admin.email})
    db.commit()
    return {"user_id": user.id}
