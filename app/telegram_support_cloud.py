"""Settings and the Telegram Bot API client for Telegram customer support.

The support bot is a SEPARATE bot from the existing TradeLens bots. Never use TELEGRAM_BOT_TOKEN or CONNECT_BOT_TOKEN here.

Environment (Render > Environment; never commit these):
  TELEGRAM_SUPPORT_BOT_TOKEN        token of the support bot (from @BotFather); NOT the existing bot's token
  TELEGRAM_SUPPORT_WEBHOOK_SECRET   random string chosen by the owner (A-Z a-z 0-9 _ -); sent to Telegram with setWebhook
  TELEGRAM_SUPPORT_DRY_RUN=1        do not call Telegram: store messages and record replies as "dry run"
  TELEGRAM_SUPPORT_API_BASE         optional Bot API base (default https://api.telegram.org)
"""
import os
import re

import httpx

CHAT_ID = re.compile(r"^-?\d{1,20}$")


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _dry_run() -> bool:
    return _env("TELEGRAM_SUPPORT_DRY_RUN") == "1"


def _api_base() -> str:
    return _env("TELEGRAM_SUPPORT_API_BASE", "https://api.telegram.org").rstrip("/")


def token_conflict() -> bool:
    """True when the support token is the token of an existing TradeLens bot. The support bot must be separate."""
    tok = _env("TELEGRAM_SUPPORT_BOT_TOKEN")
    if not tok:
        return False
    return tok in {_env("TELEGRAM_BOT_TOKEN"), _env("CONNECT_BOT_TOKEN")}


def status() -> dict:
    """Which settings are present. Secrets are never returned, only whether they are set."""
    tok, sec = bool(_env("TELEGRAM_SUPPORT_BOT_TOKEN")), bool(_env("TELEGRAM_SUPPORT_WEBHOOK_SECRET"))
    conflict = token_conflict()
    missing = [name for name, ok in (("TELEGRAM_SUPPORT_BOT_TOKEN", tok), ("TELEGRAM_SUPPORT_WEBHOOK_SECRET", sec)) if not ok]
    return {"bot_token": tok, "webhook_secret": sec, "token_conflict": conflict, "ready": not missing and not conflict,
            "dry_run": _dry_run(), "missing": missing}


def base_url(request) -> str:
    return _env("DRIVERLINE_BASE_URL", "").rstrip("/") or str(request.base_url).rstrip("/")


def clean_chat_id(value) -> str | None:
    value = str(value if value is not None else "").strip()
    return value if CHAT_ID.match(value) else None


def _api_post(method: str, payload: dict):
    """POST to the Bot API. Kept separate so tests can replace it without network access."""
    url = f"{_api_base()}/bot{_env('TELEGRAM_SUPPORT_BOT_TOKEN')}/{method}"
    r = httpx.post(url, json=payload, timeout=httpx.Timeout(15.0, connect=10.0))
    try:
        data = r.json()
    except ValueError:
        data = {}
    return r.status_code, data if isinstance(data, dict) else {}


def deliver(chat_id: str, body: str) -> tuple[str, str]:
    """Sends one text message with sendMessage. Returns (Telegram message id, error text); one of them is empty."""
    if not _env("TELEGRAM_SUPPORT_BOT_TOKEN"):
        return "", "Telegram sending is not set up yet (TELEGRAM_SUPPORT_BOT_TOKEN is needed)."
    if token_conflict():
        return "", "The support bot token is the same as the existing TradeLens bot token. Use a separate bot for support."
    payload = {"chat_id": chat_id, "text": body, "disable_web_page_preview": True}
    try:
        code, data = _api_post("sendMessage", payload)
    except Exception as e:
        print(f"[telegram-support] could not reach Telegram: {type(e).__name__}", flush=True)
        return "", "Telegram could not be reached. The reply was not sent."
    res = data.get("result")
    if code == 200 and data.get("ok") and isinstance(res, dict) and res.get("message_id"):
        return str(res["message_id"]), ""
    desc = str(data.get("description") or "").strip()[:250]
    detail = f"Telegram could not send the message (HTTP {code})"
    if desc:
        detail += ": " + desc
    return "", detail


def set_webhook(url: str) -> tuple[bool, str]:
    """Registers the support webhook URL with Telegram, including the secret token header. Returns (ok, message)."""
    if token_conflict():
        return False, "The support bot token is the same as the existing TradeLens bot token. Use a separate bot for support."
    if not _env("TELEGRAM_SUPPORT_BOT_TOKEN") or not _env("TELEGRAM_SUPPORT_WEBHOOK_SECRET"):
        return False, "Set TELEGRAM_SUPPORT_BOT_TOKEN and TELEGRAM_SUPPORT_WEBHOOK_SECRET in Render first."
    if not str(url).startswith("https://"):
        return False, "The webhook URL must start with https://."
    payload = {"url": url, "secret_token": _env("TELEGRAM_SUPPORT_WEBHOOK_SECRET"), "allowed_updates": ["message"]}
    try:
        code, data = _api_post("setWebhook", payload)
    except Exception as e:
        print(f"[telegram-support] could not reach Telegram: {type(e).__name__}", flush=True)
        return False, "Telegram could not be reached. The webhook was not set."
    if code == 200 and data.get("ok"):
        return True, str(data.get("description") or "Webhook set.")[:250]
    desc = str(data.get("description") or "").strip()[:250]
    return False, f"Telegram refused the webhook (HTTP {code})" + (": " + desc if desc else "")
