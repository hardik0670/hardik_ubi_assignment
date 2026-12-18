from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth import get_current_user, log_audit, require_client_access, require_document_access
from app.config import get_settings
from app.database import get_db, is_sqlite
from app.models import (
    ClientWorkspace,
    Document,
    DocumentChunk,
    DocumentPage,
    ExtractionField,
    ExtractionFlag,
    ExtractionRow,
    IngestionJob,
    User,
)
from app.schemas import (
    DocumentExtractionResponse,
    DocumentOut,
    ExtractionFieldOut,
    ExtractionFlagOut,
    ExtractionRowOut,
    PageTranscriptionOut,
    UploadBatchResponse,
    UploadResultItem,
)
from app.services.cache import query_cache
from app.services.extractor import render_crop_png, render_page_png
from app.services.queue_worker import worker_pool
from app.services.validator import validate_upload
from app.storage import build_storage_key, delete_bytes, get_bytes, put_bytes

router = APIRouter(prefix="/api", tags=["documents"])


def _doc_to_out(doc: Document, job: Optional[IngestionJob] = None, deduplicated: bool = False) -> DocumentOut:
    summary: Dict[str, Any] = {}
    warnings: List[str] = []
    if doc.summary_json:
        try:
            summary = json.loads(doc.summary_json)
        except Exception:
            summary = {}
    if doc.warnings_json:
        try:
            warnings = json.loads(doc.warnings_json)
        except Exception:
            warnings = []
    return DocumentOut(
        id=doc.id,
        firm_id=doc.firm_id,
        client_id=doc.client_id,
        original_filename=doc.original_filename,
        mime_type=doc.mime_type,
        file_ext=doc.file_ext,
        file_size_bytes=doc.file_size_bytes,
        sha256_hash=doc.sha256_hash,
        page_count=doc.page_count,
        status=doc.status,
        failure_stage=doc.failure_stage,
        error_message=doc.error_message,
        doc_type=doc.doc_type,
        extraction_engine=doc.extraction_engine,
        is_active_index=doc.is_active_index,
        index_generation=doc.index_generation,
        summary=summary,
        warnings=warnings,
        job_id=job.id if job else None,
        job_stage=job.stage if job else None,
        attempt_count=job.attempt_count if job else 0,
        max_attempts=job.max_attempts if job else get_settings().worker_max_retries,
        extraction_ms=job.extraction_ms if job else None,
        indexing_ms=job.indexing_ms if job else None,
        deduplicated=deduplicated,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
        indexed_at=doc.indexed_at,
    )


def _latest_job(db: Session, doc_id: str) -> Optional[IngestionJob]:
    return (
        db.query(IngestionJob)
        .filter(IngestionJob.document_id == doc_id)
        .order_by(IngestionJob.created_at.desc())
        .first()
    )


@router.post("/clients/{client_id}/documents", response_model=UploadBatchResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_documents(
    client_id: str,
    files: List[UploadFile] = File(...),
    simulate_transient_failures: int = Form(default=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="upload_documents")
    if not ctx.can_upload:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have upload permission in this workspace.")

    settings = get_settings()
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files provided.")

    existing_count = (
        db.query(Document)
        .filter(Document.firm_id == ctx.firm_id, Document.client_id == ctx.client_id)
        .count()
    )
    results: List[UploadResultItem] = []

    for up in files:
        fname = (up.filename or "upload.bin").strip()[:255]
        raw = await up.read()
        val = validate_upload(fname, raw, up.content_type)

        if not val.valid:
            # Record failed document row ONLY for clear unreadable PDF? No — per spec reject unsupported/oversized clearly
            # AND still return stable error detail in batch response without blocking valid siblings!
            results.append(
                UploadResultItem(
                    filename=fname,
                    accepted=False,
                    status="rejected",
                    error=val.error,
                    failure_stage=val.failure_stage,
                )
            )
            log_audit(
                db,
                firm_id=ctx.firm_id,
                client_id=ctx.client_id,
                user_id=user.id,
                action="upload_rejected",
                resource_type="document",
                resource_id=None,
                outcome="allowed",
                detail=f"{fname}: {val.error}",
            )
            continue

        # Exact-bytes deduplication strictly scoped to this client workspace!
        existing_doc = (
            db.query(Document)
            .filter(
                Document.firm_id == ctx.firm_id,
                Document.client_id == ctx.client_id,
                Document.sha256_hash == val.sha256_hash,
            )
            .first()
        )
        if existing_doc:
            job = _latest_job(db, existing_doc.id)
            results.append(
                UploadResultItem(
                    filename=fname,
                    accepted=True,
                    deduplicated=True,
                    document_id=existing_doc.id,
                    job_id=job.id if job else None,
                    status=existing_doc.status,
                )
            )
            continue

        # Enforce max 50 files per client workspace (PDF count / total files)
        if existing_count >= settings.max_files_per_client:
            results.append(
                UploadResultItem(
                    filename=fname,
                    accepted=False,
                    status="rejected",
                    error=f"Client workspace limit reached ({settings.max_files_per_client} files maximum).",
                    failure_stage="validation",
                )
            )
            continue

        storage_key = build_storage_key(ctx.firm_id, ctx.client_id, val.sha256_hash, val.file_ext)
        put_bytes(db, storage_key, raw, firm_id=ctx.firm_id, client_id=ctx.client_id, mime_type=val.mime_type)

        doc = Document(
            firm_id=ctx.firm_id,
            client_id=ctx.client_id,
            uploaded_by=user.id,
            original_filename=fname,
            mime_type=val.mime_type,
            file_ext=val.file_ext,
            file_size_bytes=len(raw),
            sha256_hash=val.sha256_hash,
            storage_key=storage_key,
            page_count=val.page_count,
            status="queued",
            is_active_index=False,
            index_generation=0,
        )
        db.add(doc)
        db.flush()

        job = IngestionJob(
            firm_id=ctx.firm_id,
            client_id=ctx.client_id,
            document_id=doc.id,
            status="queued",
            stage="queued",
            attempt_count=0,
            max_attempts=settings.worker_max_retries,
            simulate_transient_failures=max(0, min(2, int(simulate_transient_failures or 0))),
            next_run_at=datetime.now(timezone.utc),
        )
        db.add(job)
        db.commit()
        existing_count += 1

        results.append(
            UploadResultItem(
                filename=fname,
                accepted=True,
                deduplicated=False,
                document_id=doc.id,
                job_id=job.id,
                status="queued",
            )
        )

    if any(r.accepted and not r.deduplicated for r in results):
        worker_pool.wake()
    return UploadBatchResponse(firm_id=ctx.firm_id, client_id=ctx.client_id, results=results)


@router.get("/clients/{client_id}/documents", response_model=List[DocumentOut])
def list_documents(
    client_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="list_documents")
    docs = (
        db.query(Document)
        .filter(Document.firm_id == ctx.firm_id, Document.client_id == ctx.client_id)
        .order_by(Document.created_at.desc())
        .all()
    )
    out = []
    for d in docs:
        out.append(_doc_to_out(d, _latest_job(db, d.id)))
    return out


@router.get("/clients/{client_id}/documents/{document_id}", response_model=DocumentOut)
def get_document(
    client_id: str,
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ctx, doc = require_document_access(client_id, document_id, user, db, action="get_document")
    return _doc_to_out(doc, _latest_job(db, doc.id))


def _build_extraction_response(db: Session, doc: Document) -> DocumentExtractionResponse:
    gen = doc.index_generation
    pages = (
        db.query(DocumentPage)
        .filter(
            DocumentPage.firm_id == doc.firm_id,
            DocumentPage.client_id == doc.client_id,
            DocumentPage.document_id == doc.id,
            DocumentPage.index_generation == gen,
        )
        .order_by(DocumentPage.page_number.asc())
        .all()
    )
    fields = (
        db.query(ExtractionField)
        .filter(
            ExtractionField.firm_id == doc.firm_id,
            ExtractionField.client_id == doc.client_id,
            ExtractionField.document_id == doc.id,
            ExtractionField.index_generation == gen,
        )
        .order_by(ExtractionField.page_number.asc(), ExtractionField.field_group.asc())
        .all()
    )
    rows = (
        db.query(ExtractionRow)
        .filter(
            ExtractionRow.firm_id == doc.firm_id,
            ExtractionRow.client_id == doc.client_id,
            ExtractionRow.document_id == doc.id,
            ExtractionRow.index_generation == gen,
        )
        .order_by(ExtractionRow.page_number.asc(), ExtractionRow.table_index.asc(), ExtractionRow.row_index.asc())
        .all()
    )
    flags = (
        db.query(ExtractionFlag)
        .filter(
            ExtractionFlag.firm_id == doc.firm_id,
            ExtractionFlag.client_id == doc.client_id,
            ExtractionFlag.document_id == doc.id,
            ExtractionFlag.index_generation == gen,
        )
        .order_by(ExtractionFlag.page_number.asc())
        .all()
    )

    doc_out = _doc_to_out(doc, _latest_job(db, doc.id))

    # Build clean structured invoice JSON contract when applicable
    def _first(name: str):
        for f in fields:
            if f.field_name == name:
                return {
                    "value": f.field_value,
                    "page_number": f.page_number,
                    "bbox": json.loads(f.bbox_json) if f.bbox_json else None,
                    "text_anchor": f.text_anchor,
                }
        return {"value": None, "page_number": None, "bbox": None, "text_anchor": None}

    structured_invoice = None
    if doc.doc_type in ("invoice", "credit_note") or any(r.row_kind == "line_item" for r in rows):
        line_items = [
            {
                "description": r.description,
                "quantity": r.quantity,  # stays null if missing (never coerced to 0!)
                "unit_price": r.unit_price,
                "amount": r.amount,
                "page_number": r.page_number,
                "bbox": json.loads(r.bbox_json) if r.bbox_json else None,
                "text_anchor": r.text_anchor,
                "is_handwritten": r.is_handwritten,
                "is_ambiguous": r.is_ambiguous,
            }
            for r in rows
            if r.row_kind == "line_item"
        ]
        recon = doc_out.summary.get("reconciliation") if doc_out.summary else {}
        structured_invoice = {
            "document_id": doc.id,
            "vendor": _first("vendor"),
            "invoice_number": _first("invoice_number"),
            "original_invoice_reference": _first("original_invoice_reference"),
            "date": _first("date"),
            "currency": _first("currency"),
            "bill_to": _first("bill_to"),
            "seller": _first("seller"),
            "manufacturer": _first("manufacturer"),
            "gst_registrant": _first("gst_registrant"),
            "displayed_total": _first("displayed_total"),
            "subtotal": _first("subtotal"),
            "tax_total": _first("tax_total"),
            "line_items": line_items,
            "reconciliation": recon,
        }

    return DocumentExtractionResponse(
        document=doc_out,
        pages=[
            PageTranscriptionOut(
                page_number=p.page_number,
                width=p.width,
                height=p.height,
                rotation_applied=p.rotation_applied,
                is_scanned=p.is_scanned,
                has_handwriting=p.has_handwriting,
                extraction_method=p.extraction_method,
                transcription_text=p.transcription_text,
                confidence_note=p.confidence_note,
            )
            for p in pages
        ],
        fields=[
            ExtractionFieldOut(
                id=f.id,
                document_id=f.document_id,
                page_number=f.page_number,
                field_group=f.field_group,
                field_name=f.field_name,
                field_value=f.field_value,
                value_type=f.value_type,
                bbox=json.loads(f.bbox_json) if f.bbox_json else None,
                text_anchor=f.text_anchor,
                confidence=f.confidence,
                source_method=f.source_method,
                is_ambiguous=f.is_ambiguous,
            )
            for f in fields
        ],
        rows=[
            ExtractionRowOut(
                id=r.id,
                document_id=r.document_id,
                page_number=r.page_number,
                table_index=r.table_index,
                section_name=r.section_name,
                row_index=r.row_index,
                row_kind=r.row_kind,
                description=r.description,
                quantity=r.quantity,
                unit_price=r.unit_price,
                amount=r.amount,
                raw_cells=json.loads(r.raw_cells_json) if r.raw_cells_json else {},
                bbox=json.loads(r.bbox_json) if r.bbox_json else None,
                text_anchor=r.text_anchor,
                is_handwritten=r.is_handwritten,
                is_ambiguous=r.is_ambiguous,
            )
            for r in rows
        ],
        flags=[
            ExtractionFlagOut(
                id=fl.id,
                document_id=fl.document_id,
                page_number=fl.page_number,
                flag_type=fl.flag_type,
                severity=fl.severity,
                message=fl.message,
                expected_value=fl.expected_value,
                observed_value=fl.observed_value,
                bbox=json.loads(fl.bbox_json) if fl.bbox_json else None,
                text_anchor=fl.text_anchor,
            )
            for fl in flags
        ],
        structured_invoice=structured_invoice,
    )


@router.get("/clients/{client_id}/documents/{document_id}/extraction", response_model=DocumentExtractionResponse)
def get_document_extraction(
    client_id: str,
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ctx, doc = require_document_access(client_id, document_id, user, db, action="get_extraction")
    return _build_extraction_response(db, doc)


@router.get("/clients/{client_id}/documents/{document_id}/export")
def export_document_json(
    client_id: str,
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ctx, doc = require_document_access(client_id, document_id, user, db, action="export_json")
    payload = _build_extraction_response(db, doc).model_dump(mode="json")
    safe_name = doc.original_filename.replace('"', "").replace("/", "_")
    return Response(
        content=json.dumps(payload, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.extraction.json"'},
    )


@router.get("/clients/{client_id}/documents/{document_id}/pages/{page_number}/image")
def get_page_image(
    client_id: str,
    document_id: str,
    page_number: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ctx, doc = require_document_access(client_id, document_id, user, db, action="view_page_image")
    raw = get_bytes(db, doc.storage_key, firm_id=doc.firm_id, client_id=doc.client_id)
    if raw is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Original document file missing.")
    page_meta = (
        db.query(DocumentPage)
        .filter(
            DocumentPage.document_id == doc.id,
            DocumentPage.page_number == page_number,
            DocumentPage.index_generation == doc.index_generation,
        )
        .first()
    )
    rot = page_meta.rotation_applied if page_meta else 0
    try:
        png = render_page_png(raw, doc.mime_type, page_number, rotation_applied=rot)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Cannot render page: {exc}")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.get("/clients/{client_id}/documents/{document_id}/pages/{page_number}/crop")
def get_page_crop(
    client_id: str,
    document_id: str,
    page_number: int,
    bbox: str = Query(..., description="Comma-separated normalized x0,y0,x1,y1 in [0,1]"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ctx, doc = require_document_access(client_id, document_id, user, db, action="view_page_crop")
    try:
        coords = [float(x.strip()) for x in bbox.split(",")]
        if len(coords) != 4:
            raise ValueError("Expected 4 coordinates")
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="bbox must be 'x0,y0,x1,y1'.")
    raw = get_bytes(db, doc.storage_key, firm_id=doc.firm_id, client_id=doc.client_id)
    if raw is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Original document file missing.")
    page_meta = (
        db.query(DocumentPage)
        .filter(
            DocumentPage.document_id == doc.id,
            DocumentPage.page_number == page_number,
            DocumentPage.index_generation == doc.index_generation,
        )
        .first()
    )
    rot = page_meta.rotation_applied if page_meta else 0
    png = render_crop_png(raw, doc.mime_type, page_number, coords, rotation_applied=rot)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.post("/clients/{client_id}/documents/{document_id}/retry", response_model=DocumentOut, status_code=status.HTTP_202_ACCEPTED)
def retry_document_job(
    client_id: str,
    document_id: str,
    simulate_transient_failures: int = Query(default=0, ge=0, le=2),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx, doc = require_document_access(client_id, document_id, user, db, action="retry_document")
    if not ctx.can_upload:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permission to retry jobs.")

    settings = get_settings()
    job = IngestionJob(
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        document_id=doc.id,
        status="queued",
        stage="queued",
        attempt_count=0,
        max_attempts=settings.worker_max_retries,
        simulate_transient_failures=simulate_transient_failures,
        next_run_at=datetime.now(timezone.utc),
    )
    db.add(job)
    if not doc.is_active_index:
        doc.status = "queued"
        doc.failure_stage = None
        doc.error_message = None
    doc.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(doc)
    db.refresh(job)
    worker_pool.wake()
    return _doc_to_out(doc, job)


@router.delete("/clients/{client_id}/documents/{document_id}", status_code=status.HTTP_200_OK)
def delete_document(
    client_id: str,
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx, doc = require_document_access(client_id, document_id, user, db, action="delete_document")
    if not ctx.can_delete_document:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Client users cannot delete documents.")

    if is_sqlite():
        db.execute(text("DELETE FROM chunks_fts WHERE document_id = :did"), {"did": doc.id})
    delete_bytes(db, doc.storage_key, firm_id=doc.firm_id, client_id=doc.client_id)
    db.delete(doc)

    # Bump index_version so cached answers referencing deleted doc are never returned
    client_ws = db.get(ClientWorkspace, ctx.client_id)
    if client_ws:
        client_ws.index_version = (client_ws.index_version or 1) + 1
    db.commit()
    query_cache.invalidate_client(db, ctx.firm_id, ctx.client_id)
    return {"ok": True, "deleted_document_id": document_id}
