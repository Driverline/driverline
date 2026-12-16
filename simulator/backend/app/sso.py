from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class SsoError(Exception):
    pass


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _public_key(pem: str) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(pem.encode())
    if not isinstance(key, Ed25519PublicKey):
        raise SsoError("The configured SSO public key is not an Ed25519 key.")
    return key


def verify_assertion(
    token: str,
    public_key_pem: str,
    *,
    issuer: str,
    audience: str,
    now: datetime | None = None,
    max_lifetime_seconds: int = 180,
) -> dict[str, Any]:
    """Verify a compact EdDSA assertion issued by the TradeLens SSO bridge."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if not token or token.count(".") != 2:
        raise SsoError("Malformed SSO assertion.")
    try:
        header_b64, payload_b64, signature_b64 = token.split(".")
        header = json.loads(_b64decode(header_b64))
        payload = json.loads(_b64decode(payload_b64))
        signature = _b64decode(signature_b64)
    except Exception as exc:
        raise SsoError("Malformed SSO assertion.") from exc
    if header.get("alg") != "EdDSA":
        raise SsoError("Unsupported SSO assertion algorithm.")
    try:
        _public_key(public_key_pem).verify(signature, f"{header_b64}.{payload_b64}".encode())
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise SsoError("SSO assertion signature is invalid.") from exc

    if payload.get("iss") != issuer:
        raise SsoError("SSO assertion issuer does not match.")
    aud = payload.get("aud")
    if isinstance(aud, list):
        if audience not in aud:
            raise SsoError("SSO assertion audience does not match.")
    elif aud != audience:
        raise SsoError("SSO assertion audience does not match.")

    try:
        exp = int(payload["exp"])
        iat = int(payload["iat"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SsoError("SSO assertion is missing timestamps.") from exc
    now_ts = int(now.timestamp())
    if exp <= now_ts:
        raise SsoError("SSO assertion has expired.")
    if iat > now_ts + 30:
        raise SsoError("SSO assertion is issued in the future.")
    if exp - iat > max_lifetime_seconds:
        raise SsoError("SSO assertion lifetime is too long.")
    for claim in ("sub", "jti"):
        if not isinstance(payload.get(claim), str) or not payload[claim]:
            raise SsoError(f"SSO assertion is missing {claim}.")
    return payload


def sign_assertion(
    private_key_pem: str,
    claims: dict[str, Any],
    *,
    kid: str = "tradelens-simulator-1",
) -> str:
    """Sign a compact EdDSA assertion. Used by tests and the TradeLens bridge only."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SsoError("Signing key is not an Ed25519 private key.")
    header = {"alg": "EdDSA", "typ": "JWT", "kid": kid}
    header_b64 = _b64encode(json.dumps(header, sort_keys=True, separators=(",", ":")).encode())
    payload_b64 = _b64encode(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode()
    signature = key.sign(signing_input)
    return f"{header_b64}.{payload_b64}.{_b64encode(signature)}"
