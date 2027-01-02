"""Tests for the Telegram support admin API (app/telegram_support_admin.py).
Run: python3 tests/test_telegram_support_admin.py (own process, temp SQLite database, no network: the Bot API call is
replaced by a fake)."""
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

from app import auth, dbx, telegram_support, telegram_support_admin, telegram_support_cloud as cloud   # noqa: E402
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


APP = Starlette(routes=[*telegram_support.routes, *telegram_support_admin.routes], exception_handlers={HTTPException: _err})
_seq, _clients = [0], {}
ANON = TestClient(APP)
ANON.__enter__()


def mk_user(tier="free"):
    _seq[0] += 1
    with closing(auth.db()) as con:
        uid = con.insert("INSERT INTO users(email,pw_hash,tier,created_at,blocked) VALUES(?,?,?,?,?)",
                         (f"t{_seq[0]}@t.example", "h", tier, "2026-01-01T00:00:00", 0))
        con.commit()
    return uid


def cl(uid):
    if uid not in _clients:
        c = TestClient(APP)
        c.__enter__()
        c.cookies.set(auth.COOKIE, auth.make_token(uid, "h"))
        _clients[uid] = c
    return _clients[uid]


def sql(text, *a):
    with closing(telegram_support.db()) as con:
        r = con.execute(text, a).fetchall()
        con.commit()
    return [dict(x) for x in r]


def post_inbound(body="First question", mid=1001):
    upd = {"update_id": 5001, "message": {"message_id": mid, "date": int(time.time()),
                                         "chat": {"id": int(CHAT), "type": "private"},
                                         "from": {"id": int(CHAT), "is_bot": False, "first_name": "Ada", "last_name": "Customer", "username": "ada_c"},
                                         "text": body}}
    raw = json.dumps(upd).encode()
    return ANON.post("/api/telegram/support/webhook", content=raw,
                     headers={"x-telegram-bot-api-secret-token": SECRET, "content-type": "application/json"})


class Conversations(unittest.TestCase):
    def setUp(self):
        os.environ.update(TELEGRAM_SUPPORT_BOT_TOKEN=TOKEN, TELEGRAM_SUPPORT_WEBHOOK_SECRET=SECRET)
        for k in ENV_KEYS:
            if k not in ("TELEGRAM_SUPPORT_BOT_TOKEN", "TELEGRAM_SUPPORT_WEBHOOK_SECRET"):
                os.environ.pop(k, None)
        self.a = mk_user("admin")
        for t in ("tg_messages", "tg_conversations"):
            sql(f"DELETE FROM {t}")
        self.assertEqual(post_inbound().status_code, 200)

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)

    def test_permissions(self):
        u = mk_user("member")
        for m, p in (("get", "/api/admin/telegram"), ("get", "/api/admin/telegram/status"), ("get", "/api/admin/telegram/summary"),
                     ("get", f"/api/admin/telegram/{CHAT}"), ("post", f"/api/admin/telegram/{CHAT}/read"),
                     ("post", "/api/admin/telegram/send"), ("post", "/api/admin/telegram/set-webhook")):
            kw = {"json": {"chat_id": CHAT, "body": "hi"}} if p.endswith("/send") else {}
            self.assertEqual(getattr(ANON, m)(p, **kw).status_code, 401, p)
            self.assertEqual(getattr(cl(u), m)(p, **kw).status_code, 403, p)

    def test_status_shows_webhook_url_missing_names_and_never_leaks_secrets(self):
        d = cl(self.a).get("/api/admin/telegram/status").json()
        self.assertEqual((d["ready"], d["missing"], d["dry_run"], d["token_conflict"]), (True, [], False, False))
        self.assertEqual(d["webhook_url"], "http://testserver/api/telegram/support/webhook")
        text = json.dumps(d)
        for secret in (TOKEN, SECRET):
            self.assertNotIn(secret, text)
        os.environ.pop("TELEGRAM_SUPPORT_BOT_TOKEN")
        d = cl(self.a).get("/api/admin/telegram/status").json()
        self.assertFalse(d["ready"])
        self.assertEqual(d["missing"], ["TELEGRAM_SUPPORT_BOT_TOKEN"])

    def test_admin_sees_unread_opens_and_marks_it_read(self):
        a = cl(self.a)
        self.assertEqual(a.get("/api/admin/telegram/summary").json(), {"unread": 1, "conversations": 1})
        lst = a.get("/api/admin/telegram").json()["conversations"]
        self.assertEqual((lst[0]["tg_chat_id"], lst[0]["display"], lst[0]["unread"], lst[0]["last"]["body"]),
                         (CHAT, "Ada Customer (@ada_c)", 1, "First question"))
        t = a.get(f"/api/admin/telegram/{CHAT}").json()
        self.assertEqual(t["contact"]["username"], "ada_c")
        self.assertEqual([(m["direction"], m["body"]) for m in t["messages"]], [("in", "First question")])
        self.assertEqual(a.post(f"/api/admin/telegram/{CHAT}/read").status_code, 200)
        self.assertEqual(a.get("/api/admin/telegram/summary").json()["unread"], 0)
        self.assertEqual(a.get("/api/admin/telegram/999999").status_code, 404)

    def test_dry_run_records_the_reply_without_calling_telegram(self):
        os.environ["TELEGRAM_SUPPORT_DRY_RUN"] = "1"
        os.environ.pop("TELEGRAM_SUPPORT_BOT_TOKEN")
        a = cl(self.a)
        r = a.post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "  We are on it  "})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["dry_run"])
        rows = sql("SELECT direction, body, status, admin_id FROM tg_messages ORDER BY id")
        self.assertEqual(rows[-1], {"direction": "out", "body": "We are on it", "status": "dry_run", "admin_id": self.a})
        self.assertEqual(a.get("/api/admin/telegram/summary").json()["unread"], 0)   # answering marks the customer message read

    def test_reply_is_sent_through_sendmessage_and_stored(self):
        calls = []

        def fake(method, payload):
            calls.append((method, payload))
            return 200, {"ok": True, "result": {"message_id": 778, "text": payload.get("text")}}

        old, cloud._api_post = cloud._api_post, fake
        try:
            r = cl(self.a).post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "Fixed, please check"})
        finally:
            cloud._api_post = old
        self.assertEqual((r.status_code, r.json()["status"], r.json()["message_id"]), (200, "sent", "778"))
        self.assertEqual(calls[0][0], "sendMessage")
        self.assertEqual((calls[0][1]["chat_id"], calls[0][1]["text"]), (CHAT, "Fixed, please check"))
        out = sql("SELECT * FROM tg_messages WHERE direction='out'")[0]
        self.assertEqual((out["tg_message_id"], out["status"], out["admin_id"]), (778, "sent", self.a))

    def test_a_failed_send_is_reported_and_kept_in_the_thread(self):
        old, cloud._api_post = cloud._api_post, lambda m, p: (400, {"ok": False, "description": "Bad Request: chat not found"})
        try:
            r = cl(self.a).post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "Hello"})
        finally:
            cloud._api_post = old
        self.assertEqual(r.status_code, 502)
        self.assertIn("chat not found", r.json()["detail"])
        out = sql("SELECT status, error, tg_message_id FROM tg_messages WHERE direction='out'")[0]
        self.assertEqual((out["status"], out["tg_message_id"]), ("failed", None))
        self.assertIn("chat not found", out["error"])
        self.assertEqual(len(cl(self.a).get(f"/api/admin/telegram/{CHAT}").json()["messages"]), 2)

    def test_sending_without_a_token_is_refused_before_anything_is_stored(self):
        os.environ.pop("TELEGRAM_SUPPORT_BOT_TOKEN")
        r = cl(self.a).post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "Hello"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM tg_messages WHERE direction='out'")[0]["c"], 0)

    def test_a_support_token_equal_to_the_existing_bot_token_is_refused(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
        r = cl(self.a).post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "Hello"})
        self.assertEqual(r.status_code, 503)
        self.assertIn("separate bot", r.json()["detail"])
        r = cl(self.a).post("/api/admin/telegram/set-webhook")
        self.assertEqual(r.status_code, 502)
        self.assertIn("separate bot", r.json()["detail"])

    def test_set_webhook_registers_the_support_url_in_one_action(self):
        os.environ["DRIVERLINE_BASE_URL"] = "https://tradelens360ai.live"
        calls = []

        def fake(method, payload):
            calls.append((method, payload))
            return 200, {"ok": True, "result": True, "description": "Webhook was set"}

        old, cloud._api_post = cloud._api_post, fake
        try:
            r = cl(self.a).post("/api/admin/telegram/set-webhook")
        finally:
            cloud._api_post = old
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["url"], "https://tradelens360ai.live/api/telegram/support/webhook")
        self.assertEqual(calls[0][0], "setWebhook")
        self.assertEqual(calls[0][1]["url"], "https://tradelens360ai.live/api/telegram/support/webhook")
        self.assertEqual(calls[0][1]["secret_token"], SECRET)
        old, cloud._api_post = cloud._api_post, lambda m, p: (401, {"ok": False, "description": "Unauthorized"})
        try:
            r = cl(self.a).post("/api/admin/telegram/set-webhook")
        finally:
            cloud._api_post = old
        self.assertEqual(r.status_code, 502)
        self.assertIn("Unauthorized", r.json()["detail"])
        os.environ.pop("TELEGRAM_SUPPORT_WEBHOOK_SECRET")
        self.assertEqual(cl(self.a).post("/api/admin/telegram/set-webhook").status_code, 502)
        os.environ["TELEGRAM_SUPPORT_WEBHOOK_SECRET"] = SECRET
        os.environ["DRIVERLINE_BASE_URL"] = "http://tradelens360ai.live"
        self.assertEqual(cl(self.a).post("/api/admin/telegram/set-webhook").status_code, 502)   # https is required

    def test_bad_input_is_refused(self):
        a = cl(self.a)
        self.assertEqual(a.post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "  "}).status_code, 422)
        self.assertEqual(a.post("/api/admin/telegram/send", json={"chat_id": CHAT, "body": "x" * (telegram_support_admin.ADMIN_MAX + 1)}).status_code, 422)
        self.assertEqual(a.post("/api/admin/telegram/send", json={"chat_id": "abc", "body": "hi"}).status_code, 422)
        self.assertEqual(a.post("/api/admin/telegram/send", json={"chat_id": "123456789", "body": "hi"}).status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
