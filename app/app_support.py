"""In-app customer support: the Support page for signed-in members (static/support.html).

A member writes to support in the app. The message is stored in app_support_conversations and app_support_messages. It
shows up in the same Admin > Telegram inbox as the Telegram bot conversations, labelled as coming from the app and
showing the member's email. An admin reply is stored here as an outgoing message, so it appears in the member's in-app
thread. Every member endpoint is scoped to the signed-in user, so one member can never read another's thread.
The Telegram bot flow (app/telegram_support*.py) is not changed. Additive: creates its own tables.
Mirrored by migrations/2026_12_app_support.sql.
"""
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, dbx

SCHEMA = """
    CREATE TABLE IF NOT EXISTS app_support_conversations(user_id INTEGER PRIMARY KEY, profile_name TEXT, email TEXT,
        last_inbound_at BIGINT, last_message_at BIGINT NOT NULL, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS app_support_messages(id {ID}, user_id INTEGER NOT NULL, direction TEXT NOT NULL,
        admin_id INTEGER, body TEXT NOT NULL, status TEXT, error TEXT, created_at BIGINT NOT NULL, read_at BIGINT);
    CREATE INDEX IF NOT EXISTS ix_app_support_msg_user ON app_support_messages(user_id, id);
    CREATE INDEX IF NOT EXISTS ix_app_support_unread ON app_support_messages(direction, read_at)"""

MEMBER_MAX = 2000          # characters in one message from a member
ADMIN_MAX = 4000           # characters in one reply from an admin
THREAD_SHOWN = 200         # messages shown in one conversation
INBOX_SHOWN = 100          # conversations listed to the admin
PER_MINUTE = 8             # messages one member may send in a minute
PER_DAY = 60               # ... and in 24 hours


def db():
    auth.db().close()
    return dbx.connect("app_support", SCHEMA)


def _now() -> int:
    return int(time.time())


def _text(d: dict, key: str, limit: int, label: str) -> str:
    v = d.get(key)
    v = v.strip() if isinstance(v, str) else ""
    if not v:
        raise HTTPException(422, f"Write a {label} first")
    if len(v) > limit:
        raise HTTPException(422, f"That {label} is too long (at most {limit} characters)")
    return v


def _msg(r) -> dict:
    return {"id": r["id"], "direction": r["direction"], "body": r["body"], "status": r["status"] or "",
            "error": r["error"] or "", "created_at": r["created_at"], "read": r["read_at"] is not None}


def unread_for_member(con, user_id: int) -> int:
    """Support replies the member has not opened in the Support page yet."""
    return con.execute("SELECT COUNT(*) AS c FROM app_support_messages WHERE user_id=? AND direction='out' AND read_at IS NULL",
                       (user_id,)).fetchone()["c"]


def store_inbound(user: dict, body: str, now: int | None = None) -> int:
    """Stores one message from a signed-in member and touches their conversation."""
    now = int(now if now is not None else _now())
    uid = user["id"]
    email = (user.get("email") or "").strip().lower()[:160]
    with closing(db()) as con:
        mid = con.insert("INSERT INTO app_support_messages(user_id,direction,body,status,created_at) VALUES(?,?,?,?,?)",
                         (uid, "in", body, "received", now))
        con.execute("INSERT INTO app_support_conversations(user_id,profile_name,email,last_inbound_at,last_message_at,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                    "email=CASE WHEN excluded.email<>'' THEN excluded.email ELSE app_support_conversations.email END, "
                    "last_inbound_at=CASE WHEN app_support_conversations.last_inbound_at IS NULL OR excluded.last_inbound_at>app_support_conversations.last_inbound_at "
                    "THEN excluded.last_inbound_at ELSE app_support_conversations.last_inbound_at END, "
                    "last_message_at=CASE WHEN excluded.last_message_at>app_support_conversations.last_message_at THEN excluded.last_message_at ELSE app_support_conversations.last_message_at END, "
                    "updated_at=excluded.updated_at",
                    (uid, "", email, now, now, now, now))
        con.commit()
    return mid


# ---------------------------------------------------------------- member side (signed-in users only)
async def member_summary(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        return JSONResponse({"unread": unread_for_member(con, user["id"])})


async def member_thread(request):
    """The signed-in member's own conversation with support, oldest first. Never includes another member's messages."""
    user = auth.require_user(request)
    with closing(db()) as con:
        rows = con.execute("SELECT * FROM (SELECT * FROM app_support_messages WHERE user_id=? ORDER BY id DESC LIMIT ?) t ORDER BY id",
                           (user["id"], THREAD_SHOWN)).fetchall()
        unread = unread_for_member(con, user["id"])
    return JSONResponse({"messages": [_msg(r) for r in rows], "unread": unread})


async def member_read(request):
    """The member has the Support page open: support replies are now read."""
    user = auth.require_user(request)
    with closing(db()) as con:
        con.execute("UPDATE app_support_messages SET read_at=? WHERE user_id=? AND direction='out' AND read_at IS NULL",
                    (_now(), user["id"]))
        con.commit()
    return JSONResponse({"ok": True})


async def member_send(request):
    user = auth.require_user(request)
    body = _text(await auth._json(request), "body", MEMBER_MAX, "message")
    now = _now()
    with closing(db()) as con:
        recent = con.execute("SELECT COUNT(*) AS c FROM app_support_messages WHERE user_id=? AND direction='in' AND created_at>?",
                             (user["id"], now - 60)).fetchone()["c"]
        today = con.execute("SELECT COUNT(*) AS c FROM app_support_messages WHERE user_id=? AND direction='in' AND created_at>?",
                            (user["id"], now - 86400)).fetchone()["c"]
    if recent >= PER_MINUTE:
        raise HTTPException(429, "You are sending messages too fast. Wait a minute and try again.")
    if today >= PER_DAY:
        raise HTTPException(429, "You have reached today's message limit. We will answer the ones you already sent.")
    mid = store_inbound(user, body, now)
    return JSONResponse({"ok": True, "id": mid})


routes = [
    Route("/api/support/summary", member_summary, methods=["GET"]),
    Route("/api/support/thread", member_thread, methods=["GET"]),
    Route("/api/support/messages", member_send, methods=["POST"]),
    Route("/api/support/read", member_read, methods=["POST"]),
]
