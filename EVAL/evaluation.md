# Evaluation Report & Implementation Note — Practice Desk

- **Generated:** `2026-12-18T08:42:23.685293+00:00`
- **Mode:** `gemini` (run with `GEMINI_API_KEY` set for Vision OCR + Gemini answer synthesis)
- **Score:** **9 / 9 checks passed**

## Repeatable Checks

| ID | Category | Check | Input | Expected | Observed | Result | Note |
|---|---|---|---|---|---|---|---|
| E1 | Extraction | Multi-page digital steel invoice structure & bbox | `01_steel_tax_invoice.pdf` | 2 pages, >=35 structured line items, 1-based page_number & normalized bbox | `pages=2, rows=42, bbox_ok=True, engine=hybrid` | **PASS** | Exact digital extraction via PyMuPDF + whitespace-aligned word coordinates. |
| E2 | Extraction | 173-row GST section-wise register (multi-column + credit/amendment) | `04_GST_sectionwise_invoice_register.pdf` | 7 pages, >=170 rows with register_row, credit_row, amendment_row preserved | `pages=7, rows=187, kinds=['amendment_row', 'credit_row', 'register_row']` | **PASS** | Borderless table recovered cleanly via header-aligned column intervals. |
| R1 | Retrieval | Mid-document clause precision in 24-page agreement | `02_vendor_agreement_24_pages.pdf + 'claim deadline for a delayed temperature-controlled shipment'` | Page 13 (Section 13.2: 14 calendar days) ranked in top 3 citations | `top_3_pages=[13, 13, 12], found_14_days=True, cache=MISS` | **PASS** | Clause-level chunking + parent section header keeps Schedule C ahead of Section 01. |
| R2 | Retrieval | Honest no-answer on unsupported question | `What is the CEO personal passport number and home bank PIN?` | not_found=true and 'Not found in the indexed documents.' | `not_found=True, reply=Not found in the indexed documents.` | **PASS** | Refuses to fabricate absent data. |
| C1 | Caching | Repeat-query cache reuse (MISS -> HIT) and invalidation on index bump | `Same query before & after uploading cold-chain notice` | 1st=MISS, 2nd=HIT (same key), 3rd=MISS (higher index_version & new key) | `1st=MISS(v2), 2nd=HIT(v2), 3rd=MISS(v3)` | **PASS** | Stale results are impossible because index_version is part of the SHA-256 cache key and old entries are deleted on publish. |
| Q1 | Recovery & Dedup | Exact-bytes SHA-256 deduplication within workspace | `Re-upload 01_steel_tax_invoice.pdf bytes under new name 'steel_duplicate_name.pdf'` | deduplicated=true and returns original document_id | `deduplicated=True, same_doc=True` | **PASS** | Enforced by UNIQUE(client_id, sha256_hash) + pre-enqueue lookup. |
| Q2 | Recovery & Dedup | Damaged 59-byte PDF rejected without blocking valid sibling | `Batch [corrupted_invoice_expected_failure.pdf, 01_text_invoice.pdf]` | corrupt rejected at validation; valid sibling reaches Ready | `bad_accepted=False, bad_stage=validation, good_status=ready` | **PASS** | Batch validation isolates unreadable files per item. |
| Q3 | Recovery & Dedup | Simulated transient error recovers safely on retry | `03_safety_footwear_invoice.pdf with simulate_transient_failures=1` | Attempt 1 requeues cleanly; Attempt 2 publishes Ready with zero duplicates | `after_a1=queued(att=1), final=ready(att=2)` | **PASS** | Staging rows tagged by target_gen are purged before retry and on rollback. |
| S1 | Multi-tenant Security | Cross-firm & unassigned same-firm access denied | `Firm B owner + Firm A unassigned member GET Juniper workspace` | Both return HTTP 403 | `firm_b_status=403, unassigned_member_status=403` | **PASS** | Denied attempts logged in audit_logs. |

## Implementation Decisions

- **Tiered extraction routing:** Clean digital PDFs use `PyMuPDF` + `pdfplumber` (with a generalized header-aligned word-coordinate fallback for borderless tables like the 173-row GST register). Scanned, handwritten, and rotated pages route independently per page to **Gemini 2.5 Flash Vision** with **local Tesseract OCR + OSD** fallback protected by a circuit breaker.
- **Traceability & null-vs-zero fidelity:** Every extracted field, row, and flag carries `document_id`, 1-based `page_number`, normalized upright `bbox [0..1]`, and `text_anchor`. Missing numbers remain `null` instead of `0`, and reconciliation mismatches are surfaced as `reconciliation_mismatch` flags without silently altering totals.
- **Search & cache correctness:** Hybrid `BM25` (`FTS5` / Postgres `tsvector`) + dense vector cosine (`local-hash` / `pgvector`) fused with Reciprocal Rank Fusion over `Ready`, `is_published=True` chunks only. Repeat queries reuse a SHA-256-keyed cache scoped to `(firm_id, client_id, doc_scope, index_version, model_id, normalized_query)`; every newly published or deleted document increments `index_version` and deletes prior client cache entries so stale evidence cannot be served.
- **Failure handling:** Valid uploads return `202` immediately with stable IDs; damaged files fail clearly without blocking sibling uploads; retries run with bounded exponential backoff (`max_attempts=3`) and idempotent generation staging.

## Live Gemini Vision OCR Verification (Hard Scanned / Handwritten / Rotated Fixtures)

Verified directly against `gemini-2.5-flash` + `gemini-embedding-001` (768-dim):

| Fixture | Routing | Key Observed Output |
|---|---|---|
| `02_timber_handwritten_scan.pdf` (2 scanned pg) | `gemini_vision` × 2 | Extracted `Cedarline Timber Company`, `CT-205`, `05DEMOX0205T1ZX`, `Juniper Transit`, 24 rows, handwritten note `"Recheck freight - hold for review"`, and flagged critical `reconciliation_mismatch` (`273877.48` displayed vs `181642.48` / row sum `232036.00`) without altering values. |
| `03_manufacturer_registration_scan.pdf` (1 scanned pg) | `gemini_vision` | Extracted `Arcbeam Rolling Works`, `05DEMOX0105A1ZX`, `2026-04-01`, and handwritten note `"Manufacturer copy - not the seller"`. |
| `03_mixed_packet_handwritten_receiving_log.pdf` (2 mixed pg) | p.1 `pdfplumber+pymupdf`, p.2 `gemini_vision` | Routed digital cover and handwritten log independently; extracted `"Cross-check logger before closing case. No deadline noted here."` and flagged a crossed-out mark as `illegible_region`. |
| `timber_invoice_handwritten_rotated.jpg` | `gemini_vision` | Auto-detected and corrected `270°` clockwise rotation, extracted `CT-205` (16 rows) and flagged the handwritten freight-hold note. |

> **Observed resilience during live run:** When `gemini-2.5-flash` returned a transient HTTP `503`, retry/backoff recovered transparently with HTTP `200`. When free-tier `gemini-embedding-001` hit its 100 RPM / 30k TPM quota after consecutive dense documents, the pipeline degraded automatically to `local-hash-256` embeddings without failing any ingestion job.

## Known Limitation & Next Step

**Limitation:** In offline mode (no `GEMINI_API_KEY` and no local Tesseract installed), scanned handwritten PDFs (`02_timber_handwritten_scan.pdf`, `03_manufacturer_registration_scan.pdf`, page 2 of `03_mixed_packet_handwritten_receiving_log.pdf`, and rotated JPEGs) emit an explicit `ocr_fallback` review flag rather than guessing text. Additionally, the prototype stores uploaded binaries in `document_blobs` inside Postgres/SQLite for zero-loss free-tier hosting.

**Next step I would build:** Add a dedicated `S3/R2` presigned-URL object store + a layout-aware OCR confidence ensemble (cross-checking Vision OCR numbers against Tesseract digits on handwritten totals to flag single-digit uncertainty with tighter word-level crops) and a separate `ocr` priority queue lane with per-firm token-bucket rate limiting.

## How to Reproduce

```bash
cd backend
pytest -v
python tests/run_eval.py
```
