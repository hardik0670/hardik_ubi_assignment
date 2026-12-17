from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pymupdf as fitz  # PyMuPDF
from PIL import Image, UnidentifiedImageError

from app.config import get_settings


ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}


@dataclass
class ValidationResult:
    valid: bool
    sha256_hash: str
    file_ext: str
    mime_type: str
    page_count: int = 0
    error: Optional[str] = None
    failure_stage: Optional[str] = None


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_magic_mime(data: bytes) -> Optional[str]:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def validate_upload(filename: str, data: bytes, claimed_content_type: Optional[str] = None) -> ValidationResult:
    """Validate extension, size, magic bytes, and readability (without blocking on full OCR)."""
    settings = get_settings()
    sha = compute_sha256(data)
    ext = Path(filename or "").suffix.lower()

    if not data or len(data) == 0:
        return ValidationResult(
            valid=False,
            sha256_hash=sha,
            file_ext=ext or ".bin",
            mime_type=claimed_content_type or "application/octet-stream",
            error="Uploaded file is empty (0 bytes).",
            failure_stage="validation",
        )

    if len(data) > settings.max_file_size_bytes:
        return ValidationResult(
            valid=False,
            sha256_hash=sha,
            file_ext=ext or ".bin",
            mime_type=claimed_content_type or "application/octet-stream",
            error=f"File exceeds maximum allowed size of {settings.max_file_size_mb} MB.",
            failure_stage="validation",
        )

    if ext not in ALLOWED_EXTENSIONS:
        return ValidationResult(
            valid=False,
            sha256_hash=sha,
            file_ext=ext or ".unknown",
            mime_type=claimed_content_type or "application/octet-stream",
            error=f"Unsupported file type '{ext or 'none'}'. Accepted formats: PDF, PNG, JPEG.",
            failure_stage="validation",
        )

    magic_mime = detect_magic_mime(data)
    # Note: we check extension first; if a file claims .pdf (e.g., corrupted_invoice_expected_failure.pdf)
    # we STILL accept it into the queue ONLY if magic header looks PDF OR let extraction fail cleanly!
    # Wait: the brief explicitly asks to demonstrate "a bad file failing without disrupting the other work"
    # AND "reject unsupported, oversized or unreadable files clearly".
    # If magic bytes don't match PDF/PNG/JPEG, we clearly reject with a validation message.
    if ext == ".pdf":
        if magic_mime != "application/pdf":
            return ValidationResult(
                valid=False,
                sha256_hash=sha,
                file_ext=ext,
                mime_type="application/pdf",
                error="Unreadable or corrupted PDF: missing valid %PDF header.",
                failure_stage="validation",
            )
        try:
            doc = fitz.open(stream=data, filetype="pdf")
            page_count = doc.page_count
            is_encrypted = doc.is_encrypted
            doc.close()
        except Exception as exc:
            return ValidationResult(
                valid=False,
                sha256_hash=sha,
                file_ext=ext,
                mime_type="application/pdf",
                error=f"Unreadable or damaged PDF: {exc}",
                failure_stage="validation",
            )
        if is_encrypted:
            return ValidationResult(
                valid=False,
                sha256_hash=sha,
                file_ext=ext,
                mime_type="application/pdf",
                error="Encrypted/password-protected PDFs are not supported.",
                failure_stage="validation",
            )
        if page_count <= 0:
            return ValidationResult(
                valid=False,
                sha256_hash=sha,
                file_ext=ext,
                mime_type="application/pdf",
                error="PDF contains zero pages.",
                failure_stage="validation",
            )
        if page_count > settings.max_pages_per_document:
            return ValidationResult(
                valid=False,
                sha256_hash=sha,
                file_ext=ext,
                mime_type="application/pdf",
                error=f"PDF has {page_count} pages, exceeding the limit of {settings.max_pages_per_document} pages.",
                failure_stage="validation",
            )
        return ValidationResult(
            valid=True,
            sha256_hash=sha,
            file_ext=ext,
            mime_type="application/pdf",
            page_count=page_count,
        )

    # PNG / JPEG validation
    expected_mime = "image/png" if ext == ".png" else "image/jpeg"
    if magic_mime != expected_mime:
        return ValidationResult(
            valid=False,
            sha256_hash=sha,
            file_ext=ext,
            mime_type=expected_mime,
            error=f"File content does not match expected {expected_mime} header.",
            failure_stage="validation",
        )
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except (UnidentifiedImageError, Exception) as exc:
        return ValidationResult(
            valid=False,
            sha256_hash=sha,
            file_ext=ext,
            mime_type=expected_mime,
            error=f"Unreadable or corrupted image: {exc}",
            failure_stage="validation",
        )

    return ValidationResult(
        valid=True,
        sha256_hash=sha,
        file_ext=ext,
        mime_type=expected_mime,
        page_count=1,
    )
