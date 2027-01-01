"""Executive Club events, business opportunities and right-of-first-refusal (ROFR) offers.

Only active members (registration fee current) can apply or respond. Tier requirements are enforced on the server.
An application or an acceptance is never a guarantee: an administrator decides places, and every decision is audited.
"""
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, execclub

STATUSES = ("draft", "published", "closed")
KINDS = ("event", "opportunity")
APPLICATION_STATUSES = ("applied", "approved", "declined", "withdrawn")


def db():
    return execclub.db()


def _now() -> int:
    return int(time.time())


def _text(v, limit=2000) -> str:
    return str(v or "").strip()[:limit]


def _ts(v):
    if v in (None, ""):
        return None
    try:
        x = int(v)
    except (TypeError, ValueError):
        raise HTTPException(422, "Times must be Unix timestamps in seconds")
    return x if x > 0 else None


def _tier_ok(member: dict, min_tier) -> bool:
    if not min_tier:
        return True
    return execclub.tier_rank(member.get("tier")) >= execclub.tier_rank(min_tier)


def _active_member(con, user: dict) -> dict:
    m = execclub.member_by_user(con, user["id"])
    if not execclub.is_active(m):
        raise HTTPException(403, "An active Executive Club membership is required")
    return m


def event_public(r, application=None) -> dict:
    d = {"id": r["id"], "title": r["title"], "kind": r["kind"], "description": r.get("description") or "",
         "location": r.get("location") or "", "starts_at": r.get("starts_at"), "ends_at": r.get("ends_at"),
         "capacity": r.get("capacity"), "min_tier": r.get("min_tier"), "status": r["status"],
         "created_at": r["created_at"], "updated_at": r["updated_at"]}
    if application:
        d["application"] = {"id": application["id"], "status": application["status"], "note": application.get("note") or "",
                            "created_at": application["created_at"], "decided_at": application.get("decided_at")}
    return d


# ---------------------------------------------------------------- member API
async def member_events(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = execclub.member_by_user(con, user["id"])
        if not m or not execclub.is_active(m):
            return JSONResponse({"events": []})
        rows = con.execute("SELECT * FROM ec_events WHERE status='published' ORDER BY COALESCE(starts_at, created_at), id DESC LIMIT 100").fetchall()
        out = []
        for r in rows:
            if not _tier_ok(m, r["min_tier"]):
                continue
            app = con.execute("SELECT * FROM ec_event_applications WHERE event_id=? AND user_id=?", (r["id"], user["id"])).fetchone()
            out.append(event_public(dict(r), dict(app) if app else None))
        return JSONResponse({"events": out, "tiers": execclub.tier_public()})


async def member_apply(request):
    user = auth.require_user(request)
    eid = request.path_params["eid"]
    d = await auth._json(request)
    now = _now()
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = _active_member(con, user)
        ev = con.execute("SELECT * FROM ec_events WHERE id=?", (eid,)).fetchone()
        if not ev or ev["status"] != "published":
            raise HTTPException(404, "Event not found")
        if not _tier_ok(m, ev["min_tier"]):
            raise HTTPException(403, "This event is for a higher membership tier")
        if ev["ends_at"] and ev["ends_at"] < now:
            raise HTTPException(409, "This event has already ended")
        existing = con.execute("SELECT * FROM ec_event_applications WHERE event_id=? AND user_id=?", (eid, user["id"])).fetchone()
        if existing:
            if existing["status"] in ("applied", "approved"):
                return JSONResponse({"ok": True, "application": {"id": existing["id"], "status": existing["status"],
                                                                    "note": existing["note"] or ""}})
            raise HTTPException(409, "You cannot apply again after an application was declined")
        if ev["capacity"]:
            n = con.execute("SELECT COUNT(*) AS c FROM ec_event_applications WHERE event_id=? AND status IN ('applied','approved')",
                            (eid,)).fetchone()["c"]
            if n >= ev["capacity"]:
                raise HTTPException(409, "This event is full")
        note = _text(d.get("note"), 500)
        try:
            aid = con.insert("INSERT INTO ec_event_applications(event_id,member_id,user_id,status,note,created_at) VALUES(?,?,?,?,?,?)",
                             (eid, m["id"], user["id"], "applied", note, now))
        except Exception as e:
            if execclub.dbx.is_duplicate(e):
                raise HTTPException(409, "You already applied to this event")
            raise
        execclub.audit(con, user["id"], "event_applied", f"event {eid}", user_id=user["id"], member_id=m["id"], now=now)
        con.commit()
        return JSONResponse({"ok": True, "application": {"id": aid, "status": "applied", "note": note}})


async def member_rofr(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = execclub.member_by_user(con, user["id"])
        if not m or not execclub.is_active(m):
            return JSONResponse({"offers": []})
        now = _now()
        rows = con.execute("SELECT * FROM ec_rofr_offers WHERE status='open' AND (closes_at IS NULL OR closes_at>?) "
                           "AND (member_id=? OR (member_id IS NULL AND min_tier IS NOT NULL)) ORDER BY id DESC LIMIT 50",
                           (now, m["id"])).fetchall()
        out = [{"id": r["id"], "title": r["title"], "detail": r["detail"] or "", "min_tier": r["min_tier"],
                "status": r["status"], "created_at": r["created_at"], "closes_at": r["closes_at"],
                "targeted": r["member_id"] == m["id"]} for r in rows if r["member_id"] == m["id"] or _tier_ok(m, r["min_tier"])]
        return JSONResponse({"offers": out})


async def member_rofr_respond(request):
    user = auth.require_user(request)
    oid = request.path_params["oid"]
    d = await auth._json(request)
    if not isinstance(d.get("accept"), bool):
        raise HTTPException(422, "accept must be true or false")
    accept = d["accept"]
    now = _now()
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = _active_member(con, user)
        o = con.execute("SELECT * FROM ec_rofr_offers WHERE id=?", (oid,)).fetchone()
        if not o:
            raise HTTPException(404, "Offer not found")
        if o["status"] != "open":
            raise HTTPException(409, "This offer is no longer open")
        if o["closes_at"] and o["closes_at"] <= now:
            raise HTTPException(410, "This offer has closed")
        if o["member_id"] is not None and o["member_id"] != m["id"]:
            raise HTTPException(403, "This offer is for another member")
        if o["member_id"] is None and not _tier_ok(m, o["min_tier"]):
            raise HTTPException(403, "This offer is for a higher membership tier")
        cur = con.execute("UPDATE ec_rofr_offers SET status=?, user_id=?, member_id=COALESCE(member_id, ?), decided_at=? "
                          "WHERE id=? AND status='open'",
                          ("accepted" if accept else "declined", user["id"], m["id"], now, oid))
        if cur.rowcount != 1:
            raise HTTPException(409, "This offer has just been answered by another member")
        execclub.audit(con, user["id"], "rofr_" + ("accepted" if accept else "declined"), f"offer {oid}",
                       user_id=user["id"], member_id=m["id"], now=now)
        con.commit()
        return JSONResponse({"ok": True, "status": "accepted" if accept else "declined"})


# ---------------------------------------------------------------- admin API
async def admin_events(request):
    auth.require_admin(request)
    with closing(db()) as con:
        rows = con.execute("SELECT * FROM ec_events ORDER BY id DESC LIMIT 100").fetchall()
        return JSONResponse({"events": [event_public(dict(r)) for r in rows]})


async def admin_event_create(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    now = _now()
    title = _text(d.get("title"), 150)
    if len(title) < 3:
        raise HTTPException(422, "Enter a title of at least 3 characters")
    kind = d.get("kind") or "event"
    if kind not in KINDS:
        raise HTTPException(422, "kind must be event or opportunity")
    status = d.get("status") or "draft"
    if status not in STATUSES:
        raise HTTPException(422, "status must be draft, published or closed")
    min_tier = d.get("min_tier") or None
    if min_tier is not None and min_tier not in execclub.TIERS:
        raise HTTPException(422, "min_tier must be executive, elite or sovereign, or empty")
    starts_at, ends_at = _ts(d.get("starts_at")), _ts(d.get("ends_at"))
    if starts_at and ends_at and ends_at <= starts_at:
        raise HTTPException(422, "The end time must be after the start time")
    capacity = d.get("capacity")
    if capacity not in (None, ""):
        try:
            capacity = int(capacity)
        except (TypeError, ValueError):
            raise HTTPException(422, "capacity must be a whole number")
        if capacity < 1 or capacity > 100000:
            raise HTTPException(422, "capacity must be between 1 and 100000")
    else:
        capacity = None
    with closing(db()) as con:
        eid = con.insert("INSERT INTO ec_events(title,kind,description,location,starts_at,ends_at,capacity,min_tier,status,created_by,"
                         "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (title, kind, _text(d.get("description"), 4000), _text(d.get("location"), 200), starts_at, ends_at,
                          capacity, min_tier, status, u["id"], now, now))
        execclub.audit(con, u["id"], "event_created", f"event {eid}: {title}", now=now)
        con.commit()
        r = con.execute("SELECT * FROM ec_events WHERE id=?", (eid,)).fetchone()
        return JSONResponse({"ok": True, "event": event_public(dict(r))})


async def admin_event_status(request):
    u = auth.require_admin(request)
    eid = request.path_params["eid"]
    d = await auth._json(request)
    status = d.get("status")
    if status not in STATUSES:
        raise HTTPException(422, "status must be draft, published or closed")
    now = _now()
    with closing(db()) as con:
        cur = con.execute("UPDATE ec_events SET status=?, updated_at=? WHERE id=?", (status, now, eid))
        if cur.rowcount != 1:
            raise HTTPException(404, "Event not found")
        execclub.audit(con, u["id"], "event_status", f"event {eid} -> {status}", now=now)
        con.commit()
        r = con.execute("SELECT * FROM ec_events WHERE id=?", (eid,)).fetchone()
        return JSONResponse({"ok": True, "event": event_public(dict(r))})


async def admin_event_applications(request):
    auth.require_admin(request)
    eid = request.path_params["eid"]
    with closing(db()) as con:
        rows = con.execute("SELECT a.*, u.email AS email FROM ec_event_applications a LEFT JOIN users u ON u.id=a.user_id "
                           "WHERE a.event_id=? ORDER BY a.id DESC LIMIT 200", (eid,)).fetchall()
        return JSONResponse({"applications": [{"id": r["id"], "event_id": r["event_id"], "member_id": r["member_id"],
                                               "email": r["email"], "status": r["status"], "note": r["note"] or "",
                                               "created_at": r["created_at"], "decided_at": r["decided_at"]} for r in rows]})


async def admin_application_decide(request):
    u = auth.require_admin(request)
    eid, aid = request.path_params["eid"], request.path_params["aid"]
    d = await auth._json(request)
    decision = d.get("decision")
    if decision not in ("approved", "declined"):
        raise HTTPException(422, "decision must be approved or declined")
    now = _now()
    with closing(db()) as con:
        ev = con.execute("SELECT * FROM ec_events WHERE id=?", (eid,)).fetchone()
        app = con.execute("SELECT * FROM ec_event_applications WHERE id=? AND event_id=?", (aid, eid)).fetchone()
        if not ev or not app:
            raise HTTPException(404, "Application not found")
        if app["status"] != "applied":
            raise HTTPException(409, f"This application is already {app['status']}")
        if decision == "approved" and ev["capacity"]:
            n = con.execute("SELECT COUNT(*) AS c FROM ec_event_applications WHERE event_id=? AND status='approved'", (eid,)).fetchone()["c"]
            if n >= ev["capacity"]:
                raise HTTPException(409, "The event is at capacity")
        con.execute("UPDATE ec_event_applications SET status=?, decided_by=?, decided_at=?, note=COALESCE(?, note) WHERE id=?",
                    (decision, u["id"], now, _text(d.get("note"), 300) or None, aid))
        execclub.audit(con, u["id"], "event_application_" + decision, f"event {eid}, application {aid}",
                       user_id=app["user_id"], member_id=app["member_id"], now=now)
        con.commit()
        return JSONResponse({"ok": True, "status": decision})


async def admin_rofr_create(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    now = _now()
    title = _text(d.get("title"), 150)
    if len(title) < 3:
        raise HTTPException(422, "Enter a title of at least 3 characters")
    min_tier = d.get("min_tier") or None
    if min_tier is not None and min_tier not in execclub.TIERS:
        raise HTTPException(422, "min_tier must be executive, elite or sovereign, or empty")
    closes_at = _ts(d.get("closes_at"))
    with closing(db()) as con:
        mid = d.get("member_id")
        if mid not in (None, ""):
            try:
                m = execclub.member_by_id(con, int(mid))
            except (TypeError, ValueError):
                m = None
            if not m:
                raise HTTPException(404, "Member not found")
            if not execclub.is_active(m, now):
                raise HTTPException(409, "The member is not active")
            row = (m["id"], m["user_id"])
        else:
            if not min_tier:
                raise HTTPException(422, "Give either a member_id or a min_tier")
            row = (None, None)
        oid = con.insert("INSERT INTO ec_rofr_offers(member_id,user_id,title,detail,min_tier,status,admin_id,created_at,closes_at) "
                         "VALUES(?,?,?,?,?,'open',?,?,?)",
                         (row[0], row[1], title, _text(d.get("detail"), 2000), min_tier, u["id"], now, closes_at))
        execclub.audit(con, u["id"], "rofr_created", f"offer {oid}: {title}", member_id=row[0], now=now)
        con.commit()
        r = dict(con.execute("SELECT * FROM ec_rofr_offers WHERE id=?", (oid,)).fetchone())
        return JSONResponse({"ok": True, "offer": {"id": r["id"], "member_id": r["member_id"], "title": r["title"],
                                                     "detail": r.get("detail") or "", "min_tier": r.get("min_tier"),
                                                     "status": r["status"], "created_at": r["created_at"],
                                                     "closes_at": r.get("closes_at")}})


async def admin_rofr_list(request):
    auth.require_admin(request)
    with closing(db()) as con:
        rows = con.execute("SELECT * FROM ec_rofr_offers ORDER BY id DESC LIMIT 100").fetchall()
        return JSONResponse({"offers": [{"id": r["id"], "member_id": r["member_id"], "user_id": r["user_id"],
                                         "title": r["title"], "detail": r["detail"] or "", "min_tier": r["min_tier"],
                                         "status": r["status"], "created_at": r["created_at"], "decided_at": r["decided_at"],
                                         "closes_at": r["closes_at"]} for r in rows]})


routes = [
    Route("/api/execclub/events", member_events, methods=["GET"]),
    Route("/api/execclub/events/{eid:int}/apply", member_apply, methods=["POST"]),
    Route("/api/execclub/rofr", member_rofr, methods=["GET"]),
    Route("/api/execclub/rofr/{oid:int}/respond", member_rofr_respond, methods=["POST"]),
    Route("/api/admin/execclub/events", admin_events, methods=["GET"]),
    Route("/api/admin/execclub/events", admin_event_create, methods=["POST"]),
    Route("/api/admin/execclub/events/{eid:int}/status", admin_event_status, methods=["POST"]),
    Route("/api/admin/execclub/events/{eid:int}/applications", admin_event_applications, methods=["GET"]),
    Route("/api/admin/execclub/events/{eid:int}/applications/{aid:int}/decide", admin_application_decide, methods=["POST"]),
    Route("/api/admin/execclub/rofr", admin_rofr_list, methods=["GET"]),
    Route("/api/admin/execclub/rofr", admin_rofr_create, methods=["POST"]),
]
