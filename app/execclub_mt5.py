"""Executive Club MT5 link and the AI-trading gate.

Reuses the existing EA and MT5 connection-request flow unchanged: the member sends MT5 login details with
mt5_requests.py, an administrator provisions the connection key, the Companion EA reports to /api/ea/report.
This module only:

  * links one of the member's existing ea_accounts rows to their Executive Club membership (ec_accounts),
    after checking from the EA's own report that the account is LIVE and in USD (no demo, no other currency);
  * records observed equity snapshots (ec_equity_events) for the tier limit and the profit-share session gate;
  * imports closed deals (profit + commission + swap) into the profit-share ledger when the account is on Option B;
  * answers ai_trading_allowed(user, con, ea_account_id): the server-side gate used by AutoTrading, and
    credits.mt5_can_report gives Executive Club members the reporting exception so their EA can connect.
"""
import json
import math
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, credits, dbx, ea, execclub


_ea_ready = False


def db():
    global _ea_ready
    if not _ea_ready:
        ea.db().close()
        _ea_ready = True
    return execclub.db()


def _now() -> int:
    return int(time.time())


def _f(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def validate_live_usd(acc: dict) -> tuple:
    """(ok, reason). Only live MT5 accounts in US dollars may be linked to the Executive Club."""
    if not acc:
        return False, "The MT5 account has not reported yet. Connect it first, then link it."
    if str(acc.get("currency") or "").upper() != "USD":
        return False, "Only USD MT5 accounts can be linked to the Executive Club"
    if acc.get("demo") is not False:
        return False, "Only live MT5 accounts can be linked to the Executive Club"
    return True, ""


def _state_account(con, ea_account_id: int) -> dict:
    r = con.execute("SELECT state FROM ea_acct_state WHERE account_id=?", (ea_account_id,)).fetchone()
    if not r:
        return {}
    try:
        return (json.loads(r["state"]).get("account") or {})
    except (TypeError, ValueError):
        return {}


def _ea_row(con, ea_account_id: int):
    r = con.execute("SELECT * FROM ea_accounts WHERE id=?", (ea_account_id,)).fetchone()
    return dict(r) if r else None


def link_account(con, actor: dict, member_id: int, ea_account_id, now=None) -> dict:
    """Link one of the member's MT5 accounts. The EA must have reported it as live and in USD."""
    now = now or _now()
    m = execclub.member_by_id(con, member_id)
    if not m:
        raise HTTPException(404, "Member not found")
    if m["status"] not in ("approved", "active"):
        raise HTTPException(409, "Only an approved or active member can link an MT5 account")
    try:
        aid = int(ea_account_id)
    except (TypeError, ValueError):
        raise HTTPException(422, "ea_account_id must be a number")
    row = _ea_row(con, aid)
    if not row or row["user_id"] != m["user_id"]:
        raise HTTPException(404, "No such MT5 account for this member")
    acc = _state_account(con, aid)
    ok, why = validate_live_usd(acc)
    if not ok:
        raise HTTPException(422, why)
    execclub.require_accepted(con, m["user_id"], ["mt5_authorization"])
    existing = con.execute("SELECT * FROM ec_accounts WHERE ea_account_id=?", (aid,)).fetchone()
    if existing:
        if existing["status"] == "linked":
            raise HTTPException(409, "This MT5 account is already linked to the Executive Club")
        if existing["member_id"] != m["id"]:
            raise HTTPException(409, "This MT5 account is linked to another Executive Club member")
        con.execute("UPDATE ec_accounts SET status='linked', login=?, server=?, currency='USD', billing_mode=NULL, linked_at=?, "
                    "linked_by=?, billing_since=NULL, last_report_at=?, updated_at=? WHERE id=?",
                    (str(acc.get("login") or row.get("login") or ""), str(acc.get("server") or "")[:60], now, actor["id"], now, now, existing["id"]))
        eid = existing["id"]
    else:
        n = con.execute("SELECT COUNT(*) AS c FROM ec_accounts WHERE member_id=? AND status IN ('linked','invalid')", (m["id"],)).fetchone()["c"]
        if n >= ea.MAX_ACCOUNTS:
            raise HTTPException(409, f"You can link up to {ea.MAX_ACCOUNTS} MT5 accounts")
        eid = con.insert("INSERT INTO ec_accounts(member_id,user_id,ea_account_id,login,server,currency,status,linked_at,linked_by,"
                         "last_report_at,updated_at) VALUES(?,?,?,?,?,'USD','linked',?,?,?,?)",
                         (m["id"], m["user_id"], aid, str(acc.get("login") or row.get("login") or ""), str(acc.get("server") or "")[:60],
                          now, actor["id"], now, now))
    equity = _f(acc.get("equity"))
    if equity is not None:
        con.execute("INSERT INTO ec_equity_events(member_id,account_id,kind,observed_equity_cents,source,actor_id,created_at) "
                    "VALUES(?,?,'observed',?,'admin',?,?)", (m["id"], eid, int(round(equity * 100)), actor["id"], now))
    execclub.audit(con, actor["id"], "mt5_linked", f"member {m['id']} linked ea_account {aid}, login {acc.get('login')}",
                   user_id=m["user_id"], member_id=m["id"], now=now)
    return dict(con.execute("SELECT ec.*, ea.label AS ea_label FROM ec_accounts ec LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id "
                            "WHERE ec.id=?", (eid,)).fetchone())


def unlink_account(con, actor: dict, account_id: int, now=None) -> dict:
    now = now or _now()
    r = con.execute("SELECT * FROM ec_accounts WHERE id=?", (account_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Linked account not found")
    if r["status"] == "unlinked":
        raise HTTPException(409, "This account is already unlinked")
    con.execute("UPDATE ec_accounts SET status='unlinked', billing_mode=NULL, updated_at=? WHERE id=?", (now, account_id))
    execclub.audit(con, actor["id"], "mt5_unlinked", f"account {account_id}", user_id=r["user_id"], member_id=r["member_id"], now=now)
    return dict(con.execute("SELECT * FROM ec_accounts WHERE id=?", (account_id,)).fetchone())


def _account_public(con, a: dict) -> dict:
    d = {"id": a["id"], "ea_account_id": a["ea_account_id"], "login": a.get("login"), "server": a.get("server"),
         "currency": a.get("currency"), "status": a["status"], "billing_mode": a.get("billing_mode"),
         "linked_at": a["linked_at"], "billing_since": a.get("billing_since"), "last_report_at": a.get("last_report_at"),
         "label": a.get("ea_label")}
    return d


def _available_accounts(con, user_id: int) -> list:
    """The member's own MT5 connections that can be linked, with the live/USD check from the EA's last report."""
    rows = con.execute("SELECT a.id, a.label, a.login AS ea_login, s.state FROM ea_accounts a "
                       "LEFT JOIN ea_acct_state s ON s.account_id=a.id WHERE a.user_id=? ORDER BY a.id", (user_id,)).fetchall()
    linked = {r["ea_account_id"] for r in con.execute("SELECT ea_account_id FROM ec_accounts WHERE user_id=? AND status!='unlinked'", (user_id,)).fetchall()}
    out = []
    for r in rows:
        try:
            acc = (json.loads(r["state"]).get("account") or {}) if r["state"] else {}
        except (TypeError, ValueError):
            acc = {}
        ok, why = validate_live_usd(acc)
        is_linked = r["id"] in linked
        out.append({"ea_account_id": r["id"], "label": r["label"], "login": acc.get("login") or r["ea_login"],
                    "server": acc.get("server") or "", "currency": acc.get("currency"), "demo": acc.get("demo"),
                    "linked": is_linked, "eligible": ok and not is_linked,
                    "reason": "Already linked" if is_linked else ("" if ok else why)})
    return out


def _linked_accounts(con, member_id: int, ea_account_id=None) -> list:
    if ea_account_id is not None:
        rows = con.execute("SELECT ec.*, ea.label AS ea_label FROM ec_accounts ec LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id "
                           "WHERE ec.member_id=? AND ec.status='linked' AND ec.ea_account_id=?", (member_id, ea_account_id)).fetchall()
    else:
        rows = con.execute("SELECT ec.*, ea.label AS ea_label FROM ec_accounts ec LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id "
                           "WHERE ec.member_id=? AND ec.status='linked' ORDER BY ec.id", (member_id,)).fetchall()
    return [dict(r) for r in rows]


def _account_gate(con, member: dict, acct: dict, now: int) -> str:
    """'' when this linked account may trade now, otherwise the reason."""
    from . import execclub_billing
    acc = _state_account(con, acct["ea_account_id"])
    ok, why = validate_live_usd(acc)
    if not ok:
        return why
    tier = execclub.TIERS.get(member.get("tier"))
    if not tier:
        return "Your membership tier is not valid"
    approved = member.get("approved_equity_cents")
    observed = execclub_billing.observed_equity(con, acct["id"])
    if observed is not None and int(observed) > int(tier["max_cents"]):
        return f"Live equity is above the {tier['label']} maximum of ${tier['max_cents'] / 100:,.0f}. Reduce or withdraw the excess."
    mode = acct.get("billing_mode")
    if mode == "fee":
        if execclub_billing.active_fee_period(con, member["id"], now):
            return ""
        return "The quarterly AI fee is not active for this quarter."
    if mode == "share":
        due = con.execute("SELECT 1 FROM ec_ps_periods WHERE account_id=? AND status='due'", (acct["id"],)).fetchone()
        if due:
            return "Settle the open profit-share statement before a new session."
        if approved is None:
            return "Your approved operating equity has not been set."
        try:
            p = execclub_billing.ensure_period(con, acct, now, gate=True)
            con.commit()                       # keep the new session period (created_at/hwm_start) instead of rolling it back on close
        except HTTPException as e:
            return str(e.detail)
        if p["status"] != "open":
            return "The profit-share period for this quarter is closed."
        return ""
    return "Choose a billing option for this MT5 account."


def ai_gate(user: dict, con=None, ea_account_id=None, now=None) -> dict:
    now = now or _now()
    out = {"ok": False, "reason": "Not an Executive Club member", "member": None, "account": None}
    if con is None:
        with closing(db()) as c:
            return ai_gate(user, c, ea_account_id, now)
    m = execclub.member_by_user(con, user["id"])
    if not m:
        return out
    out["member"] = execclub.member_public(con, m, now)
    if not execclub.is_active(m, now):
        out["reason"] = "Executive Club membership is not active."
        return out
    accts = _linked_accounts(con, m["id"], ea_account_id)
    if not accts:
        out["reason"] = "Link a live USD MT5 account first."
        return out
    reasons = []
    for a in accts:
        why = _account_gate(con, m, a, now)
        if not why:
            out.update(ok=True, reason="", account=_account_public(con, a))
            return out
        reasons.append(why)
    out["reason"] = reasons[0] if reasons else "AI trading is not available."
    return out


def ai_trading_allowed(user: dict, con=None, ea_account_id=None, now=None) -> bool:
    """True only for an active Executive Club member with a linked live USD account, an active billing option,
    equity within the tier maximum and, for profit sharing, a session that may start (profits withdrawn to the
    approved operating equity first)."""
    try:
        return bool(ai_gate(user, con, ea_account_id, now)["ok"])
    except Exception as e:
        print(f"[execclub] ai gate failed: {type(e).__name__}", flush=True)
        return False


# ---------------------------------------------------------------- EA report hooks (called from ea.report)
def on_report(con, uid: int, aid: int, state: dict, now=None):
    """An EA reported. Keep the linked account's live/USD status and observed equity current. Never raises."""
    now = now or _now()
    global _ea_ready
    if not _ea_ready:                          # a report can arrive before any Executive Club call; the tables must exist first
        db().close()
        _ea_ready = True
    row = con.execute("SELECT * FROM ec_accounts WHERE ea_account_id=?", (aid,)).fetchone()
    if not row:
        return
    acc = state.get("account") or {}
    ok, _ = validate_live_usd(acc)
    status = "linked" if ok else "invalid"
    equity = _f(acc.get("equity"))
    con.execute("UPDATE ec_accounts SET status=?, login=COALESCE(NULLIF(?, ''), login), server=COALESCE(NULLIF(?, ''), server), "
                "currency=?, last_report_at=?, updated_at=? WHERE id=?",
                (status, str(acc.get("login") or "")[:40], str(acc.get("server") or "")[:60], str(acc.get("currency") or "")[:10],
                 now, now, row["id"]))
    if equity is not None and status == "linked":
        cents = int(round(equity * 100))
        last = con.execute("SELECT observed_equity_cents FROM ec_equity_events WHERE account_id=? AND kind='observed' "
                           "ORDER BY created_at DESC, id DESC LIMIT 1", (row["id"],)).fetchone()
        if not last or int(last["observed_equity_cents"] or 0) != cents:
            con.execute("INSERT INTO ec_equity_events(member_id,account_id,kind,observed_equity_cents,source,created_at) "
                        "VALUES(?,?,'observed',?,'ea',?)", (row["member_id"], row["id"], cents, now))
    con.commit()


def on_closed(uid: int, aid: int, closed: list, offset: int = 0, now=None) -> int:
    """Closed deals reported by the EA. Import them for an account on profit sharing. Never raises into the EA."""
    if not closed:
        return 0
    from . import execclub_billing
    try:
        with closing(db()) as con:
            row = con.execute("SELECT ec.*, ea.label AS ea_label FROM ec_accounts ec LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id "
                              "WHERE ec.ea_account_id=? AND ec.status='linked' AND ec.billing_mode='share'", (aid,)).fetchone()
            if not row:
                return 0
            acct = dict(row)
            m = execclub.member_by_id(con, acct["member_id"])
            if not execclub.is_active(m, now or _now()):
                return 0
            added = execclub_billing.import_closed(con, acct, closed, offset, now or _now())
            con.commit()
            return added
    except Exception as e:
        print(f"[execclub] profit-share import failed: {type(e).__name__}: {e}", flush=True)
        return 0


# ---------------------------------------------------------------- API
async def member_accounts(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = execclub.member_by_user(con, user["id"])
        if not m:
            return JSONResponse({"accounts": [], "gate": {"ok": False, "reason": "No membership"}})
        rows = con.execute("SELECT ec.*, ea.label AS ea_label FROM ec_accounts ec LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id "
                           "WHERE ec.member_id=? AND ec.status!='unlinked' ORDER BY ec.id", (m["id"],)).fetchall()
        out = []
        for r in rows:
            d = _account_public(con, dict(r))
            if d["status"] == "linked":
                d["gate"] = _account_gate(con, m, dict(r), _now())
            out.append(d)
        gate = ai_gate(user, con)
        return JSONResponse({"accounts": out, "available": _available_accounts(con, user["id"]), "gate": gate,
                             "can_report": execclub.can_report(user, con), "live_usd_only": True})


async def member_link(request):
    user = auth.require_user(request)
    d = await auth._json(request)
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = execclub.member_by_user(con, user["id"])
        if not m:
            raise HTTPException(404, "You need an Executive Club membership first")
        a = link_account(con, user, m["id"], d.get("ea_account_id"), _now())
        con.commit()
        return JSONResponse({"ok": True, "account": _account_public(con, a)})


async def member_unlink(request):
    user = auth.require_user(request)
    aid = request.path_params["aid"]
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        row = con.execute("SELECT * FROM ec_accounts WHERE id=?", (aid,)).fetchone()
        if not row or row["user_id"] != user["id"]:
            raise HTTPException(404, "Linked account not found")
        a = unlink_account(con, user, aid, _now())
        con.commit()
        return JSONResponse({"ok": True, "account_id": a["id"], "status": a["status"]})


def _admin_available(con) -> list:
    """Every MT5 connection of an approved or active member, with the live/USD check from the EA's last report."""
    rows = con.execute("SELECT a.id AS ea_account_id, a.label, a.login AS ea_login, a.user_id, u.email AS email, "
                       "m.id AS member_id, s.state, ec.status AS ec_status "
                       "FROM ea_accounts a JOIN users u ON u.id=a.user_id JOIN ec_members m ON m.user_id=a.user_id "
                       "LEFT JOIN ea_acct_state s ON s.account_id=a.id LEFT JOIN ec_accounts ec ON ec.ea_account_id=a.id "
                       "WHERE m.status IN ('approved','active') ORDER BY m.id, a.id LIMIT 500").fetchall()
    out = []
    for r in rows:
        try:
            acc = (json.loads(r["state"]).get("account") or {}) if r["state"] else {}
        except (TypeError, ValueError):
            acc = {}
        ok, why = validate_live_usd(acc)
        linked = r["ec_status"] == "linked"
        out.append({"member_id": r["member_id"], "email": r["email"], "ea_account_id": r["ea_account_id"],
                    "label": r["label"], "login": acc.get("login") or r["ea_login"], "server": acc.get("server") or "",
                    "currency": acc.get("currency"), "demo": acc.get("demo"), "linked": linked,
                    "eligible": ok and not linked, "reason": "Already linked" if linked else ("" if ok else why)})
    return out


async def admin_accounts(request):
    auth.require_admin(request)
    with closing(db()) as con:
        rows = con.execute("SELECT ec.*, ea.label AS ea_label, u.email AS email FROM ec_accounts ec "
                           "LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id LEFT JOIN users u ON u.id=ec.user_id "
                           "ORDER BY ec.id DESC LIMIT 100").fetchall()
        out = []
        for r in rows:
            d = _account_public(con, dict(r))
            d["email"] = r["email"]
            out.append(d)
        return JSONResponse({"accounts": out, "available": _admin_available(con)})


async def admin_link(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    with closing(db()) as con:
        mid = d.get("member_id")
        if mid in (None, ""):
            raise HTTPException(422, "member_id is required")
        try:
            mid = int(mid)
        except (TypeError, ValueError):
            raise HTTPException(422, "member_id must be a number")
        a = link_account(con, u, mid, d.get("ea_account_id"), _now())
        con.commit()
        return JSONResponse({"ok": True, "account": _account_public(con, a)})


async def admin_unlink(request):
    u = auth.require_admin(request)
    aid = request.path_params["aid"]
    with closing(db()) as con:
        a = unlink_account(con, u, aid, _now())
        con.commit()
        return JSONResponse({"ok": True, "account_id": a["id"], "status": a["status"]})


routes = [
    Route("/api/execclub/accounts", member_accounts, methods=["GET"]),
    Route("/api/execclub/accounts/link", member_link, methods=["POST"]),
    Route("/api/execclub/accounts/{aid:int}/unlink", member_unlink, methods=["POST"]),
    Route("/api/admin/execclub/accounts", admin_accounts, methods=["GET"]),
    Route("/api/admin/execclub/accounts/link", admin_link, methods=["POST"]),
    Route("/api/admin/execclub/accounts/{aid:int}/unlink", admin_unlink, methods=["POST"]),
]
