from __future__ import annotations

from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import DocumentBlob


def build_storage_key(firm_id: str, client_id: str, sha256_hash: str, ext: str) -> str:
    clean_ext = ext.lower().lstrip(".")
    return f"{firm_id}/{client_id}/{sha256_hash}.{clean_ext}"


def put_bytes(
    db: Session,
    storage_key: str,
    data: bytes,
    *,
    firm_id: str,
    client_id: str,
    mime_type: str,
) -> None:
    settings = get_settings()
    if settings.storage_backend == "local":
        base = Path(settings.storage_dir).resolve()
        target = (base / storage_key).resolve()
        if not str(target).startswith(str(base)):
            raise ValueError("Invalid storage key path")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return

    existing = db.get(DocumentBlob, storage_key)
    if existing is None:
        db.add(
            DocumentBlob(
                storage_key=storage_key,
                firm_id=firm_id,
                client_id=client_id,
                mime_type=mime_type,
                size_bytes=len(data),
                data=data,
            )
        )
        db.flush()


def get_bytes(db: Session, storage_key: str, *, firm_id: str, client_id: str) -> Optional[bytes]:
    settings = get_settings()
    if settings.storage_backend == "local":
        base = Path(settings.storage_dir).resolve()
        target = (base / storage_key).resolve()
        if not str(target).startswith(str(base)):
            raise ValueError("Invalid storage key path")
        if not target.exists():
            return None
        return target.read_bytes()

    blob = (
        db.query(DocumentBlob)
        .filter(
            DocumentBlob.storage_key == storage_key,
            DocumentBlob.firm_id == firm_id,
            DocumentBlob.client_id == client_id,
        )
        .first()
    )
    return blob.data if blob else None


def delete_bytes(db: Session, storage_key: str, *, firm_id: str, client_id: str) -> None:
    settings = get_settings()
    if settings.storage_backend == "local":
        base = Path(settings.storage_dir).resolve()
        target = (base / storage_key).resolve()
        if str(target).startswith(str(base)) and target.exists():
            target.unlink(missing_ok=True)
        return

    (
        db.query(DocumentBlob)
        .filter(
            DocumentBlob.storage_key == storage_key,
            DocumentBlob.firm_id == firm_id,
            DocumentBlob.client_id == client_id,
        )
        .delete()
    )
