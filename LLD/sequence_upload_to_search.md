# Upload-to-Search Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    actor User as Accountant (Browser)
    participant API as FastAPI Server
    participant Auth as RBAC Guard
    participant Store as Blob Store & DB
    participant Queue as ingestion_jobs
    participant Worker as Background Worker
    participant Ext as Extractor (PyMuPDF / pdfplumber / Gemini / Tesseract)
    participant Idx as Chunker + Embeddings
    participant Cache as ScopedQueryCache

    User->>API: POST /api/clients/{client_id}/documents (PDF/PNG/JPEG)
    API->>Auth: require_client_access(client_id, jwt)
    Auth-->>API: AccessContext(firm_id, client_id, role)
    API->>API: validate_upload() (magic bytes, size<=20MB, pages<=60)
    API->>Store: Check UNIQUE(client_id, sha256_hash)
    alt Exact duplicate bytes in workspace
        Store-->>API: Existing doc_id + job_id
        API-->>User: 202 {deduplicated: true, document_id, job_id}
    else New valid file
        API->>Store: Save bytes + Document(status=queued)
        API->>Queue: Insert IngestionJob(status=queued, stage=queued)
        API-->>User: 202 {accepted: true, document_id, job_id, status: "queued"}
    end

    Note over User,Store: Meanwhile, queries against ALREADY-READY docs continue undisturbed!
    User->>API: POST /api/clients/{client_id}/chat/sessions/{sid}/messages
    API->>Cache: Lookup key(firm, client, scope, v1, model, q)
    Cache-->>API: MISS
    API->>Store: hybrid_search WHERE is_published=TRUE AND doc.status='ready'
    Store-->>API: Only prior Ready chunks (never staging chunks!)
    API-->>User: 200 Answer + Citations (v1, cache_status=MISS)

    loop Background Polling (fair-share per-firm cap + lease)
        Worker->>Queue: Claim job (FOR UPDATE SKIP LOCKED)
        Worker->>Ext: Stage 1: extract_document() per page
        Ext-->>Worker: pages, fields, rows, flags, bboxes (0..1)
        Worker->>Store: Save staging rows (index_generation = target_gen)
        Worker->>Idx: Stage 2: build_chunks() + embed_documents()
        Idx-->>Worker: clause/row chunks + vectors
        Worker->>Store: Insert chunks (is_published = FALSE)
        rect rgb(236, 253, 245)
            Note over Worker,Cache: ATOMIC PUBLISH
            Worker->>Store: Delete old gen, flip is_published=TRUE, sync FTS5/pgvector
            Worker->>Store: Document.status='ready', client.index_version = v2
            Worker->>Cache: invalidate_client(firm_id, client_id)
        end
    end

    User->>API: Same question asked again
    API->>Cache: Lookup key(firm, client, scope, v2, model, q)
    Cache-->>API: MISS (v1 entry structurally unreachable & evicted!)
    API->>Store: hybrid_search (now includes newly Ready document!)
    API->>Cache: Store under v2
    API-->>User: 200 Updated Answer + Citations (v2, cache_status=MISS)

    User->>API: Repeat question unchanged
    API->>Cache: Lookup key(firm, client, scope, v2, model, q)
    Cache-->>API: HIT
    API-->>User: 200 Reused Answer + Citations (v2, cache_status=HIT, <10ms)

    User->>API: Click Citation -> GET .../pages/{p}/image + bbox highlight
    API->>Auth: require_document_access(client_id, doc_id, jwt)
    API-->>User: 200 Upright PNG + SVG highlight overlay & crop
```
