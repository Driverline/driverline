"""Telegram customer support: inbound webhook (Telegram -> TradeLens) and storage.

Telegram posts updates for the separate support bot to /api/telegram/support/webhook. Each call is checked against the
secret header (X-Telegram-Bot-Api-Secret-Token, set with setWebhook), then a private customer message is stored in the
tg_conversations and tg_messages tables. Admins read and answer in Admin > Telegram (static/admin-telegram.html,
app/telegram_support_admin.py); replies go back through app/telegram_support_cloud.py.
Settings are in app/telegram_support_cloud.py. Additive: creates its own tables. Mirrored by
migrations/2026_12_telegram_support.sql. The existing TradeLens bot (/api/telegram/webhook, app/tg_bot.py) is not touched.
"""
import asyncio
import hmac
import json
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, dbx
from . import telegram_support_cloud as cloud

SCHEMA = """
    CREATE TABLE IF NOT EXISTS tg_conversations(tg_chat_id TEXT PRIMARY KEY, profile_name TEXT, username TEXT,
        last_inbound_at BIGINT, last_message_at BIGINT NOT NULL, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS tg_messages(id {ID}, tg_chat_id TEXT NOT NULL, direction TEXT NOT NULL, tg_message_id BIGINT,
        admin_id INTEGER, body TEXT NOT NULL, status TEXT, error TEXT, created_at BIGINT NOT NULL, read_at BIGINT);
    CREATE UNIQUE INDEX IF NOT EXISTS ux_tg_message ON tg_messages(tg_chat_id, tg_message_id);
    CREATE INDEX IF NOT EXISTS ix_tg_msg_conv ON tg_messages(tg_chat_id, id);
    CREATE INDEX IF NOT EXISTS ix_tg_unread ON tg_messages(direction, read_at)"""

MEMBER_MAX = 4000          # characters stored from one customer message
NAME_MAX = 120
MAX_BODY = 1_000_000       # bytes accepted from Telegram in one webhook call


def db():
    auth.db().close()
    return dbx.connect("telegram_support", SCHEMA)


def _now() -> int:
    return int(time.time())


def _inbound_text(msg: dict) -> str:
    """Plain text of one incoming message. Other kinds get a short label so support still sees them."""
    text = msg.get("text")
    if isinstance(text, str) and text.strip():
        return text
    caption = msg.get("caption") if isinstance(msg.get("caption"), str) else ""
    label = ""
    if msg.get("photo"):
        label = "[photo]"
    elif msg.get("document"):
        name = str((msg.get("document") or {}).get("file_name") or "")[:80]
        label = f"[document: {name}]" if name else "[document]"
    elif msg.get("voice"):
        label = "[voice message]"
    elif msg.get("audio"):
        label = "[audio]"
    elif msg.get("video"):
        label = "[video]"
    elif msg.get("video_note"):
        label = "[video note]"
    elif msg.get("sticker"):
        label = "[sticker]"
    elif msg.get("animation"):
        label = "[animation]"
    elif msg.get("location"):
        label = "[location]"
    elif msg.get("contact"):
        label = "[contact card]"
    elif msg.get("poll"):
        label = "[poll]"
    caption = caption.strip()
    if caption and label:
        return caption + "\n" + label
    if caption:
        return caption
    if label:
        return label
    return "[unsupported message]"


def _profile(msg: dict):  # (display name, username) from the Telegram sender
    frm = msg.get("from") if isinstance(msg.get("from"), dict) else {}
    name = " ".join(x for x in (str(frm.get("first_name") or "").strip(), str(frm.get("last_name") or "").strip()) if x)
    return name[:NAME_MAX], str(frm.get("username") or "").strip()[:64]


def ingest(update: dict, now: int | None = None) -> dict:
    """Stores a customer message from one verified update. Safe to repeat: a repeated message is ignored.
    Anything that is not a private message from a person (channel posts, group chats, bots, edits, callbacks) is ignored."""
    now = int(now if now is not None else _now())
    out = {"messages": 0, "duplicates": 0, "ignored": 0}
    msg = update.get("message") if isinstance(update, dict) else None
    if not isinstance(msg, dict):
        out["ignored"] += 1
        return out
    chat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
    frm = msg.get("from") if isinstance(msg.get("from"), dict) else {}
    if chat.get("type") != "private" or frm.get("is_bot"):
        out["ignored"] += 1
        return out
    chat_id = cloud.clean_chat_id(chat.get("id"))
    if not chat_id:
        out["ignored"] += 1
        return out
    mid = msg.get("message_id")
    mid = mid if isinstance(mid, int) and mid > 0 else None
    body = _inbound_text(msg).strip()[:MEMBER_MAX] or "[empty message]"
    ts = msg.get("date")
    ts = ts if isinstance(ts, int) and ts > 0 else now
    name, username = _profile(msg)
    with closing(db()) as con:
        cur = con.execute("INSERT INTO tg_messages(tg_chat_id,direction,tg_message_id,body,status,created_at) "
                          "VALUES(?,?,?,?,?,?) ON CONFLICT(tg_chat_id,tg_message_id) DO NOTHING",
                          (chat_id, "in", mid, body, "received", ts))
        if cur.rowcount == 0:
            out["duplicates"] += 1
            return out
        con.execute("INSERT INTO tg_conversations(tg_chat_id,profile_name,username,last_inbound_at,last_message_at,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?) ON CONFLICT(tg_chat_id) DO UPDATE SET "
                    "profile_name=CASE WHEN excluded.profile_name<>'' THEN excluded.profile_name ELSE tg_conversations.profile_name END, "
                    "username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE tg_conversations.username END, "
                    "last_inbound_at=CASE WHEN tg_conversations.last_inbound_at IS NULL OR excluded.last_inbound_at>tg_conversations.last_inbound_at "
                    "THEN excluded.last_inbound_at ELSE tg_conversations.last_inbound_at END, "
                    "last_message_at=CASE WHEN excluded.last_message_at>tg_conversations.last_message_at THEN excluded.last_message_at ELSE tg_conversations.last_message_at END, "
                    "updated_at=excluded.updated_at",
                    (chat_id, name, username, ts, ts, ts, now))
        con.commit()
    out["messages"] += 1
    return out


def unread_count() -> int:
    with closing(db()) as con:
        return con.execute("SELECT COUNT(*) AS c FROM tg_messages WHERE direction='in' AND read_at IS NULL").fetchone()["c"]


async def webhook(request):
    """Telegram posts support bot updates here. A wrong or missing secret header is refused. A verified call gets 200
    so Telegram does not keep retrying it, unless storing it failed."""
    secret = cloud._env("TELEGRAM_SUPPORT_WEBHOOK_SECRET")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "Too large")
    if cloud.token_conflict():
        raise HTTPException(503, "Telegram support is not set up correctly.")
    if secret:
        sent = request.headers.get("x-telegram-bot-api-secret-token", "")
        if not hmac.compare_digest(sent.encode(), secret.encode()):
            print("[telegram-support] webhook rejected: bad secret token", flush=True)
            raise HTTPException(403, "Invalid secret")
    elif not cloud._dry_run():
        raise HTTPException(503, "Telegram support is not set up yet.")
    try:
        update = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid JSON")
    try:
        result = await asyncio.to_thread(ingest, update)
    except Exception as e:
        print(f"[telegram-support] webhook could not be stored: {type(e).__name__}", flush=True)
        raise HTTPException(500, "Could not store the message")
    if result["messages"] or result["duplicates"]:
        print(f"[telegram-support] webhook: {result['messages']} new, {result['duplicates']} duplicate, {result['ignored']} ignored", flush=True)
    return JSONResponse({"ok": True})


routes = [
    Route("/api/telegram/support/webhook", webhook, methods=["POST"]),
]
