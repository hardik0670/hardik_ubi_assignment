"""Repeatable evaluation harness producing EVAL/eval_results.json and EVAL/evaluation.md.
Executes 9 end-to-end checks across extraction, retrieval, isolation, deduplication,
failure recovery, and repeat-query cache reuse."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent
FIXTURES_DIR = ROOT_DIR / "demo_fixtures" / "UBI_SDE_Dense_Demo_Fixtures"
EVAL_DIR = ROOT_DIR / "EVAL"

# Isolated DB so eval runs cleanly and reproducibly every time
_TMP = tempfile.mkdtemp(prefix="pd_eval_")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_TMP, 'eval.db').as_posix()}"
os.environ["RUN_IN_PROCESS_WORKER"] = "false"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["SEED_DEMO_FIXTURES"] = "false"
os.environ["JWT_SECRET"] = "eval-secret-key-practice-desk-2026"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import IngestionJob  # noqa: E402
from app.seed import seed_demo_data  # noqa: E402
from app.services.queue_worker import drain_one_job  # noqa: E402


def _login(client: TestClient, email: str) -> str:
    r = client.post("/api/auth/login", json={"email": email, "password": "PracticeDeskDemo!2026"})
    assert r.status_code == 200
    return r.json()["access_token"]


def _hdr(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def run_evaluation() -> dict:
    get_settings.cache_clear()
    init_db()
    db = SessionLocal()
    try:
        ids = seed_demo_data(db, ingest_fixtures=False)
    finally:
        db.close()

    checks = []
    with TestClient(app) as client:
        owner_a = _login(client, "owner@patelrao.demo")
        unassigned_a = _login(client, "unassigned@patelrao.demo")
        owner_b = _login(client, "owner@vermaledger.demo")

        # 1. Digital invoice extraction & traceable bbox
        p_inv = FIXTURES_DIR / "01_Juniper_Transit" / "01_steel_tax_invoice.pdf"
        up1 = client.post(
            f"/api/clients/{ids['juniper_id']}/documents",
            files=[("files", (p_inv.name, p_inv.read_bytes(), "application/pdf"))],
            headers=_hdr(owner_a),
        ).json()["results"][0]
        while drain_one_job("eval"):
            pass
        ext1 = client.get(
            f"/api/clients/{ids['juniper_id']}/documents/{up1['document_id']}/extraction",
            headers=_hdr(owner_a),
        ).json()
        has_bbox = bool(ext1["rows"]) and isinstance(ext1["rows"][0]["bbox"], list)
        checks.append({
            "id": "E1",
            "category": "Extraction",
            "name": "Multi-page digital steel invoice structure & bbox",
            "input": p_inv.name,
            "expected": "2 pages, >=35 structured line items, 1-based page_number & normalized bbox",
            "observed": f"pages={ext1['document']['page_count']}, rows={len(ext1['rows'])}, bbox_ok={has_bbox}, engine={ext1['document']['extraction_engine']}",
            "passed": ext1["document"]["page_count"] == 2 and len(ext1["rows"]) >= 35 and has_bbox,
            "note": "Exact digital extraction via PyMuPDF + whitespace-aligned word coordinates.",
        })

        # 2. Dense 173-row GST register extraction
        p_gst = FIXTURES_DIR / "02_Meridian_Venue_Works" / "04_GST_sectionwise_invoice_register.pdf"
        up_gst = client.post(
            f"/api/clients/{ids['meridian_id']}/documents",
            files=[("files", (p_gst.name, p_gst.read_bytes(), "application/pdf"))],
            headers=_hdr(owner_a),
        ).json()["results"][0]
        while drain_one_job("eval"):
            pass
        ext_gst = client.get(
            f"/api/clients/{ids['meridian_id']}/documents/{up_gst['document_id']}/extraction",
            headers=_hdr(owner_a),
        ).json()
        kinds = {r["row_kind"] for r in ext_gst["rows"]}
        checks.append({
            "id": "E2",
            "category": "Extraction",
            "name": "173-row GST section-wise register (multi-column + credit/amendment)",
            "input": p_gst.name,
            "expected": "7 pages, >=170 rows with register_row, credit_row, amendment_row preserved",
            "observed": f"pages={ext_gst['document']['page_count']}, rows={len(ext_gst['rows'])}, kinds={sorted(kinds)}",
            "passed": ext_gst["document"]["page_count"] == 7 and len(ext_gst["rows"]) >= 170 and {"register_row", "credit_row", "amendment_row"}.issubset(kinds),
            "note": "Borderless table recovered cleanly via header-aligned column intervals.",
        })

        # 3. 24-page agreement buried clause retrieval (Page 13 overrides Page 1)
        p_agr = FIXTURES_DIR / "03_Cedar_Fulfilment" / "02_vendor_agreement_24_pages.pdf"
        up_agr = client.post(
            f"/api/clients/{ids['cedar_id']}/documents",
            files=[("files", (p_agr.name, p_agr.read_bytes(), "application/pdf"))],
            headers=_hdr(owner_a),
        ).json()["results"][0]
        while drain_one_job("eval"):
            pass
        sr = client.post(
            f"/api/clients/{ids['cedar_id']}/search",
            json={"query": "claim deadline for a delayed temperature-controlled shipment"},
            headers=_hdr(owner_a),
        ).json()
        top_pages = [r["page_number"] for r in sr["results"][:3]]
        found_14 = any("14 calendar days" in r["snippet"].lower() for r in sr["results"][:3])
        checks.append({
            "id": "R1",
            "category": "Retrieval",
            "name": "Mid-document clause precision in 24-page agreement",
            "input": f"{p_agr.name} + 'claim deadline for a delayed temperature-controlled shipment'",
            "expected": "Page 13 (Section 13.2: 14 calendar days) ranked in top 3 citations",
            "observed": f"top_3_pages={top_pages}, found_14_days={found_14}, cache={sr['cache_status']}",
            "passed": 13 in top_pages and found_14,
            "note": "Clause-level chunking + parent section header keeps Schedule C ahead of Section 01.",
        })

        # 4. Honest no-answer behavior
        sess = client.post(f"/api/clients/{ids['cedar_id']}/chat/sessions", json={"title": "eval"}, headers=_hdr(owner_a)).json()
        nf = client.post(
            f"/api/clients/{ids['cedar_id']}/chat/sessions/{sess['id']}/messages",
            json={"question": "What is the CEO personal passport number and home bank PIN?"},
            headers=_hdr(owner_a),
        ).json()
        checks.append({
            "id": "R2",
            "category": "Retrieval",
            "name": "Honest no-answer on unsupported question",
            "input": "What is the CEO personal passport number and home bank PIN?",
            "expected": "not_found=true and 'Not found in the indexed documents.'",
            "observed": f"not_found={nf['not_found']}, reply={nf['content'][:80]}",
            "passed": nf["not_found"] is True and "not found" in nf["content"].lower(),
            "note": "Refuses to fabricate absent data.",
        })

        # 5. Repeat-query cache reuse & invalidation check
        q_cache = "What is the claim deadline for a delayed temperature-controlled shipment?"
        c_miss = client.post(
            f"/api/clients/{ids['cedar_id']}/chat/sessions/{sess['id']}/messages",
            json={"question": q_cache},
            headers=_hdr(owner_a),
        ).json()
        c_hit = client.post(
            f"/api/clients/{ids['cedar_id']}/chat/sessions/{sess['id']}/messages",
            json={"question": q_cache},
            headers=_hdr(owner_a),
        ).json()
        # Upload notice -> bumps index_version -> invalidates cache
        p_notice = FIXTURES_DIR / "03_Cedar_Fulfilment" / "01_cold_chain_service_notice.pdf"
        client.post(
            f"/api/clients/{ids['cedar_id']}/documents",
            files=[("files", (p_notice.name, p_notice.read_bytes(), "application/pdf"))],
            headers=_hdr(owner_a),
        )
        while drain_one_job("eval"):
            pass
        c_after = client.post(
            f"/api/clients/{ids['cedar_id']}/chat/sessions/{sess['id']}/messages",
            json={"question": q_cache},
            headers=_hdr(owner_a),
        ).json()
        checks.append({
            "id": "C1",
            "category": "Caching",
            "name": "Repeat-query cache reuse (MISS -> HIT) and invalidation on index bump",
            "input": "Same query before & after uploading cold-chain notice",
            "expected": "1st=MISS, 2nd=HIT (same key), 3rd=MISS (higher index_version & new key)",
            "observed": f"1st={c_miss['cache_status']}(v{c_miss['index_version']}), 2nd={c_hit['cache_status']}(v{c_hit['index_version']}), 3rd={c_after['cache_status']}(v{c_after['index_version']})",
            "passed": (
                c_miss["cache_status"] == "MISS"
                and c_hit["cache_status"] == "HIT"
                and c_miss["cache_key"] == c_hit["cache_key"]
                and c_after["cache_status"] == "MISS"
                and c_after["index_version"] > c_miss["index_version"]
            ),
            "note": "Stale results are impossible because index_version is part of the SHA-256 cache key and old entries are deleted on publish.",
        })

        # 6. Exact-bytes deduplication
        dup = client.post(
            f"/api/clients/{ids['juniper_id']}/documents",
            files=[("files", ("steel_duplicate_name.pdf", p_inv.read_bytes(), "application/pdf"))],
            headers=_hdr(owner_a),
        ).json()["results"][0]
        checks.append({
            "id": "Q1",
            "category": "Recovery & Dedup",
            "name": "Exact-bytes SHA-256 deduplication within workspace",
            "input": f"Re-upload {p_inv.name} bytes under new name 'steel_duplicate_name.pdf'",
            "expected": "deduplicated=true and returns original document_id",
            "observed": f"deduplicated={dup['deduplicated']}, same_doc={dup['document_id'] == up1['document_id']}",
            "passed": dup["deduplicated"] is True and dup["document_id"] == up1["document_id"],
            "note": "Enforced by UNIQUE(client_id, sha256_hash) + pre-enqueue lookup.",
        })

        # 7. Damaged PDF isolation
        p_bad = FIXTURES_DIR / "04_OCR_And_Recovery" / "corrupted_invoice_expected_failure.pdf"
        p_good = FIXTURES_DIR / "04_OCR_And_Recovery" / "01_text_invoice.pdf"
        batch = client.post(
            f"/api/clients/{ids['northstar_id']}/documents",
            files=[
                ("files", (p_bad.name, p_bad.read_bytes(), "application/pdf")),
                ("files", (p_good.name, p_good.read_bytes(), "application/pdf")),
            ],
            headers=_hdr(owner_b),
        ).json()["results"]
        while drain_one_job("eval"):
            pass
        by_name = {r["filename"]: r for r in batch}
        good_doc = client.get(
            f"/api/clients/{ids['northstar_id']}/documents/{by_name[p_good.name]['document_id']}",
            headers=_hdr(owner_b),
        ).json()
        checks.append({
            "id": "Q2",
            "category": "Recovery & Dedup",
            "name": "Damaged 59-byte PDF rejected without blocking valid sibling",
            "input": f"Batch [{p_bad.name}, {p_good.name}]",
            "expected": "corrupt rejected at validation; valid sibling reaches Ready",
            "observed": f"bad_accepted={by_name[p_bad.name]['accepted']}, bad_stage={by_name[p_bad.name]['failure_stage']}, good_status={good_doc['status']}",
            "passed": by_name[p_bad.name]["accepted"] is False and good_doc["status"] == "ready",
            "note": "Batch validation isolates unreadable files per item.",
        })

        # 8. Simulated transient error -> safe retry recovery
        p_foot = FIXTURES_DIR / "01_Juniper_Transit" / "03_safety_footwear_invoice.pdf"
        up_ret = client.post(
            f"/api/clients/{ids['juniper_id']}/documents",
            files=[("files", (p_foot.name, p_foot.read_bytes(), "application/pdf"))],
            data={"simulate_transient_failures": "1"},
            headers=_hdr(owner_a),
        ).json()["results"][0]
        drain_one_job("eval")
        db = SessionLocal()
        try:
            j = db.get(IngestionJob, up_ret["job_id"])
            status_after_1 = j.status
            attempts_after_1 = j.attempt_count
            j.next_run_at = datetime.now(timezone.utc) - timedelta(seconds=2)
            db.commit()
        finally:
            db.close()
        drain_one_job("eval")
        doc_ret = client.get(
            f"/api/clients/{ids['juniper_id']}/documents/{up_ret['document_id']}",
            headers=_hdr(owner_a),
        ).json()
        checks.append({
            "id": "Q3",
            "category": "Recovery & Dedup",
            "name": "Simulated transient error recovers safely on retry",
            "input": f"{p_foot.name} with simulate_transient_failures=1",
            "expected": "Attempt 1 requeues cleanly; Attempt 2 publishes Ready with zero duplicates",
            "observed": f"after_a1={status_after_1}(att={attempts_after_1}), final={doc_ret['status']}(att={doc_ret['attempt_count']})",
            "passed": status_after_1 == "queued" and attempts_after_1 == 1 and doc_ret["status"] == "ready" and doc_ret["attempt_count"] == 2,
            "note": "Staging rows tagged by target_gen are purged before retry and on rollback.",
        })

        # 9. Multi-tenant & client-level access enforcement
        r_cross = client.get(f"/api/clients/{ids['juniper_id']}", headers=_hdr(owner_b)).status_code
        r_unass = client.get(f"/api/clients/{ids['juniper_id']}", headers=_hdr(unassigned_a)).status_code
        checks.append({
            "id": "S1",
            "category": "Multi-tenant Security",
            "name": "Cross-firm & unassigned same-firm access denied",
            "input": "Firm B owner + Firm A unassigned member GET Juniper workspace",
            "expected": "Both return HTTP 403",
            "observed": f"firm_b_status={r_cross}, unassigned_member_status={r_unass}",
            "passed": r_cross == 403 and r_unass == 403,
            "note": "Denied attempts logged in audit_logs.",
        })

    passed = sum(1 for c in checks if c["passed"])
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "gemini" if get_settings().gemini_api_key.strip() else "offline_fallback",
        "total_checks": len(checks),
        "passed": passed,
        "failed": len(checks) - passed,
        "checks": checks,
    }

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    (EVAL_DIR / "eval_results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    md_lines = [
        "# Evaluation Report & Implementation Note — Practice Desk",
        "",
        f"- **Generated:** `{report['generated_at']}`",
        f"- **Mode:** `{report['mode']}` (run with `GEMINI_API_KEY` set for Vision OCR + Gemini answer synthesis)",
        f"- **Score:** **{passed} / {len(checks)} checks passed**",
        "",
        "## Repeatable Checks",
        "",
        "| ID | Category | Check | Input | Expected | Observed | Result | Note |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in checks:
        status_txt = "PASS" if c["passed"] else "FAIL"
        md_lines.append(
            f"| {c['id']} | {c['category']} | {c['name']} | `{c['input']}` | {c['expected']} | `{c['observed']}` | **{status_txt}** | {c['note']} |"
        )

    md_lines.extend([
        "",
        "## Implementation Decisions",
        "",
        "- **Tiered extraction routing:** Clean digital PDFs use `PyMuPDF` + `pdfplumber` (with a generalized header-aligned word-coordinate fallback for borderless tables like the 173-row GST register). Scanned, handwritten, and rotated pages route independently per page to **Gemini 2.5 Flash Vision** with **local Tesseract OCR + OSD** fallback protected by a circuit breaker.",
        "- **Traceability & null-vs-zero fidelity:** Every extracted field, row, and flag carries `document_id`, 1-based `page_number`, normalized upright `bbox [0..1]`, and `text_anchor`. Missing numbers remain `null` instead of `0`, and reconciliation mismatches are surfaced as `reconciliation_mismatch` flags without silently altering totals.",
        "- **Search & cache correctness:** Hybrid `BM25` (`FTS5` / Postgres `tsvector`) + dense vector cosine (`local-hash` / `pgvector`) fused with Reciprocal Rank Fusion over `Ready`, `is_published=True` chunks only. Repeat queries reuse a SHA-256-keyed cache scoped to `(firm_id, client_id, doc_scope, index_version, model_id, normalized_query)`; every newly published or deleted document increments `index_version` and deletes prior client cache entries so stale evidence cannot be served.",
        "- **Failure handling:** Valid uploads return `202` immediately with stable IDs; damaged files fail clearly without blocking sibling uploads; retries run with bounded exponential backoff (`max_attempts=3`) and idempotent generation staging.",
        "",
        "## Known Limitation & Next Step",
        "",
        "**Limitation:** In offline mode (no `GEMINI_API_KEY` and no local Tesseract installed), scanned handwritten PDFs (`02_timber_handwritten_scan.pdf`, `03_manufacturer_registration_scan.pdf`, page 2 of `03_mixed_packet_handwritten_receiving_log.pdf`, and rotated JPEGs) emit an explicit `ocr_fallback` review flag rather than guessing text. Additionally, the prototype stores uploaded binaries in `document_blobs` inside Postgres/SQLite for zero-loss free-tier hosting.",
        "",
        "**Next step I would build:** Add a dedicated `S3/R2` presigned-URL object store + a layout-aware OCR confidence ensemble (cross-checking Vision OCR numbers against Tesseract digits on handwritten totals to flag single-digit uncertainty with tighter word-level crops) and a separate `ocr` priority queue lane with per-firm token-bucket rate limiting.",
        "",
        "## How to Reproduce",
        "",
        "```bash",
        "cd backend",
        "pytest -v",
        "python tests/run_eval.py",
        "```",
    ])
    (EVAL_DIR / "evaluation.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_evaluation()
    print(f"Eval complete: {rep['passed']}/{rep['total_checks']} passed -> {EVAL_DIR / 'evaluation.md'}")
    if rep["failed"] > 0:
        for c in rep["checks"]:
            if not c["passed"]:
                print("FAILED:", c)
        raise SystemExit(1)
