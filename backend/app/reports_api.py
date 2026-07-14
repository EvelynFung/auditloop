"""Evidence report: the artifact the compliance officer files. PDF via reportlab."""
import io
import json
import datetime as dt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from sqlalchemy.orm import Session
from .db import get_db
from .models import Document, Claim, Check, Decision, User, Org
from .auth import current_user, require_admin
from .audit import verify_chain, append_audit
from . import config

router = APIRouter(tags=["reports"])

INK = colors.HexColor("#16233A")     # ledger ink
PASS = colors.HexColor("#1E6B45")    # ledger green
FLAG = colors.HexColor("#B3541E")    # signal amber
FAIL = colors.HexColor("#8C1D18")    # signal red
RULE = colors.HexColor("#C9CDD6")

def _styles():
    ss = getSampleStyleSheet()
    ss.add(ParagraphStyle("H", parent=ss["Title"], textColor=INK, fontName="Helvetica-Bold", fontSize=18, spaceAfter=4))
    ss.add(ParagraphStyle("Eyebrow", parent=ss["Normal"], textColor=FLAG, fontName="Helvetica-Bold", fontSize=8))
    ss.add(ParagraphStyle("Meta", parent=ss["Normal"], fontName="Courier", fontSize=7.5, textColor=INK))
    ss.add(ParagraphStyle("Body", parent=ss["Normal"], textColor=INK, fontSize=9, leading=13))
    ss.add(ParagraphStyle("Cell", parent=ss["Normal"], textColor=INK, fontSize=8, leading=11))
    ss.add(ParagraphStyle("Small", parent=ss["Normal"], fontSize=7.5, textColor=colors.HexColor("#5A6172"), leading=10))
    return ss

@router.get("/documents/{doc_id}/report")
def report(doc_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id, Document.org_id == user.org_id).first()
    if not doc:
        raise HTTPException(404, "Document not found")
    org = db.get(Org, user.org_id)
    ss = _styles()
    buf = io.BytesIO()
    pdf = SimpleDocTemplate(buf, pagesize=A4, topMargin=18*mm, bottomMargin=18*mm,
                            leftMargin=16*mm, rightMargin=16*mm,
                            title=f"AI Output Review Report - {doc.filename}")
    story = []
    # --- Page 1: summary ---
    story.append(Paragraph("AI OUTPUT REVIEW · EVIDENCE OF HUMAN OVERSIGHT", ss["Eyebrow"]))
    story.append(Paragraph("AI Output Review Report", ss["H"]))
    story.append(Paragraph(f"SHA-256 {doc.sha256}", ss["Meta"]))
    story.append(Spacer(1, 8))
    claims = db.query(Claim).filter(Claim.document_id == doc.id).all()
    all_checks = [ch for c in claims for ch in c.checks]
    all_decisions = [d for c in claims for d in c.decisions]
    reviewers = sorted({db.get(User, d.user_id).email for d in all_decisions}) if all_decisions else []
    flags = sum(1 for ch in all_checks if ch.result == "flag")
    rows = [["Firm", org.name],
            ["Document", doc.filename],
            ["Status", doc.status],
            ["Generated (UTC)", dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M")],
            ["Claims examined", str(len(claims))],
            ["Automated checks run", str(len(all_checks))],
            ["Flags raised", str(flags)],
            ["Human decisions recorded", str(len(all_decisions))],
            ["Reviewers", ", ".join(reviewers) or "—"]]
    t = Table([[Paragraph(f"<b>{k}</b>", ss["Cell"]), Paragraph(v, ss["Cell"])] for k, v in rows],
              colWidths=[45*mm, 120*mm])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
                           ("TOPPADDING", (0, 0), (-1, -1), 4),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story.append(t)
    story.append(Spacer(1, 10))
    story.append(Paragraph(
        "Control description (for the firm's AI governance policy): AI-generated content is routed "
        "through AuditLoop prior to use. Automated checks (firm rulebook, consistency, grounding against "
        "firm reference documents) flag statements for review; a named human reviewer records a decision "
        "on every flag; all checks and decisions are written to a tamper-evident hash-chained audit log.",
        ss["Body"]))
    story.append(PageBreak())
    # --- Page 2: per-claim table ---
    story.append(Paragraph("PER-CLAIM RECORD", ss["Eyebrow"]))
    story.append(Spacer(1, 6))
    header = [Paragraph(f"<b>{h}</b>", ss["Cell"]) for h in ["Claim", "Check", "Result", "Human decision"]]
    data = [header]
    for c in claims:
        dec = c.decisions[-1].decision if c.decisions else "—"
        dcomment = c.decisions[-1].comment if c.decisions else ""
        for ch in c.checks:
            detail = json.loads(ch.detail_json or "{}")
            rationale = detail.get("rationale") or detail.get("phrase") or detail.get("reason") or ""
            data.append([Paragraph(c.text[:220], ss["Cell"]),
                         Paragraph(f"{ch.check_name}<br/><font size=7 color='#5A6172'>{str(rationale)[:160]}</font>", ss["Cell"]),
                         Paragraph(ch.result.upper(), ss["Cell"]),
                         Paragraph(f"{dec}{('<br/><font size=7>' + dcomment[:120] + '</font>') if dcomment else ''}", ss["Cell"])])
    t2 = Table(data, colWidths=[62*mm, 55*mm, 20*mm, 33*mm], repeatRows=1)
    style = [("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
             ("LINEBELOW", (0, 0), (-1, 0), 0.9, INK),
             ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    for i, row in enumerate(data[1:], start=1):
        res = row[2].text if hasattr(row[2], "text") else ""
        color = PASS if "PASS" in res else (FAIL if "CONTRADICT" in res else (FLAG if "FLAG" in res else INK))
        style.append(("TEXTCOLOR", (2, i), (2, i), color))
    t2.setStyle(TableStyle(style))
    story.append(t2)
    story.append(PageBreak())
    # --- Page 3: audit chain verification + disclaimer ---
    story.append(Paragraph("AUDIT CHAIN VERIFICATION", ss["Eyebrow"]))
    story.append(Spacer(1, 6))
    chain = verify_chain(db, user.org_id)
    if chain["ok"]:
        story.append(Paragraph(f"Chain verified: {chain['length']} events, no breaks. Each event's hash "
                               f"binds it to all prior events; any alteration is detectable.", ss["Body"]))
    else:
        story.append(Paragraph(f"CHAIN VERIFICATION FAILED at seq {chain['broken_at_seq']} "
                               f"({chain['reason']}). Investigate before relying on this report.", ss["Body"]))
    story.append(Spacer(1, 10))
    story.append(Paragraph(config.DISCLAIMER, ss["Small"]))
    pdf.build(story)
    buf.seek(0)
    append_audit(db, user.org_id, "report_generated", {"document_id": doc.id, "by": user.email})
    db.commit()
    return StreamingResponse(buf, media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="report_doc{doc.id}.pdf"'})

@router.get("/orgs/analytics")
def analytics(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Admin dashboard numbers: volumes, flag mix, decisions, spend."""
    from sqlalchemy import func
    from .models import LLMCall
    from .llm import month_cost
    org = admin.org_id
    docs_q = db.query(Document).filter(Document.org_id == org, Document.kind == "review")
    by_status = dict(db.query(Document.status, func.count(Document.id))
                     .filter(Document.org_id == org, Document.kind == "review")
                     .group_by(Document.status).all())
    flags_by_check = dict(db.query(Check.check_name, func.count(Check.id))
                          .join(Claim).join(Document)
                          .filter(Document.org_id == org, Check.result == "flag")
                          .group_by(Check.check_name).all())
    decisions_by_type = dict(db.query(Decision.decision, func.count(Decision.id))
                             .join(Claim).join(Document)
                             .filter(Document.org_id == org)
                             .group_by(Decision.decision).all())
    total_claims = (db.query(func.count(Claim.id)).join(Document)
                    .filter(Document.org_id == org).scalar()) or 0
    refs = db.query(func.count(Document.id)).filter(Document.org_id == org,
                                                    Document.kind == "reference").scalar() or 0
    return {"documents_total": docs_q.count(), "documents_by_status": by_status,
            "reference_documents": refs, "claims_total": total_claims,
            "flags_by_check": flags_by_check, "decisions_by_type": decisions_by_type,
            "llm_cost_month_usd": round(month_cost(db), 4)}

@router.get("/orgs/cost")
def cost(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from .llm import month_cost
    c = month_cost(db)
    return {"month_cost_usd": round(c, 4), "alert": c > config.MONTHLY_COST_ALERT_USD}
