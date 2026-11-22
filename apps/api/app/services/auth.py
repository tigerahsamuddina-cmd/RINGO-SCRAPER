from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.core.config import settings
from app.models import User, UserSession
from pwdlib import PasswordHash


password_hash = PasswordHash.recommended()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    raw_token = request.cookies.get(settings.auth_session_cookie_name)

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    session_record = db.scalar(
        select(UserSession).where(
            UserSession.token_hash == token_digest(raw_token)
        )
    )

    if (
        session_record is None
        or session_record.revoked_at is not None
        or _as_utc(session_record.expires_at) <= utcnow()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or revoked. Please sign in again.",
        )

    user = db.get(User, session_record.user_id)

    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This account is inactive.",
        )

    # Cookie-authenticated state-changing requests must present the
    # separate CSRF token. The session cookie itself is HttpOnly.
    if request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
        csrf_token = request.headers.get("X-CSRF-Token", "")

        if not csrf_token or not hmac.compare_digest(
            token_digest(csrf_token),
            session_record.csrf_token_hash,
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing or invalid CSRF token.",
            )

    request.state.auth_session = session_record
    return user


def require_owner(
    current_user: User = Depends(get_current_user),
) -> User:
    if current_user.role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the RINGO owner can manage access.",
        )

    return current_user
