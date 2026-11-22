from __future__ import annotations

import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models import Invitation, User, UserSession
from app.models.entities import utcnow
from app.schemas.auth import (
    InvitationAccept,
    InvitationCreate,
    InvitationCreated,
    InvitationRead,
    LoginRequest,
    UserRead,
)
from app.services.auth import (
    get_current_user,
    password_hash,
    require_owner,
    token_digest,
    utcnow as auth_utcnow,
    _as_utc,
)


router = APIRouter(prefix="/auth", tags=["authentication"])

# Used to reduce timing differences for unknown email addresses.
_DUMMY_PASSWORD_HASH = password_hash.hash(
    "RINGO-DUMMY-LOGIN-PASSWORD-DO-NOT-USE"
)


def _require_trusted_origin(request: Request) -> None:
    origin = request.headers.get("origin")

    if not origin or origin not in settings.cors_origins:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Request origin is not authorized.",
        )


def _cookie_secure() -> bool:
    return settings.auth_cookie_secure or (
        settings.environment.casefold() in {"production", "prod"}
    )


def _set_session_cookies(
    response: Response,
    session_token: str,
    csrf_token: str,
) -> None:
    max_age = settings.auth_session_ttl_days * 24 * 60 * 60
    secure = _cookie_secure()

    response.set_cookie(
        key=settings.auth_session_cookie_name,
        value=session_token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )

    response.set_cookie(
        key=settings.auth_csrf_cookie_name,
        value=csrf_token,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
        domain=settings.auth_cookie_domain or None,
    )


def _clear_session_cookies(response: Response) -> None:
    secure = _cookie_secure()

    for name, httponly, domain in (
        (settings.auth_session_cookie_name, True, None),
        (
            settings.auth_csrf_cookie_name,
            False,
            settings.auth_cookie_domain or None,
        ),
    ):
        response.delete_cookie(
            key=name,
            path="/",
            domain=domain,
            secure=secure,
            httponly=httponly,
            samesite="lax",
        )


def _create_session(db: Session, user: User) -> tuple[str, str]:
    session_token = secrets.token_urlsafe(48)
    csrf_token = secrets.token_urlsafe(32)
    now = auth_utcnow()

    record = UserSession(
        user_id=user.id,
        token_hash=token_digest(session_token),
        csrf_token_hash=token_digest(csrf_token),
        expires_at=now + timedelta(days=settings.auth_session_ttl_days),
    )

    db.add(record)
    db.commit()

    return session_token, csrf_token


@router.post("/login", response_model=UserRead)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    _require_trusted_origin(request)

    email = str(payload.email).strip().lower()
    user = db.scalar(select(User).where(User.email == email))

    stored_hash = user.password_hash if user else _DUMMY_PASSWORD_HASH

    try:
        password_valid = password_hash.verify(payload.password, stored_hash)
    except Exception:
        password_valid = False

    if not user or not user.is_active or not password_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    user.last_login_at = auth_utcnow()
    session_token, csrf_token = _create_session(db, user)
    _set_session_cookies(response, session_token, csrf_token)

    return user


@router.get("/me", response_model=UserRead)
def get_me(current_user: User = Depends(get_current_user)):
    return current_user


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    session_record = getattr(request.state, "auth_session", None)

    if session_record is not None:
        session_record.revoked_at = auth_utcnow()
        db.commit()

    _clear_session_cookies(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/users", response_model=list[UserRead])
def list_users(
    db: Session = Depends(get_db),
    owner: User = Depends(require_owner),
):
    return list(
        db.scalars(
            select(User).order_by(User.created_at.asc(), User.id.asc())
        ).all()
    )


@router.post(
    "/invitations",
    response_model=InvitationCreated,
    status_code=status.HTTP_201_CREATED,
)
def create_invitation(
    payload: InvitationCreate,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    email = str(payload.email).strip().lower()

    existing_user = db.scalar(select(User).where(User.email == email))
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account already exists for this email address.",
        )

    # Replace an earlier unused invitation for the same email.
    previous = db.scalars(
        select(Invitation).where(
            Invitation.email == email,
            Invitation.accepted_at.is_(None),
        )
    ).all()

    for invitation in previous:
        db.delete(invitation)

    raw_token = secrets.token_urlsafe(48)
    expires_at = auth_utcnow() + timedelta(hours=48)

    invitation = Invitation(
        email=email,
        role=payload.role,
        token_hash=token_digest(raw_token),
        expires_at=expires_at,
        created_by_user_id=owner.id,
    )

    db.add(invitation)
    db.commit()

    return InvitationCreated(
        email=email,
        role=payload.role,
        token=raw_token,
        expires_at=expires_at,
    )


@router.get("/invitations", response_model=list[InvitationRead])
def list_invitations(
    db: Session = Depends(get_db),
    owner: User = Depends(require_owner),
):
    now = auth_utcnow()
    invitations = db.scalars(
        select(Invitation)
        .where(Invitation.accepted_at.is_(None))
        .order_by(Invitation.created_at.desc())
    ).all()

    return [
        invitation
        for invitation in invitations
        if _as_utc(invitation.expires_at) > now
    ]


@router.post("/invitations/accept", response_model=UserRead)
def accept_invitation(
    payload: InvitationAccept,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    _require_trusted_origin(request)

    invitation = db.scalar(
        select(Invitation).where(
            Invitation.token_hash == token_digest(payload.token)
        )
    )

    if (
        invitation is None
        or invitation.accepted_at is not None
        or _as_utc(invitation.expires_at) <= auth_utcnow()
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This invitation is invalid, expired, or already used.",
        )

    if db.scalar(select(User).where(User.email == invitation.email)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account already exists for this invitation.",
        )

    user = User(
        email=invitation.email,
        display_name=payload.display_name.strip(),
        role=invitation.role,
        password_hash=password_hash.hash(payload.password),
        is_active=True,
        last_login_at=auth_utcnow(),
    )

    db.add(user)
    db.flush()

    invitation.accepted_at = auth_utcnow()

    session_token, csrf_token = _create_session(db, user)
    _set_session_cookies(response, session_token, csrf_token)

    return user


@router.delete("/invitations/{invitation_id}", status_code=204)
def revoke_invitation(
    invitation_id: int,
    response: Response,
    db: Session = Depends(get_db),
    owner: User = Depends(require_owner),
):
    invitation = db.get(Invitation, invitation_id)

    if invitation is None:
        raise HTTPException(status_code=404, detail="Invitation not found.")

    if invitation.accepted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This invitation has already been accepted.",
        )

    db.delete(invitation)
    db.commit()

    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.delete("/users/{user_id}", status_code=204)
def revoke_user(
    user_id: int,
    response: Response,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)

    if target is None:
        raise HTTPException(status_code=404, detail="User not found.")

    if target.id == owner.id or target.role == "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The owner account cannot be revoked.",
        )

    target.is_active = False

    active_sessions = db.scalars(
        select(UserSession).where(
            UserSession.user_id == target.id,
            UserSession.revoked_at.is_(None),
        )
    ).all()

    for session_record in active_sessions:
        session_record.revoked_at = auth_utcnow()

    db.commit()

    response.status_code = status.HTTP_204_NO_CONTENT
    return response
