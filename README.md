# AuditLoop

[![CI/CD](https://github.com/EvelynFung/auditloop/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/EvelynFung/auditloop/actions/workflows/ci-cd.yml)

**AI output review and tamper-evident audit trail for regulated firms.**

Employees at regulated firms increasingly use AI tools to draft documents. AuditLoop gives
compliance teams a structured way to review that output before it is used: automated checks
flag statements that need attention, a named human reviewer records a decision on every
flag, and everything is written to a hash-chained, append-only audit log. The firm can
export a regulator-ready evidence report (PDF) showing exactly what was checked, by whom,
and what was decided.

AuditLoop does not determine whether statements are correct — it surfaces **evidence gaps**
for a human reviewer and produces a defensible record of the review.

---

## How it works

```
Upload document (.pdf / .docx / .txt)
        │
        ▼
Claim extraction ──► Triage ──► Rulebook check ──► Grounding check ──► Web evidence (optional)
        │                                                                      │
        ▼                                                                      ▼
Human reviewer decides every flag  ◄──────────────────────────────────────────┘
        │
        ▼
Hash-chained audit log ──► Evidence report (PDF)
```

| Stage | What it does |
|---|---|
| **Claim extraction** | Splits the document into individual checkable statements |
| **Triage** | Classifies each claim; document titles, headings, and general context skip the expensive checks |
| **Rulebook** | Deterministic YAML rules — banned phrases, numeric consistency (e.g. percentages that don't sum) |
| **Grounding** | Retrieves the firm's own reference documents and checks whether each claim is supported, contradicted, or not found |
| **Web evidence** | Optional live search; results are labelled by source tier (regulator / press / user-generated) as an advisory signal |
| **Human review** | A reviewer approves, rejects, or marks each flag as needing an edit — with a comment |
| **Audit log** | Every event is hash-chained to the previous one; the chain is re-verified in every report |

## Quick start

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000, register a firm, then:

1. Upload `docs/samples/factsheet.txt` as a **reference document** (source of record)
2. Upload `docs/samples/ai_draft.txt` as **AI-generated content**
3. Review the flags and record decisions
4. Download the evidence report PDF

By default the app runs in **mock mode** — the full pipeline works offline with
deterministic stand-in judgments and zero API cost. For real LLM-backed checks, copy
`.env.example` to `.env` and set a provider key (Gemini or Anthropic), then set
`AUDITLOOP_LLM_MOCK=0`.

## Configuration

All configuration is via environment variables — see [.env.example](.env.example).

| Variable | Purpose |
|---|---|
| `AUDITLOOP_DB_URL` | SQLite by default; point at Postgres for production |
| `AUDITLOOP_JWT_SECRET` | Auth token secret — set a long random value in production |
| `AUDITLOOP_LLM_PROVIDER` | `gemini` or `anthropic` |
| `AUDITLOOP_LLM_MOCK` | `1` = offline deterministic mode (default), `0` = real LLM |
| `AUDITLOOP_LLM_DELAY` | Seconds between LLM calls, for rate-limited API tiers |
| `AUDITLOOP_SEARCH` | Web evidence provider: `ddg` (free), `tavily`, or `mock` |

## Tests

```bash
cd backend && python3 -m pytest tests/ -q
```

The suite covers document ingestion and deduplication, the full check pipeline,
per-claim error isolation (one failed LLM call never fails a whole document),
audit-chain integrity and tamper detection, org-level data isolation, and role
permissions.

## CI/CD

[`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml) runs on every push and pull
request against `main`: it installs dependencies and runs the full test suite on a clean
runner. On `main`, once tests pass, a second job triggers a deploy via a Render deploy
hook — it's a no-op with a clear log message until `RENDER_DEPLOY_HOOK_URL` is configured
as a repository secret, so the pipeline is safe to run before a deploy target exists.

## Architecture notes

- **FastAPI + SQLAlchemy**, single process. The frontend is one served static page —
  no build step.
- **The audit log is insert-only.** There is no update or delete path; each event stores
  `sha256(prev_hash | seq | event_type | payload | timestamp)`, and `verify_chain`
  recomputes the whole chain and reports the first broken link.
- **Deterministic before LLM.** Rulebook checks, numeric consistency, and source-tier
  classification are plain pattern matching and YAML lookups — inspectable, repeatable,
  and free. LLM calls are reserved for judgments that genuinely need semantic comparison.
- **Per-item error isolation.** Every LLM call inside the pipeline is wrapped per claim:
  a failed call records a visible `error` result on that claim and the document still
  completes.
- **Rulebooks are YAML** ([shared/rulebooks](shared/rulebooks)) so a compliance officer
  can edit rules without touching code.
- **Every LLM call is cost-logged** with token counts; hard per-document caps keep spend
  bounded.

## Limitations

- Grounding retrieval is TF-IDF based — solid at small reference-corpus sizes, weaker on
  very long reference documents.
- Source-tier labels are domain-based advisory signals for the reviewer, not verdicts.
- No accuracy metrics are claimed: results are flags for human review, and every report
  carries that disclaimer.

## Note

- PoC using Claude Code
