from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pymupdf as fitz
from conftest import FIXTURES_DIR, auth_headers, login_token

from app.database import SessionLocal
from app.models import DocumentChunk, IngestionJob
from app.services.queue_worker import drain_one_job, recover_expired_leases


def _make_pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 80), text)
    out = doc.tobytes()
    doc.close()
    return out


def test_exact_bytes_dedup_vs_same_filename_different_bytes(test_client):
    ids = test_client.demo_ids
    owner_b = login_token(test_client, "owner@vermaledger.demo")
    ws = ids["northstar_id"]

    pdf_v1 = _make_pdf_bytes("TAX INVOICE NS-101\nVendor: Alpha Bolts\nTotal: 500.00")
    pdf_v2 = _make_pdf_bytes("TAX INVOICE NS-102\nVendor: Beta Bolts\nTotal: 950.00")

    # 1. First upload
    r1 = test_client.post(
        f"/api/clients/{ws}/documents",
        files=[("files", ("invoice.pdf", pdf_v1, "application/pdf"))],
        headers=auth_headers(owner_b),
    )
    assert r1.status_code == 202
    res1 = r1.json()["results"][0]
    assert res1["accepted"] is True and res1["deduplicated"] is False
    doc1_id = res1["document_id"]
    drain_one_job("test-dedup")

    # 2. Exact same bytes (different filename!) -> MUST deduplicate
    r2 = test_client.post(
        f"/api/clients/{ws}/documents",
        files=[("files", ("invoice_copy.pdf", pdf_v1, "application/pdf"))],
        headers=auth_headers(owner_b),
    )
    res2 = r2.json()["results"][0]
    assert res2["accepted"] is True and res2["deduplicated"] is True
    assert res2["document_id"] == doc1_id

    # 3. Same filename ("invoice.pdf") with DIFFERENT bytes -> MUST be accepted as new document!
    r3 = test_client.post(
        f"/api/clients/{ws}/documents",
        files=[("files", ("invoice.pdf", pdf_v2, "application/pdf"))],
        headers=auth_headers(owner_b),
    )
    res3 = r3.json()["results"][0]
    assert res3["accepted"] is True and res3["deduplicated"] is False
    assert res3["document_id"] != doc1_id
    drain_one_job("test-dedup")


def test_corrupted_pdf_and_unsupported_ext_do_not_block_valid_sibling(test_client):
    ids = test_client.demo_ids
    owner_b = login_token(test_client, "owner@vermaledger.demo")
    ws = ids["northstar_id"]

    bad_pdf = (FIXTURES_DIR / "04_OCR_And_Recovery" / "corrupted_invoice_expected_failure.pdf").read_bytes()
    good_pdf = _make_pdf_bytes("TAX INVOICE NS-200\nVendor: Valid Supply Co\nGrand Total: 1200.00")

    resp = test_client.post(
        f"/api/clients/{ws}/documents",
        files=[
            ("files", ("corrupted_invoice_expected_failure.pdf", bad_pdf, "application/pdf")),
            ("files", ("malware.exe", b"MZfake", "application/octet-stream")),
            ("files", ("valid_sibling.pdf", good_pdf, "application/pdf")),
        ],
        headers=auth_headers(owner_b),
    )
    assert resp.status_code == 202
    results = {r["filename"]: r for r in resp.json()["results"]}
    assert results["corrupted_invoice_expected_failure.pdf"]["accepted"] is False
    assert results["corrupted_invoice_expected_failure.pdf"]["failure_stage"] == "validation"
    assert results["malware.exe"]["accepted"] is False
    assert results["valid_sibling.pdf"]["accepted"] is True

    drain_one_job("test-batch")
    doc_check = test_client.get(
        f"/api/clients/{ws}/documents/{results['valid_sibling.pdf']['document_id']}",
        headers=auth_headers(owner_b),
    )
    assert doc_check.json()["status"] == "ready"


def test_simulated_transient_failure_retries_idempotently_and_lease_recovers(test_client):
    ids = test_client.demo_ids
    owner_b = login_token(test_client, "owner@vermaledger.demo")
    ws = ids["northstar_id"]

    pdf_bytes = _make_pdf_bytes("TAX INVOICE NS-RETRY-1\nVendor: Resilient Hardware\nTotal: 345.00")
    up = test_client.post(
        f"/api/clients/{ws}/documents",
        files=[("files", ("retry_me.pdf", pdf_bytes, "application/pdf"))],
        data={"simulate_transient_failures": "1"},
        headers=auth_headers(owner_b),
    )
    assert up.status_code == 202
    doc_id = up.json()["results"][0]["document_id"]
    job_id = up.json()["results"][0]["job_id"]

    # Attempt 1 triggers simulated transient failure -> requeued (not ready, not permanently failed)
    drain_one_job("test-retry")
    db = SessionLocal()
    try:
        job = db.get(IngestionJob, job_id)
        assert job.status == "queued"
        assert job.attempt_count == 1
        assert job.failure_stage == "extraction"
        # Fast-forward backoff timer so test runs immediately
        job.next_run_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
    finally:
        db.close()

    # Attempt 2 succeeds cleanly with ZERO duplicate chunks
    drain_one_job("test-retry")
    db = SessionLocal()
    try:
        job = db.get(IngestionJob, job_id)
        assert job.status == "ready"
        assert job.attempt_count == 2
        chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).all()
        assert len(chunks) > 0
        assert all(c.is_published for c in chunks)
        gen_set = {c.index_generation for c in chunks}
        assert len(gen_set) == 1

        # Simulate crashed worker holding an expired lease
        job.status = "processing"
        job.attempt_count = 1
        job.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=30)
        db.commit()
        recovered = recover_expired_leases(db)
        assert recovered == 1
        db.refresh(job)
        assert job.status == "queued"
    finally:
        db.close()
