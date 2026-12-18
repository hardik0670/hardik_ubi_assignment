from __future__ import annotations

import shutil

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import IngestionJob
from app.services.cache import query_cache
from app.services.gemini_client import get_breaker

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health(db: Session = Depends(get_db)):
    settings = get_settings()
    queued = db.query(IngestionJob).filter(IngestionJob.status == "queued").count()
    return {
        "status": "ok",
        "service": "practice-desk",
        "env": settings.app_env,
        "db_dialect": db.bind.dialect.name if db.bind else "unknown",
        "gemini_configured": bool(settings.gemini_api_key.strip()),
        "tesseract_available": shutil.which("tesseract") is not None,
        "queue_depth": queued,
    }


@router.get("/metrics")
def metrics(db: Session = Depends(get_db)):
    settings = get_settings()
    counts = dict(
        db.query(IngestionJob.status, func.count(IngestionJob.id)).group_by(IngestionJob.status).all()
    )
    avg_extract = db.query(func.avg(IngestionJob.extraction_ms)).filter(IngestionJob.extraction_ms.isnot(None)).scalar()
    avg_index = db.query(func.avg(IngestionJob.indexing_ms)).filter(IngestionJob.indexing_ms.isnot(None)).scalar()
    return {
        "jobs": {
            "queued": counts.get("queued", 0),
            "processing": counts.get("processing", 0),
            "ready": counts.get("ready", 0),
            "failed": counts.get("failed", 0),
        },
        "avg_extraction_ms": round(float(avg_extract), 1) if avg_extract is not None else 0.0,
        "avg_indexing_ms": round(float(avg_index), 1) if avg_index is not None else 0.0,
        "cache": query_cache.stats(db),
        "circuit_breaker": get_breaker().state(),
        "limits": {
            "max_files_per_client": settings.max_files_per_client,
            "max_file_size_mb": settings.max_file_size_mb,
            "max_pages_per_document": settings.max_pages_per_document,
            "max_active_jobs_per_firm": settings.max_active_jobs_per_firm,
            "worker_concurrency": settings.worker_concurrency,
        },
        "providers": {
            "gemini_model": settings.gemini_model if settings.gemini_api_key.strip() else "disabled",
            "gemini_fallback_models": settings.gemini_model_chain[1:] if settings.gemini_api_key.strip() else [],
            "embedding_model": settings.gemini_embedding_model if settings.gemini_api_key.strip() else "local-hash-256",
            "tesseract_available": shutil.which("tesseract") is not None,
        },
    }
