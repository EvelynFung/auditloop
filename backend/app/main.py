from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import os
from .db import Base, engine
from . import auth, documents_api, review_api, reports_api

Base.metadata.create_all(bind=engine)

app = FastAPI(title="AuditLoop", version="0.1.0")
app.include_router(auth.router)
app.include_router(documents_api.router)
app.include_router(review_api.router)
app.include_router(reports_api.router)

@app.get("/health")
def health():
    return {"status": "ok"}

static_dir = os.path.join(os.path.dirname(__file__), "..", "static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.get("/")
def index():
    return FileResponse(os.path.join(static_dir, "index.html"))
