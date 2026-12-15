"""Tests for the WorldStreet Mastery Academy cohort (app/academy.py): tagging by invite code, notifications, 2 free signals a day, the analyses
minimum, admin tools, and that nothing else (MT5, copy trading) is unlocked.
Run: python3 tests/test_academy.py   (own process, temp SQLite database, no network, no broker)."""
import ast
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

from app import academy, auth, credits, dbx, signal_feed        # noqa: E402
from starlette.applications import Starlette                    # noqa: E402
from starlette.exceptions import HTTPException                  # noqa: E402
from starlette.responses import JSONResponse                    # noqa: E402
from starlette.testclient import TestClient                     # noqa: E402

TMP = Path(tempfile.mkdtemp())
dbx.SQLITE_PATH = TMP / "t.db"
credits.billing_on = lambda: True


async def _err(request, exc):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


APP = Starlette(routes=[*auth.routes, *academy.routes, *credits.routes, *signal_feed.routes], exception_handlers={HTTPException: _err})
_seq, _clients = [0], {}


def mk_user(tier="free"):
    _seq[0] += 1
    with closing(auth.db()) as con:
        uid = con.insert("INSERT INTO users(email,pw_hash,tier,created_at) VALUES(?,?,?,?)", (f"w{_seq[0]}@t.example", "h", tier, "2026-01-01T00:00:00"))
        con.commit()
    return uid


def cl(uid):
    if uid not in _clients:
        c = TestClient(APP)
        c.__enter__()
        c.cookies.set(auth.COOKIE, auth.make_token(uid, "h"))
        _clients[uid] = c
    return _clients[uid]


def user(uid):
    with closing(auth.db()) as con:
        return dict(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())


def tag(uid):
    academy.on_signup(uid, "x")                                         # not an Academy code: nothing
    with closing(academy.db()) as con:
        con.execute("INSERT INTO academy_members(user_id,cohort,code,joined_at) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET ended_at=NULL",
                    (uid, academy.COHORT, "T", int(time.time())))
        con.commit()


_bar = [0]


def new_signal():
    now = int(time.time())
    _bar[0] += 1
    with closing(signal_feed.db()) as c:
        sid = c.insert("INSERT INTO signals(created_at,bar_epoch,instrument,style,setup,direction,entry,stop,target,rr,risk,status,expires_at) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (now, now + _bar[0], "eurusd", "day", "ema_pullback", 1, 1.1, 1.09, 1.12, 2.0, "normal", "open", now + 3600))
        c.commit()
    return sid


def balance(uid):
    return credits.balance(uid)


def spends(uid):
    with closing(credits.db()) as con:
        return con.execute("SELECT COUNT(*) AS c FROM credit_ledger WHERE user_id=? AND kind='spend'", (uid,)).fetchone()["c"]


class Tagging(unittest.TestCase):
    def setUp(self):
        self.admin = mk_user("admin")

    def codes(self, n=2, uses=1):
        r = cl(self.admin).post("/api/admin/academy/codes", json={"count": n, "uses": uses, "label": "cohort 1"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["codes"]

    def test_only_an_admin_can_make_codes_and_they_are_ordinary_free_invites(self):
        u = mk_user()
        self.assertEqual(cl(u).post("/api/admin/academy/codes", json={"count": 1}).status_code, 403)
        self.assertEqual(cl(u).get("/api/admin/academy").status_code, 403)
        for bad in ({"count": 0}, {"count": 201}, {"count": 1, "uses": 0}, {"count": "x"}):
            self.assertEqual(cl(self.admin).post("/api/admin/academy/codes", json=bad).status_code, 422, bad)
        codes = self.codes(3, uses=2)
        self.assertEqual(len(set(codes)), 3)
        with closing(auth.db()) as con:
            for c in codes:
                r = con.execute("SELECT tier, uses_left FROM invites WHERE code=?", (c,)).fetchone()
                self.assertEqual((r["tier"], r["uses_left"]), ("free", 2))
                self.assertTrue(c.startswith("WMA-"))

    def test_signing_up_with_an_academy_code_tags_the_account_and_a_normal_code_does_not(self):
        code = self.codes(1)[0]
        with closing(auth.db()) as con:
            con.execute("INSERT INTO invites(code,tier,uses_left) VALUES('PLAIN-CODE','free',5) ON CONFLICT(code) DO NOTHING")
            con.commit()
        anon = TestClient(APP)
        r = anon.post("/api/auth/signup", json={"email": "student1@t.example", "password": "longenough1", "invite": code})
        self.assertEqual(r.status_code, 200, r.text)
        r = anon.post("/api/auth/signup", json={"email": "plain1@t.example", "password": "longenough1", "invite": "PLAIN-CODE"})
        self.assertEqual(r.status_code, 200, r.text)
        with closing(auth.db()) as con:
            sid = con.execute("SELECT id, tier FROM users WHERE email='student1@t.example'").fetchone()
            pid = con.execute("SELECT id FROM users WHERE email='plain1@t.example'").fetchone()["id"]
        self.assertEqual(sid["tier"], "free")
        self.assertTrue(academy.is_member(sid["id"]))
        self.assertFalse(academy.is_member(pid))
        self.assertEqual(anon.post("/api/auth/signup", json={"email": "again@t.example", "password": "longenough1", "invite": code}).status_code, 403)   # one use

    def test_admin_can_tag_an_existing_account_end_and_restore_it(self):
        u = mk_user()
        with closing(auth.db()) as con:
            email = con.execute("SELECT email FROM users WHERE id=?", (u,)).fetchone()["email"]
        self.assertEqual(cl(self.admin).post("/api/admin/academy/members", json={"email": "nobody@t.example"}).status_code, 404)
        self.assertEqual(cl(self.admin).post("/api/admin/academy/members", json={"email": email}).status_code, 200)
        self.assertTrue(academy.is_member(u))
        snap = cl(self.admin).get("/api/admin/academy").json()
        self.assertTrue(any(m["user_id"] == u and m["active"] for m in snap["members"]))
        self.assertEqual(cl(self.admin).post(f"/api/admin/academy/members/{u}/end").status_code, 200)
        self.assertFalse(academy.is_member(u))
        self.assertEqual(cl(self.admin).post(f"/api/admin/academy/members/{u}/end").status_code, 404)        # already ended
        self.assertEqual(cl(u).post(f"/api/admin/academy/members/{u}/restore").status_code, 403)             # a student cannot restore themselves
        self.assertEqual(cl(self.admin).post(f"/api/admin/academy/members/{u}/restore").status_code, 200)
        self.assertTrue(academy.is_member(u))


class Benefits(unittest.TestCase):
    def test_notifications_only_and_nothing_else_is_unlocked(self):
        s, plain = mk_user(), mk_user()
        tag(s)
        ent = credits.entitled
        self.assertTrue(ent(user(s), "notify"))
        self.assertFalse(ent(user(plain), "notify"))
        self.assertFalse(ent(user(s), "mt5"))            # MT5 still needs a plan
        self.assertFalse(ent(user(s), "copy"))           # copy trading still needs its own subscription
        self.assertFalse(credits.mt5_allowed(user(s)))
        with closing(academy.db()) as con:
            con.execute("UPDATE academy_members SET ended_at=? WHERE user_id=?", (int(time.time()), s))
            con.commit()
        self.assertFalse(ent(user(s), "notify"))         # ended: back to an ordinary free account

    def test_the_analyses_minimum_never_drops_below_two_for_a_student(self):
        s, plain = mk_user(), mk_user()
        tag(s)
        old = dict(auth.LIMITS)
        auth.LIMITS["free"] = 1
        try:
            self.assertEqual(auth.quota(user(s))[1], 2)
            self.assertEqual(auth.quota(user(plain))[1], 1)
            auth.LIMITS["free"] = 3                      # the default today: students are not cut down to 2
            self.assertEqual(auth.quota(user(s))[1], 3)
        finally:
            auth.LIMITS.update(old)

    def test_two_free_signals_a_day_are_used_before_paid_signals_then_normal_rules_apply(self):
        s = mk_user()
        tag(s)
        s1, s2, s3, s4 = (new_signal() for _ in range(4))
        credits.ensure_welcome(s)                         # a new member gets 3 welcome signals
        start = balance(s)
        self.assertEqual(start, 3)
        v = cl(s).get("/api/signals").json()["budget"]
        self.assertEqual((v["kind"], v["academy_free_left"]), ("credits", 2))
        for sid in (s1, s2):
            self.assertEqual(cl(s).post(f"/api/signals/{sid}/open").status_code, 200)
        self.assertEqual((balance(s), spends(s)), (3, 0))                                    # nothing paid for the first two
        self.assertEqual(cl(s).post(f"/api/signals/{s1}/open").status_code, 200)             # reopening is free and uses nothing
        self.assertEqual(academy.free_signals_used(s), 2)
        self.assertEqual(cl(s).get("/api/signals").json()["budget"]["academy_free_left"], 0)
        self.assertEqual(cl(s).post(f"/api/signals/{s3}/open").status_code, 200)             # the third comes from the paid balance
        self.assertEqual((balance(s), spends(s)), (2, 1))

    def test_a_student_with_no_paid_signals_is_stopped_after_the_free_two_and_resets_tomorrow(self):
        s = mk_user()
        tag(s)
        credits.ensure_welcome(s)
        with closing(credits.db()) as con:                # use up the welcome signals
            con.execute("UPDATE credit_balances SET balance=0 WHERE user_id=?", (s,))
            con.commit()
        a, b, c = (new_signal() for _ in range(3))
        self.assertEqual(cl(s).post(f"/api/signals/{a}/open").status_code, 200)
        self.assertEqual(cl(s).post(f"/api/signals/{b}/open").status_code, 200)
        r = cl(s).post(f"/api/signals/{c}/open")
        self.assertEqual(r.status_code, 429, r.text)
        self.assertEqual(balance(s), 0)
        real = academy._today
        academy._today = lambda: "2999-01-01"             # next day: two more free signals
        try:
            self.assertEqual(academy.free_signals_left(s), 2)
            self.assertEqual(cl(s).post(f"/api/signals/{c}/open").status_code, 200)
        finally:
            academy._today = real

    def test_a_non_student_gets_no_free_signals_and_an_ended_student_loses_them(self):
        p, e = mk_user(), mk_user()
        tag(e)
        with closing(academy.db()) as con:
            con.execute("UPDATE academy_members SET ended_at=? WHERE user_id=?", (int(time.time()), e))
            con.commit()
        for u in (p, e):
            credits.ensure_welcome(u)
            with closing(credits.db()) as con:
                con.execute("UPDATE credit_balances SET balance=0 WHERE user_id=?", (u,))
                con.commit()
            self.assertEqual(cl(u).post(f"/api/signals/{new_signal()}/open").status_code, 429)
            self.assertNotIn("academy_free_left", cl(u).get("/api/signals").json()["budget"])

    def test_a_member_or_admin_account_is_unchanged(self):
        m = mk_user("member")
        tag(m)                                            # even if tagged, members keep their own rules (they are not on the credit budget)
        r = cl(m).post(f"/api/signals/{new_signal()}/open")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(academy.free_signals_used(m), 0)

    def test_my_view_for_the_home_tile(self):
        s, p = mk_user(), mk_user()
        tag(s)
        self.assertEqual(cl(p).get("/api/academy/me").json(), {"member": False})
        d = cl(s).get("/api/academy/me").json()
        self.assertTrue(d["member"])
        self.assertEqual(d["free_signals"], {"limit": 2, "used": 0})
        self.assertTrue(d["notifications"])
        self.assertEqual(TestClient(APP).get("/api/academy/me").status_code, 401)

    def test_a_database_problem_falls_back_to_no_benefit_and_never_breaks_the_normal_paths(self):
        s = mk_user()
        tag(s)
        real = academy.db
        def broken():
            raise RuntimeError("down")
        academy.db = broken
        try:
            self.assertFalse(academy.is_member(s))
            self.assertFalse(credits.entitled(user(s), "notify"))
            self.assertEqual(auth.quota(user(s))[1], auth.LIMITS["free"])
            self.assertEqual(academy.free_signals_left(s), 0)
            self.assertFalse(academy.take_free_signal(s, 1))
            self.assertEqual(cl(s).get("/api/signals").status_code, 200)
        finally:
            academy.db = real


class Isolation(unittest.TestCase):
    def test_the_module_never_touches_deriv_partners_or_the_network(self):
        src = (ROOT / "app" / "academy.py").read_text()
        tree = ast.parse(src)
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                mods.add(("." * n.level) + (n.module or "") + "|" + ",".join(a.name for a in n.names))
            elif isinstance(n, ast.Import):
                mods.update(a.name for a in n.names)
        allowed_stdlib = {"secrets", "time", "asyncio", "contextlib"}
        for m in mods:
            name = m.split("|")[0]
            self.assertTrue(name in allowed_stdlib or name.startswith("starlette") or m in {".|auth,dbx"}, m)
        for word in ("deriv", "partners", "httpx", "requests", "socket"):
            self.assertNotIn(f"import {word}", src.lower())
            self.assertNotIn(f"from . import {word}", src.lower())


if __name__ == "__main__":
    unittest.main(verbosity=1)
