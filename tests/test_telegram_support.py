"""Tests for the Telegram support webhook and Bot API client (app/telegram_support.py, app/telegram_support_cloud.py).
Run: python3 tests/test_telegram_support.py (own process, temp SQLite database, no network).
Admin tests are in tests/test_telegram_support_admin.py."""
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
            "TELEGRAM_SUPPORT_API_BASE", "TELEGRAM_BOT_TOKEN", "CONNECT_BOT_TOKEN")
for _k in ENV_KEYS:
    os.environ.pop(_k, None)

from app import dbx, telegram_support, telegram_support_cloud as cloud   # noqa: E402
from starlette.applications import Starlette                            # noqa: E402
from starlette.exceptions import HTTPException                          # noqa: E402
from starlette.responses import JSONResponse                            # noqa: E402
from starlette.testclient import TestClient                             # noqa: E402

TMP = Path(tempfile.mkdtemp())
dbx.SQLITE_PATH = TMP / "t.db"

SECRET = "support-secret-123"
TOKEN = "111111:AA-support-bot-token"
CHAT = "555000111"
MID = 1001
URL = "https://tradelens360ai.live/api/telegram/support/webhook"


async def _err(request, exc):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


APP = Starlette(routes=[*telegram_support.routes], exception_handlers={HTTPException: _err})
ANON = TestClient(APP)
ANON.__enter__()


def sql(text, *a):
    with closing(telegram_support.db()) as con:
        r = con.execute(text, a).fetchall()
        con.commit()
    return [dict(x) for x in r]


def hdr(secret=SECRET):
    return {"x-telegram-bot-api-secret-token": secret, "content-type": "application/json"}


def update(msg=None, **extra):
    u = {"update_id": 9001}
    if msg is not None:
        u["message"] = msg
    u.update(extra)
    return u


def cust_msg(text="Hello support", mid=MID, chat_id=CHAT, date=None, **extra):
    m = {"message_id": mid, "date": int(date if date is not None else time.time()),
         "chat": {"id": int(chat_id), "type": "private"},
         "from": {"id": int(chat_id), "is_bot": False, "first_name": "Ada", "last_name": "Customer", "username": "ada_c"},
         "text": text}
    m.update(extra)
    return m


def post_hook(body, headers=None):
    raw = json.dumps(body).encode() if not isinstance(body, bytes) else body
    return ANON.post("/api/telegram/support/webhook", content=raw, headers=hdr() if headers is None else headers)


class Fresh(unittest.TestCase):
    def setUp(self):
        os.environ.update(TELEGRAM_SUPPORT_BOT_TOKEN=TOKEN, TELEGRAM_SUPPORT_WEBHOOK_SECRET=SECRET)
        for k in ENV_KEYS:
            if k not in ("TELEGRAM_SUPPORT_BOT_TOKEN", "TELEGRAM_SUPPORT_WEBHOOK_SECRET"):
                os.environ.pop(k, None)
        for t in ("tg_messages", "tg_conversations"):
            sql(f"DELETE FROM {t}")

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)


class Webhook(Fresh):
    def test_secret_header_is_required(self):
        body = update(cust_msg())
        self.assertEqual(post_hook(body, hdr("wrong")).status_code, 403)
        self.assertEqual(post_hook(body, {"content-type": "application/json"}).status_code, 403)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM tg_messages")[0]["c"], 0)
        os.environ.pop("TELEGRAM_SUPPORT_WEBHOOK_SECRET")
        self.assertEqual(post_hook(body).status_code, 503)                # fails closed without the secret
        os.environ["TELEGRAM_SUPPORT_DRY_RUN"] = "1"
        self.assertEqual(post_hook(body, {"content-type": "application/json"}).status_code, 200)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM tg_messages")[0]["c"], 1)

    def test_customer_message_is_stored_once_even_when_telegram_retries(self):
        body = update(cust_msg("Hi, my MT5 is not connecting"))
        self.assertEqual(post_hook(body).status_code, 200)
        self.assertEqual(post_hook(body).status_code, 200)                # Telegram re-delivery of the same message
        rows = sql("SELECT * FROM tg_messages")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["tg_chat_id"], rows[0]["direction"], rows[0]["body"]), (CHAT, "in", "Hi, my MT5 is not connecting"))
        self.assertEqual(rows[0]["tg_message_id"], MID)
        conv = sql("SELECT * FROM tg_conversations")[0]
        self.assertEqual((conv["tg_chat_id"], conv["profile_name"], conv["username"]), (CHAT, "Ada Customer", "ada_c"))
        self.assertIsNone(rows[0]["read_at"])
        self.assertEqual(telegram_support.unread_count(), 1)

    def test_only_private_messages_from_people_are_stored(self):
        bad = [
            update({"message_id": 5, "date": 1, "chat": {"id": -1001, "type": "group"}, "from": {"id": 7, "is_bot": False}, "text": "group"}),
            update({"message_id": 6, "date": 1, "chat": {"id": 8, "type": "private"}, "from": {"id": 8, "is_bot": True}, "text": "bot"}),
            update(channel_post={"message_id": 7, "date": 1, "chat": {"id": -1002, "type": "channel"}, "text": "post"}),
            update(edited_message=cust_msg("edited")),
            {"update_id": 9002, "callback_query": {"id": "c", "from": {"id": 9, "is_bot": False}, "data": "x"}},
        ]
        for b in bad:
            self.assertEqual(post_hook(b).status_code, 200)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM tg_messages")[0]["c"], 0)
        self.assertEqual(post_hook(b"{not json", hdr()).status_code, 400)

    def test_photo_caption_and_other_media_get_a_short_label(self):
        photo = cust_msg(mid=11, text=None, photo=[{"file_id": "p1"}], caption="Screenshot of the error")
        del photo["text"]
        self.assertEqual(post_hook(update(photo)).status_code, 200)
        doc = cust_msg(mid=12, text=None, document={"file_id": "d1", "file_name": "statement.pdf"})
        del doc["text"]
        self.assertEqual(post_hook(update(doc)).status_code, 200)
        sticker = cust_msg(mid=13, text=None, sticker={"file_id": "s1"})
        del sticker["text"]
        self.assertEqual(post_hook(update(sticker)).status_code, 200)
        rows = sql("SELECT body FROM tg_messages ORDER BY id")
        self.assertEqual([r["body"] for r in rows], ["Screenshot of the error\n[photo]", "[document: statement.pdf]", "[sticker]"])

    def test_status_lists_missing_names_and_never_returns_secrets(self):
        d = cloud.status()
        self.assertEqual((d["ready"], d["missing"], d["dry_run"], d["token_conflict"]), (True, [], False, False))
        text = json.dumps(d)
        for secret in (TOKEN, SECRET):
            self.assertNotIn(secret, text)
        os.environ.pop("TELEGRAM_SUPPORT_BOT_TOKEN")
        os.environ.pop("TELEGRAM_SUPPORT_WEBHOOK_SECRET")
        os.environ["TELEGRAM_BOT_TOKEN"] = "999:existing-bot-token"      # the existing bot's token does not count for support
        d = cloud.status()
        self.assertFalse(d["ready"])
        self.assertEqual(d["missing"], ["TELEGRAM_SUPPORT_BOT_TOKEN", "TELEGRAM_SUPPORT_WEBHOOK_SECRET"])
        self.assertFalse(d["bot_token"])

    def test_a_support_token_equal_to_an_existing_bot_token_is_refused(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
        d = cloud.status()
        self.assertTrue(d["token_conflict"])
        self.assertFalse(d["ready"])
        self.assertEqual(post_hook(update(cust_msg())).status_code, 503)

    def test_deliver_sends_sendmessage_and_reports_errors(self):
        calls = []

        def fake(method, payload):
            calls.append((method, payload))
            return 200, {"ok": True, "result": {"message_id": 777, "text": payload.get("text")}}

        old, cloud._api_post = cloud._api_post, fake
        try:
            mid, err = cloud.deliver(CHAT, "Fixed, please check")
        finally:
            cloud._api_post = old
        self.assertEqual((mid, err), ("777", ""))
        self.assertEqual(calls[0][0], "sendMessage")
        self.assertEqual((calls[0][1]["chat_id"], calls[0][1]["text"]), (CHAT, "Fixed, please check"))
        old, cloud._api_post = cloud._api_post, lambda m, p: (400, {"ok": False, "description": "Bad Request: chat not found"})
        try:
            mid, err = cloud.deliver(CHAT, "Hello")
        finally:
            cloud._api_post = old
        self.assertEqual(mid, "")
        self.assertIn("chat not found", err)
        os.environ.pop("TELEGRAM_SUPPORT_BOT_TOKEN")
        mid, err = cloud.deliver(CHAT, "Hello")
        self.assertEqual(mid, "")
        self.assertIn("not set up", err)

    def test_set_webhook_sends_url_and_secret_token(self):
        calls = []

        def fake(method, payload):
            calls.append((method, payload))
            return 200, {"ok": True, "result": True, "description": "Webhook was set"}

        old, cloud._api_post = cloud._api_post, fake
        try:
            ok, msg = cloud.set_webhook(URL)
        finally:
            cloud._api_post = old
        self.assertTrue(ok)
        self.assertEqual(msg, "Webhook was set")
        self.assertEqual(calls[0][0], "setWebhook")
        self.assertEqual((calls[0][1]["url"], calls[0][1]["secret_token"]), (URL, SECRET))
        self.assertEqual(calls[0][1]["allowed_updates"], ["message"])
        old, cloud._api_post = cloud._api_post, lambda m, p: (401, {"ok": False, "description": "Unauthorized"})
        try:
            ok, msg = cloud.set_webhook(URL)
        finally:
            cloud._api_post = old
        self.assertFalse(ok)
        self.assertIn("Unauthorized", msg)
        os.environ.pop("TELEGRAM_SUPPORT_WEBHOOK_SECRET")
        ok, msg = cloud.set_webhook(URL)
        self.assertFalse(ok)
        self.assertIn("TELEGRAM_SUPPORT_WEBHOOK_SECRET", msg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
