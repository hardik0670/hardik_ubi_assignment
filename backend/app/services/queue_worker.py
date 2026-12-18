from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal, is_postgres, is_sqlite
from app.models import (
    ClientWorkspace,
    Document,
    DocumentChunk,
    DocumentPage,
    ExtractionField,
    ExtractionFlag,
    ExtractionRow,
    IngestionJob,
)
from app.services.cache import query_cache
from app.services.chunker import build_chunks
from app.services.embeddings import embed_documents
from app.services.extractor import extract_document
from app.storage import get_bytes

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def recover_expired_leases(db: Session) -> int:
    """Called on worker startup & periodically: requeue orphaned processing jobs whose lease expired."""
    now = _utcnow()
    stale_jobs = (
        db.query(IngestionJob)
        .filter(IngestionJob.status == "processing", IngestionJob.lease_expires_at < now)
        .all()
    )
    recovered = 0
    for job in stale_jobs:
        if job.attempt_count >= job.max_attempts:
            job.status = "failed"
            job.stage = "failed"
            job.failure_stage = job.failure_stage or "extraction"
            job.last_error = "Worker lease expired and max retry attempts reached."
            doc = db.get(Document, job.document_id)
            if doc:
                doc.status = "failed"
                doc.failure_stage = job.failure_stage
                doc.error_message = job.last_error
        else:
            job.status = "queued"
            job.stage = "queued"
            job.locked_by = None
            job.lease_expires_at = None
            job.next_run_at = now
            doc = db.get(Document, job.document_id)
            if doc and doc.status != "ready":
                doc.status = "queued"
        recovered += 1
    if recovered:
        db.commit()
        logger.info("Recovered %d expired job leases", recovered)
    return recovered


def _claim_next_job(db: Session, worker_id: str) -> Optional[str]:
    """Claim one eligible queued job respecting per-firm fair-share concurrency cap.
    Uses SELECT ... FOR UPDATE SKIP LOCKED on Postgres, atomic UPDATE on SQLite."""
    settings = get_settings()
    now = _utcnow()
    lease_until = now + timedelta(seconds=settings.worker_lease_seconds)

    # Fair-share: compute firms currently at max_active_jobs_per_firm
    busy_rows = (
        db.query(IngestionJob.firm_id, func.count(IngestionJob.id))
        .filter(IngestionJob.status == "processing")
        .group_by(IngestionJob.firm_id)
        .all()
    )
    throttled_firms = {fid for fid, cnt in busy_rows if cnt >= settings.max_active_jobs_per_firm}

    q = (
        db.query(IngestionJob)
        .filter(IngestionJob.status == "queued", IngestionJob.next_run_at <= now)
    )
    if throttled_firms:
        q = q.filter(~IngestionJob.firm_id.in_(throttled_firms))

    q = q.order_by(IngestionJob.next_run_at.asc(), IngestionJob.created_at.asc())

    if is_postgres():
        job = q.with_for_update(skip_locked=True).first()
        if not job:
            return None
        job.status = "processing"
        job.stage = "extraction"
        job.attempt_count += 1
        job.locked_by = worker_id
        job.lease_expires_at = lease_until
        job.updated_at = now
        doc = db.get(Document, job.document_id)
        if doc and doc.status != "ready":
            doc.status = "processing"
            doc.updated_at = now
        db.commit()
        return job.id

    # SQLite atomic claim loop
    candidates = q.limit(5).all()
    for cand in candidates:
        res = db.execute(
            text(
                """
                UPDATE ingestion_jobs
                SET status = 'processing',
                    stage = 'extraction',
                    attempt_count = attempt_count + 1,
                    locked_by = :wid,
                    lease_expires_at = :lease,
                    updated_at = :now
                WHERE id = :jid AND status = 'queued'
                """
            ),
            {"wid": worker_id, "lease": lease_until.isoformat(sep=" "), "now": now.isoformat(sep=" "), "jid": cand.id},
        )
        if res.rowcount == 1:
            doc = db.get(Document, cand.document_id)
            if doc and doc.status != "ready":
                doc.status = "processing"
                doc.updated_at = now
            db.commit()
            return cand.id
        db.rollback()
    return None


def _purge_staging_generation(db: Session, document_id: str, gen: int) -> None:
    """Ensure retries are 100% idempotent even if partial work was previously written."""
    db.query(DocumentPage).filter(DocumentPage.document_id == document_id, DocumentPage.index_generation == gen).delete()
    db.query(ExtractionField).filter(ExtractionField.document_id == document_id, ExtractionField.index_generation == gen).delete()
    db.query(ExtractionRow).filter(ExtractionRow.document_id == document_id, ExtractionRow.index_generation == gen).delete()
    db.query(ExtractionFlag).filter(ExtractionFlag.document_id == document_id, ExtractionFlag.index_generation == gen).delete()
    db.query(DocumentChunk).filter(
        DocumentChunk.document_id == document_id,
        DocumentChunk.index_generation == gen,
        DocumentChunk.is_published.is_(False),
    ).delete()
    db.commit()


def _cleanup_old_generations(db: Session, document_id: str, active_gen: int) -> None:
    db.query(DocumentPage).filter(DocumentPage.document_id == document_id, DocumentPage.index_generation != active_gen).delete()
    db.query(ExtractionField).filter(ExtractionField.document_id == document_id, ExtractionField.index_generation != active_gen).delete()
    db.query(ExtractionRow).filter(ExtractionRow.document_id == document_id, ExtractionRow.index_generation != active_gen).delete()
    db.query(ExtractionFlag).filter(ExtractionFlag.document_id == document_id, ExtractionFlag.index_generation != active_gen).delete()
    old_chunk_ids = [
        row[0]
        for row in db.query(DocumentChunk.id)
        .filter(DocumentChunk.document_id == document_id, DocumentChunk.index_generation != active_gen)
        .all()
    ]
    if is_sqlite() and old_chunk_ids:
        for cid in old_chunk_ids:
            db.execute(text("DELETE FROM chunks_fts WHERE chunk_id = :cid"), {"cid": cid})
    db.query(DocumentChunk).filter(DocumentChunk.document_id == document_id, DocumentChunk.index_generation != active_gen).delete()


def _handle_job_failure(db: Session, job_id: str, stage: str, err: Exception, permanent: bool = False) -> None:
    now = _utcnow()
    job = db.get(IngestionJob, job_id)
    if not job:
        return
    doc = db.get(Document, job.document_id)
    err_msg = f"[{stage}] {type(err).__name__}: {err}"

    if not permanent and job.attempt_count < job.max_attempts:
        backoff = min(60, 2 ** job.attempt_count * 2)
        job.status = "queued"
        job.stage = "queued"
        job.failure_stage = stage
        job.last_error = f"{err_msg} (retrying in {backoff}s, attempt {job.attempt_count}/{job.max_attempts})"
        job.locked_by = None
        job.lease_expires_at = None
        job.next_run_at = now + timedelta(seconds=backoff)
        job.updated_at = now
        if doc and not doc.is_active_index:
            doc.status = "queued"
            doc.failure_stage = stage
            doc.error_message = job.last_error
            doc.updated_at = now
        db.commit()
        logger.warning("Job %s transient failure at %s: %s (scheduled retry)", job_id, stage, err)
    else:
        job.status = "failed"
        job.stage = "failed"
        job.failure_stage = stage
        job.last_error = err_msg
        job.locked_by = None
        job.lease_expires_at = None
        job.updated_at = now
        job.completed_at = now
        if doc:
            # Keep previous ready doc searchable if this was a re-index; mark failed if never indexed
            if not doc.is_active_index:
                doc.status = "failed"
            doc.failure_stage = stage
            doc.error_message = err_msg
            doc.updated_at = now
        db.commit()
        logger.error("Job %s permanently failed at %s: %s", job_id, stage, err)


def process_job(job_id: str) -> bool:
    """Execute one claimed ingestion job with idempotent extraction + atomic index publish."""
    db = SessionLocal()
    current_stage = "extraction"
    try:
        job = db.get(IngestionJob, job_id)
        if not job:
            return False
        doc = db.get(Document, job.document_id)
        if not doc:
            job.status = "failed"
            job.stage = "failed"
            job.last_error = "Parent document record missing."
            db.commit()
            return False

        # Allocate next generation without touching the currently published generation!
        target_gen = max(1, (doc.index_generation or 0) + 1)
        _purge_staging_generation(db, doc.id, target_gen)

        # Retrieve bytes
        raw = get_bytes(db, doc.storage_key, firm_id=doc.firm_id, client_id=doc.client_id)
        if raw is None:
            raise FileNotFoundError(f"Stored file payload missing for key {doc.storage_key}")

        # Simulated transient error hook (used to demonstrate safe retry & zero duplicate writes!)
        if job.simulate_transient_failures and job.simulate_transient_failures > 0:
            job.simulate_transient_failures -= 1
            db.commit()
            raise RuntimeError("Simulated transient OCR/provider timeout during extraction (safe retry queued).")

        # -------- STAGE 1: EXTRACTION --------
        t0 = time.monotonic()
        result = extract_document(raw, doc.mime_type, doc.original_filename)
        extraction_ms = int((time.monotonic() - t0) * 1000)

        for pg in result.pages:
            db.add(
                DocumentPage(
                    firm_id=doc.firm_id,
                    client_id=doc.client_id,
                    document_id=doc.id,
                    page_number=pg.page_number,
                    width=pg.width,
                    height=pg.height,
                    rotation_applied=pg.rotation_applied,
                    is_scanned=pg.is_scanned,
                    has_handwriting=pg.has_handwriting,
                    extraction_method=pg.extraction_method,
                    transcription_text=pg.transcription_text,
                    confidence_note=pg.confidence_note,
                    index_generation=target_gen,
                )
            )
        for fl in result.fields:
            db.add(
                ExtractionField(
                    firm_id=doc.firm_id,
                    client_id=doc.client_id,
                    document_id=doc.id,
                    page_number=fl.page_number,
                    field_group=fl.field_group,
                    field_name=fl.field_name,
                    field_value=fl.field_value,
                    value_type=fl.value_type,
                    bbox_json=json.dumps(fl.bbox) if fl.bbox else None,
                    text_anchor=fl.text_anchor,
                    confidence=fl.confidence,
                    source_method=fl.source_method,
                    is_ambiguous=fl.is_ambiguous,
                    index_generation=target_gen,
                )
            )
        for rw in result.rows:
            db.add(
                ExtractionRow(
                    firm_id=doc.firm_id,
                    client_id=doc.client_id,
                    document_id=doc.id,
                    page_number=rw.page_number,
                    table_index=rw.table_index,
                    section_name=rw.section_name,
                    row_index=rw.row_index,
                    row_kind=rw.row_kind,
                    description=rw.description,
                    quantity=rw.quantity,
                    unit_price=rw.unit_price,
                    amount=rw.amount,
                    raw_cells_json=json.dumps(rw.raw_cells, ensure_ascii=False),
                    bbox_json=json.dumps(rw.bbox) if rw.bbox else None,
                    text_anchor=rw.text_anchor,
                    is_handwritten=rw.is_handwritten,
                    is_ambiguous=rw.is_ambiguous,
                    index_generation=target_gen,
                )
            )
        for fg in result.flags:
            db.add(
                ExtractionFlag(
                    firm_id=doc.firm_id,
                    client_id=doc.client_id,
                    document_id=doc.id,
                    page_number=fg.page_number,
                    flag_type=fg.flag_type,
                    severity=fg.severity,
                    message=fg.message,
                    expected_value=fg.expected_value,
                    observed_value=fg.observed_value,
                    bbox_json=json.dumps(fg.bbox) if fg.bbox else None,
                    text_anchor=fg.text_anchor,
                    index_generation=target_gen,
                )
            )

        # Extend lease & mark transition to indexing stage
        settings = get_settings()
        job.stage = "indexing"
        job.extraction_ms = extraction_ms
        job.lease_expires_at = _utcnow() + timedelta(seconds=settings.worker_lease_seconds)
        db.commit()

        # -------- STAGE 2: CHUNKING & INDEXING (unpublished staging!) --------
        current_stage = "indexing"
        t1 = time.monotonic()
        chunks = build_chunks(result, doc.original_filename)
        texts = [f"{c.parent_section or ''}\n{c.text}" for c in chunks]
        vectors, emb_model = embed_documents(texts) if texts else ([], "none")

        staged_chunks: list[DocumentChunk] = []
        for ch, vec in zip(chunks, vectors):
            orm_ch = DocumentChunk(
                firm_id=doc.firm_id,
                client_id=doc.client_id,
                document_id=doc.id,
                page_number=ch.page_number,
                page_end=ch.page_end,
                chunk_index=ch.chunk_index,
                chunk_type=ch.chunk_type,
                parent_section=ch.parent_section,
                section_path=ch.section_path,
                text=ch.text,
                surrounding_context=ch.surrounding_context,
                bbox_json=json.dumps(ch.bbox) if ch.bbox else None,
                text_anchor=ch.text_anchor,
                embedding_json=json.dumps(vec),
                embedding_model=emb_model,
                is_published=False,  # stays invisible until atomic publish below!
                index_generation=target_gen,
            )
            db.add(orm_ch)
            staged_chunks.append(orm_ch)
        db.flush()

        # -------- ATOMIC PUBLISH & CACHE INVALIDATION --------
        now = _utcnow()
        _cleanup_old_generations(db, doc.id, target_gen)

        for orm_ch in staged_chunks:
            orm_ch.is_published = True

        if is_sqlite():
            # Keep FTS5 strictly in sync with published generation only
            db.execute(text("DELETE FROM chunks_fts WHERE document_id = :did"), {"did": doc.id})
            for orm_ch in staged_chunks:
                db.execute(
                    text(
                        """
                        INSERT INTO chunks_fts(chunk_id, firm_id, client_id, document_id, parent_section, text, surrounding_context)
                        VALUES (:cid, :fid, :clid, :did, :sec, :txt, :ctx)
                        """
                    ),
                    {
                        "cid": orm_ch.id,
                        "fid": orm_ch.firm_id,
                        "clid": orm_ch.client_id,
                        "did": orm_ch.document_id,
                        "sec": orm_ch.parent_section or "",
                        "txt": orm_ch.text or "",
                        "ctx": orm_ch.surrounding_context or "",
                    },
                )
        elif is_postgres():
            # Populate pgvector column if extension & column exist and dimensions match
            for orm_ch, vec in zip(staged_chunks, vectors):
                if len(vec) == settings.embedding_dim:
                    vec_str = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
                    try:
                        db.execute(
                            text("UPDATE document_chunks SET embedding_vec = CAST(:v AS vector) WHERE id = :id"),
                            {"v": vec_str, "id": orm_ch.id},
                        )
                    except Exception:
                        pass

        indexing_ms = int((time.monotonic() - t1) * 1000)

        doc.page_count = result.page_count
        doc.doc_type = result.doc_type
        doc.extraction_engine = result.extraction_engine
        doc.status = "ready"
        doc.failure_stage = None
        doc.error_message = None
        doc.is_active_index = True
        doc.index_generation = target_gen
        doc.summary_json = json.dumps(result.summary, ensure_ascii=False)
        doc.warnings_json = json.dumps(result.warnings, ensure_ascii=False)
        doc.indexed_at = now
        doc.updated_at = now

        job.status = "ready"
        job.stage = "completed"
        job.failure_stage = None
        job.last_error = None
        job.indexing_ms = indexing_ms
        job.locked_by = None
        job.lease_expires_at = None
        job.completed_at = now
        job.updated_at = now

        # Bump client index_version atomically so no stale cached answers can ever be returned!
        client_ws = db.get(ClientWorkspace, doc.client_id)
        if client_ws:
            client_ws.index_version = (client_ws.index_version or 1) + 1

        db.commit()

        # Also actively clear prior cached entries for this client workspace
        query_cache.invalidate_client(db, doc.firm_id, doc.client_id)
        logger.info(
            "Published doc=%s gen=%d chunks=%d extract=%dms index=%dms",
            doc.id,
            target_gen,
            len(staged_chunks),
            extraction_ms,
            indexing_ms,
        )
        return True
    except Exception as exc:
        db.rollback()
        # Clean up any partial staging artifacts written during the failed attempt
        try:
            job_ref = db.get(IngestionJob, job_id)
            if job_ref:
                doc_ref = db.get(Document, job_ref.document_id)
                if doc_ref:
                    _purge_staging_generation(db, doc_ref.id, max(1, (doc_ref.index_generation or 0) + 1))
        except Exception:
            db.rollback()
        permanent = isinstance(exc, (ValueError, FileNotFoundError))
        _handle_job_failure(db, job_id, current_stage, exc, permanent=permanent)
        return False
    finally:
        db.close()


def drain_one_job(worker_id: str = "sync-worker") -> bool:
    """Helper used by tests and sync runners to claim & process exactly one job."""
    db = SessionLocal()
    try:
        recover_expired_leases(db)
        job_id = _claim_next_job(db, worker_id)
    finally:
        db.close()
    if not job_id:
        return False
    process_job(job_id)
    return True


class BackgroundWorkerPool:
    """Manages daemon threads executing jobs from the persistent DB queue.
    Event-driven when idle so serverless Postgres (e.g. Neon Free) can scale to zero
    instead of burning monthly CU-hours on empty polling queries."""

    def __init__(self, concurrency: int = 2, poll_when_idle: bool = False) -> None:
        self.concurrency = max(1, concurrency)
        self.poll_when_idle = poll_when_idle
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._host = socket.gethostname()
        self._pid = os.getpid()

    def wake(self) -> None:
        """Signal idle worker threads immediately when a job is enqueued or retried."""
        self._wake_event.set()

    def start(self) -> None:
        if self._threads:
            return
        db = SessionLocal()
        try:
            recover_expired_leases(db)
        finally:
            db.close()

        self._stop_event.clear()
        self._wake_event.set()  # Run one startup sweep to process any persisted queued jobs
        for i in range(self.concurrency):
            wid = f"{self._host}-{self._pid}-w{i + 1}"
            t = threading.Thread(target=self._loop, args=(wid,), name=f"pd-worker-{i + 1}", daemon=True)
            t.start()
            self._threads.append(t)
        logger.info("Started event-driven background worker pool with %d worker thread(s)", self.concurrency)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads.clear()

    def _next_retry_wait(self) -> Optional[float]:
        """If any jobs are still queued (waiting for backoff) or processing, return seconds until next check."""
        db = SessionLocal()
        try:
            now = _utcnow()
            next_job = (
                db.query(IngestionJob.next_run_at)
                .filter(IngestionJob.status == "queued")
                .order_by(IngestionJob.next_run_at.asc())
                .first()
            )
            if next_job and next_job[0] is not None:
                dt = _as_utc(next_job[0])
                if dt is not None:
                    return max(0.5, min(60.0, (dt - now).total_seconds()))
            has_processing = db.query(IngestionJob.id).filter(IngestionJob.status == "processing").first() is not None
            if has_processing:
                return 30.0
            return None
        finally:
            db.close()

    def _loop(self, worker_id: str) -> None:
        settings = get_settings()
        while not self._stop_event.is_set():
            # When in-process and queue is empty, block silently (timeout=None) so serverless DB scales to zero.
            # Standalone worker processes (separate container) pass poll_when_idle=True to check cross-process enqueues.
            idle_timeout = settings.worker_poll_interval_seconds if self.poll_when_idle else None
            self._wake_event.wait(timeout=idle_timeout)
            if self._stop_event.is_set():
                break
            self._wake_event.clear()

            try:
                while not self._stop_event.is_set():
                    db = SessionLocal()
                    try:
                        recover_expired_leases(db)
                        job_id = _claim_next_job(db, worker_id)
                    finally:
                        db.close()

                    if job_id:
                        process_job(job_id)
                        continue

                    wait_s = self._next_retry_wait()
                    if wait_s is None:
                        # Queue completely drained -> sleep silently so serverless DB can scale to zero
                        break
                    # Wait for either backoff expiry or a new job wake signal
                    if self._wake_event.wait(timeout=max(settings.worker_poll_interval_seconds, wait_s)):
                        self._wake_event.clear()
            except Exception as exc:
                logger.exception("Worker loop error (%s): %s", worker_id, exc)
                self._stop_event.wait(2.0)


worker_pool = BackgroundWorkerPool(concurrency=get_settings().worker_concurrency, poll_when_idle=False)
