from __future__ import annotations

import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth import (
    create_access_token,
    get_current_user,
    hash_password,
    log_audit,
    slugify,
    verify_password,
)
from app.database import get_db
from app.models import Firm, FirmMembership, User
from app.schemas import AuthResponse, FirmMembershipOut, LoginRequest, MeResponse, SignupRequest, UserOut

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _load_memberships(db: Session, user_id: str) -> List[FirmMembershipOut]:
    rows = (
        db.query(FirmMembership, Firm)
        .join(Firm, Firm.id == FirmMembership.firm_id)
        .filter(FirmMembership.user_id == user_id)
        .order_by(Firm.name.asc())
        .all()
    )
    return [
        FirmMembershipOut(
            firm_id=firm.id,
            firm_name=firm.name,
            firm_slug=firm.slug,
            is_solo=firm.is_solo,
            role=m.role,
        )
        for m, firm in rows
    ]


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists.")

    base_slug = slugify(payload.firm_name)
    slug = base_slug
    if db.query(Firm).filter(Firm.slug == slug).first():
        slug = f"{base_slug}-{uuid.uuid4().hex[:6]}"

    # Self-serve signup ALWAYS creates a brand-new isolated firm tenant — never joins an existing firm!
    firm = Firm(name=payload.firm_name.strip(), slug=slug, is_solo=payload.is_solo)
    user = User(email=email, full_name=payload.full_name.strip(), password_hash=hash_password(payload.password))
    db.add(firm)
    db.add(user)
    db.flush()

    membership = FirmMembership(firm_id=firm.id, user_id=user.id, role="owner")
    db.add(membership)
    db.commit()

    log_audit(
        db,
        firm_id=firm.id,
        client_id=None,
        user_id=user.id,
        action="signup",
        resource_type="firm",
        resource_id=firm.id,
        outcome="allowed",
        detail=f"Created new {'solo' if firm.is_solo else 'firm'} tenant '{firm.name}'",
    )

    token = create_access_token(user.id, user.email)
    return AuthResponse(
        access_token=token,
        user=UserOut(id=user.id, email=user.email, full_name=user.full_name),
        memberships=_load_memberships(db, user.id),
    )


@router.post("/login", response_model=AuthResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")

    token = create_access_token(user.id, user.email)
    return AuthResponse(
        access_token=token,
        user=UserOut(id=user.id, email=user.email, full_name=user.full_name),
        memberships=_load_memberships(db, user.id),
    )


@router.get("/me", response_model=MeResponse)
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return MeResponse(
        user=UserOut(id=user.id, email=user.email, full_name=user.full_name),
        memberships=_load_memberships(db, user.id),
    )
