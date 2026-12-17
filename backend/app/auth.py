from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import AuditLog, ClientAccess, ClientWorkspace, Document, Firm, FirmMembership, User

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=10)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def create_access_token(user_id: str, email: str) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "email": email,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return cleaned[:80] or "workspace"


def log_audit(
    db: Session,
    *,
    firm_id: Optional[str],
    client_id: Optional[str],
    user_id: Optional[str],
    action: str,
    resource_type: str,
    resource_id: Optional[str],
    outcome: str,
    detail: Optional[str] = None,
) -> None:
    try:
        db.add(
            AuditLog(
                firm_id=firm_id,
                client_id=client_id,
                user_id=user_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                outcome=outcome,
                detail=detail,
            )
        )
        db.commit()
    except Exception:
        db.rollback()


def _extract_token(
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials],
    token_query: Optional[str],
) -> Optional[str]:
    if creds and creds.credentials:
        return creds.credentials
    # Allow ?token= ONLY for direct image/export links rendered in <img> or download tabs
    if token_query and request.method == "GET":
        path = request.url.path
        if path.endswith(("/image", "/crop", "/export")):
            return token_query
    return None


def get_current_user(
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    token: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> User:
    raw = _extract_token(request, creds, token)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    settings = get_settings()
    try:
        payload = jwt.decode(raw, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        user_id = payload.get("sub")
        if not user_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    except jwt.PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return user


@dataclass
class AccessContext:
    user: User
    firm: Firm
    membership: FirmMembership
    client: Optional[ClientWorkspace] = None
    access_level: str = "none"

    @property
    def firm_id(self) -> str:
        return self.firm.id

    @property
    def client_id(self) -> str:
        assert self.client is not None
        return self.client.id

    @property
    def can_manage_firm(self) -> bool:
        return self.membership.role in ("owner", "admin")

    @property
    def can_upload(self) -> bool:
        return self.membership.role in ("owner", "admin", "accountant", "client") and self.access_level in (
            "manage",
            "collaborate",
            "client_upload_chat",
        )

    @property
    def can_delete_document(self) -> bool:
        return self.membership.role in ("owner", "admin", "accountant") and self.access_level in (
            "manage",
            "collaborate",
        )


def require_firm_member(
    firm_id: str,
    user: User,
    db: Session,
    *,
    require_admin: bool = False,
    action: str = "firm_access",
) -> AccessContext:
    firm = db.get(Firm, firm_id)
    if not firm:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Firm not found")

    membership = (
        db.query(FirmMembership)
        .filter(FirmMembership.firm_id == firm_id, FirmMembership.user_id == user.id)
        .first()
    )
    if not membership:
        log_audit(
            db,
            firm_id=firm_id,
            client_id=None,
            user_id=user.id,
            action=action,
            resource_type="firm",
            resource_id=firm_id,
            outcome="denied",
            detail="Cross-firm access blocked",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you do not belong to this accounting firm.",
        )

    if require_admin and membership.role not in ("owner", "admin"):
        log_audit(
            db,
            firm_id=firm_id,
            client_id=None,
            user_id=user.id,
            action=action,
            resource_type="firm",
            resource_id=firm_id,
            outcome="denied",
            detail=f"Role '{membership.role}' lacks firm admin privilege",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: firm owner or admin role required.",
        )

    return AccessContext(
        user=user,
        firm=firm,
        membership=membership,
        access_level="manage" if membership.role in ("owner", "admin") else "member",
    )


def require_client_access(
    client_id: str,
    user: User,
    db: Session,
    *,
    action: str = "client_access",
) -> AccessContext:
    client = db.get(ClientWorkspace, client_id)
    if not client:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client workspace not found")

    firm = db.get(Firm, client.firm_id)
    if not firm:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Firm not found")

    membership = (
        db.query(FirmMembership)
        .filter(FirmMembership.firm_id == client.firm_id, FirmMembership.user_id == user.id)
        .first()
    )
    if not membership:
        log_audit(
            db,
            firm_id=client.firm_id,
            client_id=client.id,
            user_id=user.id,
            action=action,
            resource_type="client_workspace",
            resource_id=client.id,
            outcome="denied",
            detail="Cross-firm client workspace access blocked",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this client workspace belongs to another firm.",
        )

    if membership.role in ("owner", "admin"):
        return AccessContext(
            user=user,
            firm=firm,
            membership=membership,
            client=client,
            access_level="manage",
        )

    grant = (
        db.query(ClientAccess)
        .filter(
            ClientAccess.firm_id == client.firm_id,
            ClientAccess.client_id == client.id,
            ClientAccess.user_id == user.id,
        )
        .first()
    )
    if not grant:
        log_audit(
            db,
            firm_id=client.firm_id,
            client_id=client.id,
            user_id=user.id,
            action=action,
            resource_type="client_workspace",
            resource_id=client.id,
            outcome="denied",
            detail="Unassigned firm member blocked from client workspace",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you are not assigned to this client workspace.",
        )

    return AccessContext(
        user=user,
        firm=firm,
        membership=membership,
        client=client,
        access_level=grant.access_level,
    )


def require_document_access(
    client_id: str,
    document_id: str,
    user: User,
    db: Session,
    *,
    action: str = "document_access",
) -> tuple[AccessContext, Document]:
    ctx = require_client_access(client_id, user, db, action=action)
    doc = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.firm_id == ctx.firm_id,
            Document.client_id == ctx.client_id,
        )
        .first()
    )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found in this client workspace")
    return ctx, doc
