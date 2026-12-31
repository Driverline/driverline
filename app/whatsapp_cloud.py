"""Settings and the Meta WhatsApp Business Cloud API client for WhatsApp support.

Environment (Render > Environment; never commit these):
  WHATSAPP_ACCESS_TOKEN     permanent System User access token (whatsapp_business_messaging)
  WHATSAPP_PHONE_NUMBER_ID  Phone Number ID of the support number
  WHATSAPP_VERIFY_TOKEN     random string chosen by the owner; entered in Meta's webhook setup as well
  WHATSAPP_APP_SECRET       Meta App Secret; proves a webhook call really comes from Meta
  WHATSAPP_WABA_ID          optional WhatsApp Business Account ID (shown on the admin status line)
  WHATSAPP_DRY_RUN=1        do not call Meta: store replies as "dry run" (for testing before go-live)
  WHATSAPP_GRAPH_VERSION    Graph API version (default v21.0)
  WHATSAPP_TEMPLATE_NAME    optional approved template for replies after the 24-hour window (one body variable)
  WHATSAPP_TEMPLATE_LANG    language code of that template (default en_US)
"""
import hashlib
import hmac
import os
import re

import httpx

WA_ID = re.compile(r"^\d{5,20}$")


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _dry_run() -> bool:
    return _env("WHATSAPP_DRY_RUN") == "1"


def _graph_version() -> str:
    return _env("WHATSAPP_GRAPH_VERSION", "v21.0")


def status() -> dict:
    """Which settings are present. Secrets are never returned, only whether they are set."""
    flags = {"access_token": bool(_env("WHATSAPP_ACCESS_TOKEN")), "phone_number_id": bool(_env("WHATSAPP_PHONE_NUMBER_ID")),
             "verify_token": bool(_env("WHATSAPP_VERIFY_TOKEN")), "app_secret": bool(_env("WHATSAPP_APP_SECRET")),
             "waba_id": bool(_env("WHATSAPP_WABA_ID"))}
    required = (("WHATSAPP_ACCESS_TOKEN", "access_token"), ("WHATSAPP_PHONE_NUMBER_ID", "phone_number_id"),
                ("WHATSAPP_VERIFY_TOKEN", "verify_token"), ("WHATSAPP_APP_SECRET", "app_secret"))
    missing = [name for name, key in required if not flags[key]]
    return {**flags, "ready": not missing, "dry_run": _dry_run(), "missing": missing,
            "waba_id_value": _env("WHATSAPP_WABA_ID"), "phone_number_id_value": _env("WHATSAPP_PHONE_NUMBER_ID"),
            "template": _env("WHATSAPP_TEMPLATE_NAME"), "graph_version": _graph_version()}


def base_url(request) -> str:
    return _env("DRIVERLINE_BASE_URL", "").rstrip("/") or str(request.base_url).rstrip("/")


def clean_wa_id(value) -> str | None:
    value = str(value or "").strip()
    return value if WA_ID.match(value) else None


def verify_signature(raw: bytes, header: str, secret: str) -> bool:
    """Meta signs the raw webhook body with the App Secret and sends sha256=<hex> in X-Hub-Signature-256."""
    header = (header or "").strip()
    if not secret or not header.lower().startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:].strip().lower())


def _graph_post(path: str, payload: dict):
    """POST to the Graph API. Kept separate so tests can replace it without network access."""
    base = _env("WHATSAPP_GRAPH_BASE", "https://graph.facebook.com").rstrip("/")
    url = f"{base}/{_graph_version()}/{path}"
    r = httpx.post(url, json=payload, headers={"Authorization": "Bearer " + _env("WHATSAPP_ACCESS_TOKEN")},
                   timeout=httpx.Timeout(15.0, connect=10.0))
    try:
        data = r.json()
    except ValueError:
        data = {}
    return r.status_code, data if isinstance(data, dict) else {}


def deliver(wa_id: str, body: str, reply_to: str | None = None, template: tuple[str, str] | None = None) -> tuple[str, str]:
    """Sends one message through the Cloud API. Returns (WhatsApp message id, error text); one of them is empty."""
    phone = _env("WHATSAPP_PHONE_NUMBER_ID")
    token = _env("WHATSAPP_ACCESS_TOKEN")
    if not phone or not token:
        return "", "WhatsApp sending is not set up yet (WHATSAPP_PHONE_NUMBER_ID and WHATSAPP_ACCESS_TOKEN are needed)."
    payload = {"messaging_product": "whatsapp", "recipient_type": "whatsapp", "to": wa_id}
    if template:
        name, lang = template
        payload["type"] = "template"
        payload["template"] = {"name": name, "language": {"code": lang},
                               "components": [{"type": "body", "parameters": [{"type": "text", "text": body}]}]}
    else:
        payload["type"] = "text"
        payload["text"] = {"preview_url": False, "body": body}
        if reply_to:
            payload["context"] = {"message_id": reply_to}
    try:
        code, data = _graph_post(f"{phone}/messages", payload)
    except Exception as e:
        print(f"[whatsapp] could not reach Meta: {type(e).__name__}", flush=True)
        return "", "WhatsApp could not be reached. The reply was not sent."
    msgs = data.get("messages")
    if code == 200 and isinstance(msgs, list) and msgs and isinstance(msgs[0], dict) and msgs[0].get("id"):
        return str(msgs[0]["id"]), ""
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    msg = str(err.get("message") or "").strip()[:250]
    detail = f"WhatsApp could not send the message ({err.get('code') or ('HTTP ' + str(code))})"
    if msg:
        detail += ": " + msg
    return "", detail
