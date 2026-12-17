# High-Level Design (HLD) — Practice Desk

> Multi-tenant Document Intelligence SaaS designed to serve **thousands of accountants across independent accounting firms**, while running cleanly on a \$0 free-tier prototype stack.

---

## 1. System Architecture & Trust Boundaries

Every request passes through server-side tenant (`firm_id`) and workspace (`client_id`) authorization before touching object storage, database tables, vector/BM25 indexes, cache entries, or LLM prompts.

```mermaid
flowchart TB
    subgraph Users["Clients & Browsers"]
        Owner["Firm Owner / Admin"]
        Acct["Assigned Accountant"]
        Unassigned["Unassigned Member"]
        ClientUser["Client User (1 workspace)"]
    end

    subgraph Edge["API & Static Edge (HTTPS / TLS)"]
        API["FastAPI Service\n(JWT Auth + RBAC Guard + SPA)"]
    end

    subgraph TenantBoundary["Strict Tenant Boundary (firm_id + client_id enforced on EVERY query)"]
        direction LR
        subgraph FirmA["Firm A (e.g. Patel & Rao)"]
            CA1["Client: Juniper Transit"]
            CA2["Client: Meridian Venue"]
            CA3["Client: Cedar Fulfilment"]
        end
        subgraph FirmB["Firm B (e.g. Verma Ledger)"]
            CB1["Client: Northstar Foods"]
        end
    end

    subgraph DataPlane["Durable Persistence Plane"]
        DB["PostgreSQL + pgvector + tsvector\n(SQLite+FTS5 adapter for local dev/tests)"]
        Blob["Object Storage (S3/R2 in prod;\nDocumentBlob in DB for free-tier demo)"]
        Queue["Durable Job Queue\n(ingestion_jobs, FOR UPDATE SKIP LOCKED)"]
        Cache["Query/Context Cache\n(L1 LRU + L2 Redis/DB,\nkeyed by firm+client+scope+index_v+model)"]
    end

    subgraph ComputePlane["Independently Scalable Worker Pools"]
        DigitalW["Digital PDF Pool\n(PyMuPDF + pdfplumber, CPU-light)"]
        OCRW["OCR / Vision Pool\n(Gemini Flash + Tesseract Fallback,\nfair-share per-firm cap)"]
        IdxW["Indexing / Embedding Pool\n(Clause Chunker + Embeddings)"]
    end

    subgraph External["External Providers (Circuit-Breaker Protected)"]
        Gemini["Gemini 2.5 Flash Vision/Text\n+ gemini-embedding-001"]
        Tess["Local Tesseract OCR\n(OSD rotation + fallback)"]
    end

    Owner & Acct & Unassigned & ClientUser --> API
    API -->|Verify JWT + FirmMembership + ClientAccess| TenantBoundary
    API -->|202 Accepted + job_id| Queue
    API -->|Store raw bytes SHA-256 keyed| Blob
    API -->|Check/Write scoped cache| Cache
    API -->|Hybrid BM25 + Vector RRF over Ready only| DB

    Queue --> DigitalW & OCRW
    DigitalW -->|Per-page routing| OCRW
    OCRW --> Gemini
    OCRW -.->|Quota/Outage fallback| Tess
    DigitalW & OCRW --> IdxW
    IdxW --> Gemini
    IdxW -->|Atomic publish + bump index_version\n+ invalidate client cache| DB
    IdxW --> Cache
```

### Key Architectural Invariants
1. **Hard tenant boundaries:** `firm_id` and `client_id` are derived and verified on the server from `FirmMembership` and `ClientAccess` — never trusted from client bodies, query strings, or cache keys alone.
2. **Read/Write decoupling during ingestion:** `DocumentChunk.is_published` stays `FALSE` until extraction + chunking + embedding succeed and commit atomically with `Document.status = 'ready'`. Previously `Ready` documents remain fully searchable during concurrent uploads.
3. **Zero-trust document handling:** Uploaded PDFs/images are validated via magic bytes + size + page count and explicitly framed as **untrusted data** in all LLM prompts (mitigating prompt injection inside invoices or agreements).

---

## 2. Production-Scale Assumptions (Thousands of Accountants)

| Metric | Assumption |
|---|---|
| Total registered firms | **2,500 accounting firms** (mix of solo practitioners and 5–50 seat practices) |
| Total accountants & client users | **10,000 users** (~2,000 DAU; ~400 concurrent during filing week peaks) |
| Active client workspaces / firm | Average **25 clients** → **62,500 client workspaces** |
| Document inflow (steady state) | **50,000 docs/day** (~0.6 docs/sec avg; **15 docs/sec peak** at GST/tax filing deadlines) |
| Page mix | 65% native digital PDFs (avg 3–4 pages), 25% scanned/photo invoices (1–2 pages), 10% dense agreements/registers (10–25 pages) ≈ **225,000 pages/day** |
| Query / Chat QPS | **~250,000 queries/day** (~3 QPS avg; **35 QPS peak** with repeat filing-week questions) |
| Retention | Hot searchable index: 24 months (~36M docs metadata; ~500M chunks in sharded Postgres/pgvector or Qdrant) |

---

## 3. What Scales Separately

| Component | Bottleneck Profile | Scaling Axis |
|---|---|---|
| **Web API (FastAPI)** | Stateless, I/O-bound (auth, upload streaming, search, citations) | Horizontal replicas behind ALB / Cloudflare; autoscale on p95 latency & CPU > 60% |
| **Digital Extraction Workers** | Fast CPU-bound (`PyMuPDF` / `pdfplumber`, ~50–200 ms/page) | High-concurrency stateless pods; separate queue lane (`lane=digital`) so fast text PDFs never wait behind slow scans |
| **OCR / Vision Workers** | Expensive external API latency/TPM or CPU-heavy Tesseract (~2–6 s/page) | Dedicated pool (`lane=ocr`) with strict global rate limiter + per-firm concurrency cap (`MAX_ACTIVE_JOBS_PER_FIRM`) |
| **Embedding & Indexing Workers** | Batched network I/O (`embed_content`) + DB write bursts | Micro-batch 50–100 chunks per API call; throttle DB upserts with backpressure |
| **Page Image / Crop Rendering** | Occasional burst when reviewers open citations | Signed CDN URLs (Cloudflare R2 + immutable `ETag` cache headers) in production; on-demand LRU render in prototype |
| **Database & Search Index** | Hybrid BM25 + HNSW vector memory + multi-tenant lock contention | Read replicas for search/citations, connection pooling (PgBouncer), partitioning by `hash(firm_id)` (16–64 partitions) |
| **Cache (L1 + L2 Redis)** | Repeat queries & identical citation assemblies | Redis Cluster keyed strictly by `{firm_id}:{client_id}:{doc_scope}:v{index_version}:{model_id}:{hash(q)}` |

---

## 4. Observability: Detecting Backlog & Query Slowdowns

Signals already exposed in the prototype (`GET /api/metrics`) and promoted to Prometheus/Grafana in production:

| Signal | Threshold / Alert | Action |
|---|---|---|
| `queue_depth{lane="ocr"}` & oldest-queued-job age | Oldest job > **60 s** (digital) / > **5 min** (OCR) | Scale worker pool; inspect per-firm skew |
| `job_failure_rate{stage="extraction\|indexing"}` | > **2%** over 5 min window | Check provider errors / DLQ growth |
| `search_latency_ms` (p50 / p95 / p99) | p95 > **600 ms** (uncached) / > **40 ms** (cached) | Check HNSW recall/ef_search, GIN index bloat, hot firm |
| `cache_hit_ratio` | Drops below **20%** unexpectedly | Check churn from rapid `index_version` bumps or TTL too low |
| `circuit_breaker_state{provider="gemini"}` | Transitions `closed → open` | Page on-call; monitor Tesseract fallback latency & queue age |
| `active_jobs_per_firm` (max/p99) | Single firm pinned at cap for > 10 min | Confirm other firms' p95 queue wait stays < 60 s |

---

## 5. Fair-Share OCR Bounds & Noisy-Neighbor Protection

To prevent one busy firm uploading 500 scanned bills from starving solo practitioners during filing week:
1. **Per-firm active job cap (`MAX_ACTIVE_JOBS_PER_FIRM`):** Implemented directly in `_claim_next_job()` — skips firms already holding `N` `processing` jobs.
2. **Weighted Fair Queuing (production):** Promote queue lanes (`digital` vs `ocr` vs `large_agreement`) and round-robin across active `firm_id`s rather than global FIFO.
3. **Upload admission guardrails:** Max 50 files/client (demo spec), max 20 MB, max 60 pages/doc, per-firm rate limit (e.g. 60 pages/min burst on standard tier) returning `429 Retry-After`.
4. **Separate retry queue / backoff:** Failing jobs back off exponentially (`2^attempt × 2 s`, capped at 60 s) with `max_attempts = 3`, preventing hot-loop starvation.

---

## 6. Handling Slow or Unavailable OCR / LLM Dependencies

1. **Tiered avoidance:** Digital PDFs (65% of volume, including 24-page agreements and 173-row registers) never call Vision OCR at all — zero dependency, zero latency, exact bounding boxes.
2. **Timeouts & bounded retries:** Every Gemini call enforces a timeout (`GEMINI_TIMEOUT_SECONDS=45`) and bounded backoff only on transient errors (`429`, `500`, `503`).
3. **Circuit breaker (`CircuitBreaker`):** After `4` consecutive failures, opens for `60 s` (half-open probe after cooldown) so worker threads don't pile up waiting on dead sockets.
4. **Graceful degradation:**
   - Vision OCR down → **Local Tesseract OCR** fallback (with OSD rotation detection + confidence review flags).
   - Embedding API down → **Deterministic local signed-hash embeddings** keep BM25 + vector hybrid indexing/search alive (marked with distinct `embedding_model` tag so re-embedding can be scheduled cleanly when recovered).
   - Answer synthesis LLM down → **Offline extractive evidence response** returns exact ranked passages + citations instead of 500 errors.

---

## 7. Storage, Indexing & Cost Trade-Offs

| Decision | Chosen Option (Prototype / Prod) | Trade-off vs Alternative |
|---|---|---|
| **Prototype Hosting** | Hugging Face Spaces Docker (Free: 2 vCPU, 16 GB RAM) + Neon Free Postgres (500 MB, pgvector) | \$0 cost, zero CC, avoids Render 512 MB OCR OOMs. Trade-off: wakes after 48 h idle; no multi-node SLA. |
| **File Storage** | DB `DocumentBlob` table (prototype) → **Cloudflare R2 / S3** (production) | Zero ephemeral-disk data loss on free hosts for small (~2.5 MB) demo fixtures. At 50k docs/day, R2 (\$0.015/GB-mo, \$0 egress) avoids bloating Postgres WAL/backups. |
| **Search Engine** | Postgres `tsvector` + `pgvector` HNSW (SQLite FTS5 dev adapter) | Single transactional store ensures ACID consistency with `firm_id`/`client_id` + `is_published`. At >50M chunks, offload vectors to Qdrant/Turbopuffer or sharded Postgres/Citus to keep HNSW RAM bounded. |
| **Extraction Routing** | Local `PyMuPDF`/`pdfplumber` first; Vision LLM only for scanned/handwritten pages | Cuts API token cost by **~70–85%** and eliminates numeric hallucination on digital tables; minor extra page-classification logic. |
| **Document Context Strategy** | Clause/row-level retrieval (top 8–10 chunks) instead of stuffing full 24-page PDFs | Cuts Q&A input tokens by **~10×**, improves pinpoint mid-agreement recall, and keeps cost at **~\$0.0004/query** on paid Flash tier (vs ~\$0.004+ full-doc). |
| **Caching** | Scoped L1 LRU + L2 DB/Redis cache keyed by `index_version` | Repeat filing-week questions return in **< 10 ms** at \$0 LLM cost. Trade-off: slight memory/storage overhead and cache churn on frequent uploads (bounded by TTL + max entries). |

### Rough Monthly Production Cost Estimate (at 50k docs/day, 250k queries/day)
- Digital extraction (65%): local CPU workers → **~\$180–\$300/mo**
- Scanned OCR via Flash-class vision (25% × 2 pg ≈ 25k pg/day): **~\$150–\$400/mo**
- Embeddings (`gemini-embedding-001` batch): **~\$60–\$120/mo**
- Q&A synthesis (assuming 35% cache hit rate): **~\$450–\$900/mo**
- Postgres/pgvector + Redis + R2 + API containers: **~\$600–\$1,200/mo**
- **Total estimate:** **~\$1.4k–\$2.9k/mo** (~**\$0.14–\$0.29 per active user/month** across 10,000 seats) — versus >\$8k/mo if sending every digital PDF through vision OCR and full-document context prompts.
