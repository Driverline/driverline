"""Tests for the in-app Support page API (app/app_support.py) and the merged Admin > Telegram inbox
(app/telegram_support_admin.py): member thread, access control, app and Telegram conversations in one list, replies.
Run: python3 tests/test_app_support.py (own process, temp SQLite database, no network: the Bot API call is replaced by
a fake)."""
import json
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
ENV_KEYS = ("TELEGRAM_SUPPORT_BOT_TOKEN", "TELEGRAM_SUPPORT_WEBHOOK_SECRET", "TELEGRAM_SUPPORT_DRY_RUN",
            "TELEGRAM_SUPPORT_API_BASE", "TELEGRAM_BOT_TOKEN", "CONNECT_BOT_TOKEN", "DRIVERLINE_BASE_URL")
for _k in ENV_KEYS:
    os.environ.pop(_k, None)

from app import app_support, auth, dbx, telegram_support, telegram_support_admin, telegram_support_cloud as cloud  # noqa: E402
from starlette.applications import Starlette                                                            # noqa: E402
from starlette.exceptions import HTTPException                                                          # noqa: E402
from starlette.responses import JSONResponse                                                            # noqa: E402
from starlette.testclient import TestClient                                                             # noqa: E402

TMP = Path(tempfile.mkdtemp())
dbx.SQLITE_PATH = TMP / "t.db"

SECRET = "support-secret-123"
TOKEN = "111111:AA-support-bot-token"
CHAT = "555000111"


async def _err(request, exc):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


APP = Starlette(routes=[*app_support.routes, *telegram_support.routes, *telegram_support_admin.routes],
                exception_handlers={HTTPException: _err})
_seq, _clients = [0], {}
ANON = TestClient(APP)
ANON.__enter__()


def mk_user(tier="member"):
    _seq[0] += 1
    email = f"u{_seq[0]}@t.example"
    with closing(auth.db()) as con:
        uid = con.insert("INSERT INTO users(email,pw_hash,tier,created_at,blocked) VALUES(?,?,?,?,?)",
                         (email, "h", tier, "2026-01-01T00:00:00", 0))
        con.commit()
    return uid, email


def cl(uid):
    if uid not in _clients:
        c = TestClient(APP)
        c.__enter__()
        c.cookies.set(auth.COOKIE, auth.make_token(uid, "h"))
        _clients[uid] = c
    return _clients[uid]


def rows(mod, text, *a):
    with closing(mod.db()) as con:
        r = con.execute(text, a).fetchall()
        con.commit()
    return [dict(x) for x in r]


def clear():
    with closing(app_support.db()) as con:
        con.execute("DELETE FROM app_support_messages")
        con.execute("DELETE FROM app_support_conversations")
        con.commit()
    with closing(telegram_support.db()) as con:
        con.execute("DELETE FROM tg_messages")
        con.execute("DELETE FROM tg_conversations")
        con.commit()


def post_telegram(body="Telegram question", mid=1001):
    upd = {"update_id": 5001, "message": {"message_id": mid, "date": int(time.time()),
                                         "chat": {"id": int(CHAT), "type": "private"},
                                         "from": {"id": int(CHAT), "is_bot": False, "first_name": "Ada",
                                                  "last_name": "Customer", "username": "ada_c"},
                                         "text": body}}
    raw = json.dumps(upd).encode()
    return ANON.post("/api/telegram/support/webhook", content=raw,
                     headers={"x-telegram-bot-api-secret-token": SECRET, "content-type": "application/json"})


class Base(unittest.TestCase):
    def setUp(self):
        clear()
        os.environ.update(TELEGRAM_SUPPORT_BOT_TOKEN=TOKEN, TELEGRAM_SUPPORT_WEBHOOK_SECRET=SECRET)
        for k in ENV_KEYS:
            if k not in ("TELEGRAM_SUPPORT_BOT_TOKEN", "TELEGRAM_SUPPORT_WEBHOOK_SECRET"):
                os.environ.pop(k, None)
        self.uid, self.email = mk_user("member")
        self.uid2, self.email2 = mk_user("member")
        self.aid, _ = mk_user("admin")

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)


class MemberApi(Base):
    def test_only_signed_in_users_can_use_support(self):
        for m, p in (("get", "/api/support/thread"), ("get", "/api/support/summary"),
                     ("post", "/api/support/messages"), ("post", "/api/support/read")):
            kw = {"json": {"body": "hi"}} if p.endswith("/messages") else {}
            self.assertEqual(getattr(ANON, m)(p, **kw).status_code, 401, p)
        u = cl(self.uid)
        self.assertEqual(u.get("/api/support/thread").status_code, 200)
        self.assertEqual(u.get("/api/support/summary").json(), {"unread": 0})

    def test_member_writes_and_sees_only_their_own_thread(self):
        a, b = cl(self.uid), cl(self.uid2)
        r = a.post("/api/support/messages", json={"body": "  My MT5 will not connect  "})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(b.post("/api/support/messages", json={"body": "Other member question"}).status_code, 200)
        ta, tb = a.get("/api/support/thread").json()["messages"], b.get("/api/support/thread").json()["messages"]
        self.assertEqual([(m["direction"], m["body"]) for m in ta], [("in", "My MT5 will not connect")])
        self.assertEqual([(m["direction"], m["body"]) for m in tb], [("in", "Other member question")])
        conv = rows(app_support, "SELECT * FROM app_support_conversations ORDER BY user_id")
        self.assertEqual([(c["user_id"], c["email"]) for c in conv], [(self.uid, self.email), (self.uid2, self.email2)])

    def test_bad_input_is_refused(self):
        a = cl(self.uid)
        self.assertEqual(a.post("/api/support/messages", json={"body": "   "}).status_code, 422)
        self.assertEqual(a.post("/api/support/messages", json={"body": "x" * (app_support.MEMBER_MAX + 1)}).status_code, 422)
        self.assertEqual(a.post("/api/support/messages", content=b"{bad", headers={"content-type": "application/json"}).status_code, 400)
        self.assertEqual(rows(app_support, "SELECT COUNT(*) AS c FROM app_support_messages")[0]["c"], 0)

    def test_rate_limit_stops_a_flood(self):
        a = cl(self.uid)
        old, app_support.PER_MINUTE = app_support.PER_MINUTE, 1
        try:
            self.assertEqual(a.post("/api/support/messages", json={"body": "one"}).status_code, 200)
            r = a.post("/api/support/messages", json={"body": "two"})
        finally:
            app_support.PER_MINUTE = old
        self.assertEqual(r.status_code, 429)

    def test_admin_only_on_app_admin_routes(self):
        u = cl(self.uid)
        for m, p, kw in (("get", f"/api/admin/telegram/app/{self.uid}", {}),
                         ("post", f"/api/admin/telegram/app/{self.uid}/read", {}),
                         ("post", "/api/admin/telegram/app/send", {"json": {"user_id": self.uid, "body": "hi"}})):
            self.assertEqual(getattr(ANON, m)(p, **kw).status_code, 401, p)
            self.assertEqual(getattr(u, m)(p, **kw).status_code, 403, p)


class AdminInbox(Base):
    def test_app_message_lands_in_admin_inbox_labelled_and_shows_email(self):
        cl(self.uid).post("/api/support/messages", json={"body": "Help with my wallet"})
        a = cl(self.aid)
        self.assertEqual(a.get("/api/admin/telegram/summary").json(), {"unread": 1, "conversations": 1})
        lst = a.get("/api/admin/telegram").json()["conversations"]
        self.assertEqual(len(lst), 1)
        c = lst[0]
        self.assertEqual((c["channel"], c["user_id"], c["email"], c["unread"]), ("app", self.uid, self.email, 1))
        self.assertIn(self.email, c["display"])
        self.assertEqual((c["last"]["direction"], c["last"]["body"]), ("in", "Help with my wallet"))
        t = a.get(f"/api/admin/telegram/app/{self.uid}").json()
        self.assertEqual((t["contact"]["channel"], t["contact"]["email"]), ("app", self.email))
        self.assertEqual([(m["direction"], m["body"]) for m in t["messages"]], [("in", "Help with my wallet")])

    def test_support_reply_appears_in_the_member_thread_and_marks_it_handled(self):
        cl(self.uid).post("/api/support/messages", json={"body": "My deposit is missing"})
        a = cl(self.aid)
        r = a.post("/api/admin/telegram/app/send", json={"user_id": self.uid, "body": "  We are checking it  "})
        self.assertEqual((r.status_code, r.json()["status"]), (200, "sent"))
        out = rows(app_support, "SELECT * FROM app_support_messages WHERE direction='out'")[0]
        self.assertEqual((out["user_id"], out["body"], out["admin_id"], out["status"]), (self.uid, "We are checking it", self.aid, "sent"))
        self.assertEqual(a.get("/api/admin/telegram/summary").json()["unread"], 0)      # answering marks the member message read
        u = cl(self.uid)
        t = u.get("/api/support/thread").json()
        self.assertEqual([(m["direction"], m["body"]) for m in t["messages"]], [("in", "My deposit is missing"), ("out", "We are checking it")])
        self.assertEqual(t["unread"], 1)
        self.assertEqual(u.get("/api/support/summary").json()["unread"], 1)
        self.assertEqual(cl(self.uid2).get("/api/support/thread").json()["messages"], [])   # another member sees none of it
        self.assertEqual(u.post("/api/support/read").status_code, 200)
        self.assertEqual(u.get("/api/support/summary").json()["unread"], 0)
        self.assertEqual(u.get("/api/support/thread").json()["unread"], 0)

    def test_bad_app_reply_is_refused(self):
        cl(self.uid).post("/api/support/messages", json={"body": "Hello"})
        a = cl(self.aid)
        self.assertEqual(a.post("/api/admin/telegram/app/send", json={"user_id": self.uid, "body": "  "}).status_code, 422)
        self.assertEqual(a.post("/api/admin/telegram/app/send", json={"user_id": self.uid, "body": "x" * (app_support.ADMIN_MAX + 1)}).status_code, 422)
        self.assertEqual(a.post("/api/admin/telegram/app/send", json={"user_id": "abc", "body": "hi"}).status_code, 422)
        self.assertEqual(a.post("/api/admin/telegram/app/send", json={"user_id": 999999, "body": "hi"}).status_code, 404)
        self.assertEqual(a.get("/api/admin/telegram/app/999999").status_code, 404)

    def test_telegram_and_app_conversations_are_merged_and_replies_go_to_the_right_channel(self):
        self.assertEqual(post_telegram("Question from Telegram").status_code, 200)
        cl(self.uid).post("/api/support/messages", json={"body": "Question from the app"})
        a = cl(self.aid)
        self.assertEqual(a.get("/api/admin/telegram/summary").json(), {"unread": 2, "conversations": 2})
        lst = a.get("/api/admin/telegram").json()["conversations"]
        by_channel = {c["channel"]: c for c in lst}
        self.assertEqual(set(by_channel), {"telegram", "app"})
        self.assertEqual((by_channel["telegram"]["tg_chat_id"], by_channel["telegram"]["display"]), (CHAT, "Ada Customer (@ada_c)"))
        self.assertEqual((by_channel["app"]["user_id"], by_channel["app"]["email"]), (self.uid, self.email))
        # Telegram thread and reply still go through sendMessage
        self.assertEqual(a.get(f"/api/admin/telegram/{CHAT}").status_code, 200)
        calls = []

        def fake(method, payload):
            calls.append((method, payload))
            return 200, {"ok": True, "result": {"message_id": 901, "text": payload.get("text")}}

        old, cloud._api_post = cloud._api_post, fake
        try:
            r = a.post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "Telegram reply"})
        finally:
            cloud._api_post = old
        self.assertEqual((r.status_code, r.json()["status"], r.json()["message_id"]), (200, "sent", "901"))
        self.assertEqual((calls[0][0], calls[0][1]["chat_id"], calls[0][1]["text"]), ("sendMessage", CHAT, "Telegram reply"))
        # App reply is stored in the member's in-app thread
        r = a.post("/api/admin/telegram/app/send", json={"user_id": self.uid, "body": "App reply"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(calls), 1)                                   # the app reply did not call Telegram
        msgs = cl(self.uid).get("/api/support/thread").json()["messages"]
        self.assertEqual([(m["direction"], m["body"]) for m in msgs], [("in", "Question from the app"), ("out", "App reply")])
        self.assertEqual([m["body"] for m in rows(telegram_support, "SELECT body FROM tg_messages ORDER BY id")],
                         ["Question from Telegram", "Telegram reply"])
        self.assertEqual(a.get("/api/admin/telegram/summary").json(), {"unread": 0, "conversations": 0})   # conversations means those with unread messages


if __name__ == "__main__":
    unittest.main(verbosity=2)
