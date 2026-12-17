from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException
from sqlalchemy import select

from app import models
from app.auth import redeem_sso
from app.config import get_settings
from app.sso import SsoError, sign_assertion, verify_assertion


def _keys():
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


def _claims(now: datetime, **overrides):
    claims = {
        "iss": "tradelens",
        "aud": "tradelens-simulator",
        "sub": "42",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=60)).timestamp()),
        "jti": "jti-test-1",
        "state": "state-1",
        "pt": "abc123",
    }
    claims.update(overrides)
    return claims


def test_valid_assertion_verifies_and_tamper_or_expiry_fails():
    private_pem, public_pem = _keys()
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    token = sign_assertion(private_pem, _claims(now))
    claims = verify_assertion(
        token, public_pem, issuer="tradelens", audience="tradelens-simulator", now=now
    )
    assert claims["sub"] == "42"
    assert claims["jti"] == "jti-test-1"

    with pytest.raises(SsoError):
        verify_assertion(
            token, public_pem, issuer="tradelens", audience="tradelens-simulator", now=now + timedelta(seconds=61)
        )
    with pytest.raises(SsoError):
        verify_assertion(
            token + "x", public_pem, issuer="tradelens", audience="tradelens-simulator", now=now
        )
    with pytest.raises(SsoError):
        verify_assertion(
            token, public_pem, issuer="tradelens", audience="other-audience", now=now
        )


def test_assertion_lifetime_is_capped():
    private_pem, public_pem = _keys()
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    token = sign_assertion(
        private_pem,
        _claims(now, exp=int((now + timedelta(minutes=30)).timestamp())),
    )
    with pytest.raises(SsoError):
        verify_assertion(
            token, public_pem, issuer="tradelens", audience="tradelens-simulator", now=now
        )


def test_redeem_creates_simulator_user_and_rejects_replay(db, monkeypatch):
    private_pem, public_pem = _keys()
    settings = get_settings()
    monkeypatch.setattr(settings, "sso_enabled", True)
    monkeypatch.setattr(settings, "sso_public_key", public_pem)
    now = datetime.now(timezone.utc)
    token = sign_assertion(private_pem, _claims(now, jti="jti-replay-1"))

    user, raw_token = redeem_sso(db, token, now=now)
    assert user.provider == "tradelens"
    assert user.external_subject == "42"
    assert user.credential_tag == "abc123"
    assert raw_token
    roles = list(db.scalars(select(models.SimUserRole.role).where(models.SimUserRole.user_id == user.id)))
    assert roles == ["trader"]

    with pytest.raises(HTTPException) as exc:
        redeem_sso(db, token, now=now)
    assert exc.value.status_code == 401
    assert "already" in exc.value.detail.lower()


def test_redeem_maps_safe_display_name_and_keeps_trader_role(db, monkeypatch):
    private_pem, public_pem = _keys()
    settings = get_settings()
    monkeypatch.setattr(settings, "sso_enabled", True)
    monkeypatch.setattr(settings, "sso_public_key", public_pem)
    now = datetime.now(timezone.utc)
    token = sign_assertion(
        private_pem,
        _claims(
            now,
            sub="77",
            jti="jti-name-1",
            name="  Ada <Admin>\n  Lovelace " + "x" * 100,
            role="admin",
            roles=["admin"],
        ),
    )
    user, _ = redeem_sso(db, token, now=now)
    assert user.display_name is not None
    assert user.display_name.startswith("Ada Admin Lovelace")
    assert len(user.display_name) <= 80
    assert "<" not in user.display_name and "\n" not in user.display_name
    assert user.email is None
    roles = list(db.scalars(select(models.SimUserRole.role).where(models.SimUserRole.user_id == user.id)))
    assert roles == ["trader"]


def test_redeem_uses_fallback_display_name_without_name_claim(db, monkeypatch):
    private_pem, public_pem = _keys()
    settings = get_settings()
    monkeypatch.setattr(settings, "sso_enabled", True)
    monkeypatch.setattr(settings, "sso_public_key", public_pem)
    now = datetime.now(timezone.utc)
    token = sign_assertion(private_pem, _claims(now, sub="78", jti="jti-name-2", name="  <>{}\n "))
    user, _ = redeem_sso(db, token, now=now)
    assert user.display_name == "TradeLens user"
    roles = list(db.scalars(select(models.SimUserRole.role).where(models.SimUserRole.user_id == user.id)))
    assert roles == ["trader"]
