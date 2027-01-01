"""Executive Club billing: registration fee once, 15% quarterly fee priced on the server, quarterly expiry that does
not touch membership or the MT5 link, billing-option exclusivity, and no deduction from tokens or the wallet.
Run: python3 tests/test_execclub_billing.py   (own process, temp SQLite database, no network)."""
import os
import secrets
import sys
import tempfile
import types
import unittest
from contextlib import closing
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
from app import credits, ea, execclub, execclub_billing, execclub_mt5, main, wallet  # noqa: E402

_seq = [0]
ADMIN = {}


def mk(tier="free"):
    _seq[0] += 1
    email = f"b{_seq[0]}@t.example"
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
    sql("INSERT INTO billing_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", k, v)
    credits._cache["ts"] = 0


def ec_put(k, v):
    sql("INSERT INTO ec_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", k, v)


def accept_all(c, option="fee_billing"):
    """Accept every agreement, except the billing option terms the member did not choose (they are exclusive)."""
    for a in c.get("/api/execclub/agreements").json()["agreements"]:
        k = a["kind"]
        if k in ("fee_billing", "profit_share") and k != option:
            continue
        assert c.post("/api/execclub/agreements/accept", json={"kind": k}).status_code == 200, k


def applicant(admin, tier="executive", equity=20000, option="fee_billing"):
    uid, c, email = mk()
    inv = admin.post("/api/admin/execclub/invitations", json={"email": email, "tier": tier}).json()["invitation"]
    rr = c.post("/api/execclub/redeem", json={"code": inv["code"]})
    assert rr.status_code == 200, rr.text
    mid = rr.json()["member"]["id"]
    accept_all(c, option)
    r = admin.post(f"/api/admin/execclub/members/{mid}/approve", json={"equity_usd": equity})
    assert r.status_code == 200, r.text
    return {"uid": uid, "c": c, "email": email, "mid": mid, "tier": tier}


def pay_reg(m, expect=200):
    o = m["c"].post("/api/billing/order", json={"product": f"ec_reg_{m['tier']}", "method": "trc20", "accepted": True})
    assert o.status_code == expect, o.text
    if expect != 200:
        return o
    oid = o.json()["order"]["id"]
    r = ADMIN["c"].post(f"/api/admin/billing/order/{oid}/approve")
    assert r.status_code == 200, r.text
    return oid


def active(admin, tier="executive", equity=20000, option="fee_billing"):
    m = applicant(admin, tier, equity, option)
    pay_reg(m)
    return m


def ea_account(uid, live=True, currency="USD", equity=10000):
    with closing(ea.db()) as con:
        aid = con.insert("INSERT INTO ea_accounts(user_id,label,key_hash,created_at) VALUES(?,?,?,?)",
                         (uid, "Live " + secrets.token_hex(2), "k" + secrets.token_hex(8), 1766700000))
        state = {"account": {"login": "12345678", "server": "Broker-Live", "currency": currency, "balance": equity,
                             "equity": equity, "demo": not live}}
        con.execute("INSERT INTO ea_acct_state(account_id,state,updated_at) VALUES(?,?,?)", (aid, __import__("json").dumps(state), 1766700000))
        con.commit()
    return aid


def link(m, **kw):
    aid = ea_account(m["uid"], **kw)
    r = ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": m["mid"], "ea_account_id": aid})
    assert r.status_code == 200, r.text
    return aid


def ec_id(ea_aid):
    return sql("SELECT id FROM ec_accounts WHERE ea_account_id=?", ea_aid)[0]["id"]


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        execclub.db().close()
        credits.db().close()
        ea.db().close()
        aid, a, _ = mk("admin")
        cls.ADMIN = {"uid": aid, "c": a, "mid": None}
        ADMIN.update(cls.ADMIN)
        put("enabled", "1")
        put("pay_trc20", "TXaddress")

    def setUp(self):
        ec_put("mode", "public")
        put("enabled", "1")
        put("pay_trc20", "TXaddress")

    def tearDown(self):
        ec_put("mode", "public")


class RegistrationFeeTests(Base):
    def test_fee_is_paid_once_through_a_normal_billing_order(self):
        m = applicant(self.ADMIN["c"], "executive", 20000)
        # cannot pay before approval
        pre = applicant(self.ADMIN["c"], "executive", 20000)
        with closing(credits.db()) as con:
            con.execute("UPDATE ec_members SET status='applied' WHERE id=?", (pre["mid"],))
            con.commit()
        r = pre["c"].post("/api/billing/order", json={"product": "ec_reg_executive", "method": "trc20", "accepted": True})
        self.assertEqual(r.status_code, 409)
        # approved member: server price, nothing granted until the approval
        o = m["c"].post("/api/billing/order", json={"product": "ec_reg_executive", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)
        order = o.json()["order"]
        self.assertEqual((order["product"], order["amount_usd"], order["status"]), ("ec_reg_executive", 500.0, "pending"))
        self.assertEqual(sql("SELECT status FROM ec_members WHERE id=?", m["mid"])[0]["status"], "approved")
        self.assertEqual(credits.balance(m["uid"]), 0)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM billing_subs WHERE user_id=?", m["uid"])[0]["c"], 0)
        r = self.ADMIN["c"].post(f"/api/admin/billing/order/{order['id']}/approve")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/billing/order/{order['id']}/approve").status_code, 409)
        mem = sql("SELECT * FROM ec_members WHERE id=?", m["mid"])[0]
        self.assertEqual((mem["status"], mem["fee_expires_at"] - mem["fee_paid_at"]), ("active", 365 * 86400))
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_payments WHERE member_id=?", m["mid"])[0]["c"], 1)
        self.assertEqual(credits.balance(m["uid"]), 0)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM wallet_ledger WHERE user_id=?", m["uid"])[0]["c"], 0)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM billing_subs WHERE user_id=?", m["uid"])[0]["c"], 0)
        # a second registration order is refused by the server
        self.assertEqual(m["c"].post("/api/billing/order", json={"product": "ec_reg_executive", "method": "trc20", "accepted": True}).status_code, 409)
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/members/{m['mid']}/fee", json={"reference": "BANK-X"}).status_code, 409)

    def test_earlier_acceptance_stays_valid_when_the_agreement_text_is_unchanged(self):
        m = applicant(self.ADMIN["c"], "executive", 20000)
        old = "2026-12-v1"
        with closing(execclub.db()) as con:
            low = con.execute("SELECT MIN(id) AS m FROM ec_agreements").fetchone()["m"] - 1
            for kind in ("membership_terms", "risk_disclosure"):
                title, body = execclub.AGREEMENTS[kind]
                con.execute("INSERT INTO ec_agreements(id,kind,version,title,body,active,created_at) VALUES(?,?,?,?,?,1,?)",
                            (low, kind, old, title, body, 1766700000))
                low -= 1
                con.execute("DELETE FROM ec_acceptances WHERE user_id=? AND kind=?", (m["uid"], kind))
                con.execute("INSERT INTO ec_acceptances(user_id,kind,version,accepted_at) VALUES(?,?,?,?)",
                            (m["uid"], kind, old, 1766700000))
            con.commit()
        opts = {o["tier"]: o for o in m["c"].get("/api/billing").json()["ec_reg"]}
        self.assertTrue(opts["executive"]["available"], opts)
        o = m["c"].post("/api/billing/order", json={"product": "ec_reg_executive", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)

    def test_earlier_acceptance_does_not_count_when_the_text_changed(self):
        m = applicant(self.ADMIN["c"], "executive", 20000)
        o = m["c"].post("/api/billing/order", json={"product": "ec_reg_executive", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)
        self.ADMIN["c"].post(f"/api/admin/billing/order/{o.json()['order']['id']}/approve")
        with closing(execclub.db()) as con:
            low = con.execute("SELECT MIN(id) AS m FROM ec_agreements").fetchone()["m"] - 1
            con.execute("INSERT INTO ec_agreements(id,kind,version,title,body,active,created_at) VALUES(?,'fee_billing','old','old text','old text',1,?)",
                        (low, 1766700000))
            con.execute("DELETE FROM ec_acceptances WHERE user_id=? AND kind='fee_billing'", (m["uid"],))
            con.execute("INSERT INTO ec_acceptances(user_id,kind,version,accepted_at) VALUES(?,'fee_billing','old',?)",
                        (m["uid"], 1766700000))
            con.commit()
            self.assertNotIn("fee_billing", execclub.accepted_kinds(con, m["uid"]))
        r = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.assertEqual(r.status_code, 409)
        self.assertIn("fee_billing", r.text)

    def test_tier_prices_are_fixed_on_the_server(self):
        for tier, fee in (("elite", 1000.0), ("sovereign", 1500.0)):
            m = applicant(self.ADMIN["c"], tier, 60000 if tier == "elite" else 200000)
            o = m["c"].post("/api/billing/order", json={"product": f"ec_reg_{tier}", "method": "trc20", "accepted": True})
            self.assertEqual(o.status_code, 200, o.text)
            self.assertEqual(o.json()["order"]["amount_usd"], fee)
            wrong = m["c"].post("/api/billing/order", json={"product": "ec_reg_executive", "method": "trc20", "accepted": True})
            self.assertEqual(wrong.status_code, 409)                        # product must match the approved tier

    def test_ec_products_are_not_in_the_ordinary_shop(self):
        uid, c, _ = mk()
        keys = {p["key"] for p in c.get("/api/billing").json()["catalog"]}
        self.assertFalse(keys & set(credits.EC_KEYS))
        self.assertEqual(set(credits.EC_KEYS) & set(credits.CATALOG), set())
        self.assertTrue(set(credits.EC_KEYS) <= set(credits.REWARD_EXCLUDED_KEYS))

    def test_registration_fee_never_uses_wallet_or_signal_balance(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        with closing(credits.db()) as con:
            wallet.credit(con, m["uid"], 100000, "adjust", "seed-" + secrets.token_hex(3), "seed")
            con.commit()
        before_w, before_s = sql("SELECT balance_cents FROM wallet_balances WHERE user_id=?", m["uid"])[0]["balance_cents"], credits.balance(m["uid"])
        r = m["c"].post("/api/wallet/pay", json={"product": "ec_qfee", "accepted": True})
        self.assertEqual(r.status_code, 422)
        with closing(execclub_billing.db()) as con:
            con.execute("UPDATE ec_members SET fee_paid_at=NULL, fee_expires_at=NULL, status='approved' WHERE id=?", (m["mid"],))
            con.execute("DELETE FROM ec_payments WHERE member_id=?", (m["mid"],))
            con.commit()
        pay_reg(m)
        self.assertEqual(sql("SELECT balance_cents FROM wallet_balances WHERE user_id=?", m["uid"])[0]["balance_cents"], before_w)
        self.assertEqual(credits.balance(m["uid"]), before_s)


class QuarterlyFeeTests(Base):
    def test_fee_is_15_percent_of_approved_equity_and_covers_the_quarter(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        now = int(__import__("time").time())
        qs, qe = execclub_billing.quarter_bounds(now)
        self.assertLess(qs, now)
        self.assertGreater(qe, now)
        self.assertEqual(execclub_billing.quarter_bounds(qs)[0], qs)
        o = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)
        order = o.json()["order"]
        self.assertEqual(order["amount_usd"], 3000.0)                    # 15% of $20,000
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/billing/order/{order['id']}/approve").status_code, 200)
        p = sql("SELECT * FROM ec_service_periods WHERE member_id=? AND kind='quarterly'", m["mid"])[0]
        self.assertEqual((p["starts_at"], p["ends_at"], p["fee_cents"], p["status"]), (qs, qe, 300000, "active"))
        self.assertEqual(credits.balance(m["uid"]), 0)
        self.assertEqual(m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True}).status_code, 409)
        v = m["c"].get("/api/execclub/billing").json()
        self.assertTrue(v["fee_active"])
        self.assertEqual(v["service_periods"][0]["fee_usd"], 3000.0)

    def test_fee_uses_approved_equity_at_the_start_of_the_quarter(self):
        m = active(self.ADMIN["c"], "executive", 10000)
        r = self.ADMIN["c"].post(f"/api/admin/execclub/members/{m['mid']}/equity", json={"equity_usd": 45000, "note": "more funds"})
        self.assertEqual(r.status_code, 200)
        o = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)
        self.assertEqual(o.json()["order"]["amount_usd"], 1500.0)         # 15% of the $10,000 approved at the quarter start

    def test_an_order_from_an_earlier_quarter_cannot_be_granted_in_this_quarter(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        o = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)
        oid = o.json()["order"]["id"]
        qs, _ = execclub_billing.quarter_bounds(int(__import__("time").time()))
        sql("UPDATE billing_orders SET created_at=? WHERE id=?", qs - 100, oid)
        r = self.ADMIN["c"].post(f"/api/admin/billing/order/{oid}/approve")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(sql("SELECT status FROM billing_orders WHERE id=?", oid)[0]["status"], "pending")
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_service_periods WHERE member_id=?", m["mid"])[0]["c"], 0)

    def test_quarterly_expiry_leaves_membership_and_mt5_link_alone(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        aid = link(m)
        o = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.ADMIN["c"].post(f"/api/admin/billing/order/{o.json()['order']['id']}/approve")
        # choose Option A for the linked account and check the gate
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": ec_id(aid), "mode": "fee"}).status_code, 200)
        with closing(execclub_billing.db()) as con:
            acct = dict(con.execute("SELECT * FROM ec_accounts WHERE ea_account_id=?", (aid,)).fetchone())
            user = {"id": m["uid"], "tier": "free"}
            self.assertTrue(execclub_mt5.ai_trading_allowed(user, con, aid))
        p = sql("SELECT * FROM ec_service_periods WHERE member_id=? AND kind='quarterly'", m["mid"])[0]
        with closing(execclub_billing.db()) as con:
            res = execclub_billing.close_due(con, None, now=p["ends_at"] + 1)
            con.commit()
        self.assertGreaterEqual(res["fee_periods_expired"], 1)
        self.assertEqual(sql("SELECT status FROM ec_service_periods WHERE id=?", p["id"])[0]["status"], "expired")
        mem = sql("SELECT * FROM ec_members WHERE id=?", m["mid"])[0]
        acct = sql("SELECT * FROM ec_accounts WHERE ea_account_id=?", aid)[0]
        self.assertEqual((mem["status"], acct["status"], acct["billing_mode"]), ("active", "linked", "fee"))
        self.assertEqual(execclub.effective_status(dict(mem)), "active")
        self.assertTrue(credits.mt5_can_report({"id": m["uid"], "tier": "free"}))
        with closing(execclub_billing.db()) as con:
            g = execclub_mt5.ai_gate({"id": m["uid"], "tier": "free"}, con, aid, now=p["ends_at"] + 2)
        self.assertFalse(g["ok"])                                        # AI trading paused until the new quarter fee
        self.assertIn("quarterly AI fee", g["reason"])


class OptionExclusivityTests(Base):
    def test_fee_and_profit_share_are_mutually_exclusive_per_account_period(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        aid = link(m)
        # Option A first: paid for this quarter
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": ec_id(aid), "mode": "fee"}).status_code, 200)
        o = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.ADMIN["c"].post(f"/api/admin/billing/order/{o.json()['order']['id']}/approve")
        r = m["c"].post("/api/execclub/billing/option", json={"account_id": ec_id(aid), "mode": "share"})
        self.assertEqual(r.status_code, 409)
        # a fresh member on profit sharing: the fee cannot be bought while a period is open
        m2 = active(self.ADMIN["c"], "executive", 20000, option="profit_share")
        aid2 = link(m2)
        self.assertEqual(m2["c"].post("/api/execclub/billing/option", json={"account_id": ec_id(aid2), "mode": "share"}).status_code, 200)
        with closing(execclub_billing.db()) as con:
            acct = dict(con.execute("SELECT * FROM ec_accounts WHERE ea_account_id=?", (aid2,)).fetchone())
            execclub_mt5.on_closed(m2["uid"], aid2, [{"id": 9001, "symbol": "XAUUSD", "profit": 500.0, "commission": -5.0, "swap": -1.0,
                                                      "closed": int(__import__("time").time())}], 0)
            self.assertTrue(con.execute("SELECT 1 FROM ec_ps_periods WHERE account_id=? AND status='open'", (acct["id"],)).fetchone())
        self.assertEqual(m2["c"].post("/api/execclub/billing/option", json={"account_id": ec_id(aid2), "mode": "fee"}).status_code, 409)
        self.assertEqual(m2["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True}).status_code, 409)

    def test_member_can_accept_the_terms_of_only_one_option(self):
        m = applicant(self.ADMIN["c"], "executive", 20000, option="fee_billing")
        r = m["c"].post("/api/execclub/agreements/accept", json={"kind": "profit_share"})
        self.assertEqual(r.status_code, 409)
        self.assertNotIn("profit_share", m["c"].get("/api/execclub").json()["accepted"])
        m2 = applicant(self.ADMIN["c"], "executive", 20000, option="profit_share")
        r = m2["c"].post("/api/execclub/agreements/accept", json={"kind": "fee_billing"})
        self.assertEqual(r.status_code, 409)
        self.assertNotIn("fee_billing", m2["c"].get("/api/execclub").json()["accepted"])

    def test_one_option_per_membership_across_accounts_and_no_switch(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        aid1 = link(m)
        aid2 = link(m)
        eid1, eid2 = ec_id(aid1), ec_id(aid2)
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": eid1, "mode": "fee"}).status_code, 200)
        # the other option is refused on a second account of the same member
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": eid2, "mode": "share"}).status_code, 409)
        # the same option is fine on the second account
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": eid2, "mode": "fee"}).status_code, 200)
        self.assertEqual(m["c"].get("/api/execclub/billing").json()["option"], "fee")
        # unlinking and linking again does not unlock the other option
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/accounts/{eid1}/unlink").status_code, 200)
        aid3 = link(m)
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": ec_id(aid3), "mode": "share"}).status_code, 409)

    def test_profit_sharing_member_cannot_pay_or_be_granted_the_quarterly_fee(self):
        m = active(self.ADMIN["c"], "executive", 20000, option="profit_share")
        link(m)
        r = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(m["c"].get("/api/execclub/billing").json()["option"], "share")
        with closing(execclub_billing.db()) as con:
            self.assertEqual(execclub_billing._member_option(con, m["mid"]), "share")
            mem = dict(con.execute("SELECT * FROM ec_members WHERE id=?", (m["mid"],)).fetchone())
            with self.assertRaises(Exception) as cm:
                execclub_billing.grant(con, m["uid"], "ec_qfee", 999999, "ref", None)
            self.assertEqual(getattr(cm.exception, "status_code", None), 409)
            self.assertIsNotNone(mem)

    def test_option_validation_and_permissions(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        aid = link(m)
        eid = ec_id(aid)
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": eid, "mode": "free"}).status_code, 422)
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": 99999, "mode": "fee"}).status_code, 404)
        other = active(self.ADMIN["c"], "executive", 20000)
        self.assertEqual(other["c"].post("/api/execclub/billing/option", json={"account_id": eid, "mode": "fee"}).status_code, 404)   # not their account
        anon = TestClient(main.app)
        self.assertEqual(anon.get("/api/execclub/billing").status_code, 401)
        self.assertEqual(anon.post("/api/execclub/billing/option", json={"account_id": eid, "mode": "fee"}).status_code, 401)

    def test_non_member_cannot_buy_ec_products(self):
        uid, c, _ = mk()
        self.assertEqual(c.post("/api/billing/order", json={"product": "ec_reg_executive", "method": "trc20", "accepted": True}).status_code, 409)
        self.assertEqual(c.post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True}).status_code, 409)
        self.assertEqual(c.get("/api/execclub/billing").json()["member"], None)


class BillingPageEntryTests(Base):
    def test_billing_api_lists_the_quarterly_fee_for_an_active_member(self):
        m = active(self.ADMIN["c"], "executive", 20000)
        fee = m["c"].get("/api/billing").json()["ec_fee"]
        self.assertEqual((fee["key"], fee["usd"], fee["available"]), ("ec_qfee", 3000.0, True))
        # once the fee is paid for this quarter the row is hidden
        o = m["c"].post("/api/billing/order", json={"product": "ec_qfee", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/billing/order/{o.json()['order']['id']}/approve").status_code, 200)
        self.assertIsNone(m["c"].get("/api/billing").json()["ec_fee"])

    def test_quarterly_fee_row_hides_for_profit_sharing_members(self):
        m = active(self.ADMIN["c"], "executive", 20000, option="profit_share")
        self.assertIsNone(m["c"].get("/api/billing").json()["ec_fee"])

    def test_executive_billing_page_sends_members_to_billing_to_pay(self):
        page = self.ADMIN["c"].get("/executive-billing.html").text
        self.assertNotIn("Ask support for the address", page)
        self.assertNotIn("showManual", page)
        self.assertIn("/billing.html#ec", page)
        self.assertIn("ec_fee", self.ADMIN["c"].get("/billing.html").text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
