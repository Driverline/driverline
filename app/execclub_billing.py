"""Executive Club billing: the one-time registration fee, the 15% quarterly AI fee and profit sharing.

Money is stored in whole US cents. Nothing here touches signal credits, the wallet or subscriptions: every payment
is an ordinary billing order whose product is in credits.EC_CATALOG, and credits.grant_product calls grant() below
in the same database transaction (so the manual admin approval, NOWPayments, Naira and the admin pilot all work
with the same idempotent code).

Option A (quarterly fee): 15% of the approved equity at the start of the calendar quarter, paid upfront. The paid
period is ec_service_periods. When it ends nothing else changes: membership and MT5 links stay exactly as they are.

Option B (profit sharing): closed-deal profit, commission and swap are imported per MT5 account into
ec_ps_ledger (once per deal). TradeLens takes its tier share (50/40/30) only of realized net profit above the
high-water mark, after earlier losses are recovered. Each calendar quarter is a statement (ec_ps_periods); an
administrator records the settled amount with its reference. Options are mutually exclusive per account/period.
"""
import math
import secrets
import time
from contextlib import closing
from datetime import datetime, timezone

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, credits, dbx, execclub

QUARTER_FEE_PCT = 0.15
ADJUST_MAX_USD = 1_000_000


_ea_ready = False


def db():
    global _ea_ready
    if not _ea_ready:                          # statements join ea_accounts for the account label
        from . import ea
        ea.db().close()
        _ea_ready = True
    return execclub.db()


def _now() -> int:
    return int(time.time())


def _usd(cents):
    return None if cents is None else round(int(cents) / 100.0, 2)


def _to_cents(usd) -> int:
    return int(round(float(usd) * 100))


def quarter_bounds(ts: int) -> tuple[int, int]:
    """Start and end (Unix seconds, UTC) of the calendar quarter that contains ts."""
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    q = (dt.month - 1) // 3
    start = datetime(dt.year, q * 3 + 1, 1, tzinfo=timezone.utc)
    end = datetime(dt.year + 1, 1, 1, tzinfo=timezone.utc) if q == 3 else datetime(dt.year, q * 3 + 4, 1, tzinfo=timezone.utc)
    return int(start.timestamp()), int(end.timestamp())


def qfee_cents(equity_cents: int) -> int:
    return int(round(int(equity_cents) * QUARTER_FEE_PCT))


# ---------------------------------------------------------------- equity history and pricing
def approved_equity_at(con, member: dict, ts: int):
    """The approved equity in force at ts: the latest approval/adjustment at or before ts; for a member who
    joined inside the quarter, the first approved equity; otherwise the current value."""
    r = con.execute("SELECT approved_equity_cents FROM ec_equity_events WHERE member_id=? AND approved_equity_cents IS NOT NULL "
                    "AND created_at<=? ORDER BY created_at DESC, id DESC LIMIT 1", (member["id"], ts)).fetchone()
    if r:
        return int(r["approved_equity_cents"])
    r = con.execute("SELECT approved_equity_cents FROM ec_equity_events WHERE member_id=? AND approved_equity_cents IS NOT NULL "
                    "ORDER BY created_at ASC, id ASC LIMIT 1", (member["id"],)).fetchone()
    if r:
        return int(r["approved_equity_cents"])
    return None if member.get("approved_equity_cents") is None else int(member["approved_equity_cents"])


def _open_ps_exists(con, member_id: int) -> bool:
    return bool(con.execute("SELECT 1 FROM ec_ps_periods p JOIN ec_accounts a ON a.id=p.account_id "
                            "WHERE a.member_id=? AND a.status='linked' AND p.status IN ('open','due')", (member_id,)).fetchone())


def active_fee_period(con, member_id: int, now=None):
    now = now or _now()
    return con.execute("SELECT * FROM ec_service_periods WHERE member_id=? AND kind='quarterly' AND status='active' "
                       "AND starts_at<=? AND ends_at>? ORDER BY starts_at DESC LIMIT 1", (member_id, now, now)).fetchone()


OPTION_LABEL = {"fee": "Option A (quarterly AI fee)", "share": "Option B (profit sharing)"}
OPTION_TERMS = {"fee": "fee_billing", "share": "profit_share"}


def _member_option(con, member_id: int):
    """The one billing option locked to this member, if any: 'fee', 'share' or None.
    Option A and Option B are mutually exclusive. Accepting one option's terms, or choosing it on any linked
    account, locks the membership to that option, so the other option cannot be accepted, chosen or paid for."""
    rows = con.execute("SELECT billing_mode FROM ec_accounts WHERE member_id=? AND billing_mode IN ('fee','share')",
                       (member_id,)).fetchall()
    modes = {r["billing_mode"] for r in rows}
    if modes:
        return "fee" if "fee" in modes else "share"
    m = con.execute("SELECT user_id FROM ec_members WHERE id=?", (member_id,)).fetchone()
    if not m:
        return None
    acc = execclub.accepted_kinds(con, m["user_id"])
    if "profit_share" in acc and "fee_billing" not in acc:
        return "share"
    if "fee_billing" in acc and "profit_share" not in acc:
        return "fee"
    return None


def _price_for_member(con, member, product: str, now=None) -> float:
    now = now or _now()
    spec = credits.EC_CATALOG.get(product)
    if not spec or not spec.get("ec"):
        raise HTTPException(422, "Unknown product")
    if not member:
        raise HTTPException(409, "You need an Executive Club invitation and an approved application before you can pay")
    if product.startswith("ec_reg_"):
        tier = product[len("ec_reg_"):]
        if member["tier"] != tier:
            raise HTTPException(409, "This registration fee does not match your membership tier")
        if member["fee_paid_at"] or member["status"] == "active":
            raise HTTPException(409, "The registration fee has already been paid")
        if member["status"] != "approved":
            raise HTTPException(409, "The registration fee can be paid after an administrator approves your application")
        execclub.require_accepted(con, member["user_id"], list(execclub.REQUIRED_AT_APPLICATION))
        return float(execclub.TIERS[tier]["fee_usd"])
    if product == "ec_qfee":
        if not execclub.is_active(member, now):
            raise HTTPException(409, "Your Executive Club membership must be active before you can pay the quarterly AI fee.")
        if _member_option(con, member["id"]) == "share":
            raise HTTPException(409, "Profit sharing (Option B) is the billing option for this membership. Option A and Option B "
                                     "are mutually exclusive, so the quarterly AI fee cannot be paid.")
        if member["approved_equity_cents"] is None:
            raise HTTPException(409, "Your approved equity has not been set yet")
        qs, _ = quarter_bounds(now)
        if con.execute("SELECT 1 FROM ec_payments WHERE member_id=? AND kind='quarterly' AND period_start=?",
                       (member["id"], qs)).fetchone():
            raise HTTPException(409, "The quarterly AI fee is already paid for this quarter.")
        if _open_ps_exists(con, member["id"]):
            raise HTTPException(409, "A profit-share period is open for one of your accounts. Settle or close it before paying the quarterly fee.")
        execclub.require_accepted(con, member["user_id"], [*execclub.REQUIRED_AT_APPLICATION, "fee_billing"])
        eq = approved_equity_at(con, member, qs)
        if eq is None:
            raise HTTPException(409, "Your approved equity has not been set yet")
        return _usd(qfee_cents(eq))
    raise HTTPException(422, "Unknown Executive Club product")


def price_for(user: dict, product: str) -> float:
    """Server-side price for an Executive Club product (called by credits._price_fields)."""
    if not execclub.allowed(user):
        raise HTTPException(403, "The Executive Club is not open to you yet")
    with closing(db()) as con:
        m = execclub.member_by_user(con, user["id"])
        return _price_for_member(con, m, product, _now())


def check_orderable(user: dict, product: str):
    """Called by credits.check_orderable for every EC product before an order is created."""
    if not execclub.allowed(user):
        raise HTTPException(403, "The Executive Club is not open to you yet")
    now = _now()
    with closing(db()) as con:
        m = execclub.member_by_user(con, user["id"])
        _price_for_member(con, m, product, now)                 # also enforces the tier, status and agreements
        qs, _ = quarter_bounds(now)
        if product == "ec_qfee":
            # an unpaid order from an earlier quarter can never be approved at this quarter's price
            con.execute("UPDATE billing_orders SET status='expired' WHERE user_id=? AND product=? AND status='pending' AND created_at<?",
                        (user["id"], product, qs))
            con.commit()
            open_row = con.execute("SELECT 1 FROM billing_orders WHERE user_id=? AND product=? AND status IN ('pending','submitted','confirming','review') "
                                   "AND created_at>=?", (user["id"], product, qs)).fetchone()
        else:
            open_row = con.execute("SELECT 1 FROM billing_orders WHERE user_id=? AND product=? AND status IN ('pending','submitted','confirming','review')",
                                   (user["id"], product)).fetchone()
        if open_row:
            raise HTTPException(409, "You already have an open order for this payment. Complete it or cancel it first.")


def registration_options(user: dict) -> list:
    """The three Executive Club registration buttons for the Billing page. Each one is available only when this member
    is approved for that tier and can pay it now (agreements accepted, fee not paid, no other blocking rule). The Club is
    not shown at all while it is closed to this member."""
    if not execclub.allowed(user):
        return []
    out = []
    with closing(db()) as con:
        m = execclub.member_by_user(con, user["id"])
        for tier in ("executive", "elite", "sovereign"):
            key, label = f"ec_reg_{tier}", execclub.TIERS[tier]["label"]
            item = {"key": key, "tier": tier, "label": f"Executive Club registration - {label}",
                    "usd": float(execclub.TIERS[tier]["fee_usd"]), "available": False, "note": ""}
            if not m:
                item["note"] = "Available after TradeLens approves your Executive Club application for this tier."
            elif m["tier"] != tier:
                mine = (execclub.TIERS.get(m["tier"]) or {}).get("label", m["tier"] or "another")
                item["note"] = f"Your application is for the {mine} tier."
            elif m["fee_paid_at"] or m["status"] == "active":
                item["note"] = "The registration fee is already paid."
            elif m["status"] != "approved":
                item["note"] = "Available after TradeLens approves your application for this tier."
            else:
                try:
                    _price_for_member(con, m, key, _now())
                    item["available"] = True
                except HTTPException as e:
                    item["note"] = str(e.detail)
            out.append(item)
    return out


def quarterly_fee_option(user: dict):
    """The quarterly AI fee row for the Billing page, when the member has an active membership and the fee is due.
    It is hidden when the membership uses Option B (profit sharing) or the fee is already paid for this quarter."""
    if not execclub.allowed(user):
        return None
    now = _now()
    with closing(db()) as con:
        m = execclub.member_by_user(con, user["id"])
        if not m or not execclub.is_active(m, now):
            return None
        if _member_option(con, m["id"]) == "share":
            return None
        if active_fee_period(con, m["id"], now):
            return None
        qs, _ = quarter_bounds(now)
        if con.execute("SELECT 1 FROM ec_payments WHERE member_id=? AND kind='quarterly' AND period_start=?",
                       (m["id"], qs)).fetchone():
            return None
        item = {"key": "ec_qfee", "label": "Executive Club quarterly AI fee", "usd": None, "available": False, "note": ""}
        try:
            item["usd"] = _price_for_member(con, m, "ec_qfee", now)
            item["available"] = True
        except HTTPException as e:
            item["note"] = str(e.detail)
        return item


# ---------------------------------------------------------------- registration fee and quarterly fee grants
def _activate_after_fee(con, m: dict, now: int):
    con.execute("UPDATE ec_members SET fee_paid_at=?, fee_expires_at=?, status='active', activated_at=?, updated_at=? WHERE id=?",
                (now, now + execclub.FEE_YEAR, now, now, m["id"]))


def record_fee_offline(con, member_id: int, actor: dict, reference, note="") -> dict:
    """An administrator records a registration fee received outside the online checkout. One per member only."""
    ref = str(reference or "").strip()
    if not 3 <= len(ref) <= 120:
        raise HTTPException(422, "Enter the payment reference (3 to 120 characters)")
    now = _now()
    m = execclub.member_by_id(con, member_id)
    if not m:
        raise HTTPException(404, "Member not found")
    if m["fee_paid_at"] or m["status"] == "active":
        raise HTTPException(409, "The registration fee has already been paid")
    if m["status"] != "approved" or m["tier"] not in execclub.TIERS:
        raise HTTPException(409, "Only an approved application can pay the registration fee")
    execclub.require_accepted(con, m["user_id"], list(execclub.REQUIRED_AT_APPLICATION))
    amount = int(execclub.TIERS[m["tier"]]["fee_usd"]) * 100
    try:
        pid = con.insert("INSERT INTO ec_payments(member_id,user_id,kind,product,order_id,ref,amount_cents,method,admin_id,created_at) "
                         "VALUES(?,?,'registration',?,NULL,?,?,'offline',?,?)",
                         (m["id"], m["user_id"], f"ec_reg_{m['tier']}", ref, amount, actor["id"], now))
    except Exception as e:
        if dbx.is_duplicate(e):
            con.raw.rollback()
            raise HTTPException(409, "The registration fee has already been paid")
        raise
    _activate_after_fee(con, m, now)
    execclub.audit(con, actor["id"], "registration_fee_offline", f"ref {ref}, {_usd(amount)} usd, tier {m['tier']}",
                   user_id=m["user_id"], member_id=m["id"], now=now)
    return {"id": pid, "member_id": m["id"], "kind": "registration", "ref": ref, "amount_usd": _usd(amount), "method": "offline",
            "created_at": now}


def grant(con, uid: int, product: str, order_id: int, ref: str, admin_id=None) -> bool:
    """Give a paid Executive Club order what it buys. Does NOT commit. False means this order was already granted."""
    spec = credits.EC_CATALOG.get(product)
    if not spec or not spec.get("ec"):
        return False
    row = con.execute("SELECT amount_usd, product, user_id, method, created_at FROM billing_orders WHERE id=?", (order_id,)).fetchone()
    if not row or row["user_id"] != uid or row["product"] != product:
        raise HTTPException(409, "This order does not match the Executive Club payment")
    m = execclub.member_by_user(con, uid)
    if not m:
        raise HTTPException(409, "No Executive Club membership exists for this account")
    amount_cents = _to_cents(row["amount_usd"])
    method = str(row["method"] or "online")[:30]
    now = _now()
    if product.startswith("ec_reg_"):
        tier = product[len("ec_reg_"):]
        if tier not in execclub.TIERS or m["tier"] != tier:
            raise HTTPException(409, "This registration fee does not match the membership tier")
        if m["fee_paid_at"] or m["status"] == "active":
            raise HTTPException(409, "The registration fee has already been paid")
        if m["status"] != "approved":
            raise HTTPException(409, "The registration fee can only be paid for an approved application")
        expected = int(execclub.TIERS[tier]["fee_usd"]) * 100
        if amount_cents != expected:
            raise HTTPException(409, "The order amount does not match the registration fee")
        try:
            pid = con.insert("INSERT INTO ec_payments(member_id,user_id,kind,product,order_id,ref,amount_cents,method,admin_id,created_at) "
                             "VALUES(?,?,'registration',?,?,?,?,?,?,?)",
                             (m["id"], uid, product, order_id, str(ref or "")[:80], amount_cents, method, admin_id, now))
        except Exception as e:
            if dbx.is_duplicate(e):
                con.raw.rollback()
                return False
            raise
        _activate_after_fee(con, m, now)
        execclub.audit(con, admin_id, "registration_fee_paid", f"order {order_id}, {_usd(amount_cents)} usd, tier {tier}",
                       user_id=uid, member_id=m["id"], now=now)
        return True
    if product == "ec_qfee":
        if not execclub.is_active(m, now):
            raise HTTPException(409, "The membership must be active to pay the quarterly AI fee")
        if _member_option(con, m["id"]) == "share":
            raise HTTPException(409, "Profit sharing (Option B) is the billing option for this membership. Option A and Option B "
                                     "are mutually exclusive, so the quarterly AI fee cannot be paid.")
        if m["approved_equity_cents"] is None:
            raise HTTPException(409, "Approved equity is not set")
        execclub.require_accepted(con, uid, [*execclub.REQUIRED_AT_APPLICATION, "fee_billing"])
        qs, qe = quarter_bounds(now)
        if int(row["created_at"] or 0) < qs:
            raise HTTPException(409, "This order was created for an earlier quarter. Please create a new order for this quarter.")
        if con.execute("SELECT 1 FROM ec_payments WHERE member_id=? AND kind='quarterly' AND period_start=?",
                       (m["id"], qs)).fetchone():
            raise HTTPException(409, "The quarterly AI fee is already paid for this quarter")
        if _open_ps_exists(con, m["id"]):
            raise HTTPException(409, "A profit-share period is open. Close it before paying the quarterly fee.")
        expected = qfee_cents(approved_equity_at(con, m, qs))
        if amount_cents != expected:
            raise HTTPException(409, "The quarterly fee amount is out of date. Please create a new order.")
        try:
            pid = con.insert("INSERT INTO ec_payments(member_id,user_id,kind,product,order_id,ref,amount_cents,method,period_start,created_at) "
                             "VALUES(?,?,'quarterly',?,?,?,?,?,?,?)",
                             (m["id"], uid, product, order_id, str(ref or "")[:80], amount_cents, method, qs, now))
            con.insert("INSERT INTO ec_service_periods(member_id,user_id,account_id,kind,starts_at,ends_at,fee_cents,status,order_id,created_at) "
                       "VALUES(?,?,NULL,'quarterly',?,?,?,'active',?,?)", (m["id"], uid, qs, qe, amount_cents, order_id, now))
        except Exception as e:
            if dbx.is_duplicate(e):
                con.raw.rollback()
                return False
            raise
        con.execute("UPDATE ec_payments SET period_id=(SELECT id FROM ec_service_periods WHERE member_id=? AND kind='quarterly' AND starts_at=?) "
                    "WHERE id=?", (m["id"], qs, pid))
        execclub.audit(con, admin_id, "quarterly_fee_paid", f"order {order_id}, {_usd(amount_cents)} usd for quarter starting {qs}, period {pid}",
                       user_id=uid, member_id=m["id"], now=now)
        return True
    raise HTTPException(422, "Unknown Executive Club product")


# ---------------------------------------------------------------- profit sharing: high-water mark, ledger, statements
def _member_pct(con, account: dict) -> float:
    m = execclub.member_by_id(con, account["member_id"])
    t = execclub.TIERS.get((m or {}).get("tier"))
    return float(t["member_pct"]) if t else 0.5


def _hwm(con, account: dict, now=None):
    r = con.execute("SELECT * FROM ec_highwater WHERE account_id=?", (account["id"],)).fetchone()
    if r:
        return dict(r)
    hwm = 0
    con.execute("INSERT INTO ec_highwater(account_id,member_id,hwm_cents,updated_at) VALUES(?,?,?,?) ON CONFLICT(account_id) DO NOTHING",
                (account["id"], account["member_id"], hwm, now or _now()))
    return {"account_id": account["id"], "member_id": account["member_id"], "hwm_cents": hwm}


def _observed_equity(con, account_id: int):
    r = con.execute("SELECT observed_equity_cents FROM ec_equity_events WHERE account_id=? AND kind='observed' "
                    "AND observed_equity_cents IS NOT NULL ORDER BY created_at DESC, id DESC LIMIT 1", (account_id,)).fetchone()
    return int(r["observed_equity_cents"]) if r else None


def observed_equity(con, account_id: int):
    return _observed_equity(con, account_id)


def _ensure_ps_period(con, account: dict, ts: int, now=None, gate: bool = False) -> dict:
    now = now or _now()
    qs, qe = quarter_bounds(ts)
    r = con.execute("SELECT * FROM ec_ps_periods WHERE account_id=? AND starts_at=?", (account["id"], qs)).fetchone()
    if r:
        return dict(r)
    m = execclub.member_by_id(con, account["member_id"]) or {}
    approved = m.get("approved_equity_cents")
    observed = _observed_equity(con, account["id"])
    if gate and approved is not None and observed is not None and observed > int(approved):
        raise HTTPException(409, "Profits above your approved operating equity must be withdrawn before a new profit-share period can start.")
    pct = _member_pct(con, account)
    hwm = _hwm(con, account, now)["hwm_cents"]
    try:
        pid = con.insert("INSERT INTO ec_ps_periods(account_id,member_id,starts_at,ends_at,status,start_equity_cents,hwm_start_cents,"
                         "firm_pct,member_pct,created_at,updated_at) VALUES(?,?,?,?,'open',?,?,?,?,?,?)",
                         (account["id"], account["member_id"], qs, qe, observed if observed is not None else approved, hwm,
                          1.0 - pct, pct, now, now))
    except Exception as e:
        if dbx.is_duplicate(e):
            con.raw.rollback()
            return dict(con.execute("SELECT * FROM ec_ps_periods WHERE account_id=? AND starts_at=?", (account["id"], qs)).fetchone())
        raise
    return dict(con.execute("SELECT * FROM ec_ps_periods WHERE id=?", (pid,)).fetchone())


def ensure_period(con, account: dict, now=None, gate: bool = False) -> dict:
    return _ensure_ps_period(con, account, now or _now(), now, gate)


def import_closed(con, account: dict, deals: list, offset: int = 0, now=None) -> int:
    """Import closed MT5 deals into the profit-share ledger, once per deal. Does NOT commit. Returns rows added.

    Net = profit + commission + swap. Deals closed before the account started profit-share billing (or before it
    was linked) are ignored, so trades from another billing option or another period never count."""
    now = now or _now()
    if account.get("billing_mode") != "share" or account.get("status") != "linked":
        return 0
    since = max(int(account.get("linked_at") or 0), int(account.get("billing_since") or account.get("linked_at") or 0))
    added = 0
    for d in deals or []:
        if not isinstance(d, dict):
            continue
        try:
            raw_id = d["id"] if d.get("id") not in (None, "") else d["ticket"]
            deal_id = str(int(raw_id))
            closed_ts = int(d.get("closed")) - int(offset or 0)
            profit, comm, swap = float(d.get("profit") or 0), float(d.get("commission") or 0), float(d.get("swap") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(x) for x in (profit, comm, swap)):
            continue
        if closed_ts < since:
            continue
        pc, cc, sc = int(round(profit * 100)), int(round(comm * 100)), int(round(swap * 100))
        net = pc + cc + sc
        cur = con.execute("INSERT INTO ec_ps_ledger(account_id,member_id,deal_id,kind,symbol,profit_cents,commission_cents,swap_cents,"
                          "net_cents,closed_at,created_at) VALUES(?,?,?,'trade',?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                          (account["id"], account["member_id"], deal_id, str(d.get("symbol") or "")[:40], pc, cc, sc, net, closed_ts, now))
        if cur.rowcount == 1:
            added += 1
            _ensure_ps_period(con, account, closed_ts, now, gate=False)
    return added


def record_adjustment(con, account: dict, actor: dict, kind: str, amount_cents: int, note: str, now=None) -> dict:
    """Admin ledger entry. kind 'withdrawal' records profit taken out of the broker account: it lowers the
    high-water mark to match, so the next profits start again above the withdrawn amount. kind 'adjustment'
    adds (+) or removes (-) a realized correction."""
    now = now or _now()
    if kind not in ("adjustment", "withdrawal"):
        raise HTTPException(422, "kind must be adjustment or withdrawal")
    if kind == "withdrawal" and amount_cents <= 0:
        raise HTTPException(422, "A withdrawal must be a positive amount")
    if amount_cents == 0:
        raise HTTPException(422, "Enter a non-zero amount in US dollars")
    note = str(note or "").strip()
    if len(note) < 3:
        raise HTTPException(422, "Write a note saying why")
    delta = -abs(int(amount_cents)) if kind == "withdrawal" else int(amount_cents)
    deal_id = ("wd-" if kind == "withdrawal" else "adj-") + secrets.token_hex(6)
    lid = con.insert("INSERT INTO ec_ps_ledger(account_id,member_id,deal_id,kind,symbol,profit_cents,commission_cents,swap_cents,"
                     "net_cents,closed_at,note,admin_id,created_at) VALUES(?,?,?,?,NULL,0,0,0,?,?,?,?,?)",
                     (account["id"], account["member_id"], deal_id, kind, delta, now, note[:200], actor["id"], now))
    h = _hwm(con, account, now)
    total = con.execute("SELECT COALESCE(SUM(net_cents),0) AS s FROM ec_ps_ledger WHERE account_id=?", (account["id"],)).fetchone()["s"]
    hwm = int(h["hwm_cents"])
    if kind == "withdrawal" and total < hwm:
        hwm = max(0, int(total))
        con.execute("UPDATE ec_highwater SET hwm_cents=?, updated_at=? WHERE account_id=?", (hwm, now, account["id"]))
    execclub.audit(con, actor["id"], f"ps_{kind}", f"account {account['id']}, {_usd(delta)} usd, note: {note[:150]}",
                   user_id=account["user_id"], member_id=account["member_id"], now=now)
    return {"id": lid, "account_id": account["id"], "kind": kind, "net_usd": _usd(delta), "member_pct": _member_pct(con, account),
            "total_realized_net_usd": _usd(int(total)), "hwm_usd": _usd(hwm)}


def period_view(p: dict, account: dict | None = None) -> dict:
    d = {"id": p["id"], "account_id": p["account_id"], "member_id": p["member_id"],
         "starts_at": p["starts_at"], "ends_at": p["ends_at"], "status": p["status"],
         "start_equity_usd": _usd(p.get("start_equity_cents")),
         "realized_net_usd": _usd(p.get("realized_net_cents")),
         "eligible_profit_usd": _usd(p.get("eligible_profit_cents")),
         "firm_share_usd": _usd(p.get("firm_share_cents")),
         "member_share_usd": _usd(p.get("member_share_cents")),
         "hwm_start_usd": _usd(p.get("hwm_start_cents")), "hwm_end_usd": _usd(p.get("hwm_end_cents")),
         "firm_pct": p.get("firm_pct"), "member_pct": p.get("member_pct"),
         "settled_at": p.get("settled_at"), "reference": p.get("reference"), "note": p.get("note") or ""}
    if account:
        d.update(account_id=account["id"], account_ea_id=account.get("ea_account_id"), login=account.get("login"),
                 server=account.get("server"), label=account.get("ea_label"))
    return d


def _period_rows(con, where: str, args: tuple, limit: int = 100) -> list:
    return [dict(r) for r in con.execute(
        "SELECT p.*, a.ea_account_id AS ea_account_id, a.login AS login, a.server AS server, ea.label AS ea_label "
        "FROM ec_ps_periods p JOIN ec_accounts a ON a.id=p.account_id LEFT JOIN ea_accounts ea ON ea.id=a.ea_account_id "
        f"WHERE {where} ORDER BY p.starts_at DESC, p.id DESC LIMIT {int(limit)}", args).fetchall()]


def close_period(con, period_id: int, actor=None, now=None) -> dict:
    """Close one profit-share period and produce its statement. Eligible profit = realized net above the high-water
    mark, after all earlier losses are recovered. The TradeLens share is taken only from that eligible profit."""
    now = now or _now()
    p = con.execute("SELECT * FROM ec_ps_periods WHERE id=?", (period_id,)).fetchone()
    if not p:
        raise HTTPException(404, "Statement period not found")
    if p["status"] != "open":
        raise HTTPException(409, f"This period is already {p['status']}")
    acct = con.execute("SELECT * FROM ec_accounts WHERE id=?", (p["account_id"],)).fetchone()
    if not acct:
        raise HTTPException(404, "Linked account not found")
    acct = dict(acct)
    if con.execute("SELECT 1 FROM ec_ps_periods WHERE account_id=? AND starts_at<? AND status='open'",
                   (p["account_id"], p["starts_at"])).fetchone():
        raise HTTPException(409, "Close the earlier statement periods for this account first")
    realized = int(con.execute("SELECT COALESCE(SUM(net_cents),0) AS s FROM ec_ps_ledger WHERE account_id=? AND closed_at>=? AND closed_at<?",
                               (p["account_id"], p["starts_at"], p["ends_at"])).fetchone()["s"])
    total = int(con.execute("SELECT COALESCE(SUM(net_cents),0) AS s FROM ec_ps_ledger WHERE account_id=? AND closed_at<?",
                            (p["account_id"], p["ends_at"])).fetchone()["s"])
    hwm = int(_hwm(con, acct, now)["hwm_cents"])
    eligible = max(0, total - hwm)
    member_pct = float(p["member_pct"] if p["member_pct"] is not None else _member_pct(con, acct))
    firm_pct = float(p["firm_pct"] if p["firm_pct"] is not None else 1.0 - member_pct)
    firm_share = int(round(eligible * firm_pct))
    member_share = eligible - firm_share
    hwm_end = max(hwm, total) if eligible > 0 else hwm
    status = "due" if firm_share > 0 else "settled"
    con.execute("UPDATE ec_ps_periods SET status=?, realized_net_cents=?, eligible_profit_cents=?, firm_share_cents=?, member_share_cents=?, "
                "hwm_start_cents=?, hwm_end_cents=?, firm_pct=?, member_pct=?, settled_at=?, settled_by=?, updated_at=? WHERE id=? AND status='open'",
                (status, realized, eligible, firm_share, member_share, hwm, hwm_end, firm_pct, member_pct,
                 now if status == "settled" else None, actor["id"] if (status == "settled" and actor) else None, now, period_id))
    if eligible > 0:
        con.execute("UPDATE ec_highwater SET hwm_cents=?, updated_at=? WHERE account_id=?", (hwm_end, now, acct["id"]))
    execclub.audit(con, actor["id"] if actor else None, "ps_period_closed",
                   f"period {period_id}, net {_usd(realized)}, eligible {_usd(eligible)}, firm {_usd(firm_share)}",
                   user_id=acct["user_id"], member_id=acct["member_id"], now=now)
    row = con.execute("SELECT * FROM ec_ps_periods WHERE id=?", (period_id,)).fetchone()
    return period_view(dict(row), acct)


def settle_period(con, period_id: int, actor: dict, reference, note="", now=None) -> dict:
    now = now or _now()
    ref = str(reference or "").strip()
    if not 3 <= len(ref) <= 120:
        raise HTTPException(422, "Enter the settlement reference (3 to 120 characters)")
    p = con.execute("SELECT * FROM ec_ps_periods WHERE id=?", (period_id,)).fetchone()
    if not p:
        raise HTTPException(404, "Statement not found")
    if p["status"] == "open":
        raise HTTPException(409, "Close the statement before recording its settlement")
    if p["status"] != "due":
        raise HTTPException(409, "This statement does not await a settlement")
    cur = con.execute("UPDATE ec_ps_periods SET status='settled', settled_at=?, settled_by=?, reference=?, note=?, updated_at=? "
                      "WHERE id=? AND status='due'", (now, actor["id"], ref, str(note or "").strip()[:200], now, period_id))
    if cur.rowcount != 1:
        raise HTTPException(409, "This statement was already settled")
    row = con.execute("SELECT * FROM ec_ps_periods WHERE id=?", (period_id,)).fetchone()
    acct = con.execute("SELECT * FROM ec_accounts WHERE id=?", (p["account_id"],)).fetchone()
    execclub.audit(con, actor["id"], "ps_statement_settled", f"period {period_id}, ref {ref}, firm share {_usd(p['firm_share_cents'])} usd",
                   user_id=acct["user_id"] if acct else None, member_id=p["member_id"], now=now)
    return period_view(dict(row), dict(acct) if acct else None)


def close_due(con, actor=None, now=None) -> dict:
    """Close every profit-share period whose quarter has ended, and mark ended quarterly fee periods expired.
    Expiring a quarterly fee period changes nothing about the membership or the MT5 links."""
    now = now or _now()
    due = [dict(r) for r in con.execute("SELECT id FROM ec_ps_periods WHERE status='open' AND ends_at<=? ORDER BY ends_at, id", (now,)).fetchall()]
    closed = []
    for r in due:
        try:
            closed.append(close_period(con, r["id"], actor, now))
        except HTTPException:
            continue
    cur = con.execute("UPDATE ec_service_periods SET status='expired' WHERE status='active' AND ends_at<=?", (now,))
    return {"closed": closed, "closed_n": len(closed), "fee_periods_expired": cur.rowcount}


# ---------------------------------------------------------------- choosing the billing option
def get_account(con, user: dict, account_id) -> dict:
    try:
        aid = int(account_id)
    except (TypeError, ValueError):
        raise HTTPException(422, "account_id must be a number")
    m = execclub.member_by_user(con, user["id"])
    if not m:
        raise HTTPException(404, "No Executive Club membership")
    r = con.execute("SELECT * FROM ec_accounts WHERE id=? AND member_id=?", (aid, m["id"])).fetchone()
    if not r:
        raise HTTPException(404, "Linked account not found")
    return dict(r)


def set_option(con, user: dict, account_id, mode: str, now=None) -> dict:
    """Choose Option A ('fee') or Option B ('share') for one linked account. The two options are mutually exclusive:
    a member accepts the terms of one option, uses it on any linked account, and cannot switch to the other."""
    now = now or _now()
    if mode not in ("fee", "share"):
        raise HTTPException(422, "mode must be fee (quarterly fee) or share (profit sharing)")
    m = execclub.member_by_user(con, user["id"])
    if not execclub.is_active(m, now):
        raise HTTPException(403, "An active Executive Club membership is required")
    acct = get_account(con, user, account_id)
    if acct["status"] != "linked":
        raise HTTPException(409, "Only a linked live USD account can choose a billing option")
    other = "share" if mode == "fee" else "fee"
    if OPTION_TERMS[other] in execclub.accepted_kinds(con, user["id"]):
        raise HTTPException(409, f"You accepted the {OPTION_LABEL[other]} terms. Option A and Option B are mutually exclusive: "
                                 f"a member can accept and use only one of them.")
    locked = _member_option(con, m["id"])
    if locked and locked != mode:
        raise HTTPException(409, f"This membership uses {OPTION_LABEL[locked]}. Option A and Option B are mutually exclusive: "
                                 f"a member can use only one option.")
    execclub.require_accepted(con, user["id"], [*execclub.REQUIRED_AT_APPLICATION, OPTION_TERMS[mode]])
    if mode == "fee":
        p = con.execute("SELECT * FROM ec_ps_periods WHERE account_id=? AND status IN ('open','due') ORDER BY starts_at DESC LIMIT 1",
                        (acct["id"],)).fetchone()
        if p:
            if p["status"] == "due":
                raise HTTPException(409, "Settle the open profit-share statement before switching to the quarterly fee")
            raise HTTPException(409, "Profit sharing is active for this account this quarter. You can switch at the next period.")
    else:
        fee = active_fee_period(con, m["id"], now)
        if fee:
            raise HTTPException(409, "The quarterly AI fee is already paid for this quarter. You can choose profit sharing next quarter.")
    since = acct.get("billing_since")
    if acct.get("billing_mode") != mode or since is None:
        since = now
    con.execute("UPDATE ec_accounts SET billing_mode=?, billing_since=?, updated_at=? WHERE id=?", (mode, since, now, acct["id"]))
    execclub.audit(con, user["id"], "billing_option", f"account {acct['id']} -> {mode}", user_id=user["id"], member_id=m["id"], now=now)
    return dict(con.execute("SELECT * FROM ec_accounts WHERE id=?", (acct["id"],)).fetchone())


# ---------------------------------------------------------------- views
def _account_public(con, a: dict) -> dict:
    return {"id": a["id"], "ea_account_id": a["ea_account_id"], "login": a.get("login"), "server": a.get("server"),
            "currency": a.get("currency"), "status": a["status"], "billing_mode": a.get("billing_mode"),
            "linked_at": a["linked_at"], "billing_since": a.get("billing_since"), "last_report_at": a.get("last_report_at"),
            "label": a.get("ea_label")}


def accounts_public(con, member_id: int) -> list:
    rows = con.execute("SELECT ec.*, ea.label AS ea_label FROM ec_accounts ec LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id "
                       "WHERE ec.member_id=? ORDER BY ec.id", (member_id,)).fetchall()
    return [_account_public(con, dict(r)) for r in rows]


def billing_view(con, user: dict) -> dict:
    m = execclub.member_by_user(con, user["id"])
    if not m:
        return {"member": None, "accounts": [], "payments": [], "service_periods": [], "ps_periods": [], "quotes": {}}
    now = _now()
    accounts = accounts_public(con, m["id"])
    payments = [{"id": r["id"], "kind": r["kind"], "product": r["product"], "ref": r["ref"], "amount_usd": _usd(r["amount_cents"]),
                 "method": r["method"], "order_id": r["order_id"], "period_start": r["period_start"], "created_at": r["created_at"]}
                for r in con.execute("SELECT * FROM ec_payments WHERE member_id=? ORDER BY id DESC LIMIT 40", (m["id"],)).fetchall()]
    periods = [{"id": r["id"], "kind": r["kind"], "starts_at": r["starts_at"], "ends_at": r["ends_at"], "fee_usd": _usd(r["fee_cents"]),
                "status": r["status"], "order_id": r["order_id"], "created_at": r["created_at"]}
               for r in con.execute("SELECT * FROM ec_service_periods WHERE member_id=? ORDER BY starts_at DESC LIMIT 12", (m["id"],)).fetchall()]
    ps = [period_view(dict(p)) for p in _period_rows(con, "p.member_id=?", (m["id"],), 30)]
    quotes = {}
    for key in (f"ec_reg_{m['tier']}", "ec_qfee"):
        try:
            quotes[key] = _price_for_member(con, m, key, now)
        except HTTPException:
            quotes[key] = None
    return {"member": execclub.member_public(con, m, now), "accounts": accounts, "payments": payments,
            "service_periods": periods, "ps_periods": ps, "quotes": quotes,
            "fee_active": bool(active_fee_period(con, m["id"], now)), "option": _member_option(con, m["id"]),
            "disclosure": "No return is guaranteed. Option A: 15% of approved equity at the start of the quarter, paid upfront. "
                          "Option B: TradeLens share of realized net profit above the high-water mark, after earlier losses are recovered."}


# ---------------------------------------------------------------- member API
async def member_billing(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        return JSONResponse(billing_view(con, user))


async def member_option(request):
    user = auth.require_user(request)
    d = await auth._json(request)
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        a = set_option(con, user, d.get("account_id"), str(d.get("mode") or ""))
        con.commit()
        return JSONResponse({"ok": True, "account_id": a["id"], "billing_mode": a["billing_mode"]})


async def member_statements(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = execclub.member_by_user(con, user["id"])
        if not m:
            return JSONResponse({"statements": []})
        rows = _period_rows(con, "p.member_id=?", (m["id"],), 60)
        return JSONResponse({"statements": [period_view(r) for r in rows]})


async def member_statement(request):
    user = auth.require_user(request)
    pid = request.path_params["pid"]
    with closing(db()) as con:
        execclub.require_allowed(user, con)
        m = execclub.member_by_user(con, user["id"])
        p = con.execute("SELECT p.*, a.ea_account_id AS ea_account_id, a.login AS login, a.server AS server, ea.label AS ea_label "
                        "FROM ec_ps_periods p JOIN ec_accounts a ON a.id=p.account_id LEFT JOIN ea_accounts ea ON ea.id=a.ea_account_id "
                        "WHERE p.id=? AND p.member_id=?", (pid, m["id"] if m else -1)).fetchone()
        if not p:
            raise HTTPException(404, "Statement not found")
        acct = dict(con.execute("SELECT * FROM ec_accounts WHERE id=?", (p["account_id"],)).fetchone())
        ledger = [{"deal_id": r["deal_id"], "kind": r["kind"], "symbol": r["symbol"], "closed_at": r["closed_at"],
                   "profit_usd": _usd(r["profit_cents"]), "commission_usd": _usd(r["commission_cents"]),
                   "swap_usd": _usd(r["swap_cents"]), "net_usd": _usd(r["net_cents"]), "note": r["note"]}
                  for r in con.execute("SELECT * FROM ec_ps_ledger WHERE account_id=? AND closed_at>=? AND closed_at<? ORDER BY closed_at, id",
                                       (p["account_id"], p["starts_at"], p["ends_at"])).fetchall()]
        out = period_view(dict(p), acct)
        out["ledger"] = ledger
        out["risk_disclosure"] = "Profit sharing is charged only on realized net profit above the high-water mark, after earlier losses are recovered. No return is guaranteed."
        return JSONResponse({"statement": out})


# ---------------------------------------------------------------- admin API
async def admin_billing(request):
    auth.require_admin(request)
    with closing(db()) as con:
        periods = [period_view(r) for r in _period_rows(con, "1=1", (), 100)]
        fees = [{"id": r["id"], "member_id": r["member_id"], "user_id": r["user_id"], "starts_at": r["starts_at"], "ends_at": r["ends_at"],
                 "fee_usd": _usd(r["fee_cents"]), "status": r["status"], "order_id": r["order_id"]}
                for r in con.execute("SELECT * FROM ec_service_periods ORDER BY starts_at DESC, id DESC LIMIT 50").fetchall()]
        accounts = []
        for r in con.execute("SELECT ec.*, ea.label AS ea_label, u.email AS email FROM ec_accounts ec "
                             "LEFT JOIN ea_accounts ea ON ea.id=ec.ea_account_id LEFT JOIN users u ON u.id=ec.user_id "
                             "ORDER BY ec.id DESC LIMIT 100").fetchall():
            d = _account_public(con, dict(r))
            d["email"] = r["email"]
            d["observed_equity_usd"] = _usd(_observed_equity(con, r["id"]))
            hwm = con.execute("SELECT hwm_cents FROM ec_highwater WHERE account_id=?", (r["id"],)).fetchone()
            d["hwm_usd"] = _usd(hwm["hwm_cents"]) if hwm else 0.0
            d["total_realized_net_usd"] = _usd(con.execute("SELECT COALESCE(SUM(net_cents),0) AS s FROM ec_ps_ledger WHERE account_id=?",
                                                           (r["id"],)).fetchone()["s"])
            accounts.append(d)
        return JSONResponse({"periods": periods, "fee_periods": fees, "accounts": accounts,
                             "due_firm_share_usd": _usd(sum(int(p.get("firm_share_cents") or 0) for p in periods if p["status"] == "due"))})


async def admin_close_due(request):
    u = auth.require_admin(request)
    with closing(db()) as con:
        res = close_due(con, u)
        con.commit()
        return JSONResponse({"ok": True, **res})


async def admin_period_close(request):
    u = auth.require_admin(request)
    pid = request.path_params["pid"]
    with closing(db()) as con:
        p = close_period(con, pid, u)
        con.commit()
        return JSONResponse({"ok": True, "period": p})


async def admin_period_settle(request):
    u = auth.require_admin(request)
    pid, d = request.path_params["pid"], await auth._json(request)
    with closing(db()) as con:
        p = settle_period(con, pid, u, d.get("reference"), d.get("note"))
        con.commit()
        return JSONResponse({"ok": True, "period": p})


async def admin_ps_adjust(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    kind = str(d.get("kind") or "adjustment")
    try:
        usd = float(d.get("amount_usd"))
    except (TypeError, ValueError):
        raise HTTPException(422, "Enter the amount in US dollars")
    if not math.isfinite(usd) or abs(usd) > ADJUST_MAX_USD or usd == 0:
        raise HTTPException(422, f"Enter a non-zero amount up to {ADJUST_MAX_USD:,} US dollars")
    with closing(db()) as con:
        aid = d.get("account_id")
        try:
            acct = con.execute("SELECT * FROM ec_accounts WHERE id=?", (int(aid),)).fetchone()
        except (TypeError, ValueError):
            acct = None
        if not acct:
            raise HTTPException(404, "Linked account not found")
        acct = dict(acct)
        if acct["billing_mode"] != "share":
            raise HTTPException(409, "This account is not on profit sharing")
        res = record_adjustment(con, acct, u, kind, _to_cents(abs(usd) if kind == "withdrawal" else usd), d.get("note"), _now())
        con.commit()
        return JSONResponse({"ok": True, **res})


routes = [
    Route("/api/execclub/billing", member_billing, methods=["GET"]),
    Route("/api/execclub/billing/option", member_option, methods=["POST"]),
    Route("/api/execclub/statements", member_statements, methods=["GET"]),
    Route("/api/execclub/statements/{pid:int}", member_statement, methods=["GET"]),
    Route("/api/admin/execclub/billing", admin_billing, methods=["GET"]),
    Route("/api/admin/execclub/billing/close_due", admin_close_due, methods=["POST"]),
    Route("/api/admin/execclub/billing/periods/{pid:int}/close", admin_period_close, methods=["POST"]),
    Route("/api/admin/execclub/billing/periods/{pid:int}/settle", admin_period_settle, methods=["POST"]),
    Route("/api/admin/execclub/ps/adjust", admin_ps_adjust, methods=["POST"]),
]
