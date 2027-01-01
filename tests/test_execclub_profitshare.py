"""Executive Club profit sharing and MT5 rules: live USD only, commission and swap in the ledger, high-water mark,
losses recovered first, statements and settlement, withdrawal lowering the HWM, equity maximum and the
withdrawal-before-a-new-session gate, AI trading gate and AutoTrading permission.
Run: python3 tests/test_execclub_profitshare.py   (own process, temp SQLite database, no network)."""
import json
import os
import secrets
import sys
import tempfile
import time
import types
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import httpx  # noqa: F401
except ImportError:
    import httpx2 as httpx
    sys.modules["httpx"] = httpx
for _n in ("websockets", "pywebpush", "psycopg", "psycopg.rows"):
    try:
        __import__(_n)
    except ImportError:
        sys.modules[_n] = types.ModuleType(_n)
os.environ.update(DRIVERLINE_SECRET="s" * 40)
os.environ.pop("DATABASE_URL", None)

from app import auth, dbx                                          # noqa: E402

dbx.SQLITE_PATH = Path(tempfile.mkdtemp()) / "t.db"
from starlette.testclient import TestClient                        # noqa: E402
from app import autotrade, credits, ea, execclub, execclub_billing, execclub_mt5, main  # noqa: E402

_seq = [0]
ADMIN = {}


def mk(tier="free"):
    _seq[0] += 1
    email = f"p{_seq[0]}@t.example"
    with closing(auth.db()) as con:
        uid = con.insert("INSERT INTO users(email,pw_hash,tier,created_at) VALUES(?,?,?,?)",
                         (email, "h", tier, "2026-01-01T00:00:00"))
        con.commit()
    c = TestClient(main.app)
    c.cookies.set(auth.COOKIE, auth.make_token(uid, "h"))
    return uid, c, email


def sql(q, *a):
    with closing(credits.db()) as con:
        r = con.execute(q, a)
        rows = r.fetchall() if q.lstrip().upper().startswith("SELECT") else None
        con.commit()
        return rows


def put(k, v):
    sql("INSERT INTO ec_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", k, v)


def accept_all(c, option="profit_share"):
    """Accept every agreement, except the billing option terms the member did not choose (they are exclusive)."""
    for a in c.get("/api/execclub/agreements").json()["agreements"]:
        k = a["kind"]
        if k in ("fee_billing", "profit_share") and k != option:
            continue
        assert c.post("/api/execclub/agreements/accept", json={"kind": k}).status_code == 200, k


def onboard(admin, tier="executive", equity=10000, option="profit_share"):
    uid, c, email = mk()
    inv = admin.post("/api/admin/execclub/invitations", json={"email": email, "tier": tier}).json()["invitation"]
    mid = c.post("/api/execclub/redeem", json={"code": inv["code"]}).json()["member"]["id"]
    accept_all(c, option)
    r = admin.post(f"/api/admin/execclub/members/{mid}/approve", json={"equity_usd": equity})
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/admin/execclub/members/{mid}/fee", json={"reference": f"BANK-{mid}"})
    assert r.status_code == 200, r.text
    assert c.get("/api/execclub").json()["member"]["status"] == "active"
    return {"uid": uid, "c": c, "email": email, "mid": mid, "tier": tier, "equity": equity}


def ea_account(uid, live=True, currency="USD", equity=10000):
    with closing(ea.db()) as con:
        aid = con.insert("INSERT INTO ea_accounts(user_id,label,key_hash,created_at) VALUES(?,?,?,?)",
                         (uid, "Live " + secrets.token_hex(2), "k" + secrets.token_hex(8), int(time.time())))
        con.commit()
    set_state(aid, live=live, currency=currency, equity=equity)
    return aid


def set_state(aid, live=True, currency="USD", equity=10000):
    state = {"account": {"login": "12345678", "server": "Broker-Live", "currency": currency, "balance": equity,
                         "equity": equity, "demo": not live}}
    with closing(ea.db()) as con:
        con.execute("INSERT INTO ea_acct_state(account_id,state,specs,updated_at) VALUES(?,?,NULL,?) "
                    "ON CONFLICT(account_id) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
                    (aid, json.dumps(state), int(time.time())))
        con.commit()
    return state


def link(admin, m, live=True, currency="USD", equity=None):
    aid = ea_account(m["uid"], live=live, currency=currency, equity=equity or m["equity"])
    r = admin.post("/api/admin/execclub/accounts/link", json={"member_id": m["mid"], "ea_account_id": aid})
    return aid, r


def report(m, aid, equity=None, live=True, currency="USD", now=None):
    state = set_state(aid, live=live, currency=currency, equity=equity if equity is not None else m["equity"])
    with closing(execclub_mt5.db()) as con:
        execclub_mt5.on_report(con, m["uid"], aid, state, now or int(time.time()))


def deal(i, profit, commission=0.0, swap=0.0, closed=None, symbol="XAUUSD"):
    return {"id": i, "ticket": i, "symbol": symbol, "type": "BUY", "volume": 0.1, "open": 100.0, "close": 101.0,
            "profit": profit, "commission": commission, "swap": swap, "opened": int(time.time()) - 3600,
            "closed": int(closed if closed is not None else time.time() + 5), "reason": "tp"}


def option_share(m, aid):
    r = m["c"].post("/api/execclub/billing/option", json={"account_id": acct_row(aid)["id"], "mode": "share"})
    assert r.status_code == 200, r.text


def acct_row(aid):
    return dict(sql("SELECT * FROM ec_accounts WHERE ea_account_id=?", aid)[0])


def hwm_row(aid):
    r = sql("SELECT hwm_cents FROM ec_highwater WHERE account_id=?", acct_row(aid)["id"])
    return r[0]["hwm_cents"] if r else 0


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        execclub.db().close()
        credits.db().close()
        ea.db().close()
        aid, a, _ = mk("admin")
        cls.ADMIN = {"uid": aid, "c": a, "mid": None}
        ADMIN.update(cls.ADMIN)
        put("mode", "public")

    def setUp(self):
        put("mode", "public")

    def ready(self, tier="executive", equity=10000, balance_equity=None):
        m = onboard(self.ADMIN["c"], tier, equity)
        aid, r = link(self.ADMIN["c"], m, equity=balance_equity or equity)
        self.assertEqual(r.status_code, 200, r.text)
        option_share(m, aid)
        return m, aid


class QuarterMathTests(unittest.TestCase):
    def test_quarter_bounds(self):
        ts = lambda y, mo, d: int(datetime(y, mo, d, 12, 0, tzinfo=timezone.utc).timestamp())
        for y, mo, d, sy, sm, ey, em in ((2026, 1, 15, 2026, 1, 2026, 4), (2026, 3, 31, 2026, 1, 2026, 4),
                                         (2026, 4, 1, 2026, 4, 2026, 7), (2026, 9, 30, 2026, 7, 2026, 10),
                                         (2026, 10, 1, 2026, 10, 2027, 1), (2026, 12, 31, 2026, 10, 2027, 1)):
            s, e = execclub_billing.quarter_bounds(ts(y, mo, d))
            self.assertEqual(datetime.fromtimestamp(s, tz=timezone.utc).date(), datetime(sy, sm, 1).date())
            self.assertEqual(datetime.fromtimestamp(e, tz=timezone.utc).date(), datetime(ey, em, 1).date())
            self.assertEqual(execclub_billing.quarter_bounds(s)[0], s)

    def test_fee_is_15_percent_in_cents(self):
        self.assertEqual(execclub_billing.qfee_cents(1_000_000), 150_000)
        self.assertEqual(execclub_billing.qfee_cents(5_000_000), 750_000)
        self.assertEqual(execclub_billing.qfee_cents(15_000_000), 2_250_000)
        self.assertEqual(execclub_billing.qfee_cents(50_000_000), 7_500_000)


class Mt5LinkTests(Base):
    def test_only_live_usd_accounts_can_be_linked(self):
        uid, c, email = mk()
        inv = self.ADMIN["c"].post("/api/admin/execclub/invitations", json={"email": email, "tier": "executive"}).json()["invitation"]
        mid = c.post("/api/execclub/redeem", json={"code": inv["code"]}).json()["member"]["id"]
        for k in ("membership_terms", "risk_disclosure"):
            c.post("/api/execclub/agreements/accept", json={"kind": k})
        self.ADMIN["c"].post(f"/api/admin/execclub/members/{mid}/approve", json={"equity_usd": 10000})
        m = {"uid": uid, "c": c, "mid": mid, "equity": 10000}
        aid_live = ea_account(uid, live=True, currency="USD")
        r = self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": mid, "ea_account_id": aid_live})
        self.assertEqual(r.status_code, 409)                              # mt5_authorization not accepted yet
        c.post("/api/execclub/agreements/accept", json={"kind": "mt5_authorization"})
        for live, cur in ((False, "USD"), (True, "EUR"), (True, "GBP")):
            aid = ea_account(uid, live=live, currency=cur)
            r = self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": mid, "ea_account_id": aid})
            self.assertEqual(r.status_code, 422, (live, cur, r.text))
        aid_nostate = None
        with closing(ea.db()) as con:
            aid_nostate = con.insert("INSERT INTO ea_accounts(user_id,label,key_hash,created_at) VALUES(?,?,?,?)",
                                     (uid, "NoReport", "n" + secrets.token_hex(8), int(time.time())))
            con.commit()
        r = self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": mid, "ea_account_id": aid_nostate})
        self.assertEqual(r.status_code, 422)
        r = self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": mid, "ea_account_id": aid_live})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["account"]["status"], "linked")
        self.assertEqual(self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": mid, "ea_account_id": aid_live}).status_code, 409)
        # another member's account cannot be linked
        other = onboard(self.ADMIN["c"])
        r = self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": other["mid"], "ea_account_id": aid_live})
        self.assertEqual(r.status_code, 404)
        # permissions
        anon = TestClient(main.app)
        self.assertEqual(anon.post("/api/admin/execclub/accounts/link", json={"member_id": mid, "ea_account_id": aid_live}).status_code, 401)
        self.assertEqual(c.post("/api/admin/execclub/accounts/link", json={"member_id": mid, "ea_account_id": aid_live}).status_code, 403)
        self.assertEqual(c.get("/api/execclub/accounts").status_code, 200)
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/accounts/{acct_row(aid_live)['id']}/unlink").status_code, 200)

    def test_observed_equity_follows_the_ea_report(self):
        m, aid = self.ready()
        report(m, aid, equity=10500)
        ev = sql("SELECT observed_equity_cents FROM ec_equity_events WHERE account_id=? AND kind='observed' ORDER BY id DESC LIMIT 1",
                 acct_row(aid)["id"])[0]
        self.assertEqual(ev["observed_equity_cents"], 1_050_000)
        report(m, aid, equity=10500)
        n = sql("SELECT COUNT(*) AS c FROM ec_equity_events WHERE account_id=? AND kind='observed'", acct_row(aid)["id"])[0]["c"]
        self.assertEqual(n, 2)                                           # linked value + 10500, unchanged repeat adds none
        report(m, aid, equity=10500, live=False)                          # a demo report makes the link invalid
        self.assertEqual(acct_row(aid)["status"], "invalid")


class ProfitShareTests(Base):
    def test_ledger_includes_commission_and_swap_and_is_idempotent(self):
        m, aid = self.ready("executive", 10000)
        now = int(time.time()) + 10
        since = acct_row(aid)["billing_since"]
        # a deal closed before profit-share billing started is ignored
        execclub_mt5.on_closed(m["uid"], aid, [deal(1, 999.0, closed=since - 50)], 0)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_ps_ledger WHERE account_id=?", acct_row(aid)["id"])[0]["c"], 0)
        deals = [deal(11, 1000.0, -50.0, -10.0, now), deal(12, -1200.0, -10.0, -5.0, now + 1), deal(13, 500.0, -10.0, -5.0, now + 2)]
        self.assertEqual(execclub_mt5.on_closed(m["uid"], aid, deals, 0), 3)
        self.assertEqual(execclub_mt5.on_closed(m["uid"], aid, deals, 0), 0)          # repeat never double counts
        rows = sql("SELECT * FROM ec_ps_ledger WHERE account_id=? ORDER BY deal_id", acct_row(aid)["id"])
        self.assertEqual(len(rows), 3)
        by = {r["deal_id"]: r for r in rows}
        self.assertEqual((by["11"]["profit_cents"], by["11"]["commission_cents"], by["11"]["swap_cents"], by["11"]["net_cents"]),
                         (100_000, -5_000, -1_000, 94_000))
        self.assertEqual(by["12"]["net_cents"], -121_500)
        self.assertEqual(by["13"]["net_cents"], 48_500)
        self.assertEqual(sum(r["net_cents"] for r in rows), 21_000)

    def test_statement_charges_only_eligible_profit_and_settlement_is_one_time(self):
        m, aid = self.ready("executive", 10000)
        now = int(time.time()) + 10
        execclub_mt5.on_closed(m["uid"], aid, [deal(11, 1000.0, -50.0, -10.0, now),
                                               deal(12, -1200.0, -10.0, -5.0, now + 1),
                                               deal(13, 500.0, -10.0, -5.0, now + 2)], 0)
        pid = sql("SELECT id FROM ec_ps_periods WHERE account_id=? AND status='open'", acct_row(aid)["id"])[0]["id"]
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/billing/periods/{pid}/settle", json={"reference": "PAY-1"}).status_code, 409)
        r = self.ADMIN["c"].post(f"/api/admin/execclub/billing/periods/{pid}/close")
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()["period"]
        self.assertEqual((p["status"], p["realized_net_usd"], p["eligible_profit_usd"], p["firm_share_usd"], p["member_share_usd"]),
                         ("due", 210.0, 210.0, 105.0, 105.0))
        self.assertEqual(hwm_row(aid), 21_000)
        st = m["c"].get(f"/api/execclub/statements/{pid}")
        self.assertEqual(st.status_code, 200, st.text)
        s = st.json()["statement"]
        self.assertEqual((s["firm_share_usd"], s["member_share_usd"]), (105.0, 105.0))
        self.assertEqual(len(s["ledger"]), 3)
        self.assertEqual((s["ledger"][0]["profit_usd"], s["ledger"][0]["commission_usd"], s["ledger"][0]["swap_usd"], s["ledger"][0]["net_usd"]),
                         (1000.0, -50.0, -10.0, 940.0))
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/billing/periods/{pid}/close").status_code, 409)
        other = onboard(self.ADMIN["c"])
        self.assertEqual(other["c"].get(f"/api/execclub/statements/{pid}").status_code, 404)
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/billing/periods/{pid}/settle", json={"reference": ""}).status_code, 422)
        self.assertEqual(m["c"].post(f"/api/admin/execclub/billing/periods/{pid}/settle", json={"reference": "X"}).status_code, 403)
        r = self.ADMIN["c"].post(f"/api/admin/execclub/billing/periods/{pid}/settle", json={"reference": "TX-ABC", "note": "bank transfer"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["period"]["status"], r.json()["period"]["reference"]), ("settled", "TX-ABC"))
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/billing/periods/{pid}/settle", json={"reference": "TX-ABC"}).status_code, 409)
        self.assertEqual(m["c"].get("/api/execclub/statements").json()["statements"][0]["status"], "settled")

    def test_high_water_mark_recovers_losses_before_new_profit_share(self):
        m, aid = self.ready("executive", 10000)
        arow = acct_row(aid)
        # quarter 1: +$1000 net -> firm 50% of 1000 = 500, HWM 1000
        t = int(time.time()) + 10
        execclub_mt5.on_closed(m["uid"], aid, [deal(101, 1000.0, 0.0, 0.0, t)], 0)
        pid1 = sql("SELECT id FROM ec_ps_periods WHERE account_id=? AND status='open'", arow["id"])[0]["id"]
        with closing(execclub_billing.db()) as con:
            p1 = execclub_billing.close_period(con, pid1, None, now=t + 5)
            con.commit()
        self.assertEqual((p1["firm_share_usd"], p1["eligible_profit_usd"]), (500.0, 1000.0))
        self.assertEqual(hwm_row(aid), 100_000)
        # quarter 2: -$500 -> nothing charged, HWM stays 1000, loss is carried
        qs2 = p1["ends_at"]
        with closing(execclub_billing.db()) as con:
            acct = dict(con.execute("SELECT * FROM ec_accounts WHERE id=?", (arow["id"],)).fetchone())
            p2 = execclub_billing._ensure_ps_period(con, acct, qs2 + 10, now=qs2 + 10, gate=False)
            con.commit()
        execclub_mt5.on_closed(m["uid"], aid, [deal(102, -500.0, 0.0, 0.0, qs2 + 100)], 0)
        with closing(execclub_billing.db()) as con:
            p2c = execclub_billing.close_period(con, p2["id"], None, now=p2["ends_at"] + 1)
            con.commit()
        self.assertEqual((p2c["firm_share_usd"], p2c["eligible_profit_usd"], p2c["realized_net_usd"], p2c["status"]), (0.0, 0.0, -500.0, "settled"))
        self.assertEqual(hwm_row(aid), 100_000)
        # quarter 3: +$800 -> first 500 recovers the loss, only 300 is eligible -> firm 150
        qs3 = p2["ends_at"]
        with closing(execclub_billing.db()) as con:
            acct = dict(con.execute("SELECT * FROM ec_accounts WHERE id=?", (arow["id"],)).fetchone())
            p3 = execclub_billing._ensure_ps_period(con, acct, qs3 + 10, now=qs3 + 10, gate=False)
            con.commit()
        execclub_mt5.on_closed(m["uid"], aid, [deal(103, 800.0, 0.0, 0.0, qs3 + 100)], 0)
        with closing(execclub_billing.db()) as con:
            p3c = execclub_billing.close_period(con, p3["id"], None, now=p3["ends_at"] + 1)
            con.commit()
        self.assertEqual((p3c["realized_net_usd"], p3c["eligible_profit_usd"], p3c["firm_share_usd"], p3c["member_share_usd"]),
                         (800.0, 300.0, 150.0, 150.0))
        self.assertEqual(hwm_row(aid), 130_000)

    def test_tier_shares_60_40_and_70_30(self):
        for tier, equity, firm, member in (("elite", 60000, 400.0, 600.0), ("sovereign", 200000, 300.0, 700.0)):
            m, aid = self.ready(tier, equity)
            t = int(time.time()) + 10
            execclub_mt5.on_closed(m["uid"], aid, [deal(201, 1000.0, 0.0, 0.0, t)], 0)
            pid = sql("SELECT id FROM ec_ps_periods WHERE account_id=? AND status='open'", acct_row(aid)["id"])[0]["id"]
            with closing(execclub_billing.db()) as con:
                p = execclub_billing.close_period(con, pid, None, now=t + 5)
                con.commit()
            self.assertEqual((p["firm_share_usd"], p["member_share_usd"]), (firm, member), tier)

    def test_withdrawal_lowers_the_high_water_mark(self):
        m, aid = self.ready("executive", 10000)
        arow = acct_row(aid)
        t = int(time.time()) + 10
        execclub_mt5.on_closed(m["uid"], aid, [deal(301, 1000.0, 0.0, 0.0, t)], 0)
        pid = sql("SELECT id FROM ec_ps_periods WHERE account_id=? AND status='open'", arow["id"])[0]["id"]
        with closing(execclub_billing.db()) as con:
            execclub_billing.close_period(con, pid, None, now=t + 5)
            con.commit()
        self.assertEqual(hwm_row(aid), 100_000)
        url = "/api/admin/execclub/ps/adjust"
        self.assertEqual(m["c"].post(url, json={"account_id": arow["id"], "kind": "withdrawal", "amount_usd": 400, "note": "x"}).status_code, 403)
        self.assertEqual(self.ADMIN["c"].post(url, json={"account_id": arow["id"], "kind": "withdrawal", "amount_usd": 0, "note": "none"}).status_code, 422)
        self.assertEqual(self.ADMIN["c"].post(url, json={"account_id": arow["id"], "kind": "withdrawal", "amount_usd": 400}).status_code, 422)
        r = self.ADMIN["c"].post(url, json={"account_id": arow["id"], "kind": "withdrawal", "amount_usd": 400, "note": "member withdrew profit"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["net_usd"], r.json()["total_realized_net_usd"], r.json()["hwm_usd"]), (-400.0, 600.0, 600.0))
        self.assertEqual(hwm_row(aid), 60_000)
        r = self.ADMIN["c"].post(url, json={"account_id": arow["id"], "kind": "adjustment", "amount_usd": -50, "note": "broker correction"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["total_realized_net_usd"], r.json()["hwm_usd"]), (550.0, 600.0))
        # an account not on profit sharing cannot take ledger entries
        m2 = onboard(self.ADMIN["c"])
        aid2, _ = link(self.ADMIN["c"], m2)
        r = self.ADMIN["c"].post(url, json={"account_id": acct_row(aid2)["id"], "kind": "adjustment", "amount_usd": 10, "note": "nope"})
        self.assertEqual(r.status_code, 409)

    def test_fee_mode_accounts_are_not_charged_profit_share(self):
        m = onboard(self.ADMIN["c"], "executive", 10000, option="fee_billing")
        aid, r = link(self.ADMIN["c"], m)
        m["c"].post("/api/execclub/billing/option", json={"account_id": acct_row(aid)["id"], "mode": "fee"})
        t = int(time.time()) + 10
        self.assertEqual(execclub_mt5.on_closed(m["uid"], aid, [deal(401, 500.0, 0.0, 0.0, t)], 0), 0)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_ps_ledger WHERE account_id=?", acct_row(aid)["id"])[0]["c"], 0)


class GateTests(Base):
    def test_ai_gate_requires_an_active_billing_option(self):
        m = onboard(self.ADMIN["c"], "executive", 10000)
        aid, r = link(self.ADMIN["c"], m)
        self.assertEqual(r.status_code, 200)
        user = {"id": m["uid"], "tier": "free"}
        with closing(execclub_mt5.db()) as con:
            g = execclub_mt5.ai_gate(user, con, aid)
            self.assertFalse(g["ok"])
            self.assertIn("billing option", g["reason"])
        option_share(m, aid)
        with closing(execclub_mt5.db()) as con:
            self.assertTrue(execclub_mt5.ai_trading_allowed(user, con, aid))
        with closing(ea.db()) as con:
            self.assertEqual(autotrade.allowed(con, user, aid), "")        # AutoTrading pass-through for the EC gate
        self.ADMIN["c"].post(f"/api/admin/execclub/members/{m['mid']}/suspend", json={"note": "review"})
        with closing(ea.db()) as con:
            self.assertNotEqual(autotrade.allowed(con, user, aid), "")
        self.assertFalse(execclub_mt5.ai_trading_allowed(user, None, aid))

    def test_live_equity_above_the_tier_maximum_stops_ai_trading(self):
        m, aid = self.ready("executive", 10000)
        report(m, aid, equity=60000)                                     # above the Executive $50,000 maximum
        with closing(execclub_mt5.db()) as con:
            g = execclub_mt5.ai_gate({"id": m["uid"], "tier": "free"}, con, aid)
        self.assertFalse(g["ok"])
        self.assertIn("maximum", g["reason"])

    def test_profits_above_operating_equity_must_be_withdrawn_before_a_new_session(self):
        m = onboard(self.ADMIN["c"], "executive", 10000)
        aid, _ = link(self.ADMIN["c"], m)
        option_share(m, aid)
        report(m, aid, equity=11000)                                     # above the approved $10,000 operating equity
        user = {"id": m["uid"], "tier": "free"}
        with closing(execclub_mt5.db()) as con:
            g = execclub_mt5.ai_gate(user, con, aid)
            self.assertFalse(g["ok"])
            self.assertIn("withdrawn", g["reason"])
            self.assertFalse(con.execute("SELECT 1 FROM ec_ps_periods WHERE account_id=? AND status='open'", (acct_row(aid)["id"],)).fetchone())
        report(m, aid, equity=10000)                                     # back to the approved operating equity
        with closing(execclub_mt5.db()) as con:
            self.assertTrue(execclub_mt5.ai_trading_allowed(user, con, aid))
            self.assertTrue(con.execute("SELECT 1 FROM ec_ps_periods WHERE account_id=? AND status='open'", (acct_row(aid)["id"],)).fetchone())

    def test_unsettled_statement_pauses_a_new_session(self):
        m, aid = self.ready("executive", 10000)
        t = int(time.time()) + 10
        execclub_mt5.on_closed(m["uid"], aid, [deal(501, 1000.0, 0.0, 0.0, t)], 0)
        pid = sql("SELECT id FROM ec_ps_periods WHERE account_id=? AND status='open'", acct_row(aid)["id"])[0]["id"]
        with closing(execclub_mt5.db()) as con:
            execclub_billing.close_period(con, pid, None, now=t + 5)
            con.commit()
        with closing(execclub_mt5.db()) as con:
            g = execclub_mt5.ai_gate({"id": m["uid"], "tier": "free"}, con, aid)
            self.assertFalse(g["ok"])
            self.assertIn("Settle", g["reason"])
        self.ADMIN["c"].post(f"/api/admin/execclub/billing/periods/{pid}/settle", json={"reference": "TX-9"})
        with closing(execclub_mt5.db()) as con:
            g = execclub_mt5.ai_gate({"id": m["uid"], "tier": "free"}, con, aid, now=t + 20)
        self.assertFalse(g["ok"])                                        # quarter already closed for this account
        self.assertIn("closed", g["reason"])

    def test_the_new_session_period_is_saved_when_the_gate_runs(self):
        m = onboard(self.ADMIN["c"], "executive", 10000)
        aid, r = link(self.ADMIN["c"], m)
        self.assertEqual(r.status_code, 200, r.text)
        option_share(m, aid)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_ps_periods WHERE account_id=?", acct_row(aid)["id"])[0]["c"], 0)
        with closing(execclub_mt5.db()) as con:
            self.assertTrue(execclub_mt5.ai_trading_allowed({"id": m["uid"], "tier": "free"}, con, aid))
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_ps_periods WHERE account_id=? AND status='open'", acct_row(aid)["id"])[0]["c"], 1)

    def test_member_api_shows_linked_accounts_and_gate(self):
        m, aid = self.ready("executive", 10000)
        d = m["c"].get("/api/execclub/accounts").json()
        self.assertEqual(len(d["accounts"]), 1)
        self.assertEqual(d["accounts"][0]["billing_mode"], "share")
        self.assertTrue(d["gate"]["ok"])
        self.assertTrue(d["can_report"])
        self.assertTrue(d["live_usd_only"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
