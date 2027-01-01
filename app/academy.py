"""WorldStreet Mastery Academy cohort (Dec 2026).

What it is: a partner training academy sends its students to TradeLens. Students sign up with an ordinary TradeLens invite code that the admin
generates for the Academy (Admin > Academy). That code only TAGS the new account as an Academy student; the account is otherwise a normal free
account. While the tag is active the student gets, on top of what every free account gets:
  * notifications (push and Telegram alerts): the same switch a Signals Plus plan turns on, for "notify" only;
  * 2 free signal opens per UTC day, taken before any paid signal is spent (a student who wants more still buys signals as usual);
  * at least 2 AI analyses per day (a free account already gets 3 by default, so this only guards the promise if that default is lowered).
What it does NOT give: MT5 connection, copy trading, auto-trading and every other feature that needs a plan. Those stay exactly as they are.

What it is NOT: nothing here depends on, records or rewards a Deriv sign-up, a Deriv link, Deriv tagging or Deriv commission. The Academy's Deriv and
enrolment links are plain links on the home page (static/index.html) with a disclosure. Nobody is told TradeLens has Deriv's approval.

Everything is additive: three new tables, no change to existing tables, and any error here falls back to the ordinary behaviour (no benefit)."""
import secrets
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, dbx

COHORT = "wma"
FREE_SIGNALS_PER_DAY = 2
MIN_ANALYSES_PER_DAY = 2
CODE_PREFIX = "WMA-"
MAX_CODES_AT_ONCE = 200

SCHEMA = """
    CREATE TABLE IF NOT EXISTS academy_invites(code TEXT PRIMARY KEY, cohort TEXT NOT NULL, label TEXT, created_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS academy_members(user_id INTEGER PRIMARY KEY, cohort TEXT NOT NULL, code TEXT, joined_at BIGINT NOT NULL,
        ended_at BIGINT, ended_by INTEGER, note TEXT);
    CREATE TABLE IF NOT EXISTS academy_free_signals(user_id INTEGER NOT NULL, signal_id BIGINT NOT NULL, day TEXT NOT NULL, created_at BIGINT NOT NULL,
        PRIMARY KEY(user_id, signal_id));
    CREATE INDEX IF NOT EXISTS ix_academy_free_day ON academy_free_signals(user_id, day)"""


def db():
    return dbx.connect("academy", SCHEMA)


def _now() -> int:
    return int(time.time())


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


# ---------------------------------------------------------------- the rules (used by auth, credits and signal_feed)
def is_member(uid) -> bool:
    """True while the account carries an active Academy tag. Any trouble reading it means False (no benefit, the safe default)."""
    try:
        with closing(db()) as con:
            r = con.execute("SELECT 1 FROM academy_members WHERE user_id=? AND ended_at IS NULL", (int(uid),)).fetchone()
        return bool(r)
    except Exception as e:
        print(f"[academy] could not read membership: {type(e).__name__}", flush=True)
        return False


def free_signals_used(uid) -> int:
    with closing(db()) as con:
        return con.execute("SELECT COUNT(*) AS c FROM academy_free_signals WHERE user_id=? AND day=?", (int(uid), _today())).fetchone()["c"]


def free_signals_left(uid) -> int:
    """Free signal opens still available today (0 for anyone who is not an active student)."""
    try:
        if not is_member(uid):
            return 0
        return max(0, FREE_SIGNALS_PER_DAY - free_signals_used(uid))
    except Exception as e:
        print(f"[academy] could not count free signals: {type(e).__name__}", flush=True)
        return 0


def take_free_signal(uid, signal_id) -> bool:
    """Uses one of today's free signal opens for this signal. True means the signal is free and no paid signal must be spent.
    Safe to call twice for the same signal (the second call is also True and takes nothing more)."""
    try:
        if not is_member(uid):
            return False
        with closing(db()) as con:
            if con.execute("SELECT 1 FROM academy_free_signals WHERE user_id=? AND signal_id=?", (int(uid), int(signal_id))).fetchone():
                return True
            used = con.execute("SELECT COUNT(*) AS c FROM academy_free_signals WHERE user_id=? AND day=?", (int(uid), _today())).fetchone()["c"]
            if used >= FREE_SIGNALS_PER_DAY:
                return False
            cur = con.execute("INSERT INTO academy_free_signals(user_id,signal_id,day,created_at) VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                              (int(uid), int(signal_id), _today(), _now()))
            con.commit()
            return True
    except Exception as e:
        print(f"[academy] could not take a free signal: {type(e).__name__}", flush=True)
        return False


def on_signup(uid: int, code: str):
    """Called right after an account is created with an invite code: tags it when the code is an Academy code."""
    code = (code or "").strip()
    if not code:
        return
    with closing(db()) as con:
        inv = con.execute("SELECT cohort FROM academy_invites WHERE code=?", (code,)).fetchone()
        if not inv:
            return
        con.execute("INSERT INTO academy_members(user_id,cohort,code,joined_at) VALUES(?,?,?,?) ON CONFLICT(user_id) DO NOTHING",
                    (int(uid), inv["cohort"], code, _now()))
        con.commit()


# ---------------------------------------------------------------- the member's own view (home page tile)
async def api_me(request):
    u = auth.require_user(request)
    member = await _to_thread(is_member, u["id"])
    out = {"member": member}
    if member:
        used = await _to_thread(free_signals_used, u["id"])
        out.update(free_signals={"limit": FREE_SIGNALS_PER_DAY, "used": min(used, FREE_SIGNALS_PER_DAY)},
                   analyses_per_day=max(auth.LIMITS.get(u["tier"], 0), MIN_ANALYSES_PER_DAY), notifications=True)
    return JSONResponse(out)


async def _to_thread(fn, *a):
    import asyncio
    return await asyncio.to_thread(fn, *a)


# ---------------------------------------------------------------- admin
def _codes_view(con):
    rows = con.execute("SELECT code,label,created_at FROM academy_invites ORDER BY created_at DESC, code").fetchall()
    return [dict(r) for r in rows]


def admin_snapshot() -> dict:
    with closing(db()) as con:
        members = [dict(r) for r in con.execute("SELECT * FROM academy_members ORDER BY joined_at DESC").fetchall()]
        codes = _codes_view(con)
    with closing(auth.db()) as con:
        emails = {r["id"]: r["email"] for r in con.execute("SELECT id,email FROM users").fetchall()}
        left = {r["code"]: r["uses_left"] for r in con.execute("SELECT code,uses_left FROM invites").fetchall()}
    day = _today()
    with closing(db()) as con:
        free = {r["user_id"]: r["c"] for r in con.execute("SELECT user_id, COUNT(*) AS c FROM academy_free_signals WHERE day=? GROUP BY user_id", (day,)).fetchall()}
    for m in members:
        m["email"] = emails.get(m["user_id"], "?")
        m["active"] = m["ended_at"] is None
        m["free_signals_today"] = free.get(m["user_id"], 0)
    for c in codes:
        c["uses_left"] = left.get(c["code"])
    return {"members": members, "codes": codes, "active": sum(1 for m in members if m["active"]),
            "limits": {"free_signals_per_day": FREE_SIGNALS_PER_DAY, "min_analyses_per_day": MIN_ANALYSES_PER_DAY}}


async def admin_list(request):
    auth.require_admin(request)
    return JSONResponse(await _to_thread(admin_snapshot))


def _make_codes(count: int, uses: int, label: str) -> list:
    out = []
    for _ in range(count):
        code = CODE_PREFIX + secrets.token_hex(4).upper()
        with closing(db()) as con:
            con.execute("INSERT INTO academy_invites(code,cohort,label,created_at) VALUES(?,?,?,?)", (code, COHORT, label, _now()))
            con.commit()
        with closing(auth.db()) as con:                      # an ordinary FREE invite: the Academy tag is what carries the benefits
            con.execute("INSERT INTO invites(code,tier,uses_left) VALUES(?,?,?)", (code, "free", uses))
            con.commit()
        out.append(code)
    return out


async def admin_codes(request):
    auth.require_admin(request)
    d = await auth._json(request)
    try:
        count, uses = int(d.get("count", 1)), int(d.get("uses", 1))
    except (TypeError, ValueError):
        raise HTTPException(422, "count and uses must be numbers")
    label = str(d.get("label") or "").strip()[:60]
    if not 1 <= count <= MAX_CODES_AT_ONCE or not 1 <= uses <= 1000:
        raise HTTPException(422, f"count 1 to {MAX_CODES_AT_ONCE}, uses 1 to 1000")
    return JSONResponse({"codes": await _to_thread(_make_codes, count, uses, label), "uses_each": uses})


def _set_active(admin_id: int, uid: int, active: bool, note: str = ""):
    with closing(db()) as con:
        if active:
            cur = con.execute("UPDATE academy_members SET ended_at=NULL, ended_by=NULL, note=? WHERE user_id=?", (note or None, uid))
        else:
            cur = con.execute("UPDATE academy_members SET ended_at=?, ended_by=?, note=? WHERE user_id=? AND ended_at IS NULL", (_now(), admin_id, note or None, uid))
        con.commit()
        return cur.rowcount


async def admin_end(request):
    me = auth.require_admin(request)
    if not await _to_thread(_set_active, me["id"], request.path_params["uid"], False):
        raise HTTPException(404, "That student is not an active Academy student")
    return JSONResponse({"ok": True})


async def admin_restore(request):
    me = auth.require_admin(request)
    if not await _to_thread(_set_active, me["id"], request.path_params["uid"], True):
        raise HTTPException(404, "No such Academy student")
    return JSONResponse({"ok": True})


def _add_by_email(email: str, admin_id: int):
    with closing(auth.db()) as con:
        u = con.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if not u:
        raise HTTPException(404, "No TradeLens account with that email")
    with closing(db()) as con:
        con.execute("INSERT INTO academy_members(user_id,cohort,code,joined_at,note) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(user_id) DO UPDATE SET ended_at=NULL, ended_by=NULL, note=excluded.note",
                    (u["id"], COHORT, None, _now(), f"added by admin {admin_id}"))
        con.commit()
    return u["id"]


async def admin_add(request):
    me = auth.require_admin(request)
    d = await auth._json(request)
    email = str(d.get("email", "")).strip().lower()
    if not auth.EMAIL_RE.match(email):
        raise HTTPException(422, "Enter a valid email")
    return JSONResponse({"ok": True, "user_id": await _to_thread(_add_by_email, email, me["id"])})


routes = [
    Route("/api/academy/me", api_me, methods=["GET"]),
    Route("/api/admin/academy", admin_list, methods=["GET"]),
    Route("/api/admin/academy/codes", admin_codes, methods=["POST"]),
    Route("/api/admin/academy/members", admin_add, methods=["POST"]),
    Route("/api/admin/academy/members/{uid:int}/end", admin_end, methods=["POST"]),
    Route("/api/admin/academy/members/{uid:int}/restore", admin_restore, methods=["POST"]),
]
