from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import ROOT_DIR, get_settings
from app.database import SessionLocal, init_db
from app.models import (
    ClientAccess,
    ClientWorkspace,
    Document,
    Firm,
    FirmMembership,
    IngestionJob,
    User,
)
from app.services.validator import validate_upload
from app.storage import build_storage_key, put_bytes

logger = logging.getLogger(__name__)


def _get_or_create_firm(db: Session, slug: str, name: str, is_solo: bool = False) -> Firm:
    firm = db.query(Firm).filter(Firm.slug == slug).first()
    if firm:
        return firm
    firm = Firm(slug=slug, name=name, is_solo=is_solo)
    db.add(firm)
    db.flush()
    return firm


def _get_or_create_user(db: Session, email: str, full_name: str, password: str) -> User:
    user = db.query(User).filter(User.email == email.lower()).first()
    if user:
        return user
    user = User(email=email.lower(), full_name=full_name, password_hash=hash_password(password))
    db.add(user)
    db.flush()
    return user


def _ensure_membership(db: Session, firm_id: str, user_id: str, role: str) -> None:
    existing = (
        db.query(FirmMembership)
        .filter(FirmMembership.firm_id == firm_id, FirmMembership.user_id == user_id)
        .first()
    )
    if not existing:
        db.add(FirmMembership(firm_id=firm_id, user_id=user_id, role=role))
        db.flush()


def _get_or_create_client(db: Session, firm_id: str, slug: str, name: str, description: str) -> ClientWorkspace:
    c = (
        db.query(ClientWorkspace)
        .filter(ClientWorkspace.firm_id == firm_id, ClientWorkspace.slug == slug)
        .first()
    )
    if c:
        return c
    c = ClientWorkspace(firm_id=firm_id, slug=slug, name=name, description=description, index_version=1)
    db.add(c)
    db.flush()
    return c


def _ensure_access(db: Session, firm_id: str, client_id: str, user_id: str, level: str) -> None:
    existing = (
        db.query(ClientAccess)
        .filter(ClientAccess.client_id == client_id, ClientAccess.user_id == user_id)
        .first()
    )
    if not existing:
        db.add(ClientAccess(firm_id=firm_id, client_id=client_id, user_id=user_id, access_level=level))
        db.flush()


def _enqueue_fixture_file(db: Session, firm_id: str, client_id: str, uploaded_by: str, path: Path) -> bool:
    if not path.exists():
        return False
    raw = path.read_bytes()
    val = validate_upload(path.name, raw)
    if not val.valid:
        logger.info("Skipping invalid demo fixture %s during auto-seed: %s", path.name, val.error)
        return False
    existing = (
        db.query(Document)
        .filter(Document.firm_id == firm_id, Document.client_id == client_id, Document.sha256_hash == val.sha256_hash)
        .first()
    )
    if existing:
        return False
    key = build_storage_key(firm_id, client_id, val.sha256_hash, val.file_ext)
    put_bytes(db, key, raw, firm_id=firm_id, client_id=client_id, mime_type=val.mime_type)
    doc = Document(
        firm_id=firm_id,
        client_id=client_id,
        uploaded_by=uploaded_by,
        original_filename=path.name,
        mime_type=val.mime_type,
        file_ext=val.file_ext,
        file_size_bytes=len(raw),
        sha256_hash=val.sha256_hash,
        storage_key=key,
        page_count=val.page_count,
        status="queued",
    )
    db.add(doc)
    db.flush()
    db.add(
        IngestionJob(
            firm_id=firm_id,
            client_id=client_id,
            document_id=doc.id,
            status="queued",
            stage="queued",
            max_attempts=get_settings().worker_max_retries,
            next_run_at=datetime.now(timezone.utc),
        )
    )
    return True


def seed_demo_data(db: Session, *, ingest_fixtures: bool = False) -> Dict[str, str]:
    """Idempotently create 2 independent firms, 4 client workspaces, and role-diverse accounts."""
    pw = get_settings().demo_password

    # Firm A: Patel & Rao Chartered Accountants
    firm_a = _get_or_create_firm(db, "patel-rao-ca", "Patel & Rao Chartered Accountants", is_solo=False)
    owner_a = _get_or_create_user(db, "owner@patelrao.demo", "Meera Patel (Owner)", pw)
    assigned_a = _get_or_create_user(db, "assigned@patelrao.demo", "Arjun Rao (Accountant)", pw)
    unassigned_a = _get_or_create_user(db, "unassigned@patelrao.demo", "Priya Nair (Unassigned)", pw)
    client_user_juniper = _get_or_create_user(db, "client.juniper@patelrao.demo", "Kiran Shah (Juniper Client)", pw)

    _ensure_membership(db, firm_a.id, owner_a.id, "owner")
    _ensure_membership(db, firm_a.id, assigned_a.id, "accountant")
    _ensure_membership(db, firm_a.id, unassigned_a.id, "accountant")
    _ensure_membership(db, firm_a.id, client_user_juniper.id, "client")

    juniper = _get_or_create_client(
        db, firm_a.id, "juniper-transit", "Juniper Transit", "Steel, timber (handwritten scan), and safety footwear invoices."
    )
    meridian = _get_or_create_client(
        db, firm_a.id, "meridian-venue-works", "Meridian Venue Works", "Distributor invoice, credit note, manufacturer registration, and GST register."
    )
    cedar = _get_or_create_client(
        db, firm_a.id, "cedar-fulfilment", "Cedar Fulfilment", "Cold-chain service notice, 24-page vendor agreement, and mixed receiving log."
    )

    # Assigned accountant sees Juniper + Meridian (NOT Cedar!)
    _ensure_access(db, firm_a.id, juniper.id, assigned_a.id, "collaborate")
    _ensure_access(db, firm_a.id, meridian.id, assigned_a.id, "collaborate")
    # Client user sees Juniper ONLY
    _ensure_access(db, firm_a.id, juniper.id, client_user_juniper.id, "client_upload_chat")
    # unassigned_a intentionally gets ZERO ClientAccess grants!

    # Firm B: Verma Ledger Advisory (independent tenant!)
    firm_b = _get_or_create_firm(db, "verma-ledger", "Verma Ledger Advisory", is_solo=False)
    owner_b = _get_or_create_user(db, "owner@vermaledger.demo", "Rohan Verma (Firm B Owner)", pw)
    _ensure_membership(db, firm_b.id, owner_b.id, "owner")
    northstar = _get_or_create_client(
        db, firm_b.id, "northstar-foods", "Northstar Foods", "Isolated workspace belonging exclusively to Verma Ledger Advisory."
    )

    db.commit()

    if ingest_fixtures:
        base = ROOT_DIR / "demo_fixtures" / "UBI_SDE_Dense_Demo_Fixtures"
        if base.exists():
            mapping = [
                (firm_a.id, juniper.id, owner_a.id, base / "01_Juniper_Transit"),
                (firm_a.id, meridian.id, owner_a.id, base / "02_Meridian_Venue_Works"),
                (firm_a.id, cedar.id, owner_a.id, base / "03_Cedar_Fulfilment"),
            ]
            enqueued = 0
            for fid, cid, uid, folder in mapping:
                if folder.exists():
                    for f in sorted(folder.iterdir()):
                        if f.is_file() and _enqueue_fixture_file(db, fid, cid, uid, f):
                            enqueued += 1
            if enqueued:
                db.commit()
                logger.info("Auto-enqueued %d demo fixture file(s) for background ingestion", enqueued)

    return {
        "firm_a_id": firm_a.id,
        "firm_b_id": firm_b.id,
        "juniper_id": juniper.id,
        "meridian_id": meridian.id,
        "cedar_id": cedar.id,
        "northstar_id": northstar.id,
    }


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO)
    init_db()
    with_fixtures = "--fixtures" in sys.argv
    db = SessionLocal()
    try:
        ids = seed_demo_data(db, ingest_fixtures=with_fixtures)
        print("Seeded demo tenants:", ids)
    finally:
        db.close()
