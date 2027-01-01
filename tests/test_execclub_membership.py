"""Executive Club membership: tiers and equity boundaries, invitations (existing accounts only, no reuse), admin
approval and permissions, agreements, referrals, suspension and the feature flag.
Run: python3 tests/test_execclub_membership.py   (own process, temp SQLite database, no network)."""
import os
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
from app import credits, ea, execclub, main                        # noqa: E402

_seq = [0]


def mk(tier="free"):
    _seq[0] += 1
    email = f"m{_seq[0]}@t.example"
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


def set_mode(m):
    sql("INSERT INTO ec_settings(key,value) VALUES('mode',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", m)


def invite(admin, email, tier="executive", **kw):
    return admin.post("/api/admin/execclub/invitations", json={"email": email, "tier": tier, **kw})


def make_applicant(admin, tier="executive"):
    uid, c, email = mk()
    r = invite(admin, email, tier)
    assert r.status_code == 200, r.text
    code = r.json()["invitation"]["code"]
    rr = c.post("/api/execclub/redeem", json={"code": code})
    assert rr.status_code == 200, rr.text
    return uid, c, email, rr.json()["member"]["id"]


def accept(c, *kinds):
    for k in kinds:
        r = c.post("/api/execclub/agreements/accept", json={"kind": k})
        assert r.status_code == 200, r.text


def approve(admin, mid, usd, tier=None):
    body = {"equity_usd": usd}
    if tier:
        body["tier"] = tier
    return admin.post(f"/api/admin/execclub/members/{mid}/approve", json=body)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        execclub.db().close()
        credits.db().close()
        ea.db().close()
        cls.aid, cls.a, cls.aemail = mk("admin")

    def setUp(self):
        set_mode("public")

    def tearDown(self):
        set_mode("public")


class TierTests(unittest.TestCase):
    def test_non_overlapping_boundaries(self):
        t = execclub.tier_for_equity
        self.assertIsNone(t(999_999))
        self.assertEqual(t(1_000_000), "executive")              # $10,000
        self.assertEqual(t(4_999_999), "executive")              # $49,999.99
        self.assertEqual(t(5_000_000), "elite")                  # $50,000
        self.assertEqual(t(14_999_999), "elite")                 # $149,999.99
        self.assertEqual(t(15_000_000), "sovereign")             # $150,000
        self.assertEqual(t(50_000_000), "sovereign")             # $500,000
        self.assertIsNone(t(50_000_001))                         # above $500,000

    def test_server_side_validation_rejects_wrong_tier(self):
        execclub.validate_equity("executive", 1_000_000)
        execclub.validate_equity("elite", 5_000_000)
        execclub.validate_equity("sovereign", 50_000_000)
        for tier, cents in (("executive", 999_999), ("executive", 5_000_000), ("elite", 4_999_999),
                            ("elite", 15_000_000), ("sovereign", 14_999_999), ("sovereign", 50_000_001), ("gold", 20_000_000)):
            with self.assertRaises(Exception) as cm:
                execclub.validate_equity(tier, cents)
            self.assertEqual(getattr(cm.exception, "status_code", None), 422, (tier, cents))

    def test_tier_fees_and_shares(self):
        d = {t["key"]: t for t in execclub.tier_public()}
        self.assertEqual([d[k]["registration_fee_usd"] for k in ("executive", "elite", "sovereign")], [500, 1000, 1500])
        self.assertEqual([d[k]["share_label"] for k in ("executive", "elite", "sovereign")], ["50/50", "60/40", "70/30"])
        self.assertEqual([d[k]["min_equity_usd"] for k in ("executive", "elite", "sovereign")], [10000.0, 50000.0, 150000.0])
        self.assertEqual(d["executive"]["max_equity_usd"], 50000.0)
        self.assertTrue(d["executive"]["max_exclusive"])
        self.assertFalse(d["sovereign"]["max_exclusive"])


class InvitationTests(Base):
    def test_only_existing_accounts_can_be_invited(self):
        r = invite(self.a, "nobody-here@t.example", "executive")
        self.assertEqual(r.status_code, 404)
        uid, c, email = mk()
        r = invite(self.a, email, "elite")
        self.assertEqual(r.status_code, 200, r.text)
        inv = r.json()["invitation"]
        self.assertTrue(inv["code"].startswith("EC-"))
        self.assertIn(inv["code"], inv["link"])
        self.assertEqual((inv["status"], inv["tier"], inv["issuer_type"], inv["issuer_id"]), ("pending", "elite", "admin", self.aid))

    def test_redeem_is_bound_to_the_target_account_and_a_code_is_never_reused(self):
        t1, c1, e1 = mk()
        t2, c2, e2 = mk()
        code = invite(self.a, e1, "executive").json()["invitation"]["code"]
        r = c2.post("/api/execclub/redeem", json={"code": code})            # another account cannot use it
        self.assertEqual(r.status_code, 403)
        r = c1.post("/api/execclub/redeem", json={"code": code})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["member"]["status"], "applied")
        self.assertEqual(c1.post("/api/execclub/redeem", json={"code": code}).status_code, 409)       # used twice
        self.assertEqual(c2.post("/api/execclub/redeem", json={"code": code}).status_code, 409)       # used by anyone
        row = sql("SELECT * FROM ec_invitations WHERE code=?", code)[0]
        self.assertEqual((row["status"], row["used_by"]), ("used", t1))
        self.assertEqual(sql("SELECT status FROM ec_members WHERE user_id=?", t1)[0]["status"], "applied")
        self.assertGreaterEqual(len(sql("SELECT * FROM ec_invitation_events WHERE invite_id=?", row["id"])), 1)

    def test_unknown_and_blank_codes(self):
        uid, c, _ = mk()
        self.assertEqual(c.post("/api/execclub/redeem", json={"code": "EC-NOPE"}).status_code, 404)
        self.assertEqual(c.post("/api/execclub/redeem", json={"code": ""}).status_code, 422)

    def test_revoked_and_expired_invitations_cannot_be_used(self):
        uid1, c1, e1 = mk()
        inv = invite(self.a, e1).json()["invitation"]
        self.assertEqual(self.a.post(f"/api/admin/execclub/invitations/{inv['id']}/revoke", json={"reason": "issued by mistake"}).status_code, 200)
        self.assertEqual(c1.post("/api/execclub/redeem", json={"code": inv["code"]}).status_code, 409)
        self.assertEqual(self.a.post(f"/api/admin/execclub/invitations/{inv['id']}/revoke", json={}).status_code, 409)
        uid2, c2, e2 = mk()
        inv2 = invite(self.a, e2, expires_days=1).json()["invitation"]
        sql("UPDATE ec_invitations SET expires_at=? WHERE id=?", 1000, inv2["id"])
        self.assertEqual(c2.post("/api/execclub/redeem", json={"code": inv2["code"]}).status_code, 410)
        self.assertEqual(sql("SELECT status FROM ec_invitations WHERE id=?", inv2["id"])[0]["status"], "expired")

    def test_invitation_days_are_validated(self):
        uid, c, e = mk()
        self.assertEqual(invite(self.a, e, expires_days=0).status_code, 422)
        self.assertEqual(invite(self.a, e, expires_days=91).status_code, 422)

    def test_feature_flag_off_admin_pilot_public(self):
        uid, c, email = mk()
        inv = invite(self.a, email).json()["invitation"]
        set_mode("off")
        self.assertFalse(c.get("/api/execclub/public").json()["open"])
        self.assertEqual(c.get("/api/execclub").status_code, 403)
        self.assertEqual(c.post("/api/execclub/redeem", json={"code": inv["code"]}).status_code, 403)
        self.assertEqual(self.a.get("/api/admin/execclub").json()["mode"], "off")
        set_mode("admin")
        self.assertEqual(c.get("/api/execclub").status_code, 403)                 # normal account still closed
        self.assertEqual(self.a.get("/api/execclub").status_code, 200)            # admin pilot
        set_mode("pilot")
        self.assertEqual(c.get("/api/execclub").status_code, 200)                 # invited account in pilot
        other, oc, _ = mk()
        self.assertEqual(oc.get("/api/execclub").status_code, 403)               # not invited
        set_mode("public")
        self.assertEqual(oc.get("/api/execclub").status_code, 200)

    def test_permissions_on_invitation_admin_routes(self):
        uid, c, email = mk()
        anon = TestClient(main.app)
        self.assertEqual(anon.post("/api/admin/execclub/invitations", json={"email": email, "tier": "executive"}).status_code, 401)
        self.assertEqual(c.post("/api/admin/execclub/invitations", json={"email": email, "tier": "executive"}).status_code, 403)
        self.assertEqual(c.get("/api/admin/execclub/invitations").status_code, 403)
        self.assertEqual(self.a.post("/api/admin/execclub/mode", json={"mode": "bogus"}).status_code, 422)


class ApprovalTests(Base):
    def test_agreements_are_required_before_approval(self):
        uid, c, email, mid = make_applicant(self.a)
        self.assertEqual(approve(self.a, mid, 20000).status_code, 409)
        accept(c, "membership_terms")
        self.assertEqual(approve(self.a, mid, 20000).status_code, 409)
        accept(c, "risk_disclosure")
        r = approve(self.a, mid, 20000)
        self.assertEqual(r.status_code, 200, r.text)
        m = r.json()["member"]
        self.assertEqual((m["status"], m["tier"], m["approved_equity_usd"], m["fee_paid"]), ("approved", "executive", 20000.0, False))

    def test_approval_enforces_equity_ranges_per_tier(self):
        cases = [("executive", 9999.99, 422), ("executive", 50000, 422), ("executive", 49999.99, 200),
                 ("elite", 49999.99, 422), ("elite", 50000, 200), ("elite", 150000, 422),
                 ("sovereign", 149999.99, 422), ("sovereign", 150000, 200), ("sovereign", 500000.01, 422)]
        for tier, usd, code in cases:
            uid, c, email, mid = make_applicant(self.a, tier)
            accept(c, "membership_terms", "risk_disclosure")
            r = approve(self.a, mid, usd)
            self.assertEqual(r.status_code, code, (tier, usd, r.text))
            if code == 200:
                self.assertEqual(r.json()["member"]["approved_equity_usd"], usd)
        self.assertEqual(approve(self.a, 999999, 20000).status_code, 404)

    def test_admin_has_final_authority_on_tier_and_equity(self):
        uid, c, email, mid = make_applicant(self.a, "executive")
        accept(c, "membership_terms", "risk_disclosure")
        r = approve(self.a, mid, 60000, tier="elite")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["member"]["tier"], r.json()["member"]["approved_equity_usd"]), ("elite", 60000.0))
        self.assertEqual(approve(self.a, mid, 10000).status_code, 409)            # already decided
        self.assertEqual(approve(c, mid, 10000).status_code, 403)                 # member cannot approve
        anon = TestClient(main.app)
        self.assertEqual(approve(anon, mid, 10000).status_code, 401)

    def test_equity_change_is_bounded_by_the_tier(self):
        uid, c, email, mid = make_applicant(self.a, "executive")
        accept(c, "membership_terms", "risk_disclosure")
        approve(self.a, mid, 20000)
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/equity", json={"equity_usd": 60000}).status_code, 422)
        r = self.a.post(f"/api/admin/execclub/members/{mid}/equity", json={"equity_usd": 30000, "note": "verified deposit"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["member"]["approved_equity_usd"], 30000.0)
        n = sql("SELECT COUNT(*) AS c FROM ec_equity_events WHERE member_id=?", mid)[0]["c"]
        self.assertEqual(n, 2)
        self.assertGreaterEqual(sql("SELECT COUNT(*) AS c FROM ec_audit WHERE member_id=? AND action='equity_changed'", mid)[0]["c"], 1)

    def test_reject_then_a_fresh_invitation_can_reopen_the_application(self):
        uid, c, email, mid = make_applicant(self.a)
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/reject", json={"note": "incomplete"}).status_code, 200)
        self.assertEqual(sql("SELECT status FROM ec_members WHERE id=?", mid)[0]["status"], "rejected")
        r = invite(self.a, email, "elite")
        self.assertEqual(r.status_code, 200, r.text)
        rr = c.post("/api/execclub/redeem", json={"code": r.json()["invitation"]["code"]})
        self.assertEqual(rr.status_code, 200, rr.text)
        self.assertEqual((rr.json()["member"]["id"], rr.json()["member"]["tier"], rr.json()["member"]["status"]), (mid, "elite", "applied"))

    def _active(self):
        uid, c, email, mid = make_applicant(self.a)
        accept(c, "membership_terms", "risk_disclosure")
        self.assertEqual(approve(self.a, mid, 20000).status_code, 200)
        r = self.a.post(f"/api/admin/execclub/members/{mid}/fee", json={"reference": f"BANK-{mid}"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["member"]["status"], "active")
        return uid, c, email, mid

    def test_offline_registration_fee_is_one_time_and_activates(self):
        uid, c, email, mid = self._active()
        m = sql("SELECT * FROM ec_members WHERE id=?", mid)[0]
        self.assertTrue(m["fee_paid_at"] and m["fee_expires_at"] - m["fee_paid_at"] == 365 * 86400)
        r = self.a.post(f"/api/admin/execclub/members/{mid}/fee", json={"reference": "BANK-2"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM ec_payments WHERE member_id=?", mid)[0]["c"], 1)
        self.assertEqual(credits.balance(uid), 0)                                 # no signal credits involved
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM billing_subs WHERE user_id=?", uid)[0]["c"], 0)

    def test_suspend_reactivate_end(self):
        uid, c, email, mid = self._active()
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/suspend", json={"note": "review"}).status_code, 200)
        self.assertEqual(sql("SELECT status FROM ec_members WHERE id=?", mid)[0]["status"], "suspended")
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/suspend", json={}).status_code, 409)
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/reactivate", json={}).status_code, 200)
        self.assertEqual(sql("SELECT status FROM ec_members WHERE id=?", mid)[0]["status"], "active")
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/end", json={"note": "left"}).status_code, 200)
        self.assertEqual(sql("SELECT status FROM ec_members WHERE id=?", mid)[0]["status"], "ended")
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/reactivate", json={}).status_code, 409)
        self.assertEqual(self.a.post(f"/api/admin/execclub/members/{mid}/end", json={}).status_code, 409)


class ReferralTests(Base):
    def test_active_members_can_refer_existing_accounts_only(self):
        uid, c, email, mid = make_applicant(self.a, "elite")
        target, tc, temail = mk()
        r = c.post("/api/execclub/referrals", json={"email": temail})             # not active yet
        self.assertEqual(r.status_code, 403)
        accept(c, "membership_terms", "risk_disclosure")
        approve(self.a, mid, 60000)
        self.a.post(f"/api/admin/execclub/members/{mid}/fee", json={"reference": "BANK-R"})
        r = c.post("/api/execclub/referrals", json={"email": temail, "note": "friend"})
        self.assertEqual(r.status_code, 200, r.text)
        inv = r.json()["invitation"]
        self.assertEqual((inv["issuer_type"], inv["issuer_id"], inv["tier"]), ("member", uid, "elite"))
        self.assertEqual(c.post("/api/execclub/referrals", json={"email": "ghost@t.example"}).status_code, 404)
        self.assertEqual(c.post("/api/execclub/referrals", json={"email": email}).status_code, 422)   # self-referral
        for i in range(4):
            x, xc, xe = mk()
            self.assertEqual(c.post("/api/execclub/referrals", json={"email": xe}).status_code, 200)
        y, yc, ye = mk()
        self.assertEqual(c.post("/api/execclub/referrals", json={"email": ye}).status_code, 429)      # 5 open referrals max


if __name__ == "__main__":
    unittest.main(verbosity=2)
