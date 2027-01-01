"""Executive Club end-to-end wiring: the real Starlette app serves the routes, the Companion EA report (with
commission and swap) feeds the profit-share ledger, permissions hold, and events/ROFR obey tier rules.
Run: python3 tests/test_execclub_wiring.py   (own process, temp SQLite database, no network)."""
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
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
from app import credits, ea, execclub, execclub_events, main        # noqa: E402

_seq = [0]
ADMIN = {}


def mk(tier="free"):
    _seq[0] += 1
    email = f"w{_seq[0]}@t.example"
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


def accept_all(c, option="profit_share"):
    """Accept every agreement, except the billing option terms the member did not choose (they are exclusive)."""
    for a in c.get("/api/execclub/agreements").json()["agreements"]:
        k = a["kind"]
        if k in ("fee_billing", "profit_share") and k != option:
            continue
        assert c.post("/api/execclub/agreements/accept", json={"kind": k}).status_code == 200, k


def onboard(admin, tier="executive", equity=10000):
    uid, c, email = mk()
    inv = admin.post("/api/admin/execclub/invitations", json={"email": email, "tier": tier}).json()["invitation"]
    mid = c.post("/api/execclub/redeem", json={"code": inv["code"]}).json()["member"]["id"]
    accept_all(c)
    assert admin.post(f"/api/admin/execclub/members/{mid}/approve", json={"equity_usd": equity}).status_code == 200
    assert admin.post(f"/api/admin/execclub/members/{mid}/fee", json={"reference": f"BANK-{mid}"}).status_code == 200
    return {"uid": uid, "c": c, "email": email, "mid": mid, "tier": tier, "equity": equity}


def make_ea_key(uid, label="Live"):
    raw = "dlk_" + secrets.token_urlsafe(24)
    with closing(ea.db()) as con:
        aid = con.insert("INSERT INTO ea_accounts(user_id,label,key_hash,created_at) VALUES(?,?,?,?)",
                         (uid, label + secrets.token_hex(2), hashlib.sha256(raw.encode()).hexdigest(), int(time.time())))
        con.commit()
    return aid, raw


def report_body(login="555111", currency="USD", demo=False, equity=12000.0, closed=None):
    body = {"account": {"login": login, "server": "Broker-Live", "currency": currency, "balance": equity, "equity": equity,
                        "margin_free": equity, "demo": demo, "remote_close": True, "manage_allowed": True,
                        "protect_allowed": True, "execute_allowed": True, "pending_allowed": True, "server_offset": 0},
            "today": {"closed_pnl": 0.0, "trades": 0}, "positions": [], "orders": [], "specs": []}
    if closed is not None:
        body["closed"] = closed
    return body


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


class AppWiringTests(Base):
    def test_routes_exist_and_permissions_hold(self):
        uid, c, _ = mk()
        anon = TestClient(main.app)
        self.assertEqual(anon.get("/api/execclub/public").status_code, 200)
        self.assertEqual(c.get("/api/execclub/public").json()["mode"], "public")
        self.assertEqual(len(c.get("/api/execclub/public").json()["tiers"]), 3)
        self.assertIn("risk_disclosure", c.get("/api/execclub/public").json())
        for path in ("/api/execclub", "/api/execclub/billing", "/api/execclub/accounts", "/api/execclub/events", "/api/execclub/rofr"):
            self.assertEqual(anon.get(path).status_code, 401, path)
        for path in ("/api/admin/execclub", "/api/admin/execclub/members", "/api/admin/execclub/invitations",
                     "/api/admin/execclub/billing", "/api/admin/execclub/accounts", "/api/admin/execclub/events",
                     "/api/admin/execclub/rofr"):
            self.assertEqual(anon.get(path).status_code, 401, path)
            self.assertEqual(c.get(path).status_code, 403, path)
            self.assertEqual(self.ADMIN["c"].get(path).status_code, 200, path)
        self.assertEqual(c.get("/api/execclub").status_code, 200)                  # public mode, signed in
        self.assertEqual(c.get("/api/execclub").json()["member"], None)

    def test_ec_products_are_not_in_the_shop_and_ordinary_products_are_unchanged(self):
        uid, c, _ = mk()
        keys = {p["key"] for p in c.get("/api/billing").json()["catalog"]}
        self.assertEqual(keys, {"topup", "boost", "plus", "pro", "copy", "vaultlite", "vault"})
        self.assertFalse(keys & set(credits.EC_KEYS))

    def test_ea_report_uses_the_executive_club_exception_and_feeds_profit_share(self):
        m = onboard(self.ADMIN["c"], "executive", 10000)
        aid, raw = make_ea_key(m["uid"])
        h = {"x-driverline-key": raw}
        # billing is open and this free-tier account has no paid plan: only the Executive Club exception lets the EA report
        self.assertFalse(credits.entitled({"id": m["uid"], "tier": "free"}, "mt5"))
        self.assertTrue(credits.mt5_can_report({"id": m["uid"], "tier": "free"}))
        ea._last_report.clear()
        r = self.ADMIN["c"].post("/api/ea/report", headers=h, json=report_body())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "OK")
        r = self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": m["mid"], "ea_account_id": aid})
        self.assertEqual(r.status_code, 200, r.text)
        eid = sql("SELECT id FROM ec_accounts WHERE ea_account_id=?", aid)[0]["id"]
        self.assertEqual(m["c"].post("/api/execclub/billing/option", json={"account_id": eid, "mode": "share"}).status_code, 200)
        now = int(time.time()) + 5
        closed = [{"id": 777, "symbol": "XAUUSD", "type": "BUY", "volume": 0.1, "open": 2400.0, "close": 2410.0, "sl": 2390.0,
                   "tp": 2420.0, "profit": 100.0, "commission": -7.0, "swap": -3.0, "opened": now - 600, "closed": now, "reason": "tp"}]
        ea._last_report.clear()
        r = m["c"].post("/api/ea/report", headers=h, json=report_body(equity=12100.0, closed=closed))
        self.assertEqual(r.status_code, 200, r.text)
        rows = sql("SELECT * FROM ec_ps_ledger WHERE account_id=?", sql("SELECT id FROM ec_accounts WHERE ea_account_id=?", aid)[0]["id"])
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["deal_id"], rows[0]["profit_cents"], rows[0]["commission_cents"], rows[0]["swap_cents"], rows[0]["net_cents"]),
                         ("777", 10_000, -700, -300, 9_000))
        # repeat report with the same closed deal never double counts
        ea._last_report.clear()
        r = m["c"].post("/api/ea/report", headers=h, json=report_body(equity=12100.0, closed=closed))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_ps_ledger WHERE account_id=?", sql("SELECT id FROM ec_accounts WHERE ea_account_id=?", aid)[0]["id"])[0]["c"], 1)
        # the linked account is live USD and equity snapshots were recorded
        self.assertEqual(m["c"].get("/api/execclub/accounts").json()["accounts"][0]["status"], "linked")
        obs = sql("SELECT observed_equity_cents FROM ec_equity_events WHERE account_id=? AND kind='observed' ORDER BY id DESC LIMIT 1",
                  sql("SELECT id FROM ec_accounts WHERE ea_account_id=?", aid)[0]["id"])[0]["observed_equity_cents"]
        self.assertEqual(obs, 1_210_000)

    def test_ea_report_from_a_demo_account_marks_the_link_invalid(self):
        m = onboard(self.ADMIN["c"], "executive", 10000)
        aid, raw = make_ea_key(m["uid"])
        ea._last_report.clear()
        self.assertEqual(self.ADMIN["c"].post("/api/ea/report", headers={"x-driverline-key": raw}, json=report_body(demo=True)).status_code, 200)
        r = self.ADMIN["c"].post("/api/admin/execclub/accounts/link", json={"member_id": m["mid"], "ea_account_id": aid})
        self.assertEqual(r.status_code, 422)                                      # a demo account can never be linked

    def test_member_self_links_and_unlinks_own_live_usd_account(self):
        m = onboard(self.ADMIN["c"], "executive", 10000)
        aid, raw = make_ea_key(m["uid"])
        ea._last_report.clear()
        self.assertEqual(self.ADMIN["c"].post("/api/ea/report", headers={"x-driverline-key": raw}, json=report_body()).status_code, 200)
        d = m["c"].get("/api/execclub/accounts").json()
        self.assertEqual([a["ea_account_id"] for a in d["available"] if a["eligible"]], [aid])
        r = m["c"].post("/api/execclub/accounts/link", json={"ea_account_id": aid})
        self.assertEqual(r.status_code, 200, r.text)
        eid = r.json()["account"]["id"]
        self.assertEqual(m["c"].get("/api/execclub/accounts").json()["accounts"][0]["id"], eid)
        self.assertEqual(m["c"].post("/api/execclub/accounts/link", json={"ea_account_id": aid}).status_code, 409)
        # another member cannot unlink it
        other = onboard(self.ADMIN["c"], "executive", 10000)
        self.assertEqual(other["c"].post(f"/api/execclub/accounts/{eid}/unlink").status_code, 404)
        self.assertEqual(m["c"].post(f"/api/execclub/accounts/{eid}/unlink").status_code, 200)
        after = m["c"].get("/api/execclub/accounts").json()
        self.assertEqual(after["accounts"], [])                                  # an unlinked account leaves the linked list
        self.assertTrue(avail_by_id := {a["ea_account_id"]: a for a in after["available"]}[aid]["eligible"])   # and can be linked again
        r = m["c"].post("/api/execclub/accounts/link", json={"ea_account_id": aid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["account"]["id"], eid)
        # a demo account is listed but cannot be linked
        demo_aid, demo_raw = make_ea_key(m["uid"], "Demo")
        ea._last_report.clear()
        self.ADMIN["c"].post("/api/ea/report", headers={"x-driverline-key": demo_raw}, json=report_body(demo=True))
        avail = {a["ea_account_id"]: a for a in m["c"].get("/api/execclub/accounts").json()["available"]}
        self.assertFalse(avail[demo_aid]["eligible"])
        self.assertEqual(m["c"].post("/api/execclub/accounts/link", json={"ea_account_id": demo_aid}).status_code, 422)

    def test_member_pages_are_served(self):
        uid, c, _ = mk()
        for page in ("/executive.html", "/executive-billing.html", "/executive-mt5.html"):
            r = c.get(page)
            self.assertEqual(r.status_code, 200, page)
            self.assertIn("TradeLens", r.text)

    def test_admin_page_is_served_and_accounts_list_available_connections(self):
        r = self.ADMIN["c"].get("/admin-executive.html")
        self.assertEqual(r.status_code, 200)
        self.assertIn("TradeLens Admin: Executive Club", r.text)
        m = onboard(self.ADMIN["c"], "executive", 10000)
        aid, raw = make_ea_key(m["uid"])
        ea._last_report.clear()
        self.assertEqual(self.ADMIN["c"].post("/api/ea/report", headers={"x-driverline-key": raw}, json=report_body()).status_code, 200)
        d = self.ADMIN["c"].get("/api/admin/execclub/accounts").json()
        row = {a["ea_account_id"]: a for a in d["available"]}[aid]
        self.assertEqual(row["member_id"], m["mid"])
        self.assertTrue(row["eligible"])
        self.assertEqual(row["email"], m["email"])
        # linking through the admin API removes it from the eligible list
        self.assertEqual(self.ADMIN["c"].post("/api/admin/execclub/accounts/link",
                                               json={"member_id": m["mid"], "ea_account_id": aid}).status_code, 200)
        d = self.ADMIN["c"].get("/api/admin/execclub/accounts").json()
        self.assertFalse({a["ea_account_id"]: a for a in d["available"]}[aid]["eligible"])

    def test_suspended_or_ended_member_loses_the_ea_report_exception(self):
        m = onboard(self.ADMIN["c"], "executive", 10000)
        self.assertTrue(credits.mt5_can_report({"id": m["uid"], "tier": "free"}))
        self.ADMIN["c"].post(f"/api/admin/execclub/members/{m['mid']}/end", json={"note": "ended"})
        self.assertFalse(credits.mt5_can_report({"id": m["uid"], "tier": "free"}))
        self.assertFalse(execclub.can_report({"id": m["uid"], "tier": "free"}))


class EventTests(Base):
    def setUp(self):
        super().setUp()
        sql("DELETE FROM ec_event_applications")
        sql("DELETE FROM ec_events")
        sql("DELETE FROM ec_rofr_offers")

    def event(self, title="Boardroom Dinner", kind="event", min_tier=None, capacity=None, status="published", **kw):
        return self.ADMIN["c"].post("/api/admin/execclub/events", json={"title": title, "kind": kind, "min_tier": min_tier,
                                                                     "capacity": capacity, "status": status, **kw})

    def test_event_creation_validation_and_permissions(self):
        uid, c, _ = mk()
        self.assertEqual(c.post("/api/admin/execclub/events", json={"title": "Hack"}).status_code, 403)
        self.assertEqual(self.ADMIN["c"].post("/api/admin/execclub/events", json={"title": "x"}).status_code, 422)
        self.assertEqual(self.event(kind="party").status_code, 422)
        self.assertEqual(self.event(min_tier="gold").status_code, 422)
        self.assertEqual(self.ADMIN["c"].post("/api/admin/execclub/events", json={"title": "Bad times", "starts_at": 200, "ends_at": 100}).status_code, 422)
        self.assertEqual(self.event(status="draft").status_code, 200)
        r = self.event("Boardroom Dinner", description="Executive dinner", location="London")
        self.assertEqual(r.status_code, 200, r.text)
        ev = r.json()["event"]
        self.assertEqual((ev["status"], ev["kind"]), ("published", "event"))

    def test_members_apply_and_admin_decides_with_tier_and_capacity_rules(self):
        ex = onboard(self.ADMIN["c"], "executive", 10000)
        el = onboard(self.ADMIN["c"], "elite", 60000)
        draft = self.event("Draft only", status="draft").json()["event"]
        self.assertEqual(ex["c"].get("/api/execclub/events").json()["events"], [])
        self.assertEqual(ex["c"].post(f"/api/execclub/events/{draft['id']}/apply", json={}).status_code, 404)
        ev = self.event("Sovereign Summit", min_tier="elite", capacity=1).json()["event"]
        self.assertEqual([e["id"] for e in ex["c"].get("/api/execclub/events").json()["events"]], [])   # tier too low to see it
        self.assertEqual(ex["c"].post(f"/api/execclub/events/{ev['id']}/apply", json={}).status_code, 403)
        self.assertEqual(el["c"].post(f"/api/execclub/events/{ev['id']}/apply", json={"note": "please"}).status_code, 200)
        self.assertEqual(el["c"].post(f"/api/execclub/events/{ev['id']}/apply", json={"note": "again"}).status_code, 200)  # one application
        seen = el["c"].get("/api/execclub/events").json()["events"][0]
        self.assertEqual((seen["id"], seen["application"]["status"]), (ev["id"], "applied"))
        apps = self.ADMIN["c"].get(f"/api/admin/execclub/events/{ev['id']}/applications").json()["applications"]
        self.assertEqual(len(apps), 1)
        app = apps[0]
        self.assertEqual(el["c"].post(f"/api/admin/execclub/events/{ev['id']}/applications/{app['id']}/decide", json={"decision": "approved"}).status_code, 403)
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/events/{ev['id']}/applications/{app['id']}/decide", json={"decision": "maybe"}).status_code, 422)
        r = self.ADMIN["c"].post(f"/api/admin/execclub/events/{ev['id']}/applications/{app['id']}/decide", json={"decision": "approved"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/events/{ev['id']}/applications/{app['id']}/decide", json={"decision": "declined"}).status_code, 409)
        # capacity 1: a second elite member cannot even apply
        el2 = onboard(self.ADMIN["c"], "elite", 60000)
        self.assertEqual(el2["c"].post(f"/api/execclub/events/{ev['id']}/apply", json={}).status_code, 409)
        # a declined member cannot re-apply
        lib = onboard(self.ADMIN["c"], "executive", 10000)
        ev2 = self.event("Open event").json()["event"]
        lib["c"].post(f"/api/execclub/events/{ev2['id']}/apply", json={})
        a2 = self.ADMIN["c"].get(f"/api/admin/execclub/events/{ev2['id']}/applications").json()["applications"][0]
        self.ADMIN["c"].post(f"/api/admin/execclub/events/{ev2['id']}/applications/{a2['id']}/decide", json={"decision": "declined"})
        self.assertEqual(lib["c"].post(f"/api/execclub/events/{ev2['id']}/apply", json={}).status_code, 409)
        # closing the event hides it from members
        self.assertEqual(self.ADMIN["c"].post(f"/api/admin/execclub/events/{ev2['id']}/status", json={"status": "closed"}).status_code, 200)
        self.assertEqual([e["id"] for e in lib["c"].get("/api/execclub/events").json()["events"]], [])

    def test_only_active_members_can_apply(self):
        uid, c, email = mk()
        inv = self.ADMIN["c"].post("/api/admin/execclub/invitations", json={"email": email, "tier": "executive"}).json()["invitation"]
        c.post("/api/execclub/redeem", json={"code": inv["code"]})
        ev = self.event("Open event").json()["event"]
        self.assertEqual(c.post(f"/api/execclub/events/{ev['id']}/apply", json={}).status_code, 403)

    def test_rofr_offers_targeted_and_tier_based(self):
        ex = onboard(self.ADMIN["c"], "executive", 10000)
        el = onboard(self.ADMIN["c"], "elite", 60000)
        el2 = onboard(self.ADMIN["c"], "elite", 70000)
        self.assertEqual(self.ADMIN["c"].post("/api/admin/execclub/rofr", json={"title": "x"}).status_code, 422)
        self.assertEqual(self.ADMIN["c"].post("/api/admin/execclub/rofr", json={"title": "No audience"}).status_code, 422)
        r = self.ADMIN["c"].post("/api/admin/execclub/rofr", json={"title": "Private placement", "member_id": ex["mid"]})
        self.assertEqual(r.status_code, 200, r.text)
        oid = r.json()["offer"]["id"]
        self.assertEqual(el["c"].post(f"/api/execclub/rofr/{oid}/respond", json={"accept": True}).status_code, 403)
        self.assertEqual(el["c"].get("/api/execclub/rofr").json()["offers"], [])
        self.assertEqual(ex["c"].post(f"/api/execclub/rofr/{oid}/respond", json={"accept": "yes"}).status_code, 422)
        r = ex["c"].post(f"/api/execclub/rofr/{oid}/respond", json={"accept": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(ex["c"].post(f"/api/execclub/rofr/{oid}/respond", json={"accept": False}).status_code, 409)
        # open offer for elite and above: first acceptance wins
        oid2 = self.ADMIN["c"].post("/api/admin/execclub/rofr", json={"title": "Business opportunity", "min_tier": "elite"}).json()["offer"]["id"]
        self.assertEqual(sorted(o["id"] for o in el["c"].get("/api/execclub/rofr").json()["offers"]), [oid2])
        self.assertEqual(ex["c"].post(f"/api/execclub/rofr/{oid2}/respond", json={"accept": True}).status_code, 403)
        self.assertEqual(el["c"].post(f"/api/execclub/rofr/{oid2}/respond", json={"accept": True}).status_code, 200)
        self.assertEqual(el2["c"].post(f"/api/execclub/rofr/{oid2}/respond", json={"accept": True}).status_code, 409)
        # an expired offer cannot be accepted
        oid3 = self.ADMIN["c"].post("/api/admin/execclub/rofr", json={"title": "Old offer", "member_id": ex["mid"], "closes_at": 1000}).json()["offer"]["id"]
        self.assertEqual(ex["c"].post(f"/api/execclub/rofr/{oid3}/respond", json={"accept": True}).status_code, 410)


if __name__ == "__main__":
    unittest.main(verbosity=2)
