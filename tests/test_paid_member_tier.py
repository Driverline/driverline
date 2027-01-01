"""Paid plan accounts are members while the plan runs, and free again after it expires. Admin email directory.
Run: python3 tests/test_paid_member_tier.py   (own process, temp SQLite database, no network)."""
import os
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

from app import auth, credits, dbx                                      # noqa: E402

dbx.SQLITE_PATH = Path(tempfile.mkdtemp()) / "t.db"
from starlette.testclient import TestClient                            # noqa: E402
from app import main                                                   # noqa: E402

_seq = [0]


def mk(tier="free"):
    _seq[0] += 1
    email = f"t{_seq[0]}@t.example"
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


class PaidMemberTierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        credits.db().close()
        aid, a, _ = mk("admin")
        cls.admin = a
        sql("INSERT INTO billing_settings(key,value) VALUES('enabled','1') ON CONFLICT(key) DO UPDATE SET value='1'")
        sql("INSERT INTO billing_settings(key,value) VALUES('pay_trc20','TXaddress') ON CONFLICT(key) DO UPDATE SET value='TXaddress'")
        credits._cache["ts"] = 0

    def test_paid_user_becomes_member_then_free_after_expiry(self):
        uid, c, _ = mk("free")
        o = c.post("/api/billing/order", json={"product": "plus", "method": "trc20", "accepted": True})
        self.assertEqual(o.status_code, 200, o.text)
        self.assertEqual(self.admin.post(f"/api/admin/billing/order/{o.json()['order']['id']}/approve").status_code, 200)
        me = c.get("/api/auth/me").json()
        self.assertEqual((me["tier"], me["limit"]), ("member", auth.LIMITS["member"]))
        self.assertFalse(credits.grandfathered({"id": uid, "tier": "member", "paid_tier": 1}))
        self.assertFalse(credits.entitled({"id": uid, "tier": "member", "paid_tier": 1}, "copy"))
        # the plan ends: the next request sees a free account again
        sql("UPDATE billing_subs SET ends_at=? WHERE user_id=?", int(time.time()) - 60, uid)
        me = c.get("/api/auth/me").json()
        self.assertEqual((me["tier"], me["limit"]), ("free", auth.LIMITS["free"]))

    def test_renewal_restores_member_and_manual_member_is_not_downgraded(self):
        uid, c, _ = mk("free")
        sql("INSERT INTO billing_subs(user_id,plan,starts_at,ends_at) VALUES(?,?,?,?)",
            uid, "pro", int(time.time()) - 100, int(time.time()) - 1)
        self.assertEqual(c.get("/api/auth/me").json()["tier"], "free")
        sql("INSERT INTO billing_subs(user_id,plan,starts_at,ends_at) VALUES(?,?,?,?)",
            uid, "pro", int(time.time()), int(time.time()) + 86400)
        self.assertEqual(c.get("/api/auth/me").json()["tier"], "member")
        mid, mc, _ = mk("member")
        self.assertEqual(mc.get("/api/auth/me").json()["tier"], "member")
        credits.sync_member_tiers()
        self.assertEqual(sql("SELECT tier FROM users WHERE id=?", mid)[0]["tier"], "member")

    def test_admin_directory_is_admin_only_and_sorted(self):
        uid, c, email = mk("free")
        self.assertEqual(c.get("/api/admin/directory").status_code, 403)
        r = self.admin.get("/api/admin/directory")
        self.assertEqual(r.status_code, 200)
        emails = [u["email"] for u in r.json()["users"]]
        self.assertIn(email, emails)
        self.assertEqual(emails, sorted(emails, key=str.lower))
        page = self.admin.get("/admin-directory.html")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Copy", page.text)
        js = self.admin.get("/auth.js").text
        self.assertIn("/admin-directory.html", js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
