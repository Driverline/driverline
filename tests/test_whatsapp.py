"""Tests for the WhatsApp webhook (app/whatsapp.py, app/whatsapp_cloud.py). Run: python3 tests/test_whatsapp.py
(own process, temp SQLite database, no network). Admin tests are in tests/test_whatsapp_admin.py."""
import hashlib
import hmac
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
ENV_KEYS = ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET",
            "WHATSAPP_WABA_ID", "WHATSAPP_DRY_RUN", "WHATSAPP_TEMPLATE_NAME", "WHATSAPP_TEMPLATE_LANG",
            "WHATSAPP_GRAPH_VERSION", "WHATSAPP_GRAPH_BASE")
for _k in ENV_KEYS:
    os.environ.pop(_k, None)

from app import auth, dbx, whatsapp, whatsapp_cloud as cloud         # noqa: E402
from starlette.applications import Starlette                        # noqa: E402
from starlette.exceptions import HTTPException                      # noqa: E402
from starlette.responses import JSONResponse                        # noqa: E402
from starlette.testclient import TestClient                         # noqa: E402

TMP = Path(tempfile.mkdtemp())
dbx.SQLITE_PATH = TMP / "t.db"

APP_SECRET = "app-secret-for-tests"
VERIFY = "verify-me-123"
PHONE_ID = "1234567890"
TOKEN = "EAAG-test-token"
WA = "2348012345678"


async def _err(request, exc):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


APP = Starlette(routes=[*whatsapp.routes], exception_handlers={HTTPException: _err})
ANON = TestClient(APP)
ANON.__enter__()


def sql(text, *a):
    with closing(whatsapp.db()) as con:
        r = con.execute(text, a).fetchall()
        con.commit()
    return [dict(x) for x in r]


def signed(raw: bytes, secret: str = APP_SECRET) -> dict:
    return {"x-hub-signature-256": "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(),
            "content-type": "application/json"}


def payload(messages=None, statuses=None, contacts=None, phone_number_id=PHONE_ID):
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{
        "field": "messages", "value": {"messaging_product": "whatsapp",
                                        "metadata": {"display_phone_number": "2348000000000", "phone_number_id": phone_number_id},
                                        "contacts": contacts if contacts is not None else [{"wa_id": WA, "profile": {"name": "Ada Customer"}}],
                                        "messages": messages or [], "statuses": statuses or []}}]}]}


def text_msg(body="Hello support", mid="wamid.IN1", ts=None, wa=WA):
    return {"from": wa, "id": mid, "timestamp": str(int(ts if ts is not None else time.time())),
            "type": "text", "text": {"body": body}}


def post_hook(body, headers=None):
    raw = json.dumps(body).encode()
    return ANON.post("/api/whatsapp/webhook", content=raw, headers=signed(raw) if headers is None else headers)


class Fresh(unittest.TestCase):
    def setUp(self):
        os.environ.update(WHATSAPP_ACCESS_TOKEN=TOKEN, WHATSAPP_PHONE_NUMBER_ID=PHONE_ID,
                          WHATSAPP_VERIFY_TOKEN=VERIFY, WHATSAPP_APP_SECRET=APP_SECRET)
        for k in ENV_KEYS:
            if k not in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET"):
                os.environ.pop(k, None)
        for t in ("wa_messages", "wa_conversations"):
            sql(f"DELETE FROM {t}")

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)


class WebhookVerify(Fresh):
    def test_meta_verification_echoes_the_challenge_only_with_the_right_token(self):
        q = {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "12345"}
        r = ANON.get("/api/whatsapp/webhook", params=q)
        self.assertEqual((r.status_code, r.text), (200, "12345"))
        self.assertEqual(ANON.get("/api/whatsapp/webhook", params={**q, "hub.verify_token": "wrong"}).status_code, 403)
        self.assertEqual(ANON.get("/api/whatsapp/webhook", params={**q, "hub.mode": "other"}).status_code, 403)
        os.environ.pop("WHATSAPP_VERIFY_TOKEN")
        self.assertEqual(ANON.get("/api/whatsapp/webhook", params=q).status_code, 503)

    def test_webhook_fails_closed_without_the_app_secret(self):
        os.environ.pop("WHATSAPP_APP_SECRET")
        self.assertEqual(post_hook(payload([text_msg()])).status_code, 503)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM wa_messages")[0]["c"], 0)


class WebhookReceive(Fresh):
    def test_a_signed_customer_message_is_stored_once_even_when_meta_retries(self):
        body = payload([text_msg("Hi, my MT5 is not connecting")])
        self.assertEqual(post_hook(body).status_code, 200)
        self.assertEqual(post_hook(body).status_code, 200)              # Meta re-delivery of the same message id
        self.assertEqual(post_hook(body, headers={"content-type": "application/json"}).status_code, 403)
        self.assertEqual(post_hook(body, headers=signed(b"{}", "wrong-secret")).status_code, 403)
        rows = sql("SELECT * FROM wa_messages")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["wa_id"], rows[0]["direction"], rows[0]["body"]), (WA, "in", "Hi, my MT5 is not connecting"))
        conv = sql("SELECT * FROM wa_conversations")[0]
        self.assertEqual((conv["wa_id"], conv["profile_name"]), (WA, "Ada Customer"))
        self.assertIsNone(rows[0]["read_at"])
        self.assertEqual(whatsapp.unread_count(), 1)

    def test_messages_for_another_whatsapp_number_are_ignored(self):
        self.assertEqual(post_hook(payload([text_msg()], phone_number_id="999999")).status_code, 200)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM wa_messages")[0]["c"], 0)

    def test_non_text_messages_are_labelled_and_delivery_statuses_update_the_reply(self):
        media = {"from": WA, "id": "wamid.IMG", "timestamp": str(int(time.time())), "type": "image",
                 "image": {"caption": "Screenshot", "id": "x"}}
        self.assertEqual(post_hook(payload([media])).status_code, 200)
        self.assertEqual(sql("SELECT body FROM wa_messages")[0]["body"], "Screenshot\n[image]")
        sql("INSERT INTO wa_messages(wa_id,direction,wa_message_id,body,status,created_at) VALUES(?,?,?,?,?,?)",
            WA, "out", "wamid.OUT1", "reply", "sent", int(time.time()))
        st = payload([], [{"id": "wamid.OUT1", "status": "read", "timestamp": str(int(time.time())), "recipient_id": WA}])
        self.assertEqual(post_hook(st).status_code, 200)
        self.assertEqual(sql("SELECT status FROM wa_messages WHERE wa_message_id='wamid.OUT1'")[0]["status"], "read")
        fail = payload([], [{"id": "wamid.OUT1", "status": "failed", "errors": [{"title": "Re-engagement message"}]}])
        self.assertEqual(post_hook(fail).status_code, 200)
        row = sql("SELECT status, error FROM wa_messages WHERE wa_message_id='wamid.OUT1'")[0]
        self.assertEqual((row["status"], row["error"]), ("failed", "Re-engagement message"))

    def test_settings_status_lists_missing_names_and_never_returns_secrets(self):
        d = cloud.status()
        self.assertEqual((d["ready"], d["missing"], d["dry_run"]), (True, [], False))
        text = json.dumps(d)
        for secret in (TOKEN, VERIFY, APP_SECRET):
            self.assertNotIn(secret, text)
        os.environ.pop("WHATSAPP_ACCESS_TOKEN")
        os.environ.pop("WHATSAPP_APP_SECRET")
        d = cloud.status()
        self.assertFalse(d["ready"])
        self.assertEqual(d["missing"], ["WHATSAPP_ACCESS_TOKEN", "WHATSAPP_APP_SECRET"])

    def test_deliver_payloads_for_a_text_reply_and_a_template(self):
        calls = []

        def fake(path, body):
            calls.append((path, body))
            return 200, {"messaging_product": "whatsapp", "messages": [{"id": "wamid.OUT9"}]}

        old, cloud._graph_post = cloud._graph_post, fake
        try:
            mid, err = cloud.deliver(WA, "Fixed, please check", "wamid.IN1")
            tmid, terr = cloud.deliver(WA, "Still there?", None, ("support_reply", "en_US"))
        finally:
            cloud._graph_post = old
        self.assertEqual((mid, err, tmid, terr), ("wamid.OUT9", "", "wamid.OUT9", ""))
        path, body = calls[0]
        self.assertEqual(path, f"{PHONE_ID}/messages")
        self.assertEqual((body["messaging_product"], body["to"], body["type"]), ("whatsapp", WA, "text"))
        self.assertEqual(body["text"]["body"], "Fixed, please check")
        self.assertEqual(body["context"]["message_id"], "wamid.IN1")
        self.assertEqual(calls[1][1]["type"], "template")
        self.assertEqual(calls[1][1]["template"]["name"], "support_reply")
        self.assertEqual(calls[1][1]["template"]["components"][0]["parameters"][0]["text"], "Still there?")

    def test_deliver_reports_graph_errors_and_missing_credentials(self):
        old, cloud._graph_post = cloud._graph_post, lambda p, b: (400, {"error": {"code": 131030, "message": "Recipient not in allowed list"}})
        try:
            mid, err = cloud.deliver(WA, "Hello")
        finally:
            cloud._graph_post = old
        self.assertEqual(mid, "")
        self.assertIn("131030", err)
        self.assertIn("Recipient not in allowed list", err)
        os.environ.pop("WHATSAPP_ACCESS_TOKEN")
        mid, err = cloud.deliver(WA, "Hello")
        self.assertEqual(mid, "")
        self.assertIn("not set up", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
