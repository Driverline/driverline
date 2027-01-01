from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import SimSessionToken, SimSsoNonce, SimUser, SimUserRole
from .sso import SsoError, verify_assertion
from .timeutil import as_utc, utcnow


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_session(db: Session, user: SimUser) -> tuple[SimSessionToken, str]:
    settings = get_settings()
    raw = secrets.token_urlsafe(32)
    token = SimSessionToken(
        user_id=user.id,
        token_hash=token_hash(raw),
        expires_at=utcnow() + timedelta(seconds=settings.session_ttl_seconds),
    )
    db.add(token)
    db.flush()
    return token, raw


def set_session_cookie(response: Response, raw_token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        settings.session_cookie,
        raw_token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(settings.session_cookie, path="/")


def user_from_token(db: Session, raw: str | None) -> SimUser | None:
    if not raw:
        return None
    token = db.scalar(select(SimSessionToken).where(SimSessionToken.token_hash == token_hash(raw)))
    if token is None or token.revoked_at is not None or as_utc(token.expires_at) <= utcnow():
        return None
    user = db.get(SimUser, token.user_id)
    if user is None or user.status != "active":
        return None
    return user


def current_user(request: Request, db: Session = Depends(get_db)) -> SimUser:
    settings = get_settings()
    user = user_from_token(db, request.cookies.get(settings.session_cookie))
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to use the simulator.")
    return user


def require_csrf(request: Request) -> None:
    if request.headers.get("x-sim-request") != "1":
        raise HTTPException(status_code=403, detail="Missing required request header.")


def user_roles(db: Session, user_id: str) -> list[str]:
    return list(db.scalars(select(SimUserRole.role).where(SimUserRole.user_id == user_id)))


def require_role(role: str):
    """Return a dependency that requires the signed-in user to hold a role."""

    def dependency(
        user: SimUser = Depends(current_user), db: Session = Depends(get_db)
    ) -> SimUser:
        if role not in user_roles(db, user.id):
            raise HTTPException(status_code=403, detail=f"This action requires the {role} role.")
        return user

    return dependency


_DISPLAY_NAME_MAX = 80


def clean_display_name(value: object) -> str | None:
    """Make a display name safe to store: text only, no control or markup characters, short."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch for ch in value if ch.isprintable() and ch not in "<>{}")
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > _DISPLAY_NAME_MAX:
        cleaned = cleaned[:_DISPLAY_NAME_MAX].rstrip()
    return cleaned or None


def ensure_user(
    db: Session,
    *,
    provider: str,
    external_subject: str,
    display_name: str | None = None,
    email: str | None = None,
    credential_tag: str | None = None,
    default_role: str = "trader",
) -> SimUser:
    user = db.scalar(
        select(SimUser).where(SimUser.provider == provider, SimUser.external_subject == external_subject)
    )
    if user is None:
        user = SimUser(
            provider=provider,
            external_subject=external_subject,
            display_name=display_name,
            email=email,
            credential_tag=credential_tag,
            status="active",
        )
        db.add(user)
        db.flush()
        db.add(SimUserRole(user_id=user.id, role=default_role))
    else:
        if credential_tag is not None:
            user.credential_tag = credential_tag
        if display_name is not None and user.display_name != display_name:
            user.display_name = display_name
    if user.status != "active":
        raise HTTPException(status_code=403, detail="This simulator account is not active.")
    db.flush()
    return user


def dev_login(db: Session, *, display_name: str | None = None) -> tuple[SimUser, str]:
    settings = get_settings()
    if not settings.demo_login_enabled:
        raise HTTPException(status_code=404, detail="Development sign-in is disabled.")
    # Demo login always creates a trader. Grant admin only with scripts/grant_role.py.
    user = ensure_user(
        db,
        provider="dev",
        external_subject="demo-user",
        display_name=display_name or "Demo trader",
        default_role="trader",
    )
    _, raw = issue_session(db, user)
    db.commit()
    return user, raw


def redeem_sso(db: Session, assertion: str, now: datetime | None = None) -> tuple[SimUser, str]:
    settings = get_settings()
    if not settings.sso_configured:
        raise HTTPException(status_code=404, detail="TradeLens SSO is disabled.")
    now = as_utc(now or utcnow())
    try:
        claims = verify_assertion(
            assertion,
            settings.sso_public_key,
            issuer=settings.sso_issuer,
            audience=settings.sso_audience,
            now=now,
        )
    except SsoError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    jti = claims["jti"]
    existing = db.get(SimSsoNonce, jti)
    exp = datetime.fromtimestamp(int(claims["exp"]), tz=now.tzinfo)
    if existing is not None:
        if existing.consumed_at is not None:
            raise HTTPException(status_code=401, detail="SSO assertion has already been used.")
        existing.consumed_at = now
    else:
        db.add(SimSsoNonce(jti=jti, expires_at=exp, consumed_at=now))
    db.flush()

    user = ensure_user(
        db,
        provider="tradelens",
        external_subject=str(claims["sub"]),
        display_name=clean_display_name(claims.get("name")) or "TradeLens user",
        default_role="trader",
        credential_tag=claims.get("pt"),
    )
    _, raw = issue_session(db, user)
    db.commit()
    return user, raw


def revoke_session(request: Request, db: Session) -> None:
    settings = get_settings()
    raw = request.cookies.get(settings.session_cookie)
    if not raw:
        return
    token = db.scalar(select(SimSessionToken).where(SimSessionToken.token_hash == token_hash(raw)))
    if token is not None and token.revoked_at is None:
        token.revoked_at = utcnow()
        db.commit()
