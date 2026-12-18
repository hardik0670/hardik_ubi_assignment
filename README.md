# Practice Desk — Document Intelligence for Accountants

A self-serve, multi-tenant SaaS prototype built for the **UBI SDE Take-Home Assignment**. Accounting practices can sign up, create client workspaces, assign accountants/client users, upload mixed document batches (digital PDFs, dense tables, 24-page agreements, handwritten/rotated scans), inspect traceable structured extractions with bounding-box overlays, and ask cited questions without mixing up firms or clients.

- **Zero-cost stack:** Runs locally with zero paid services, and deploys free on **Hugging Face Spaces (Docker, 16 GB RAM)** + **Neon Free Postgres (`pgvector`)** + **Google AI Studio Gemini Free Tier** (with local `PyMuPDF` + `pdfplumber` + `Tesseract` offline fallbacks).
- **No hard-coded outputs:** Generalized per-page extraction, table alignment, clause chunking, and hybrid search work on unfamiliar invoices, notices, registers, and agreements.

---

## Repository Structure

```text
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, lifespan, SPA static serving
│   │   ├── worker_main.py       # Standalone worker process entrypoint
│   │   ├── auth.py              # bcrypt, JWT, RBAC & audit logging
│   │   ├── models.py            # SQLAlchemy schema (multi-tenant + queue + cache)
│   │   ├── storage.py           # DB blob store (prod HLD: S3/R2)
│   │   ├── seed.py              # Idempotent 2-firm / 4-client demo seeder
│   │   ├── routers/             # auth, workspace, documents, chat, health/metrics
│   │   └── services/
│   │       ├── validator.py     # Magic bytes, size, page & corruption checks
│   │       ├── extractor.py     # Tiered PyMuPDF + pdfplumber + Vision + Tesseract
│   │       ├── chunker.py       # Clause & row-level chunker w/ parent sections
│   │       ├── embeddings.py    # gemini-embedding-001 + local hash fallback
│   │       ├── queue_worker.py  # Durable queue, fair-share cap, leases, atomic publish
│   │       ├── retrieval.py     # Hybrid BM25 + vector RRF (Ready-only & scoped)
│   │       ├── cache.py         # Version-scoped L1/L2 query cache
│   │       ├── chat.py          # Grounded QA, party separation, conflicts, no-answer
│   │       └── gemini_client.py # Retry/backoff + circuit breaker wrapper
│   └── tests/                   # pytest suite + run_eval.py harness
├── frontend/                    # React + Vite + TypeScript UI
├── HLD/                         # High-level design & scaling analysis + Mermaid diagrams
├── LLD/                         # API contracts, schema, RBAC, retries, sequence diagram
├── EVAL/                        # Repeatable checks, results JSON, implementation note
├── demo_fixtures/               # Synthetic demo fixtures from assignment brief
├── Dockerfile                   # Multi-stage build (Node + Python + Tesseract, port 7860)
├── docker-compose.yml           # Local Postgres/pgvector + API + standalone worker
└── .env.example                 # Configuration template (no secrets)
```

---

## Demo Accounts (Seeded Automatically)

Password for all demo accounts (configurable via `DEMO_PASSWORD`): **`PracticeDeskDemo!2026`**

| Firm | Email | Role | Accessible Clients |
|---|---|---|---|
| **Patel & Rao CA** (Firm A) | `owner@patelrao.demo` | `owner` | Juniper Transit, Meridian Venue Works, Cedar Fulfilment |
| **Patel & Rao CA** (Firm A) | `assigned@patelrao.demo` | `accountant` | Juniper Transit, Meridian Venue Works *(denied Cedar)* |
| **Patel & Rao CA** (Firm A) | `unassigned@patelrao.demo` | `accountant` | *(none — denied all links with HTTP 403)* |
| **Patel & Rao CA** (Firm A) | `client.juniper@patelrao.demo` | `client` | Juniper Transit only *(upload & chat; cannot delete)* |
| **Verma Ledger** (Firm B) | `owner@vermaledger.demo` | `owner` | Northstar Foods only *(denied all Firm A links with HTTP 403)* |

Self-serve **New Firm Signup** always creates a brand-new isolated firm tenant.

---

## Run Locally

### 1. Configure Environment
```bash
cp .env.example .env
# Add your free Google AI Studio key to GEMINI_API_KEY in .env (optional — offline fallback works too)
```

### 2. Backend + Built Frontend (Single Server, SQLite dev DB)
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   Linux/macOS: source .venv/bin/activate
pip install -r backend/requirements.txt

cd frontend
npm install
npm run build
cd ../backend

uvicorn app.main:app --host 127.0.0.1 --port 7860
```
Open **http://127.0.0.1:7860**

### 3. Docker Compose (Postgres + pgvector + Separate Worker)
```bash
docker compose up --build
```

---

## Automated Tests & Repeatable Evaluation

```bash
cd backend
pytest -v
python tests/run_eval.py
```

- `pytest -v` verifies tenant/client RBAC (HTTP 403 + audit logs), exact-bytes dedup vs same-filename-new-bytes, corrupt-file isolation, transient failure retries, expired lease recovery, GST 173-row borderless table extraction, reconciliation mismatch flagging, mid-agreement Page 13 retrieval, honest no-answer behavior, and cache MISS → HIT → index-bump invalidation.
- `python tests/run_eval.py` writes fresh results to `EVAL/eval_results.json` and `EVAL/evaluation.md`.

---

## Free-Tier Deployment (Render Free + Neon Postgres, \$0, No Credit Card)

1. Your **Neon Free Postgres** database (`pgvector` + `tsvector`) stores all metadata, chunks, and uploaded file blobs persistently (no 30-day expiry).
2. On **https://dashboard.render.com** → **New +** → **Web Service** → connect `https://github.com/hardik0670/hardik_ubi_assignment`.
   - Runtime: **Docker** (auto-detected from `Dockerfile`)
   - Instance Type: **Free** (512 MB RAM, \$0, no card required)
   - Health Check Path: `/api/health`
3. Add these **Environment Variables** in Render:
   - `APP_ENV=production`
   - `JWT_SECRET=<32+ random characters>`
   - `DATABASE_URL=<Neon Postgres URI from your .env>`
   - `GEMINI_API_KEY=<Google AI Studio key>`
   - `GEMINI_MODEL=gemini-3.5-flash-lite`
   - `GEMINI_FALLBACK_MODELS=gemini-3.1-flash-lite,gemini-2.5-flash-lite,gemini-3.6-flash`
   - `GEMINI_MIN_INTERVAL_SECONDS=4.2`
   - `STORAGE_BACKEND=db`
   - `RUN_IN_PROCESS_WORKER=true`
   - `WORKER_CONCURRENCY=1`
   - `MAX_ACTIVE_JOBS_PER_FIRM=1`
   - `CACHE_TTL_SECONDS=3600`
   - `SEED_DEMO_DATA=true`
   - `SEED_DEMO_FIXTURES=true` *(optional: auto-ingests demo fixtures on first boot)*
4. Click **Create Web Service**. Render injects `PORT` automatically and serves both the API and React SPA from one URL.

---

## Input Limits & Pipeline Behavior

- **Accepted formats:** PDF, PNG, JPEG (magic-byte verified; encrypted or unreadable files clearly rejected)
- **Limits:** `50` files per client workspace · `20 MB` per file · `60` pages per document
- **Extraction routing:**
  - *Clean digital PDFs:* `PyMuPDF` reading-order blocks + `pdfplumber` tables + word-coordinate header-aligned fallback for borderless dense tables (no API cost, exact bounding boxes).
  - *Scanned / handwritten / rotated pages & images:* Routed per-page to **Gemini 2.5 Flash Vision** (orientation correction, table & handwritten transcription, ambiguous-region flagging) with **Tesseract OCR + OSD** fallback when the API key is absent or circuit breaker is open.
- **Disclosures & Tools Relied On:** Built using `FastAPI`, `SQLAlchemy`, `PyMuPDF`, `pdfplumber`, `Pillow`, `pytesseract`, `bcrypt`, `PyJWT`, `pgvector`, `React`, `Vite`, `TypeScript`, `lucide-react`, and the `google-genai` SDK (`gemini-2.5-flash`, `gemini-embedding-001`). AI coding assistance (Antigravity / Gemini) was used to accelerate scaffolding, UI, and documentation; all design decisions, code, and tests are inspectable and reproducible in this repository.
- **Security & Data Privacy:** Uploaded content is treated strictly as untrusted data inside LLM prompts. Secrets stay server-side via environment variables and are never committed. All demo fixtures are synthetic; do not upload real personal or confidential financial records to a free-tier LLM key.
