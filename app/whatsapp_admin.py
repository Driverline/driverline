"""Admin API for WhatsApp support (Admin > WhatsApp, static/admin-whatsapp.html).

List conversations, open a thread, mark it read and answer the customer on WhatsApp through the Cloud API. A reply after
the 24-hour customer service window needs an approved template (WHATSAPP_TEMPLATE_NAME, one body variable). A reply Meta
rejects is stored as "failed" with the error so it stays visible in the thread.
"""
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, whatsapp
from . import whatsapp_cloud as cloud

ADMIN_MAX = 4000           # characters in one reply (WhatsApp's text limit is 4096)
WINDOW = 24 * 3600         # the customer service window for a free-form reply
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


def _window_open(last_inbound_at, now: int) -> bool:
    return last_inbound_at is not None and now - int(last_inbound_at) <= WINDOW


async def admin_summary(request):
    auth.require_admin(request)
    with closing(whatsapp.db()) as con:
        n = con.execute("SELECT COUNT(*) AS c, COUNT(DISTINCT wa_id) AS u FROM wa_messages WHERE direction='in' AND read_at IS NULL").fetchone()
    return JSONResponse({"unread": n["c"], "conversations": n["u"]})


async def admin_status(request):
    auth.require_admin(request)
    return JSONResponse({**cloud.status(), "webhook_url": cloud.base_url(request) + "/api/whatsapp/webhook"})


async def admin_list(request):
    auth.require_admin(request)
    now = _now()
    with closing(whatsapp.db()) as con:
        rows = con.execute("SELECT c.*, "
                           "(SELECT COUNT(*) FROM wa_messages m WHERE m.wa_id=c.wa_id) AS n, "
                           "(SELECT COUNT(*) FROM wa_messages m WHERE m.wa_id=c.wa_id AND m.direction='in' AND m.read_at IS NULL) AS unread "
                           "FROM wa_conversations c ORDER BY unread DESC, c.last_message_at DESC LIMIT ?", (INBOX_SHOWN,)).fetchall()
        out = []
        for r in rows:
            last = con.execute("SELECT direction, body, status, created_at FROM wa_messages WHERE wa_id=? ORDER BY id DESC LIMIT 1",
                               (r["wa_id"],)).fetchone()
            out.append({"wa_id": r["wa_id"], "profile_name": r["profile_name"] or "", "unread": int(r["unread"] or 0),
                        "count": r["n"], "last_inbound_at": r["last_inbound_at"],
                        "window_open": _window_open(r["last_inbound_at"], now),
                        "last": {"direction": last["direction"], "body": last["body"][:140], "status": last["status"] or "",
                                 "created_at": last["created_at"]} if last else None})
    return JSONResponse({"conversations": out})


async def admin_thread(request):
    auth.require_admin(request)
    wa_id = cloud.clean_wa_id(request.path_params.get("wa_id"))
    if not wa_id:
        raise HTTPException(404, "No such conversation")
    now = _now()
    with closing(whatsapp.db()) as con:
        conv = con.execute("SELECT * FROM wa_conversations WHERE wa_id=?", (wa_id,)).fetchone()
        if not conv:
            raise HTTPException(404, "No such conversation")
        rows = con.execute("SELECT * FROM (SELECT * FROM wa_messages WHERE wa_id=? ORDER BY id DESC LIMIT ?) t ORDER BY id",
                           (wa_id, THREAD_SHOWN)).fetchall()
    return JSONResponse({"contact": {"wa_id": conv["wa_id"], "profile_name": conv["profile_name"] or "",
                                     "last_inbound_at": conv["last_inbound_at"],
                                     "window_open": _window_open(conv["last_inbound_at"], now)},
                         "messages": [_msg(r) for r in rows]})


async def admin_read(request):
    auth.require_admin(request)
    wa_id = cloud.clean_wa_id(request.path_params.get("wa_id"))
    if not wa_id:
        raise HTTPException(404, "No such conversation")
    with closing(whatsapp.db()) as con:
        con.execute("UPDATE wa_messages SET read_at=? WHERE wa_id=? AND direction='in' AND read_at IS NULL", (_now(), wa_id))
        con.commit()
    return JSONResponse({"ok": True})


async def admin_send(request):
    """Answers a WhatsApp customer. Stored first, then sent through the Cloud API; a failed attempt stays in the thread."""
    admin = auth.require_admin(request)
    d = await auth._json(request)
    body = _text(d, "body", ADMIN_MAX, "message")
    wa_id = cloud.clean_wa_id(d.get("wa_id"))
    if not wa_id:
        raise HTTPException(422, "Enter a valid WhatsApp number")
    now = _now()
    dry = cloud._dry_run()
    with closing(whatsapp.db()) as con:
        conv = con.execute("SELECT * FROM wa_conversations WHERE wa_id=?", (wa_id,)).fetchone()
        if not conv:
            raise HTTPException(404, "No WhatsApp conversation with that number")
        if not dry and not (cloud._env("WHATSAPP_PHONE_NUMBER_ID") and cloud._env("WHATSAPP_ACCESS_TOKEN")):
            raise HTTPException(503, "WhatsApp sending is not set up yet. Add WHATSAPP_PHONE_NUMBER_ID and WHATSAPP_ACCESS_TOKEN in Render.")
        template = None
        window_open = _window_open(conv["last_inbound_at"], now)
        if not dry and not window_open:
            name = cloud._env("WHATSAPP_TEMPLATE_NAME")
            if not name:
                raise HTTPException(409, "The 24-hour reply window has closed. WhatsApp only allows a free-form reply within 24 hours "
                                         "of the customer's last message. Ask the customer to message again, or set WHATSAPP_TEMPLATE_NAME "
                                         "to an approved template.")
            template = (name, cloud._env("WHATSAPP_TEMPLATE_LANG", "en_US"))
        last_in = con.execute("SELECT wa_message_id FROM wa_messages WHERE wa_id=? AND direction='in' ORDER BY id DESC LIMIT 1",
                              (wa_id,)).fetchone()
        reply_to = last_in["wa_message_id"] if last_in and window_open else None
        if dry:
            wamid, error, state = None, "", "dry_run"
        else:
            wamid, error = cloud.deliver(wa_id, body, reply_to, template)
            wamid = wamid or None                           # NULL (not "") so failed attempts do not clash on the unique index
            state = "sent" if wamid else "failed"
        mid = con.insert("INSERT INTO wa_messages(wa_id,direction,wa_message_id,admin_id,body,status,error,created_at) "
                         "VALUES(?,?,?,?,?,?,?,?)", (wa_id, "out", wamid, admin["id"], body, state, error or None, now))
        con.execute("UPDATE wa_messages SET read_at=? WHERE wa_id=? AND direction='in' AND read_at IS NULL", (now, wa_id))
        if wamid:
            con.execute("UPDATE wa_conversations SET last_message_at=?, updated_at=? WHERE wa_id=?", (now, now, wa_id))
        con.commit()
    if error:
        raise HTTPException(502, error + " The failed attempt is shown in the conversation.")
    return JSONResponse({"ok": True, "id": mid, "status": state, "dry_run": state == "dry_run", "message_id": wamid})


routes = [
    Route("/api/admin/whatsapp/summary", admin_summary, methods=["GET"]),
    Route("/api/admin/whatsapp/status", admin_status, methods=["GET"]),
    Route("/api/admin/whatsapp/send", admin_send, methods=["POST"]),
    Route("/api/admin/whatsapp", admin_list, methods=["GET"]),
    Route("/api/admin/whatsapp/{wa_id}/read", admin_read, methods=["POST"]),
    Route("/api/admin/whatsapp/{wa_id}", admin_thread, methods=["GET"]),
]
