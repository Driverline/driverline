"""Admin API for the support inbox (Admin > Telegram, static/admin-telegram.html).

The inbox holds Telegram conversations (app/telegram_support.py) and in-app Support page conversations
(app/app_support.py). Both are listed together, each with a channel marker (telegram / app); app conversations also show
the member's email. A reply to a Telegram conversation goes back through the support bot's sendMessage API. A reply to
an app conversation is stored in the member's in-app thread. The set-webhook route registers the support webhook URL
with Telegram in one action. A Telegram reply Telegram rejects is stored as "failed" with the error so it stays visible
in the thread.
"""
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import app_support, auth, telegram_support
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
    return {"channel": "telegram", "tg_chat_id": r["tg_chat_id"], "profile_name": r["profile_name"] or "",
            "username": r["username"] or "", "display": who, "last_inbound_at": r["last_inbound_at"]}


def _app_display(r) -> dict:
    email = (r["email"] or "").strip()
    name = (r["profile_name"] or "").strip()
    who = name or email or "App customer"
    if name and email:
        who += " (" + email + ")"
    return {"channel": "app", "user_id": r["user_id"], "name": name, "email": email, "display": who}


def _clean_uid(value) -> int | None:
    if isinstance(value, bool):
        return None
    s = str(value if value is not None else "").strip()
    return int(s) if s.isdigit() and int(s) > 0 else None


async def admin_summary(request):
    auth.require_admin(request)
    with closing(telegram_support.db()) as con:
        n = con.execute("SELECT COUNT(*) AS c, COUNT(DISTINCT tg_chat_id) AS u FROM tg_messages "
                        "WHERE direction='in' AND read_at IS NULL").fetchone()
    with closing(app_support.db()) as con:
        a = con.execute("SELECT COUNT(*) AS c, COUNT(DISTINCT user_id) AS u FROM app_support_messages "
                        "WHERE direction='in' AND read_at IS NULL").fetchone()
    return JSONResponse({"unread": n["c"] + a["c"], "conversations": n["u"] + a["u"]})


async def admin_status(request):
    auth.require_admin(request)
    return JSONResponse({**cloud.status(), "webhook_url": cloud.base_url(request) + "/api/telegram/support/webhook"})


async def admin_list(request):
    """Both channels together: Telegram conversations and in-app Support page conversations, newest or unread first."""
    auth.require_admin(request)
    out = []
    with closing(telegram_support.db()) as con:
        rows = con.execute("SELECT c.*, "
                           "(SELECT COUNT(*) FROM tg_messages m WHERE m.tg_chat_id=c.tg_chat_id) AS n, "
                           "(SELECT COUNT(*) FROM tg_messages m WHERE m.tg_chat_id=c.tg_chat_id AND m.direction='in' AND m.read_at IS NULL) AS unread "
                           "FROM tg_conversations c ORDER BY unread DESC, c.last_message_at DESC LIMIT ?", (INBOX_SHOWN,)).fetchall()
        for r in rows:
            last = con.execute("SELECT direction, body, status, created_at FROM tg_messages WHERE tg_chat_id=? ORDER BY id DESC LIMIT 1",
                               (r["tg_chat_id"],)).fetchone()
            out.append({**_display(r), "unread": int(r["unread"] or 0), "count": r["n"], "_sort": r["last_message_at"],
                        "last": {"direction": last["direction"], "body": last["body"][:140], "status": last["status"] or "",
                                 "created_at": last["created_at"]} if last else None})
    with closing(app_support.db()) as con:
        rows = con.execute("SELECT c.*, "
                           "(SELECT COUNT(*) FROM app_support_messages m WHERE m.user_id=c.user_id) AS n, "
                           "(SELECT COUNT(*) FROM app_support_messages m WHERE m.user_id=c.user_id AND m.direction='in' AND m.read_at IS NULL) AS unread "
                           "FROM app_support_conversations c ORDER BY unread DESC, c.last_message_at DESC LIMIT ?", (INBOX_SHOWN,)).fetchall()
        for r in rows:
            last = con.execute("SELECT direction, body, status, created_at FROM app_support_messages WHERE user_id=? ORDER BY id DESC LIMIT 1",
                               (r["user_id"],)).fetchone()
            out.append({**_app_display(r), "unread": int(r["unread"] or 0), "count": r["n"], "_sort": r["last_message_at"],
                        "last": {"direction": last["direction"], "body": last["body"][:140], "status": last["status"] or "",
                                 "created_at": last["created_at"]} if last else None})
    out.sort(key=lambda c: (-c["unread"], -(c["_sort"] or 0)))
    out = out[:INBOX_SHOWN]
    for c in out:
        c.pop("_sort", None)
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


async def admin_app_thread(request):
    auth.require_admin(request)
    uid = _clean_uid(request.path_params.get("user_id"))
    if not uid:
        raise HTTPException(404, "No such conversation")
    with closing(app_support.db()) as con:
        conv = con.execute("SELECT * FROM app_support_conversations WHERE user_id=?", (uid,)).fetchone()
        if not conv:
            raise HTTPException(404, "No such conversation")
        rows = con.execute("SELECT * FROM (SELECT * FROM app_support_messages WHERE user_id=? ORDER BY id DESC LIMIT ?) t ORDER BY id",
                           (uid, THREAD_SHOWN)).fetchall()
    return JSONResponse({"contact": _app_display(conv), "messages": [app_support._msg(r) for r in rows]})


async def admin_app_read(request):
    auth.require_admin(request)
    uid = _clean_uid(request.path_params.get("user_id"))
    if not uid:
        raise HTTPException(404, "No such conversation")
    with closing(app_support.db()) as con:
        con.execute("UPDATE app_support_messages SET read_at=? WHERE user_id=? AND direction='in' AND read_at IS NULL", (_now(), uid))
        con.commit()
    return JSONResponse({"ok": True})


async def admin_app_send(request):
    """Answers an in-app conversation. The reply is stored in the member's thread; no outside call is needed."""
    admin = auth.require_admin(request)
    d = await auth._json(request)
    body = app_support._text(d, "body", app_support.ADMIN_MAX, "message")
    uid = _clean_uid(d.get("user_id"))
    if not uid:
        raise HTTPException(422, "Enter a valid member")
    now = _now()
    with closing(app_support.db()) as con:
        conv = con.execute("SELECT * FROM app_support_conversations WHERE user_id=?", (uid,)).fetchone()
        if not conv:
            raise HTTPException(404, "No app conversation with that member")
        mid = con.insert("INSERT INTO app_support_messages(user_id,direction,admin_id,body,status,created_at) VALUES(?,?,?,?,?,?)",
                         (uid, "out", admin["id"], body, "sent", now))
        con.execute("UPDATE app_support_messages SET read_at=? WHERE user_id=? AND direction='in' AND read_at IS NULL", (now, uid))
        con.execute("UPDATE app_support_conversations SET last_message_at=?, updated_at=? WHERE user_id=?", (now, now, uid))
        con.commit()
    return JSONResponse({"ok": True, "id": mid, "status": "sent", "dry_run": False, "message_id": None})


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
    Route("/api/admin/telegram/app/send", admin_app_send, methods=["POST"]),
    Route("/api/admin/telegram/app/{user_id:int}/read", admin_app_read, methods=["POST"]),
    Route("/api/admin/telegram/app/{user_id:int}", admin_app_thread, methods=["GET"]),
    Route("/api/admin/telegram", admin_list, methods=["GET"]),
    Route("/api/admin/telegram/{chat_id}/read", admin_read, methods=["POST"]),
    Route("/api/admin/telegram/{chat_id}", admin_thread, methods=["GET"]),
]
