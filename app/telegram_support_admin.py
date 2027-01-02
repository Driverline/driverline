"""Admin API for Telegram support (Admin > Telegram, static/admin-telegram.html).

List conversations, open a thread, mark it read and answer the customer on Telegram through the support bot's sendMessage
API. The set-webhook route registers the support webhook URL with Telegram in one action. A reply Telegram rejects is
stored as "failed" with the error so it stays visible in the thread.
"""
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, telegram_support
from . import telegram_support_cloud as cloud

ADMIN_MAX = 4000           # characters in one reply (Telegram's text limit is 4096)
THREAD_SHOWN = 200
INBOX_SHOWN = 100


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


def _display(r) -> dict:
    who = r["profile_name"] or "Telegram customer"
    if r["username"]:
        who += " (@" + r["username"] + ")"
    return {"tg_chat_id": r["tg_chat_id"], "profile_name": r["profile_name"] or "", "username": r["username"] or "",
            "display": who, "last_inbound_at": r["last_inbound_at"]}


async def admin_summary(request):
    auth.require_admin(request)
    with closing(telegram_support.db()) as con:
        n = con.execute("SELECT COUNT(*) AS c, COUNT(DISTINCT tg_chat_id) AS u FROM tg_messages "
                        "WHERE direction='in' AND read_at IS NULL").fetchone()
    return JSONResponse({"unread": n["c"], "conversations": n["u"]})


async def admin_status(request):
    auth.require_admin(request)
    return JSONResponse({**cloud.status(), "webhook_url": cloud.base_url(request) + "/api/telegram/support/webhook"})


async def admin_list(request):
    auth.require_admin(request)
    with closing(telegram_support.db()) as con:
        rows = con.execute("SELECT c.*, "
                           "(SELECT COUNT(*) FROM tg_messages m WHERE m.tg_chat_id=c.tg_chat_id) AS n, "
                           "(SELECT COUNT(*) FROM tg_messages m WHERE m.tg_chat_id=c.tg_chat_id AND m.direction='in' AND m.read_at IS NULL) AS unread "
                           "FROM tg_conversations c ORDER BY unread DESC, c.last_message_at DESC LIMIT ?", (INBOX_SHOWN,)).fetchall()
        out = []
        for r in rows:
            last = con.execute("SELECT direction, body, status, created_at FROM tg_messages WHERE tg_chat_id=? ORDER BY id DESC LIMIT 1",
                               (r["tg_chat_id"],)).fetchone()
            out.append({**_display(r), "unread": int(r["unread"] or 0), "count": r["n"],
                        "last": {"direction": last["direction"], "body": last["body"][:140], "status": last["status"] or "",
                                 "created_at": last["created_at"]} if last else None})
    return JSONResponse({"conversations": out})


async def admin_thread(request):
    auth.require_admin(request)
    chat_id = cloud.clean_chat_id(request.path_params.get("chat_id"))
    if not chat_id:
        raise HTTPException(404, "No such conversation")
    with closing(telegram_support.db()) as con:
        conv = con.execute("SELECT * FROM tg_conversations WHERE tg_chat_id=?", (chat_id,)).fetchone()
        if not conv:
            raise HTTPException(404, "No such conversation")
        rows = con.execute("SELECT * FROM (SELECT * FROM tg_messages WHERE tg_chat_id=? ORDER BY id DESC LIMIT ?) t ORDER BY id",
                           (chat_id, THREAD_SHOWN)).fetchall()
    return JSONResponse({"contact": _display(conv), "messages": [_msg(r) for r in rows]})


async def admin_read(request):
    auth.require_admin(request)
    chat_id = cloud.clean_chat_id(request.path_params.get("chat_id"))
    if not chat_id:
        raise HTTPException(404, "No such conversation")
    with closing(telegram_support.db()) as con:
        con.execute("UPDATE tg_messages SET read_at=? WHERE tg_chat_id=? AND direction='in' AND read_at IS NULL", (_now(), chat_id))
        con.commit()
    return JSONResponse({"ok": True})


async def admin_send(request):
    """Answers a Telegram customer. Stored first, then sent with sendMessage; a failed attempt stays in the thread."""
    admin = auth.require_admin(request)
    d = await auth._json(request)
    body = _text(d, "body", ADMIN_MAX, "message")
    chat_id = cloud.clean_chat_id(d.get("chat_id"))
    if not chat_id:
        raise HTTPException(422, "Enter a valid Telegram chat id")
    now = _now()
    dry = cloud._dry_run()
    with closing(telegram_support.db()) as con:
        conv = con.execute("SELECT * FROM tg_conversations WHERE tg_chat_id=?", (chat_id,)).fetchone()
        if not conv:
            raise HTTPException(404, "No Telegram conversation with that chat id")
        if not dry:
            if cloud.token_conflict():
                raise HTTPException(503, "The support bot token is the same as the existing TradeLens bot token. "
                                         "Use a separate bot for support and set TELEGRAM_SUPPORT_BOT_TOKEN.")
            if not cloud._env("TELEGRAM_SUPPORT_BOT_TOKEN"):
                raise HTTPException(503, "Telegram sending is not set up yet. Add TELEGRAM_SUPPORT_BOT_TOKEN in Render.")
        if dry:
            mid_tg, error, state = None, "", "dry_run"
        else:
            mid_tg, error = cloud.deliver(chat_id, body)
            num = int(mid_tg) if mid_tg.isdigit() else None
            mid_tg = num or None                             # NULL (not 0) so failed attempts do not clash on the unique index
            state = "sent" if mid_tg else "failed"
        mid = con.insert("INSERT INTO tg_messages(tg_chat_id,direction,tg_message_id,admin_id,body,status,error,created_at) "
                         "VALUES(?,?,?,?,?,?,?,?)", (chat_id, "out", mid_tg, admin["id"], body, state, error or None, now))
        con.execute("UPDATE tg_messages SET read_at=? WHERE tg_chat_id=? AND direction='in' AND read_at IS NULL", (now, chat_id))
        if mid_tg:
            con.execute("UPDATE tg_conversations SET last_message_at=?, updated_at=? WHERE tg_chat_id=?", (now, now, chat_id))
        con.commit()
    if error:
        raise HTTPException(502, error + " The failed attempt is shown in the conversation.")
    return JSONResponse({"ok": True, "id": mid, "status": state, "dry_run": state == "dry_run",
                         "message_id": str(mid_tg) if mid_tg else None})


async def admin_set_webhook(request):
    """One action: registers the support webhook URL (with the secret token) with Telegram using setWebhook."""
    auth.require_admin(request)
    url = cloud.base_url(request) + "/api/telegram/support/webhook"
    ok, message = cloud.set_webhook(url)
    if not ok:
        raise HTTPException(502, message)
    return JSONResponse({"ok": True, "url": url, "message": message})


routes = [
    Route("/api/admin/telegram/summary", admin_summary, methods=["GET"]),
    Route("/api/admin/telegram/status", admin_status, methods=["GET"]),
    Route("/api/admin/telegram/send", admin_send, methods=["POST"]),
    Route("/api/admin/telegram/set-webhook", admin_set_webhook, methods=["POST"]),
    Route("/api/admin/telegram", admin_list, methods=["GET"]),
    Route("/api/admin/telegram/{chat_id}/read", admin_read, methods=["POST"]),
    Route("/api/admin/telegram/{chat_id}", admin_thread, methods=["GET"]),
]
