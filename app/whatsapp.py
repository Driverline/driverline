"""WhatsApp customer support: inbound webhook (Meta -> TradeLens) and storage.

Meta's WhatsApp Business Cloud API posts messages and delivery statuses to /api/whatsapp/webhook. Each call is
signature-checked, then stored in the wa_conversations and wa_messages tables. Admins read and answer in Admin > WhatsApp
(static/admin-whatsapp.html, app/whatsapp_admin.py); replies go back through app/whatsapp_cloud.py.
Settings are in app/whatsapp_cloud.py. Additive: creates its own tables. Mirrored by migrations/2026_12_whatsapp_support.sql.
"""
import asyncio
import hmac
import json
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from . import auth, dbx
from . import whatsapp_cloud as cloud

SCHEMA = """
    CREATE TABLE IF NOT EXISTS wa_conversations(wa_id TEXT PRIMARY KEY, profile_name TEXT, phone_number_id TEXT,
        last_inbound_at BIGINT, last_message_at BIGINT NOT NULL, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS wa_messages(id {ID}, wa_id TEXT NOT NULL, direction TEXT NOT NULL, wa_message_id TEXT,
        admin_id INTEGER, body TEXT NOT NULL, status TEXT, error TEXT, created_at BIGINT NOT NULL, read_at BIGINT);
    CREATE UNIQUE INDEX IF NOT EXISTS ux_wa_message ON wa_messages(wa_message_id);
    CREATE INDEX IF NOT EXISTS ix_wa_msg_conv ON wa_messages(wa_id, id);
    CREATE INDEX IF NOT EXISTS ix_wa_unread ON wa_messages(direction, read_at)"""

MEMBER_MAX = 4000          # characters stored from one customer message
NAME_MAX = 120
MAX_BODY = 1_000_000       # bytes accepted from Meta in one webhook call


def db():
    auth.db().close()
    return dbx.connect("whatsapp", SCHEMA)


def _now() -> int:
    return int(time.time())


def _inbound_text(m: dict) -> str:
    """Plain text of one incoming message. Other kinds get a short label so support still sees them."""
    kind = str(m.get("type") or "")
    if kind == "text":
        return str((m.get("text") or {}).get("body") or "")
    if kind == "button":
        return str((m.get("button") or {}).get("text") or "[button]")
    if kind == "interactive":
        inter = m.get("interactive") if isinstance(m.get("interactive"), dict) else {}
        for key in ("button_reply", "list_reply"):
            reply = inter.get(key) if isinstance(inter.get(key), dict) else {}
            if reply.get("title"):
                return str(reply["title"])
        return "[interactive reply]"
    labels = {"image": "image", "video": "video", "audio": "audio", "sticker": "sticker", "document": "document",
              "location": "location", "contacts": "contact card", "reaction": "reaction"}
    if kind in labels:
        media = m.get(kind) if isinstance(m.get(kind), dict) else {}
        caption = str(media.get("caption") or "").strip()
        label = f"[{labels[kind]}]"
        if kind == "document" and media.get("filename"):
            label = f"[document: {str(media['filename'])[:80]}]"
        if kind == "reaction" and media.get("emoji"):
            label = f"[reaction: {str(media['emoji'])[:8]}]"
        return (caption + "\n" + label) if caption else label
    return "[unsupported message]"


def ingest(payload: dict, now: int | None = None) -> dict:
    """Stores inbound messages and delivery statuses from one verified webhook call. Safe to repeat: a repeated message
    id is ignored."""
    now = int(now if now is not None else _now())
    out = {"messages": 0, "duplicates": 0, "statuses": 0}
    if not isinstance(payload, dict):
        return out
    ours = cloud._env("WHATSAPP_PHONE_NUMBER_ID")
    with closing(db()) as con:
        for entry in payload.get("entry") or []:
            if not isinstance(entry, dict):
                continue
            for change in entry.get("changes") or []:
                val = change.get("value") if isinstance(change, dict) else None
                if not isinstance(val, dict):
                    continue
                meta = val.get("metadata") if isinstance(val.get("metadata"), dict) else {}
                phone_number_id = str(meta.get("phone_number_id") or "")
                if ours and phone_number_id and phone_number_id != ours:
                    continue                                   # a message for another WhatsApp number, not ours
                names = {}
                for c in val.get("contacts") or []:
                    if isinstance(c, dict) and c.get("wa_id"):
                        names[str(c["wa_id"])] = str(((c.get("profile") or {}).get("name")) or "")[:NAME_MAX]
                for m in val.get("messages") or []:
                    if not isinstance(m, dict):
                        continue
                    wa_id = cloud.clean_wa_id(m.get("from"))
                    if not wa_id:
                        continue
                    wamid = str(m.get("id") or "").strip()[:200] or None
                    body = _inbound_text(m).strip()[:MEMBER_MAX] or "[empty message]"
                    try:
                        ts = int(str(m.get("timestamp") or ""))
                    except ValueError:
                        ts = now
                    if ts <= 0:
                        ts = now
                    cur = con.execute("INSERT INTO wa_messages(wa_id,direction,wa_message_id,body,status,created_at) "
                                      "VALUES(?,?,?,?,?,?) ON CONFLICT(wa_message_id) DO NOTHING",
                                      (wa_id, "in", wamid, body, "received", ts))
                    if cur.rowcount == 0:
                        out["duplicates"] += 1
                        continue
                    con.execute("INSERT INTO wa_conversations(wa_id,profile_name,phone_number_id,last_inbound_at,last_message_at,created_at,updated_at) "
                                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(wa_id) DO UPDATE SET "
                                "profile_name=CASE WHEN excluded.profile_name<>'' THEN excluded.profile_name ELSE wa_conversations.profile_name END, "
                                "phone_number_id=CASE WHEN excluded.phone_number_id<>'' THEN excluded.phone_number_id ELSE wa_conversations.phone_number_id END, "
                                "last_inbound_at=CASE WHEN wa_conversations.last_inbound_at IS NULL OR excluded.last_inbound_at>wa_conversations.last_inbound_at "
                                "THEN excluded.last_inbound_at ELSE wa_conversations.last_inbound_at END, "
                                "last_message_at=CASE WHEN excluded.last_message_at>wa_conversations.last_message_at THEN excluded.last_message_at ELSE wa_conversations.last_message_at END, "
                                "updated_at=excluded.updated_at",
                                (wa_id, names.get(wa_id, ""), phone_number_id, ts, ts, ts, now))
                    out["messages"] += 1
                for s in val.get("statuses") or []:
                    if not isinstance(s, dict):
                        continue
                    wamid = str(s.get("id") or "").strip()
                    st = str(s.get("status") or "").strip().lower()
                    if not wamid or st not in ("sent", "delivered", "read", "failed"):
                        continue
                    err = ""
                    if st == "failed":
                        errs = s.get("errors") or []
                        if errs and isinstance(errs[0], dict):
                            err = str(errs[0].get("title") or errs[0].get("message") or "")[:300]
                    con.execute("UPDATE wa_messages SET status=?, error=CASE WHEN ?<>'' THEN ? ELSE error END "
                                "WHERE wa_message_id=? AND direction='out'", (st, err, err, wamid))
                    out["statuses"] += 1
        con.commit()
    return out


def unread_count() -> int:
    with closing(db()) as con:
        return con.execute("SELECT COUNT(*) AS c FROM wa_messages WHERE direction='in' AND read_at IS NULL").fetchone()["c"]


async def webhook_verify(request):
    """Meta calls this once (GET) when the owner saves the webhook URL. Echo hub.challenge when the token matches."""
    expected = cloud._env("WHATSAPP_VERIFY_TOKEN")
    if not expected:
        raise HTTPException(503, "WhatsApp support is not set up yet.")
    mode = request.query_params.get("hub.mode", "")
    token = request.query_params.get("hub.verify_token", "")
    challenge = request.query_params.get("hub.challenge", "")
    if mode == "subscribe" and token and hmac.compare_digest(token.encode(), expected.encode()):
        return PlainTextResponse(challenge, status_code=200)
    raise HTTPException(403, "Verification failed")


async def webhook_receive(request):
    """Meta posts messages and delivery statuses here. Bad signatures are refused. A verified call gets 200 so Meta
    does not retry it forever, unless storing it failed."""
    secret = cloud._env("WHATSAPP_APP_SECRET")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "Too large")
    if secret:
        if not cloud.verify_signature(raw, request.headers.get("x-hub-signature-256", ""), secret):
            print("[whatsapp] webhook rejected: bad signature", flush=True)
            raise HTTPException(403, "Invalid signature")
    elif not cloud._dry_run():
        raise HTTPException(503, "WhatsApp support is not set up yet.")
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid JSON")
    try:
        result = await asyncio.to_thread(ingest, payload)
    except Exception as e:
        print(f"[whatsapp] webhook could not be stored: {type(e).__name__}", flush=True)
        raise HTTPException(500, "Could not store the message")
    if result["messages"] or result["duplicates"] or result["statuses"]:
        print(f"[whatsapp] webhook: {result['messages']} new, {result['duplicates']} duplicate, {result['statuses']} status", flush=True)
    return JSONResponse({"ok": True})


routes = [
    Route("/api/whatsapp/webhook", webhook_verify, methods=["GET"]),
    Route("/api/whatsapp/webhook", webhook_receive, methods=["POST"]),
]
