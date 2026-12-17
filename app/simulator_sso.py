"""Additive SSO bridge for the independent TradeLens Trading Simulator.

This route is OFF unless SIMULATOR_SSO=1. It reuses the existing dl_session login
state and issues a short-lived, one-time Ed25519 assertion that the simulator
verifies with its own public key. No existing login, cookie, user table, or
TradeLens secret is changed.

Environment:
    SIMULATOR_SSO=1                       enable this route (default: off)
    SIMULATOR_SSO_RETURN_TO               comma-separated allow-list of simulator callback URLs
    SIMULATOR_SSO_PRIVATE_KEY             Ed25519 private key in PEM form
    SIMULATOR_SSO_ISSUER                  default: tradelens
    SIMULATOR_SSO_AUDIENCE                default: tradelens-simulator
    SIMULATOR_SSO_KID                     default: tradelens-simulator-1
    SIMULATOR_SSO_TTL_SECONDS             default: 60 (clamped to 15..120)

Rollback: set SIMULATOR_SSO=0 or remove this route/import. The simulator sign-in
then stops; the rest of TradeLens is unaffected.
"""
import base64
import html
import json
import os
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from . import auth

_STATE_RE = re.compile(r"^[A-Za-z0-9._~-]{8,256}$")


def enabled() -> bool:
    return os.environ.get("SIMULATOR_SSO") == "1"


def _return_to_allowlist() -> set[str]:
    raw = os.environ.get("SIMULATOR_SSO_RETURN_TO", "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _private_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    raw = os.environ.get("SIMULATOR_SSO_PRIVATE_KEY", "").replace("\\n", "\n").strip()
    if not raw:
        raise RuntimeError("SIMULATOR_SSO_PRIVATE_KEY is not set")
    key = serialization.load_pem_private_key(raw.encode(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise RuntimeError("SIMULATOR_SSO_PRIVATE_KEY must be an Ed25519 private key")
    return key


def _display_name(user: dict) -> str | None:
    """Derive a short display name from the email local part. Never send the full address."""
    email = str(user.get("email") or "").strip()
    local = email.split("@", 1)[0] if "@" in email else ""
    cleaned = "".join(ch for ch in local if ch.isprintable() and ch not in "<>{}")
    cleaned = " ".join(cleaned.split())[:40].strip()
    return cleaned or None


def issue_assertion(user: dict, state: str, now: int | None = None) -> str:
    """Create a compact EdDSA assertion for this signed-in TradeLens user."""
    now = int(time.time() if now is None else now)
    try:
        ttl = int(os.environ.get("SIMULATOR_SSO_TTL_SECONDS", "60"))
    except ValueError:
        ttl = 60
    ttl = max(15, min(ttl, 120))
    claims = {
        "iss": os.environ.get("SIMULATOR_SSO_ISSUER", "tradelens"),
        "aud": os.environ.get("SIMULATOR_SSO_AUDIENCE", "tradelens-simulator"),
        "sub": str(user["id"]),
        "iat": now,
        "exp": now + ttl,
        "jti": secrets.token_urlsafe(18),
        "state": state,
        "pt": auth._tag(user["pw_hash"]),
    }
    name = _display_name(user)
    if name:
        claims["name"] = name
    header = {
        "alg": "EdDSA",
        "typ": "JWT",
        "kid": os.environ.get("SIMULATOR_SSO_KID", "tradelens-simulator-1"),
    }
    header_b64 = _b64(json.dumps(header, sort_keys=True, separators=(",", ":")).encode())
    payload_b64 = _b64(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode()
    signature = _private_key().sign(signing_input)
    return f"{header_b64}.{payload_b64}.{_b64(signature)}"


def _bad_request(message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=400, headers={"Cache-Control": "no-store"})


async def start(request):
    if not enabled():
        raise HTTPException(404, "Not found")
    allowlist = _return_to_allowlist()
    return_to = request.query_params.get("return_to", "")
    state = request.query_params.get("state", "")
    if return_to not in allowlist or not allowlist:
        return _bad_request("return_to is not allowed")
    if not _STATE_RE.match(state):
        return _bad_request("state is missing or invalid")

    user = auth.current_user(request)
    if not user:
        # login.html has no next-URL support. The user signs in and retries from the simulator.
        return RedirectResponse("/login.html", status_code=302, headers={"Cache-Control": "no-store"})

    try:
        assertion = issue_assertion(user, state)
    except Exception as exc:
        # Do not expose key material or configuration details to the browser.
        print(f"[simulator_sso] not configured: {type(exc).__name__}", flush=True)
        return JSONResponse(
            {"detail": "Simulator sign-in is temporarily unavailable"},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )

    action = html.escape(return_to, quote=True)
    assertion_attr = html.escape(assertion, quote=True)
    state_attr = html.escape(state, quote=True)
    body = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        "<title>Continue to TradeLens Simulator</title></head><body>"
        f"<form method=\"post\" action=\"{action}\">"
        f"<input type=\"hidden\" name=\"assertion\" value=\"{assertion_attr}\">"
        f"<input type=\"hidden\" name=\"state\" value=\"{state_attr}\">"
        "<noscript><button type=\"submit\">Continue to simulator</button></noscript>"
        "</form><script>document.forms[0].submit();</script></body></html>"
    )
    parts = urlsplit(return_to)
    origin = f"{parts.scheme}://{parts.netloc}"
    headers = {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": f"default-src 'none'; script-src 'unsafe-inline'; form-action {origin}",
    }
    return HTMLResponse(body, headers=headers)


routes = [Route("/simulator/sso/start", start)]
