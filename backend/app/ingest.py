"""File ingestion: .docx / .pdf / .txt -> plain text with stable offsets."""
import hashlib
import io
import os
from fastapi import HTTPException
from . import config

def extract_text(filename: str, blob: bytes) -> str:
    name = filename.lower()
    if name.endswith(".txt"):
        return blob.decode("utf-8", errors="replace")
    if name.endswith(".docx"):
        import docx
        d = docx.Document(io.BytesIO(blob))
        return "\n".join(p.text for p in d.paragraphs)
    if name.endswith(".pdf"):
        import pdfplumber
        out = []
        with pdfplumber.open(io.BytesIO(blob)) as pdf:
            for page in pdf.pages:
                out.append(page.extract_text() or "")
        return "\n".join(out)
    raise HTTPException(422, "Unsupported file type (use .docx, .pdf, or .txt)")

def store_file(org_id: int, sha: str, blob: bytes) -> str:
    d = os.path.join(config.UPLOAD_DIR, str(org_id))
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, sha)
    with open(path, "wb") as f:
        f.write(blob)
    return path

def sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()
