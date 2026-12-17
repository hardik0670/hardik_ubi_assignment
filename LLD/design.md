# Low-Level Design (LLD) — Practice Desk

This document mirrors the exact implementation in `backend/app/` and covers API contracts, data model, RBAC enforcement, job state machine, retry/deduplication rules, citation mapping, and cache invalidation.

---

## 1. API Contracts

All endpoints except `/api/health`, `/api/auth/signup`, and `/api/auth/login` require `Authorization: Bearer <JWT>`. (GET-only `?token=` is accepted strictly on `/image`, `/crop`, and `/export` for browser `<img>` and download links.)

| Method & Path | Auth / Scope | Request | Response / Status |
|---|---|---|---|
| `POST /api/auth/signup` | Public | `{full_name, email, password, firm_name, is_solo}` | `201` creates a **new isolated firm** + `owner` role + JWT |
| `POST /api/auth/login` | Public | `{email, password}` | `200` `{access_token, user, memberships[]}` |
| `GET /api/auth/me` | JWT | — | `200` current user + firm memberships |
| `GET /api/firms/{firm_id}/clients` | Firm member | — | `200` all firm clients (owner/admin) or assigned-only (accountant/client) |
| `POST /api/firms/{firm_id}/clients` | Owner/Admin | `{name, description?}` | `201` new `ClientWorkspace` (`index_version=1`) |
| `GET /api/clients/{client_id}` | Client access | — | `200` workspace stats; `403` cross-firm or unassigned |
| `GET /api/firms/{firm_id}/members` | Owner/Admin | — | `200` members + `assigned_client_ids[]` |
| `POST /api/firms/{firm_id}/members` | Owner/Admin | `{email, full_name, role, password?}` | `201` invite/update role within firm |
| `POST /api/clients/{client_id}/access` | Owner/Admin | `{user_id, access_level}` | `200` grants access (rejects users outside firm!) |
| `DELETE /api/clients/{client_id}/access/{user_id}` | Owner/Admin | — | `200` revokes workspace grant |
| `GET /api/firms/{firm_id}/audit` | Owner/Admin | — | `200` latest 80 audit entries (`allowed` & `denied`) |
| `POST /api/clients/{client_id}/documents` | Upload allowed | `multipart/form-data` `files[]`, optional `simulate_transient_failures` | `202` per-file `{accepted, deduplicated, document_id, job_id, status, error, failure_stage}` |
| `GET /api/clients/{client_id}/documents` | Client access | — | `200` `DocumentOut[]` with job stage & attempts |
| `GET /api/clients/{client_id}/documents/{doc_id}` | Client access | — | `200` single doc status |
| `GET /api/clients/{client_id}/documents/{doc_id}/extraction` | Client access | — | `200` `{document, pages[], fields[], rows[], flags[], structured_invoice}` |
| `GET /api/clients/{client_id}/documents/{doc_id}/export` | Client access | — | `200` `application/json` attachment |
| `GET /api/clients/{client_id}/documents/{doc_id}/pages/{page}/image` | Client access | 1-based `page` | `200` upright `image/png` (`rotation_applied` applied) |
| `GET /api/clients/{client_id}/documents/{doc_id}/pages/{page}/crop` | Client access | `bbox=x0,y0,x1,y1` | `200` cropped `image/png` highlight |
| `POST /api/clients/{client_id}/documents/{doc_id}/retry` | Upload allowed | `?simulate_transient_failures=0..2` | `202` new `IngestionJob` (idempotent!) |
| `DELETE /api/clients/{client_id}/documents/{doc_id}` | Owner/Admin/Accountant | — | `200`, bumps `index_version`, purges cache & FTS |
| `POST /api/clients/{client_id}/search` | Client access | `{query, document_id?, top_k, bypass_cache}` | `200` ranked `CitationOut[]` + cache metadata |
| `GET/POST /api/clients/{client_id}/chat/sessions` | Client access | `{title?, doc_scope_id?}` | `200`/`201` user-scoped sessions inside client |
| `GET/POST /api/clients/{client_id}/chat/sessions/{sid}/messages` | Client access | `{question, document_id?, bypass_cache}` | `200` grounded answer, citations, conflicts, `not_found`, `cache_status`, `cache_key`, `latency_ms` |
| `GET /api/clients/{client_id}/cache/stats` | Client access | — | `200` hit/miss stats + `index_version` |
| `GET /api/health` / `GET /api/metrics` | Public / Ops | — | Health probe / queue, latency, cache, breaker stats |

### Structured Invoice Output Contract (`structured_invoice`)
- Preserves **missing values as `null`**, strictly distinct from `0`.
- Preserves `displayed_total` and `line_items` verbatim; **never auto-corrects** mismatches.
- Reports `reconciliation: { computed_line_sum, subtotal, tax_total, displayed_total, reconciliation_mismatch, reconciliation_delta }`.
- Every scalar field, line item, and flag includes `{ page_number (1-based), bbox ([x0,y0,x1,y1] in 0..1), text_anchor }`.

---

## 2. Relational Data Model

```mermaid
erDiagram
    FIRMS ||--o{ FIRM_MEMBERSHIPS : has
    USERS ||--o{ FIRM_MEMBERSHIPS : joins
    FIRMS ||--o{ CLIENT_WORKSPACES : owns
    CLIENT_WORKSPACES ||--o{ CLIENT_ACCESS : grants
    USERS ||--o{ CLIENT_ACCESS : holds
    CLIENT_WORKSPACES ||--o{ DOCUMENTS : contains
    DOCUMENTS ||--o{ INGESTION_JOBS : schedules
    DOCUMENTS ||--o{ DOCUMENT_PAGES : extracts
    DOCUMENTS ||--o{ EXTRACTION_FIELDS : yields
    DOCUMENTS ||--o{ EXTRACTION_ROWS : yields
    DOCUMENTS ||--o{ EXTRACTION_FLAGS : raises
    DOCUMENTS ||--o{ DOCUMENT_CHUNKS : indexes
    CLIENT_WORKSPACES ||--o{ CHAT_SESSIONS : scopes
    CHAT_SESSIONS ||--o{ CHAT_MESSAGES : stores
    CLIENT_WORKSPACES ||--o{ QUERY_CACHE_ENTRIES : caches

    DOCUMENTS {
        string id PK
        string firm_id FK
        string client_id FK
        string sha256_hash "UNIQUE(client_id, sha256_hash)"
        string status "queued|processing|ready|failed"
        string failure_stage "validation|extraction|indexing|null"
        bool is_active_index
        int index_generation
    }
    INGESTION_JOBS {
        string id PK
        string document_id FK
        string status "queued|processing|ready|failed"
        string stage "queued|extraction|indexing|completed|failed"
        int attempt_count
        int max_attempts
        datetime next_run_at
        datetime lease_expires_at
        string locked_by
    }
    DOCUMENT_CHUNKS {
        string id PK
        string firm_id
        string client_id
        string document_id FK
        int page_number
        string parent_section
        bool is_published "TRUE only after atomic publish"
        int index_generation
    }
```

Additional storage/index structures:
- `document_blobs`: `(storage_key PK, firm_id, client_id, mime_type, size_bytes, data)` — durable binary storage for zero-loss free-tier hosting.
- SQLite dev adapter: `chunks_fts` (`FTS5`, `porter unicode61`) synced strictly on atomic publish.
- PostgreSQL production adapter: generated `search_vector tsvector` (GIN index) + `embedding_vec vector(768)` (HNSW cosine index).
- `audit_logs`: immutable record of `signup`, `create_client`, `invite_member`, `grant_client_access`, `upload_rejected`, and **every denied cross-firm or unassigned access check**.

---

## 3. Role-Based Access Control (RBAC) Matrix

Enforced centrally in `backend/app/auth.py` (`require_firm_member`, `require_client_access`, `require_document_access`).

| Action | Firm Owner / Admin | Assigned Accountant | Unassigned Accountant | Client User (assigned) | Cross-Firm User |
|---|---|---|---|---|---|
| Sign up (creates **new** firm) | Allowed | Allowed | Allowed | Allowed | Allowed |
| Create client / Invite / Grant access | Allowed (own firm) | `403` | `403` | `403` | `403` |
| List client workspaces | All in own firm | Assigned only | `[]` (empty) | Assigned only | Own firm only |
| Open client link / doc / page / crop / export | Allowed (own firm) | Allowed (assigned) | **`403`** | Allowed (assigned) | **`403`** |
| Upload / retry documents | Allowed | Allowed | **`403`** | Allowed (own client) | **`403`** |
| Delete documents | Allowed | Allowed | **`403`** | **`403`** | **`403`** |
| Search / Chat / Cache stats | Allowed | Allowed | **`403`** | Allowed (own client) | **`403`** |
| View audit log | Allowed (own firm) | `403` | `403` | `403` | `403` |

Every SQL query after RBAC also includes explicit `.filter(Model.firm_id == ctx.firm_id, Model.client_id == ctx.client_id)` as defense-in-depth.

---

## 4. Job State Machine, Retry & Deduplication Rules

```mermaid
stateDiagram-v2
    [*] --> Validation
    Validation --> Rejected : unsupported ext / >20MB / >60pg / bad magic bytes / encrypted
    Validation --> DedupHit : existing (client_id, sha256_hash)
    Validation --> Queued : new valid file (202 + job_id)

    Queued --> Processing_Extraction : worker claims (fair-share cap + SKIP LOCKED + lease)
    Processing_Extraction --> Processing_Indexing : pages/fields/rows/flags staged in target_gen
    Processing_Extraction --> Queued : transient error & attempt < max_attempts (exp backoff)
    Processing_Extraction --> Failed_Extraction : permanent error or attempts exhausted

    Processing_Indexing --> Ready : ATOMIC PUBLISH (flip is_published, sync FTS/vec, delete old gen, bump index_version, clear cache)
    Processing_Indexing --> Queued : transient error (purge unpublished target_gen) & attempt < max_attempts
    Processing_Indexing --> Failed_Indexing : attempts exhausted

    Failed_Extraction --> Queued : manual /retry
    Failed_Indexing --> Queued : manual /retry
    Ready --> Queued : manual re-index (old gen stays searchable until new gen commits!)
```

### Deduplication Rules
- **Same bytes, same workspace** (`SHA-256` match + `UNIQUE(client_id, sha256_hash)`): returns `202` with `deduplicated: true` and existing `document_id` / `job_id`. Zero duplicate DB rows, zero duplicate search hits.
- **Same filename, different bytes**: distinct `SHA-256` → accepted as a brand-new document.
- **Same bytes, different client workspace or firm**: isolated tenants → allowed independently with separate `storage_key` (`{firm_id}/{client_id}/{sha256}.{ext}`).

### Persistence, Retries & Crash Recovery
- **Survives restart:** `documents`, `document_blobs`, `ingestion_jobs`, `document_chunks`, and `query_cache_entries` all persist in PostgreSQL (or SQLite WAL locally).
- **Lease recovery:** Workers set `lease_expires_at = now + 120s`. On startup and every 30 s, `recover_expired_leases()` requeues orphaned `processing` jobs (or marks `failed` once `attempt_count >= max_attempts`).
- **Idempotent retries:** Each attempt writes into `target_gen = doc.index_generation + 1` and purges any leftover rows for `target_gen` before starting and upon rollback — guaranteeing retries never duplicate pages, fields, rows, flags, or searchable chunks.
- **Bounded retries:** `max_attempts = 3`, exponential backoff `min(60, 2^attempt * 2)` seconds. Zero infinite retry loops.

---

## 5. Citation Mapping & Coordinate System

- Every PDF page and image is normalized into an **upright coordinate space** `[0.0, 1.0] × [0.0, 1.0]` (`[x0, y0, x1, y1]`).
- Rotated scans detected by Gemini Vision or Tesseract OSD store `rotation_applied` (`0 | 90 | 180 | 270`); both `/image` and `/crop` apply that rotation so SVG highlight boxes in `EvidenceDrawer` align identically at any zoom or DPI.
- Fields extracted from digital text by LLM are re-anchored to exact `PyMuPDF` line bounding boxes via `_find_anchor_bbox()`.
- Every `CitationOut` carries `document_id`, `filename`, `page_number` (1-based), `parent_section`, `section_path`, `snippet`, `surrounding_context`, `bbox`, `text_anchor`, `bm25_rank`, and `vector_rank`.

---

## 6. Scoped Query/Context Cache Rules

- **Cache Key:** `SHA-256(f"{kind}|{firm_id}|{client_id}|{doc_scope}|v{index_version}|{model_id}|{normalize_query(q)}")`
- **Scope:** Strictly isolated to `(firm_id, client_id)` in both key and L2 SQL `WHERE` clause.
- **Bounds:** `CACHE_TTL_SECONDS = 600` (10 min) and `CACHE_MAX_ENTRIES = 500` (L1 `OrderedDict` LRU + L2 expiry/LRU trim).
- **Invalidation & Bypass:**
  1. New document reaches `ready` → `client.index_version += 1` + active `DELETE` of client cache rows & L1 clear (never serves stale results!).
  2. Document deleted → `client.index_version += 1` + invalidation.
  3. Changed `document_id` scope or `top_k` → distinct key.
  4. Changed `GEMINI_MODEL` / `GEMINI_EMBEDDING_MODEL` → distinct `model_id` → distinct key.
  5. Caller passes `bypass_cache: true` → skips cache, recomputes fresh, returns `cache_status: "BYPASS"`.
- **Observability:** Every response returns `cache_status` (`HIT` | `MISS` | `BYPASS`), `cache_key`, `index_version`, and `latency_ms`.
