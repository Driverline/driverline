"""Copy trading: trades on the master MT5 account are copied to every subscribed member who switched copying on. Either the admin FLAGS a
trade by hand, or (when Admin > Copy trading > "Copy every master trade automatically" is on) every NEW master trade is flagged by the
system the moment it appears, so the followers' price is close to the master's. Both use the same rules below.

Design (see docs/COPY_TRADING.md):
- Only flagged trades are copied (a flag is made by the admin, or automatically for every new master trade when that switch is on). A flag needs a stop loss and a take profit on the master position, so a copy is never unprotected.
- Pull model: flagging creates one `copy_jobs` row per eligible follower account. Each follower's EA collects its own job on its next poll
  (dispatch), when sizing is worked out from that account's fresh balance and contract specs. Nothing is pushed and nothing waits for
  a busy account: a job that cannot be taken in JOB_TTL seconds is skipped (never executed late).
- Sizing: fixed lot (default = the symbol's minimum lot) or percent risk. Either way, if the lot would risk more than the cap
  (the member's own limit), NOTHING is traded and the reason is recorded.
- SL and TP are the master's distances from the master's entry, applied to the follower's own fill, and the EA refuses a fill that is too
  far from the master's price (same slippage guard as one-click trades).
- Closing: when the master trade closes (or the admin ends it), the follower's copy is closed too. The follower's ticket is found by the
  new position that appeared after the copy command; if that is ambiguous the copy is left for the member to close (never guessed).
- The member's EA still decides: it executes only with AllowExecute (and closes only with AllowRemoteClose) switched on.
Every public function here is called from ea.py inside try/except, so a bug in copy trading can never stop MT5 reporting or polling."""
import json
import math
import os
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, copy_plan, ea, journal, signal_feed
from .config import unit_per_lot

JOB_TTL = 120            # seconds a copy job may wait for the follower's EA to collect it, then it is skipped
TICKET_WAIT = 60         # seconds to look for the follower's new position before giving up on finding its ticket
AUTO_GAP = 90            # automatic copying: if the master's EA had been silent this long, trades found open afterwards are NOT copied (we cannot know when they opened)
AUTO_SLTP_WAIT = 45      # seconds a new master trade may take to get its stop loss and take profit before it is left uncopied
AUTO_MAX_PER_DAY = 40    # safety brake: at most this many automatic copies per rolling 24 hours
SUB_MAX_DAYS = 366
MODES = ("fixed", "risk", "mirror")      # mirror = risk the same percentage of balance as the team's trade (the default for members switched on automatically)
OPEN_STATES = ("waiting", "sent", "open")
LOT_FALLBACK = os.environ.get("DRIVERLINE_COPY_LOT_FALLBACK", "1") != "0"   # set to 0 on Render to go back to skipping those trades
_f = ea._f


# ---------------------------------------------------------------- pure sizing (unit tested on its own)
def _dec(step: float) -> int:
    t = f"{step:.10f}".rstrip("0")
    return len(t.split(".")[1]) if "." in t else 0


def size(*a, **k):
    """(lots, risk_pct_of_balance, reason): see size_ex."""
    return size_ex(*a, **k)[:3]


def size_ex(spec: dict, balance: float, sl_dist: float, mode: str, fixed_lots, risk_pct, cap_pct, master_risk=None, master_lots=None):
    """(lots, risk_pct_of_balance, reason, note). note is non-empty only when the lot fallback below was used.
    LOT FALLBACK (mirror mode only): when a small master account risks a big PERCENTAGE of itself (say 40% for 4 lots), matching that percentage on a
    bigger member account would breach the member's limit and the trade used to be skipped. If the member took the master's own lot size instead,
    that trade may risk only a small share of THEIR balance, so when the lot the master traded (master_lots) fits the member's own limit, it is used.
    The member's limit is still checked against the member's own contract details; nothing above the limit is ever traded.
    lots is None when the trade must NOT be placed; reason says why.
    fixed: the member's fixed lot, or the symbol's minimum lot when none is set. risk: lots so the stop loss risks risk_pct of balance.
    cap_pct: the member's own limit per trade: a lot that would risk more than it is never traded.
    mirror: the lot that risks the same % of THIS balance as the team's trade did; when that is below the broker's smallest lot, the smallest lot is
    used if (and only if) it stays within cap_pct, otherwise nothing is placed."""
    unit = unit_per_lot(spec)
    vmin, vstep, vmax = _f(spec.get("vol_min")), _f(spec.get("vol_step")), _f(spec.get("vol_max"))
    if not (unit > 0 and vmin > 0 and vstep > 0 and sl_dist > 0):
        return None, None, "Contract details for this symbol are missing from your MT5, so the risk cannot be worked out", ""
    if not balance > 0:
        return None, None, "Your account balance is not known yet", ""
    per_lot = sl_dist * unit
    if mode == "mirror":                 # the same share of THIS balance as the team's trade risked of its own: a $10 account trades a tenth of a $100 account
        if not (master_risk and master_risk > 0):
            return None, None, "The size of the team's trade could not be worked out, so it was not copied", ""
        want = balance * master_risk / 100.0 / per_lot
        lots = math.floor(want / vstep + 1e-9) * vstep
        if lots < vmin:                  # a small account cannot match the team's share exactly: the broker's smallest lot is used if it still fits the member's OWN limit (checked below)
            lots = vmin
    elif mode == "risk":
        want = balance * _f(risk_pct) / 100.0 / per_lot
        lots = math.floor(want / vstep + 1e-9) * vstep
        if lots < vmin:
            return None, None, f"Even the minimum lot ({vmin:g}) risks more than your {_f(risk_pct):g}% for this trade", ""
    else:
        lots = _f(fixed_lots) if _f(fixed_lots) > 0 else vmin
        lots = max(vmin, math.floor(lots / vstep + 1e-9) * vstep)
    if vmax > 0:
        lots = min(lots, vmax)
    lots = round(lots, max(_dec(vstep), 2))
    pct = lots * per_lot / balance * 100.0
    if cap_pct and pct > cap_pct + 1e-9:
        if mode == "mirror" and LOT_FALLBACK and _f(master_lots) > 0:
            fl = max(vmin, math.floor(_f(master_lots) / vstep + 1e-9) * vstep)
            if vmax > 0:
                fl = min(fl, vmax)
            fl = round(fl, max(_dec(vstep), 2))
            fpct = fl * per_lot / balance * 100.0
            if fpct <= cap_pct + 1e-9:
                return fl, round(fpct, 2), "", (f"Copied at the team's own lot size ({fl:g}): matching the team's {_f(master_risk):g}% of its balance would be above your "
                                                f"{cap_pct:g}% limit, but these lots risk only {fpct:.2f}% of yours")
        return None, round(pct, 2), f"Lot {lots:g} would risk {pct:.2f}% of your balance, above your {cap_pct:g}% limit, so it was not traded", ""
    return lots, round(pct, 2), "", ""


# ---------------------------------------------------------------- small helpers
def _now() -> int:
    return int(time.time())


def master_id(con):
    r = con.execute("SELECT v FROM ea_meta WHERE k='copy_master'").fetchone()
    try:
        return int(r["v"]) if r else None
    except (TypeError, ValueError):
        return None


def subscribed(con, uid) -> int:
    """Seconds-since-epoch until which the member may copy (Copy Trading plan, Signals Pro, Signals Plus in copy mode for IB-linked members,
    or an admin grant), or 0 when they may not. See copy_plan.py."""
    from . import copy_plan
    try:
        return copy_plan.copy_until(uid, con)
    except Exception as e:
        print(f"[copy] entitlement check failed: {type(e).__name__}", flush=True)
        return 0


def _state(con, aid):
    r = con.execute("SELECT state, specs FROM ea_acct_state WHERE account_id=?", (aid,)).fetchone()
    if not r:
        return None, []
    return json.loads(r["state"]), [x for x in json.loads(r["specs"] or "[]") if isinstance(x, dict)]


def _tickets(st) -> set:
    return {int(_f(p.get("ticket"))) for p in (st or {}).get("positions", [])}


def _set(con, jid, **kw):
    kw["updated_at"] = _now()
    cols = ",".join(f"{k}=?" for k in kw)
    con.execute(f"UPDATE copy_jobs SET {cols} WHERE id=?", (*kw.values(), jid))


def _busy(con, aid, now) -> bool:
    return bool(con.execute("SELECT 1 FROM ea_commands WHERE account_id=? AND status IN ('pending','sent') AND created_at>?",
                            (aid, now - ea.CMD_TTL)).fetchone())


def _cmd_msg(con, cid) -> str:
    r = con.execute("SELECT result FROM ea_commands WHERE id=?", (cid,)).fetchone()
    try:
        return str(json.loads(r["result"]).get("message") or "") if r and r["result"] else ""
    except ValueError:
        return ""


# ---------------------------------------------------------------- flagging (admin) -> one job per eligible follower
def master_risk(con, mid, st, pos, op, sl):
    """(lots, % of the master's balance risked by the stop loss) of a master position, or (lots, None) when the master's contract details or balance are not known."""
    lots = _f(pos.get("volume"))
    try:
        _, specs = _state(con, mid)
        sym = str(pos.get("symbol"))
        want = journal._norm(sym)
        spec = next((x for x in specs if x.get("symbol") == sym), None) or next((x for x in specs if journal._norm(str(x.get("symbol", ""))) == want), None)
        bal = _f(((st or {}).get("account") or {}).get("balance"))
        unit = unit_per_lot(spec) if spec else 0
        if lots > 0 and unit > 0 and bal > 0 and abs(op - sl) > 0:
            return lots, round(lots * abs(op - sl) * unit / bal * 100.0, 4)
    except Exception as e:
        print(f"[copy] could not work out the master's risk: {type(e).__name__}", flush=True)
    return lots or None, None


def create_flag(con, admin_id: int, ticket: int, source: str = "manual") -> dict:
    mid = master_id(con)
    if not mid:
        raise HTTPException(409, "Choose the master MT5 account first")
    acct = con.execute("SELECT * FROM ea_accounts WHERE id=?", (mid,)).fetchone()
    st, _ = _state(con, mid)
    if not acct or not st or not ea._connected(dict(acct)):
        raise HTTPException(409, "The master MT5 account is not connected right now")
    pos = next((p for p in st["positions"] if int(_f(p.get("ticket"))) == ticket), None)
    if not pos:
        raise HTTPException(404, "That position is not open on the master account")
    op, sl, tp = _f(pos.get("open")), _f(pos.get("sl")), _f(pos.get("tp"))
    if not (op > 0 and sl > 0 and tp > 0):
        raise HTTPException(422, "Set both a stop loss and a take profit on this trade in MT5 first. Copies are never placed without them.")
    d = "BUY" if str(pos.get("type")).upper() == "BUY" else "SELL"
    if (d == "BUY" and not sl < op < tp) or (d == "SELL" and not tp < op < sl):
        raise HTTPException(422, "The stop loss and take profit are on the wrong sides of the entry price")
    if con.execute("SELECT 1 FROM copy_flags WHERE master_account_id=? AND master_ticket=? AND status='open'", (mid, ticket)).fetchone():
        raise HTTPException(409, "This trade is already flagged")
    now = _now()
    mlots, mrisk = master_risk(con, mid, st, pos, op, sl)
    fid = con.insert("INSERT INTO copy_flags(master_account_id,master_ticket,symbol,dir,open_price,sl,tp,status,admin_id,created_at,source,master_lots,master_risk_pct) "
                     "VALUES(?,?,?,?,?,?,?,'open',?,?,?,?,?)", (mid, ticket, str(pos.get("symbol")), d, op, sl, tp, admin_id, now, source, mlots, mrisk))
    n = 0
    for m in con.execute("SELECT m.account_id, m.user_id FROM copy_members m JOIN ea_accounts a ON a.id=m.account_id "
                         "WHERE m.enabled=1 AND m.account_id<>?", (mid,)).fetchall():
        if not subscribed(con, m["user_id"]):
            continue
        con.execute("INSERT INTO copy_jobs(flag_id,account_id,user_id,status,symbol,dir,created_at,updated_at) VALUES(?,?,?,'waiting',?,?,?,?)",
                    (fid, m["account_id"], m["user_id"], str(pos.get("symbol")), d, now, now))
        n += 1
    con.commit()
    return {"id": fid, "followers": n, "symbol": str(pos.get("symbol")), "dir": d}


def request_close(con, fid: int) -> int:
    """Ask every follower copy of this flag to close. Returns how many copies were affected."""
    now = _now()
    con.execute("UPDATE copy_jobs SET status='skipped', note='The trade was ended before your copy was placed', updated_at=? "
                "WHERE flag_id=? AND status='waiting'", (now, fid))
    cur = con.execute("UPDATE copy_jobs SET close_req=1, updated_at=? WHERE flag_id=? AND status IN ('sent','open') AND close_req=0", (now, fid))
    con.commit()
    return cur.rowcount


# ---------------------------------------------------------------- EA hooks
def dispatch(con, aid: int):
    """Called from poll(): the follower's EA asked for work. Turn at most ONE copy job of this account into a command."""
    now = _now()
    if _busy(con, aid, now):
        return
    job = con.execute("SELECT j.*, f.status AS fstatus, f.open_price, f.sl, f.tp, f.master_risk_pct, f.master_lots FROM copy_jobs j JOIN copy_flags f ON f.id=j.flag_id "
                      "WHERE j.account_id=? AND ((j.status='open' AND j.close_req=1 AND j.close_cmd IS NULL AND j.ticket IS NOT NULL) "
                      "OR j.status='waiting') ORDER BY (j.status='waiting'), j.id LIMIT 1", (aid,)).fetchone()
    if not job:
        return
    job = dict(job)
    st, specs = _state(con, aid)
    if job["status"] == "open":                                      # close the copy
        if not st or job["ticket"] not in _tickets(st):
            return                                                   # on_report will mark it closed
        if not st["account"].get("remote_close"):
            _set(con, job["id"], note="The trade ended but AllowRemoteClose is off in your EA, so close this trade yourself in MT5")
            con.execute("UPDATE copy_jobs SET close_cmd=0 WHERE id=?", (job["id"],))           # do not retry
            con.commit()
            return
        cid = con.insert("INSERT INTO ea_commands(user_id,account_id,kind,ticket,created_at,status) VALUES(?,?,?,?,?,'pending')",
                         (job["user_id"], aid, "close", job["ticket"], now))
        _set(con, job["id"], close_cmd=cid, close_tries=job["close_tries"] + 1)
        con.commit()
        return
    # an open copy
    def skip(why):
        _set(con, job["id"], status="skipped", note=why)
        con.commit()
    if now - job["created_at"] > JOB_TTL:
        return skip("Your EA was not connected in time, so this trade was skipped (copies are never placed late)")
    if job["fstatus"] != "open":
        return skip("The trade had already ended")
    acct = con.execute("SELECT * FROM ea_accounts WHERE id=?", (aid,)).fetchone()
    mem = con.execute("SELECT * FROM copy_members WHERE account_id=?", (aid,)).fetchone()
    if not acct or not mem or not mem["enabled"]:
        return skip("Copy trading is off for this account")
    if not subscribed(con, job["user_id"]):
        return skip("Your copy trading subscription is not active")
    if not st:
        return skip("No data from your MT5 yet")
    acc = st["account"]
    if not acc.get("execute_allowed"):
        return skip("Trading from the app is not enabled on your account (AllowExecute is off)")
    rules = ea.get_rules(con, aid)
    if ea.risk_check(st, rules)["status"] == "STOP":
        return skip(f"You reached your own daily loss limit of {rules['daily_loss_pct']:g}%")
    if len(st["positions"]) >= rules["max_positions"]:
        return skip(f"You already have {len(st['positions'])} open positions, your own maximum")
    want = journal._norm(job["symbol"])
    spec = next((x for x in specs if journal._norm(str(x.get("symbol", ""))) == want and x.get("symbol") == job["symbol"]), None) \
        or next((x for x in specs if journal._norm(str(x.get("symbol", ""))) == want), None)
    if not spec:
        return skip(f"{job['symbol']} was not found in your MT5 Market Watch. Add it in MT5 (Market Watch, right-click, Symbols). If you have just added it, "
                    f"restart the EA or wait up to 30 minutes (EA version 1.57 and later notice it within seconds); copies already skipped are not placed late")
    sd = abs(job["open_price"] - job["sl"])
    cap = _f(mem["max_risk_pct"]) or _f(rules.get("max_risk_pct"))
    lots, pct, why, fnote = size_ex(spec, _f(acc.get("balance")), sd, mem["mode"], mem["fixed_lots"], mem["risk_pct"], cap, job.get("master_risk_pct"), job.get("master_lots"))
    if lots is None:
        _set(con, job["id"], status="skipped", note=why, risk_pct=pct)
        con.commit()
        return
    payload = {"symbol": spec["symbol"], "dir": job["dir"], "lots": lots, "sl_dist": sd, "tp_dist": abs(job["tp"] - job["open_price"]),
               "ref": job["open_price"], "maxdev": signal_feed.CFG["exec_max_dev_r"] * sd, "comment": f"TLC-{job['flag_id']}", "copy_job": job["id"]}
    cid = con.insert("INSERT INTO ea_commands(user_id,account_id,kind,ticket,created_at,status,payload) VALUES(?,?,?,?,?,'pending',?)",
                     (job["user_id"], aid, "open", None, now, json.dumps(payload)))
    _set(con, job["id"], status="sent", command_id=cid, lots=lots, risk_pct=pct, before=json.dumps(sorted(_tickets(st))), symbol=spec["symbol"], **({"note": fnote} if fnote else {}))
    con.commit()


# ---------------------------------------------------------------- automatic copying of every master trade
def auto_on(con) -> bool:
    r = con.execute("SELECT v FROM ea_meta WHERE k='copy_auto'").fetchone()
    return bool(r and r["v"] == "1")


def _seen(con, mid) -> dict:
    return {int(r["ticket"]): dict(r) for r in con.execute("SELECT * FROM copy_auto_seen WHERE master_account_id=?", (mid,)).fetchall()}


def _mark(con, mid, tk, action, now, pos=None, note=None, flag_id=None):
    sym = str(pos.get("symbol")) if pos else None
    d = ("BUY" if str(pos.get("type")).upper() == "BUY" else "SELL") if pos else None
    con.execute("INSERT INTO copy_auto_seen(master_account_id,ticket,symbol,dir,action,note,flag_id,first_seen,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(master_account_id,ticket) DO UPDATE SET action=excluded.action, note=excluded.note, flag_id=excluded.flag_id, "
                "updated_at=excluded.updated_at", (mid, tk, sym, d, action, note, flag_id, now, now))


def auto_baseline(con, mid: int, state: dict, why: str):
    """Every trade open right now stays the master's own: it is recorded as seen and NEVER copied. Used when automatic copying is switched on
    and after the master's EA was offline (we cannot tell when those trades were opened, and a late copy would be at a different price)."""
    now = _now()
    seen = _seen(con, mid)
    for p in (state or {}).get("positions", []):
        tk = int(_f(p.get("ticket")))
        if tk not in seen:
            _mark(con, mid, tk, "baseline", now, p, why)
    con.commit()


def _auto_skip(con, mid, tk, pos, now, why):
    _mark(con, mid, tk, "skipped", now, pos, why)
    con.commit()                                                      # the alert uses its own connection: do not hold this one's write open
    try:
        from . import admin_alerts
        admin_alerts.copy_skipped(mid, tk, str(pos.get("symbol")), why)
    except Exception as e:
        print(f"[copy] could not raise the skipped-trade alert: {type(e).__name__}", flush=True)


def auto_follow(con, mid: int, state: dict, prev_seen):
    """The master's report arrived: copy every NEW master trade automatically, as if the admin had flagged it that second.
    Same rules as a manual flag (stop loss and take profit required, followers decide their own size and limits), plus safeguards:
    nothing found after an offline gap, nothing already open when it was switched on, and a daily brake."""
    now = _now()
    acct = con.execute("SELECT user_id FROM ea_accounts WHERE id=?", (mid,)).fetchone()
    if not acct:
        return
    positions = [p for p in state.get("positions", []) if isinstance(p, dict)]
    if not prev_seen or now - prev_seen > AUTO_GAP:
        auto_baseline(con, mid, state, "Found open after the master account had been offline, so it was not copied")
        return
    seen = _seen(con, mid)
    for p in positions:
        tk = int(_f(p.get("ticket")))
        row = seen.get(tk)
        if row and row["action"] != "waiting":
            continue                                                  # already handled: copied, skipped, or the master's earlier trade
        sl, tp = _f(p.get("sl")), _f(p.get("tp"))
        if not (sl > 0 and tp > 0):
            first = row["first_seen"] if row else now
            if not row:
                _mark(con, mid, tk, "waiting", now, p, "Waiting for a stop loss and a take profit")
            elif now - first > AUTO_SLTP_WAIT:
                _auto_skip(con, mid, tk, p, now, f"No stop loss and take profit within {AUTO_SLTP_WAIT} s, so it was not copied (copies are never placed without them). "
                                               "You can still flag it by hand once both are set.")
            continue
        made = con.execute("SELECT COUNT(*) AS c FROM copy_flags WHERE source='auto' AND created_at>?", (now - 86400,)).fetchone()["c"]
        if made >= AUTO_MAX_PER_DAY:
            _auto_skip(con, mid, tk, p, now, f"Safety brake: {AUTO_MAX_PER_DAY} automatic copies in 24 hours already")
            continue
        try:
            r = create_flag(con, acct["user_id"], tk, source="auto")
            _mark(con, mid, tk, "flagged", now, p, f"Copied to {r['followers']} follower account(s)", r["id"])
        except HTTPException as e:
            if e.status_code == 409 and "already flagged" in str(e.detail):
                _mark(con, mid, tk, "flagged", now, p, "Already flagged")
            else:
                con.raw.rollback()
                _auto_skip(con, mid, tk, p, now, str(e.detail))
    con.commit()
    # forget closed master trades after a while so the table stays small
    if now % 50 == 0:
        con.execute("DELETE FROM copy_auto_seen WHERE master_account_id=? AND updated_at<?", (mid, now - 14 * 86400))
        con.commit()


def alert_unplaced(con, now: int):
    """A recent master trade that EVERY follower refused or failed: tell the admin once, with the reasons, so a trade nobody copied is never a silent surprise."""
    from collections import Counter
    for f in con.execute("SELECT id, symbol FROM copy_flags WHERE created_at>? ORDER BY id DESC LIMIT 10", (now - 1200,)).fetchall():
        jobs = con.execute("SELECT status, note FROM copy_jobs WHERE flag_id=?", (f["id"],)).fetchall()
        if not jobs or any(j["status"] not in ("skipped", "failed") for j in jobs):
            continue
        why = Counter((j["note"] or j["status"])[:110] for j in jobs).most_common(2)
        con.commit()                                                  # the alert uses its own connection
        try:
            from . import admin_alerts
            admin_alerts.copy_unplaced(f["id"], f["symbol"], len(jobs), "; ".join(f"{n}x {w}" for w, n in why))
        except Exception as e:
            print(f"[copy] could not raise the not-copied alert: {type(e).__name__}", flush=True)


def needs_for(con, spec_list, balance: float, cap) -> list:
    """For the symbols the master traded recently: what the smallest lot risks on THIS account and the balance it needs at the member's limit."""
    out, seen = [], set()
    for f in con.execute("SELECT symbol, open_price, sl FROM copy_flags ORDER BY id DESC LIMIT 40").fetchall():
        if f["symbol"] in seen or len(out) >= 4:
            continue
        seen.add(f["symbol"])
        want = journal._norm(f["symbol"])
        spec = next((x for x in spec_list if x.get("symbol") == f["symbol"]), None) or next((x for x in spec_list if journal._norm(str(x.get("symbol", ""))) == want), None)
        sd = abs(_f(f["open_price"]) - _f(f["sl"]))
        if not spec or not sd > 0:
            continue
        vmin, unit = _f(spec.get("vol_min")), unit_per_lot(spec)
        if not (vmin > 0 and unit > 0):
            continue
        risk = vmin * sd * unit
        need = risk / (cap / 100.0) if cap and cap > 0 else None
        out.append({"symbol": f["symbol"], "min_lot": vmin, "risk_at_min": round(risk, 2), "min_balance": round(need, 2) if need else None,
                    "balance": round(balance, 2), "ok": bool(need is None or balance >= need)})
    return out


def _tell(uid: int, text: str):
    """One message from the team in the member's Messages. Best effort."""
    try:
        from . import inbox
        with closing(inbox.db()) as c:
            c.insert("INSERT INTO inbox_messages(user_id,sender,body,created_at) VALUES(?,?,?,?)", (uid, "admin", text[:1000], _now()))
            c.commit()
    except Exception as e:
        print(f"[copy] could not message the member: {type(e).__name__}", flush=True)


def enrol(con, aid: int, uid: int, how: str = "auto") -> bool:
    """Switch copy trading on for this account with the default settings ("match the team's risk", limited by the member's own risk rule).
    Only when the account has no copy settings yet, so a member who switched it off, or chose their own settings, is never overridden.
    Not for Signals Plus members whose copy trading replaces their signals: that is a choice they must make themselves."""
    if con.execute("SELECT 1 FROM copy_members WHERE account_id=?", (aid,)).fetchone():
        return False
    user = con.execute("SELECT id, tier, paid_tier FROM users WHERE id=?", (uid,)).fetchone()
    if not user:
        return False
    st = copy_plan.state({"id": uid, "tier": user["tier"], "paid_tier": user["paid_tier"]}, con)
    if not st["copy"] or st["swap"]:
        return False
    try:
        con.execute("INSERT INTO copy_members(account_id,user_id,enabled,mode,fixed_lots,risk_pct,max_risk_pct,updated_at,how) VALUES(?,?,1,'mirror',NULL,NULL,NULL,?,?)",
                    (aid, uid, _now(), how))
        con.commit()
    except Exception as e:
        con.raw.rollback()
        if not ea.dbx.is_duplicate(e):
            raise
        return False
    rules = ea.get_rules(con, aid)
    label = (con.execute("SELECT label FROM ea_accounts WHERE id=?", (aid,)).fetchone() or {"label": "your MT5 account"})["label"]
    _tell(uid, f"Copy trading is now on for {label}. You do not need to do anything. Each trade the TradeLens team takes is copied to your account with the same entry, stop loss and "
               f"take profit, sized to your balance so that it risks the same percentage as the team's trade. A copy is never placed if it would risk more than your limit "
               f"({rules['max_risk_pct']:g}% per trade) or if you have reached your daily loss limit. You can change these in the MT5 tab under Copy trading.")
    try:
        from . import admin_alerts
        admin_alerts.copy_enrolled(uid, aid)
    except Exception:
        pass
    return True


def on_report(con, aid: int, state: dict, prev_seen=None):
    """Called after an account's report was stored."""
    now = _now()
    mid = master_id(con)
    if mid != aid:                                                   # a paid member's account that reports for the first time starts copying by itself
        try:
            if not con.execute("SELECT 1 FROM copy_members WHERE account_id=?", (aid,)).fetchone():
                a = con.execute("SELECT user_id FROM ea_accounts WHERE id=?", (aid,)).fetchone()
                if a:
                    enrol(con, aid, a["user_id"])
        except Exception as e:
            con.raw.rollback()
            print(f"[copy] automatic set-up failed: {type(e).__name__}", flush=True)
    have = _tickets(state)
    if mid == aid and auto_on(con):                                  # the master opened something new: copy it now
        try:
            auto_follow(con, mid, state, prev_seen)
        except Exception as e:
            con.raw.rollback()
            print(f"[copy] automatic copy failed: {type(e).__name__}: {e}", flush=True)
    if mid == aid:                                                   # the master: did a flagged trade close?
        for f in con.execute("SELECT id, master_ticket FROM copy_flags WHERE master_account_id=? AND status='open'", (aid,)).fetchall():
            if f["master_ticket"] not in have:
                con.execute("UPDATE copy_flags SET status='closed', closed_at=? WHERE id=?", (now, f["id"]))
                request_close(con, f["id"])
        con.commit()
        try:
            alert_unplaced(con, now)
        except Exception as e:
            con.raw.rollback()
            print(f"[copy] not-copied check failed: {type(e).__name__}", flush=True)
    for j in con.execute("SELECT * FROM copy_jobs WHERE account_id=? AND status IN ('sent','open')", (aid,)).fetchall():
        j = dict(j)
        if j["status"] == "sent":
            c = con.execute("SELECT status FROM ea_commands WHERE id=?", (j["command_id"],)).fetchone()
            if not c or c["status"] in ("failed", "expired"):
                _set(con, j["id"], status="failed", note=_cmd_msg(con, j["command_id"]) or "Your EA did not place the trade")
            elif c["status"] == "done":
                _set(con, j["id"], status="open")
                j["status"] = "open"
                j["updated_at"] = now
        if j["status"] == "open":
            if j["ticket"] is None:
                before = set(json.loads(j["before"] or "[]"))
                cand = [p for p in state.get("positions", []) if int(_f(p.get("ticket"))) not in before and p.get("symbol") == j["symbol"]
                        and str(p.get("type")).upper() == j["dir"]]
                if len(cand) > 1:
                    cand = [p for p in cand if abs(_f(p.get("volume")) - _f(j["lots"])) < 1e-6] or cand
                if len(cand) == 1:
                    _set(con, j["id"], ticket=int(_f(cand[0].get("ticket"))))
                elif not cand and now - j["updated_at"] > TICKET_WAIT:
                    _set(con, j["id"], status="closed", note="The copy is no longer open")          # opened and already closed (SL/TP hit)
                elif len(cand) > 1 and now - j["updated_at"] > TICKET_WAIT:
                    _set(con, j["id"], note="Could not tell which of your trades is this copy, so it will not be closed automatically")
            elif j["ticket"] not in have:
                _set(con, j["id"], status="closed", note=j["note"] or "")
            elif j["close_req"] and j["close_cmd"]:
                c = con.execute("SELECT status FROM ea_commands WHERE id=?", (j["close_cmd"],)).fetchone()
                if c and c["status"] in ("failed", "expired"):
                    if j["close_tries"] < 3:
                        con.execute("UPDATE copy_jobs SET close_cmd=NULL WHERE id=?", (j["id"],))       # try again on the next poll
                    else:
                        _set(con, j["id"], note="Could not close this copy automatically. Please close it in MT5")
    con.commit()


# ---------------------------------------------------------------- member API
def _job_out(r: dict) -> dict:
    return {"id": r["id"], "flag_id": r["flag_id"], "account_id": r["account_id"], "symbol": r["symbol"], "dir": r["dir"], "status": r["status"],
            "note": r["note"] or "", "lots": r["lots"], "risk_pct": r["risk_pct"], "created_at": r["created_at"]}


def _num(d, k, lo, hi, allow_none=True):
    v = d.get(k)
    if v in (None, ""):
        if allow_none:
            return None
        raise HTTPException(422, f"{k} is required")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{k} must be a number")
    if not (lo <= x <= hi) or x != x:
        raise HTTPException(422, f"{k} must be between {lo:g} and {hi:g}")
    return x


async def me_get(request):
    u = auth.require_user(request)
    now = _now()
    with closing(ea.db()) as con:
        ends = subscribed(con, u["id"])
        mid = master_id(con)
        accts, conn = [], {}
        for a in ea.user_accounts(con, u["id"]):
            m = con.execute("SELECT * FROM copy_members WHERE account_id=?", (a["id"],)).fetchone()
            rules = ea.get_rules(con, a["id"])
            st, specs = _state(con, a["id"])
            cap = (m["max_risk_pct"] if m and m["max_risk_pct"] else None) or _f(rules.get("max_risk_pct"))
            needs = [] if a["id"] == mid else needs_for(con, specs, _f(((st or {}).get("account") or {}).get("balance")), cap)
            conn[a["id"]] = ea._connected(a, now)
            accts.append({"id": a["id"], "label": a["label"], "is_master": a["id"] == mid,
                          "connected": conn[a["id"]], "last_seen_ago": int(now - a["last_seen"]) if a.get("last_seen") else None, "enabled": bool(m and m["enabled"]), "needs": needs,
                          "how": m["how"] if m else None, "mode": m["mode"] if m else "fixed", "fixed_lots": m["fixed_lots"] if m else None,
                          "risk_pct": m["risk_pct"] if m else 1.0, "max_risk_pct": (m["max_risk_pct"] if m and m["max_risk_pct"] else None),
                          "own_limit_pct": rules["max_risk_pct"], "limit_pct": cap,
                          "offer": (lambda o: {"id": o["id"], "pct": o["offered_pct"], "from_pct": o["from_pct"], "message": o["message"]} if o else None)(_pending_offer(con, a["id"]) if m else None)})
        jobs = [_job_out(dict(r)) for r in con.execute("SELECT * FROM copy_jobs WHERE user_id=? ORDER BY id DESC LIMIT 20", (u["id"],)).fetchall()]
    for j in jobs:                                   # display only: why a copy is still "waiting" (nothing is changed in the database)
        if j["status"] == "waiting":
            j["wait"] = "late" if now - j["created_at"] > JOB_TTL else ("offline" if not conn.get(j["account_id"]) else "ok")
    return JSONResponse({"subscribed": bool(ends), "ends_at": ends or None, "now": now, "accounts": accts, "recent": jobs,
                         "plan": copy_plan.view(u)})


async def me_settings(request):
    u = auth.require_user(request)
    d = await auth._json(request)
    mode = d.get("mode", "fixed")
    if mode not in MODES:
        raise HTTPException(422, "mode must be mirror, fixed or risk")
    enabled = bool(d.get("enabled"))
    fixed = _num(d, "fixed_lots", 0.0001, 1000)
    risk = _num(d, "risk_pct", 0.05, 10)
    cap = _num(d, "max_risk_pct", 0.05, 10)
    if mode == "risk" and risk is None:
        raise HTTPException(422, "risk_pct is required for percentage risk")
    with closing(ea.db()) as con:
        a = ea.resolve(con, u["id"], ea._acct_param(request, d), explicit=True)
        if a["id"] == master_id(con):
            raise HTTPException(409, "This is the master account, it cannot copy itself")
        if enabled and copy_plan.state(u, con)["swap"] and copy_plan.state(u, con)["mode"] == "signals":
            # Signals Plus linked to our IB: copy trading replaces signals while it is on. The member must agree to that.
            if d.get("switch_mode") is not True:
                return JSONResponse({"detail": f"On Signals Plus, Copy trading replaces your signals while it is on. Your signals and notifications pause, and about "
                                               f"{copy_plan.view(u)['per_day']:g} signals a day are used from your balance. Switch to Copy trading?", "need_switch": True},
                                    status_code=409)
            copy_plan.set_mode(u, "copy")
        was_on = con.execute("SELECT enabled FROM copy_members WHERE account_id=?", (a["id"],)).fetchone()
        if enabled and not subscribed(con, u["id"]):
            raise HTTPException(403, "Copy trading needs the Copy Trading plan or Signals Pro (or Signals Plus if your Deriv account is linked to TradeLens). "
                                     "See the Billing tab.")
        con.execute("INSERT INTO copy_members(account_id,user_id,enabled,mode,fixed_lots,risk_pct,max_risk_pct,updated_at,how) VALUES(?,?,?,?,?,?,?,?,'self') "
                    "ON CONFLICT(account_id) DO UPDATE SET enabled=excluded.enabled, mode=excluded.mode, fixed_lots=excluded.fixed_lots, "
                    "risk_pct=excluded.risk_pct, max_risk_pct=excluded.max_risk_pct, updated_at=excluded.updated_at",
                    (a["id"], u["id"], 1 if enabled else 0, mode, fixed, risk, cap, _now()))
        con.commit()
    if enabled and not (was_on and was_on["enabled"]):
        from . import admin_alerts
        admin_alerts.feature_on("copy_on", u["id"], "Copy trading", f"copy:{a['id']}:{_now() // 86400}")
    return JSONResponse({"ok": True, "account": a["id"]})


# ---------------------------------------------------------------- admin API
async def admin_get(request):
    u = auth.require_admin(request)
    now = _now()
    with closing(ea.db()) as con:
        mine = ea.user_accounts(con, u["id"])
        mid = master_id(con)
        master, positions = None, []
        if mid:
            row = con.execute("SELECT * FROM ea_accounts WHERE id=?", (mid,)).fetchone()
            if row:
                master = {"id": mid, "label": row["label"], "user_id": row["user_id"], "connected": ea._connected(dict(row))}
                st, _ = _state(con, mid)
                flagged = {r["master_ticket"]: r["id"] for r in con.execute(
                    "SELECT id, master_ticket FROM copy_flags WHERE master_account_id=? AND status='open'", (mid,)).fetchall()}
                for p in (st or {}).get("positions", []):
                    tk = int(_f(p.get("ticket")))
                    positions.append({"ticket": tk, "symbol": p.get("symbol"), "type": p.get("type"), "volume": p.get("volume"),
                                      "open": p.get("open"), "sl": p.get("sl"), "tp": p.get("tp"), "profit": p.get("profit"),
                                      "flag_id": flagged.get(tk), "can_flag": bool(_f(p.get("sl")) > 0 and _f(p.get("tp")) > 0)})
        flags = []
        for f in con.execute("SELECT * FROM copy_flags ORDER BY id DESC LIMIT 15").fetchall():
            counts = {r["status"]: r["c"] for r in con.execute("SELECT status, COUNT(*) AS c FROM copy_jobs WHERE flag_id=? GROUP BY status", (f["id"],)).fetchall()}
            flags.append({**{k: f[k] for k in ("id", "symbol", "dir", "open_price", "sl", "tp", "status", "created_at", "closed_at")}, "counts": counts})
        followers = sum(1 for m in con.execute("SELECT user_id FROM copy_members WHERE enabled=1").fetchall() if subscribed(con, m["user_id"]))
        subs = [{"user_id": r["user_id"], "email": r["email"], "ends_at": r["ends_at"], "note": r["note"], "active": r["ends_at"] > now}
                for r in con.execute("SELECT s.user_id, s.ends_at, s.note, u.email FROM copy_subs s JOIN users u ON u.id=s.user_id ORDER BY s.ends_at DESC LIMIT 200").fetchall()]
        auto = {"enabled": auto_on(con), "max_per_day": AUTO_MAX_PER_DAY, "recent": []}
        since = con.execute("SELECT v FROM ea_meta WHERE k='copy_auto_since'").fetchone()
        auto["since"] = int(since["v"]) if since and str(since["v"]).isdigit() else None
        if mid:
            auto["recent"] = [dict(r) for r in con.execute(
                "SELECT ticket, symbol, dir, action, note, flag_id, first_seen FROM copy_auto_seen WHERE master_account_id=? AND action<>'baseline' "
                "ORDER BY first_seen DESC LIMIT 12", (mid,)).fetchall()]
            auto["last_24h"] = con.execute("SELECT COUNT(*) AS c FROM copy_flags WHERE source='auto' AND created_at>?", (now - 86400,)).fetchone()["c"]
    return JSONResponse({"master": master, "my_accounts": [{"id": a["id"], "label": a["label"]} for a in mine], "positions": positions,
                         "flags": flags, "followers": followers, "subscribers": subs, "now": now, "auto": auto, "setup": setup_board(mid)})


OFFER_TTL = 7 * 86400
LIMIT_MAX = 10.0


def effective_limit(con, aid: int) -> float:
    """The per-trade limit that gates copies for this account: the member's own copy limit, else their account risk rule."""
    m = con.execute("SELECT max_risk_pct FROM copy_members WHERE account_id=?", (aid,)).fetchone()
    return (m["max_risk_pct"] if m and m["max_risk_pct"] else None) or _f(ea.get_rules(con, aid).get("max_risk_pct"))


def _pending_offer(con, aid: int):
    r = con.execute("SELECT * FROM copy_limit_offers WHERE account_id=? AND status='pending' ORDER BY id DESC LIMIT 1", (aid,)).fetchone()
    if r and _now() - r["created_at"] > OFFER_TTL:
        con.execute("UPDATE copy_limit_offers SET status='expired', decided_at=? WHERE id=?", (_now(), r["id"]))
        con.commit()
        return None
    return r


async def admin_offer(request):
    """Admin proposes a higher per-trade limit for a member's account. Nothing changes until the member accepts."""
    u = auth.require_admin(request)
    d = await auth._json(request)
    pct = _num(d, "pct", 0.05, LIMIT_MAX, allow_none=False)
    msg = str(d.get("message") or "").strip()[:600]
    with closing(ea.db()) as con:
        m = con.execute("SELECT account_id, user_id FROM copy_members WHERE account_id=?", (d.get("account_id"),)).fetchone() if d.get("account_id") is not None else None
        if not m or m["account_id"] == master_id(con):
            raise HTTPException(404, "That account does not have copy trading set up yet")
        aid, uid = m["account_id"], m["user_id"]
        cur = effective_limit(con, aid)
        if pct <= cur:
            raise HTTPException(422, f"The member's limit is already {cur:g}%. An offer must be higher.")
        con.execute("UPDATE copy_limit_offers SET status='cancelled', decided_at=? WHERE account_id=? AND status='pending'", (_now(), aid))
        oid = con.insert("INSERT INTO copy_limit_offers(account_id,user_id,from_pct,offered_pct,message,status,admin_id,created_at) VALUES(?,?,?,?,?,'pending',?,?)",
                         (aid, uid, cur, pct, msg, u["id"], _now()))
        con.commit()
    _tell(uid, f"TradeLens suggests raising your copy trading limit from {cur:g}% to {pct:g}% of your balance per trade, so the team's larger trades can be copied to you. "
               f"{msg + ' ' if msg else ''}Nothing changes unless you accept. Open the MT5 tab, Copy trading, and choose Accept or Decline. A higher limit means a single trade can lose more of your account. "
               f"Your daily loss limit and equity protection still apply. The offer expires in 7 days.")
    print(f"[copy] admin {u['id']} offered member {uid} a {pct:g}% limit (offer {oid})", flush=True)
    return JSONResponse({"ok": True, "id": oid})


async def admin_offer_cancel(request):
    auth.require_admin(request)
    d = await auth._json(request)
    with closing(ea.db()) as con:
        n = con.execute("UPDATE copy_limit_offers SET status='cancelled', decided_at=? WHERE id=? AND status='pending'", (_now(), d.get("id"))).rowcount
        con.commit()
    if not n:
        raise HTTPException(404, "No pending offer with that id")
    return JSONResponse({"ok": True})


async def me_offer(request):
    """The member accepts or declines an offered limit. Accepting sets their own copy limit; they can change it again whenever they like."""
    u = auth.require_user(request)
    d = await auth._json(request)
    with closing(ea.db()) as con:
        o = con.execute("SELECT * FROM copy_limit_offers WHERE id=? AND user_id=?", (d.get("id"), u["id"])).fetchone()
        if not o or o["status"] != "pending" or _now() - o["created_at"] > OFFER_TTL:
            raise HTTPException(409, "This offer is no longer open")
        accept = d.get("accept") is True
        if accept:
            if not con.execute("UPDATE copy_members SET max_risk_pct=?, updated_at=? WHERE account_id=? AND user_id=?", (o["offered_pct"], _now(), o["account_id"], u["id"])).rowcount:
                raise HTTPException(409, "Copy trading is not set up on this account")
        con.execute("UPDATE copy_limit_offers SET status=?, decided_at=? WHERE id=?", ("accepted" if accept else "declined", _now(), o["id"]))
        con.commit()
    try:
        from . import admin_alerts
        admin_alerts.limit_offer_answer(u["id"], o["id"], accept, o["offered_pct"])
    except Exception:
        pass
    return JSONResponse({"ok": True, "accepted": accept, "limit_pct": o["offered_pct"] if accept else o["from_pct"]})


def setup_board(mid) -> list:
    """Members who have paid for (or been given) copy trading, with where each one stands: no MT5 yet, connected but not copying, copying."""
    ck = sorted(copy_plan.copy_keys())
    ids = set()
    try:
        with closing(copy_plan.credits.db()) as c:
            if ck:
                ids |= {r["user_id"] for r in c.execute("SELECT user_id FROM billing_subs WHERE ends_at>? AND plan IN (%s)" % ",".join("?" * len(ck)), (_now(), *ck)).fetchall()}
    except Exception as e:
        print(f"[copy] setup board: {type(e).__name__}", flush=True)
    out = []
    with closing(ea.db()) as con:
        ids |= {r["user_id"] for r in con.execute("SELECT user_id FROM copy_subs WHERE ends_at>?", (_now(),)).fetchall()}
        for uid in sorted(ids):
            u = con.execute("SELECT id, email, tier, paid_tier FROM users WHERE id=?", (uid,)).fetchone()
            if not u:
                continue
            st = copy_plan.state({"id": uid, "tier": u["tier"], "paid_tier": u["paid_tier"]}, con)
            if not st["copy"]:
                continue
            accts = [a for a in ea.user_accounts(con, uid) if a["id"] != mid]
            rows = []
            for a in accts:
                m = con.execute("SELECT enabled, mode, how FROM copy_members WHERE account_id=?", (a["id"],)).fetchone()
                off = _pending_offer(con, a["id"]) if m else None
                rows.append({"id": a["id"], "label": a["label"], "connected": ea._connected(a), "limit_pct": effective_limit(con, a["id"]) if m else None,
                             "offer": {"id": off["id"], "pct": off["offered_pct"]} if off else None,
                             "state": "off" if m and not m["enabled"] else ("on" if m else "not_set_up"), "mode": m["mode"] if m else None, "how": m["how"] if m else None})
            out.append({"user_id": uid, "email": u["email"], "until": st["until"], "swap": st["swap"], "accounts": rows})
    out.sort(key=lambda r: (not r["accounts"], any(a["state"] == "on" for a in r["accounts"])))
    return out[:100]


async def admin_member(request):
    """Set copy trading up for a member who has paid for it (their MT5 account must already be connected). Optionally tell them."""
    u = auth.require_admin(request)
    d = await auth._json(request)
    with closing(ea.db()) as con:
        r = con.execute("SELECT id FROM users WHERE LOWER(email)=LOWER(?)", (str(d.get("email", "")).strip(),)).fetchone() if d.get("email") else \
            con.execute("SELECT id FROM users WHERE id=?", (d.get("user_id"),)).fetchone()
        if not r:
            raise HTTPException(404, "No member with that email")
        uid, mid = r["id"], master_id(con)
        accts = [a for a in ea.user_accounts(con, uid) if a["id"] != mid]
        if not accts:
            raise HTTPException(409, "This member has not connected an MT5 account yet")
        done = [a["id"] for a in accts if enrol(con, a["id"], uid, "admin")]
        if not done and not any(con.execute("SELECT 1 FROM copy_members WHERE account_id=?", (a["id"],)).fetchone() for a in accts):
            raise HTTPException(409, "This member does not have an active copy trading plan (or their plan swaps signals for copy trading and they must switch it themselves)")
    note = str(d.get("message") or "").strip()[:800]
    if note:
        _tell(uid, note)
    print(f"[copy] admin {u['id']} set up copy trading for member {uid}: {len(done)} account(s)", flush=True)
    return JSONResponse({"ok": True, "set_up": len(done), "already": len(accts) - len(done)})


async def admin_master(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    with closing(ea.db()) as con:
        a = ea.resolve(con, u["id"], d.get("account"), explicit=True)
        now, cur = _now(), master_id(con)
        # A flag whose master account no longer exists (it was removed) can never be closed by the master: end it, with its waiting copies, so it cannot block anything.
        for f in con.execute("SELECT id FROM copy_flags WHERE status='open' AND master_account_id NOT IN (SELECT id FROM ea_accounts)").fetchall():
            con.execute("UPDATE copy_flags SET status='closed', closed_at=? WHERE id=?", (now, f["id"]))
            con.execute("UPDATE copy_jobs SET status='closed', note='Master account removed' WHERE flag_id=? AND status IN ('waiting','sent','open')", (f["id"],))
        if cur and cur != a["id"] and con.execute("SELECT 1 FROM copy_flags WHERE status='open'").fetchone():
            raise HTTPException(409, "End the open flagged trades before changing the master account")
        con.execute("DELETE FROM copy_members WHERE account_id=?", (a["id"],))
        con.execute("INSERT INTO ea_meta(k,v) VALUES('copy_master',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(a["id"]),))
        con.commit()
    return JSONResponse({"ok": True, "master": a["id"]})


async def admin_auto(request):
    """Switch automatic copying of every master trade on or off. Switching on: trades already open stay the master's own."""
    u = auth.require_admin(request)
    d = await auth._json(request)
    if not isinstance(d.get("enabled"), bool):
        raise HTTPException(422, "enabled must be true or false")
    with closing(ea.db()) as con:
        mid = master_id(con)
        if d["enabled"]:
            if not mid:
                raise HTTPException(409, "Choose the master MT5 account first")
            row = con.execute("SELECT * FROM ea_accounts WHERE id=?", (mid,)).fetchone()
            st, _ = _state(con, mid)
            if not row or not st or not ea._connected(dict(row)):
                raise HTTPException(409, "The master MT5 account is not connected right now. Connect it first, so the trades open now can be left alone")
            auto_baseline(con, mid, st, "Already open when automatic copying was switched on, so it was not copied")
            con.execute("INSERT INTO ea_meta(k,v) VALUES('copy_auto_since',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(_now()),))
        con.execute("INSERT INTO ea_meta(k,v) VALUES('copy_auto',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", ("1" if d["enabled"] else "0",))
        con.commit()
    return JSONResponse({"ok": True, "enabled": d["enabled"]})


async def admin_flag(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    try:
        ticket = int(d.get("ticket"))
    except (TypeError, ValueError):
        raise HTTPException(422, "ticket must be a number")
    with closing(ea.db()) as con:
        return JSONResponse(create_flag(con, u["id"], ticket))


async def admin_flag_close(request):
    auth.require_admin(request)
    fid = request.path_params["fid"]
    with closing(ea.db()) as con:
        f = con.execute("SELECT status FROM copy_flags WHERE id=?", (fid,)).fetchone()
        if not f:
            raise HTTPException(404, "Flag not found")
        con.execute("UPDATE copy_flags SET status='closed', closed_at=? WHERE id=? AND status='open'", (_now(), fid))
        n = request_close(con, fid)
    return JSONResponse({"ok": True, "closing": n})


async def admin_flag_jobs(request):
    auth.require_admin(request)
    with closing(ea.db()) as con:
        rows = con.execute("SELECT j.*, u.email FROM copy_jobs j JOIN users u ON u.id=j.user_id WHERE j.flag_id=? ORDER BY j.id",
                           (request.path_params["fid"],)).fetchall()
    return JSONResponse([{**_job_out(dict(r)), "email": r["email"], "close_req": bool(r["close_req"])} for r in rows])


async def admin_sub(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    with closing(ea.db()) as con:
        uid = d.get("user_id")
        if uid is None and d.get("email"):
            r = con.execute("SELECT id FROM users WHERE LOWER(email)=LOWER(?)", (str(d["email"]).strip(),)).fetchone()
            uid = r["id"] if r else None
        r = con.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone() if uid is not None else None
        if not r:
            raise HTTPException(404, "No member with that email")
        uid = r["id"]
        now = _now()
        if d.get("revoke"):
            con.execute("UPDATE copy_subs SET ends_at=?, updated_at=?, admin_id=? WHERE user_id=?", (now, now, u["id"], uid))
            con.execute("UPDATE copy_members SET enabled=0, updated_at=? WHERE user_id=?", (now, uid))
            con.execute("UPDATE copy_jobs SET status='skipped', note='Copy trading subscription ended' WHERE user_id=? AND status='waiting'", (uid,))
            con.commit()
            return JSONResponse({"ok": True, "revoked": True})
        try:
            days = int(d.get("days"))
        except (TypeError, ValueError):
            raise HTTPException(422, "days must be a whole number")
        if not 1 <= days <= SUB_MAX_DAYS:
            raise HTTPException(422, f"days must be between 1 and {SUB_MAX_DAYS}")
        cur = con.execute("SELECT ends_at FROM copy_subs WHERE user_id=?", (uid,)).fetchone()
        start = max(now, cur["ends_at"] if cur else 0)
        ends = start + days * 86400
        con.execute("INSERT INTO copy_subs(user_id,ends_at,note,admin_id,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                    "ends_at=excluded.ends_at, note=excluded.note, admin_id=excluded.admin_id, updated_at=excluded.updated_at",
                    (uid, ends, str(d.get("note") or "")[:200], u["id"], now))
        con.commit()
        mid = master_id(con)
        for a in ea.user_accounts(con, uid):                       # a connected account starts copying now, without waiting for its next report
            if a["id"] != mid:
                try:
                    enrol(con, a["id"], uid, "admin")
                except Exception as e:
                    con.raw.rollback()
                    print(f"[copy] set-up after grant failed: {type(e).__name__}", flush=True)
    return JSONResponse({"ok": True, "ends_at": ends})


routes = [
    Route("/api/copy/me", me_get, methods=["GET"]),
    Route("/api/copy/me/settings", me_settings, methods=["POST"]),
    Route("/api/copy/admin", admin_get, methods=["GET"]),
    Route("/api/copy/admin/master", admin_master, methods=["POST"]),
    Route("/api/copy/admin/auto", admin_auto, methods=["POST"]),
    Route("/api/copy/admin/flag", admin_flag, methods=["POST"]),
    Route("/api/copy/admin/flag/{fid:int}/close", admin_flag_close, methods=["POST"]),
    Route("/api/copy/admin/flag/{fid:int}", admin_flag_jobs, methods=["GET"]),
    Route("/api/copy/admin/subscription", admin_sub, methods=["POST"]),
    Route("/api/copy/admin/member", admin_member, methods=["POST"]),
    Route("/api/copy/admin/limit-offer", admin_offer, methods=["POST"]),
    Route("/api/copy/admin/limit-offer/cancel", admin_offer_cancel, methods=["POST"]),
    Route("/api/copy/me/limit-offer", me_offer, methods=["POST"]),
]
