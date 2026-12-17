from __future__ import annotations

import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import (
    get_current_user,
    hash_password,
    log_audit,
    require_client_access,
    require_firm_member,
    slugify,
)
from app.config import get_settings
from app.database import get_db
from app.models import AuditLog, ClientAccess, ClientWorkspace, Document, FirmMembership, User
from app.schemas import (
    ClientWorkspaceOut,
    CreateClientRequest,
    GrantClientAccessRequest,
    InviteMemberRequest,
    MemberOut,
)

router = APIRouter(prefix="/api", tags=["workspaces"])


def _client_out(db: Session, client: ClientWorkspace, access_level: str) -> ClientWorkspaceOut:
    status_counts = dict(
        db.query(Document.status, func.count(Document.id))
        .filter(Document.firm_id == client.firm_id, Document.client_id == client.id)
        .group_by(Document.status)
        .all()
    )
    total = sum(status_counts.values())
    return ClientWorkspaceOut(
        id=client.id,
        firm_id=client.firm_id,
        name=client.name,
        slug=client.slug,
        description=client.description,
        index_version=client.index_version,
        access_level=access_level,
        document_count=total,
        ready_count=status_counts.get("ready", 0),
        processing_count=status_counts.get("queued", 0) + status_counts.get("processing", 0),
        failed_count=status_counts.get("failed", 0),
        created_at=client.created_at,
    )


@router.get("/firms/{firm_id}/clients", response_model=List[ClientWorkspaceOut])
def list_clients(
    firm_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_firm_member(firm_id, user, db, action="list_clients")
    if ctx.can_manage_firm:
        clients = (
            db.query(ClientWorkspace)
            .filter(ClientWorkspace.firm_id == firm_id)
            .order_by(ClientWorkspace.name.asc())
            .all()
        )
        return [_client_out(db, c, "manage") for c in clients]

    grants = (
        db.query(ClientWorkspace, ClientAccess.access_level)
        .join(ClientAccess, ClientAccess.client_id == ClientWorkspace.id)
        .filter(
            ClientWorkspace.firm_id == firm_id,
            ClientAccess.firm_id == firm_id,
            ClientAccess.user_id == user.id,
        )
        .order_by(ClientWorkspace.name.asc())
        .all()
    )
    return [_client_out(db, c, lvl) for c, lvl in grants]


@router.post("/firms/{firm_id}/clients", response_model=ClientWorkspaceOut, status_code=status.HTTP_201_CREATED)
def create_client(
    firm_id: str,
    payload: CreateClientRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_firm_member(firm_id, user, db, require_admin=True, action="create_client")
    base_slug = slugify(payload.name)
    slug = base_slug
    if db.query(ClientWorkspace).filter(ClientWorkspace.firm_id == firm_id, ClientWorkspace.slug == slug).first():
        slug = f"{base_slug}-{uuid.uuid4().hex[:5]}"

    client = ClientWorkspace(
        firm_id=ctx.firm_id,
        name=payload.name.strip(),
        slug=slug,
        description=payload.description.strip() if payload.description else None,
        index_version=1,
    )
    db.add(client)
    db.commit()
    db.refresh(client)

    log_audit(
        db,
        firm_id=ctx.firm_id,
        client_id=client.id,
        user_id=user.id,
        action="create_client",
        resource_type="client_workspace",
        resource_id=client.id,
        outcome="allowed",
    )
    return _client_out(db, client, "manage")


@router.get("/clients/{client_id}", response_model=ClientWorkspaceOut)
def get_client(
    client_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="get_client")
    assert ctx.client is not None
    return _client_out(db, ctx.client, ctx.access_level)


@router.get("/firms/{firm_id}/members", response_model=List[MemberOut])
def list_members(
    firm_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_firm_member(firm_id, user, db, require_admin=True, action="list_members")
    rows = (
        db.query(FirmMembership, User)
        .join(User, User.id == FirmMembership.user_id)
        .filter(FirmMembership.firm_id == firm_id)
        .order_by(User.full_name.asc())
        .all()
    )
    access_rows = db.query(ClientAccess).filter(ClientAccess.firm_id == firm_id).all()
    by_user: dict[str, list[str]] = {}
    for a in access_rows:
        by_user.setdefault(a.user_id, []).append(a.client_id)

    return [
        MemberOut(
            user_id=u.id,
            email=u.email,
            full_name=u.full_name,
            role=m.role,
            assigned_client_ids=by_user.get(u.id, []),
        )
        for m, u in rows
    ]


@router.post("/firms/{firm_id}/members", response_model=MemberOut, status_code=status.HTTP_201_CREATED)
def invite_member(
    firm_id: str,
    payload: InviteMemberRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_firm_member(firm_id, user, db, require_admin=True, action="invite_member")
    email = payload.email.strip().lower()
    target_user = db.query(User).filter(User.email == email).first()
    if not target_user:
        raw_pw = payload.password or get_settings().demo_password
        target_user = User(
            email=email,
            full_name=payload.full_name.strip(),
            password_hash=hash_password(raw_pw),
        )
        db.add(target_user)
        db.flush()

    existing_mem = (
        db.query(FirmMembership)
        .filter(FirmMembership.firm_id == firm_id, FirmMembership.user_id == target_user.id)
        .first()
    )
    if existing_mem:
        existing_mem.role = payload.role
    else:
        db.add(FirmMembership(firm_id=firm_id, user_id=target_user.id, role=payload.role))
    db.commit()

    assigned = [
        a.client_id
        for a in db.query(ClientAccess).filter(ClientAccess.firm_id == firm_id, ClientAccess.user_id == target_user.id).all()
    ]
    log_audit(
        db,
        firm_id=firm_id,
        client_id=None,
        user_id=user.id,
        action="invite_member",
        resource_type="user",
        resource_id=target_user.id,
        outcome="allowed",
        detail=f"Assigned role '{payload.role}'",
    )
    return MemberOut(
        user_id=target_user.id,
        email=target_user.email,
        full_name=target_user.full_name,
        role=payload.role,
        assigned_client_ids=assigned,
    )


@router.post("/clients/{client_id}/access", status_code=status.HTTP_200_OK)
def grant_client_access(
    client_id: str,
    payload: GrantClientAccessRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="grant_client_access")
    if not ctx.can_manage_firm:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only firm owners/admins can assign client access.")

    # Verify target user belongs to the SAME firm! Never allow cross-firm client grants.
    target_mem = (
        db.query(FirmMembership)
        .filter(FirmMembership.firm_id == ctx.firm_id, FirmMembership.user_id == payload.user_id)
        .first()
    )
    if not target_mem:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target user is not a member of this firm.",
        )

    effective_level = "client_upload_chat" if target_mem.role == "client" else payload.access_level
    existing = (
        db.query(ClientAccess)
        .filter(ClientAccess.client_id == ctx.client_id, ClientAccess.user_id == payload.user_id)
        .first()
    )
    if existing:
        existing.access_level = effective_level
    else:
        db.add(
            ClientAccess(
                firm_id=ctx.firm_id,
                client_id=ctx.client_id,
                user_id=payload.user_id,
                access_level=effective_level,
            )
        )
    db.commit()

    log_audit(
        db,
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        user_id=user.id,
        action="grant_client_access",
        resource_type="client_access",
        resource_id=payload.user_id,
        outcome="allowed",
        detail=f"access_level={effective_level}",
    )
    return {"ok": True, "client_id": ctx.client_id, "user_id": payload.user_id, "access_level": effective_level}


@router.delete("/clients/{client_id}/access/{target_user_id}", status_code=status.HTTP_200_OK)
def revoke_client_access(
    client_id: str,
    target_user_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="revoke_client_access")
    if not ctx.can_manage_firm:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only firm owners/admins can revoke client access.")
    db.query(ClientAccess).filter(
        ClientAccess.firm_id == ctx.firm_id,
        ClientAccess.client_id == ctx.client_id,
        ClientAccess.user_id == target_user_id,
    ).delete()
    db.commit()
    return {"ok": True}


@router.get("/firms/{firm_id}/audit")
def list_audit_logs(
    firm_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_firm_member(firm_id, user, db, require_admin=True, action="view_audit")
    rows = (
        db.query(AuditLog)
        .filter(AuditLog.firm_id == firm_id)
        .order_by(AuditLog.created_at.desc())
        .limit(80)
        .all()
    )
    return [
        {
            "id": r.id,
            "client_id": r.client_id,
            "user_id": r.user_id,
            "action": r.action,
            "resource_type": r.resource_type,
            "resource_id": r.resource_id,
            "outcome": r.outcome,
            "detail": r.detail,
            "created_at": r.created_at,
        }
        for r in rows
    ]
