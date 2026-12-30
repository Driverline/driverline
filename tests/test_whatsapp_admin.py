"""Tests for the WhatsApp support admin API (app/whatsapp_admin.py). Run: python3 tests/test_whatsapp_admin.py
(own process, temp SQLite database, no network: the Graph API call is replaced by a fake)."""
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

from app import auth, dbx, whatsapp, whatsapp_admin, whatsapp_cloud as cloud   # noqa: E402
from starlette.applications import Starlette                                   # noqa: E402
from starlette.exceptions import HTTPException                                 # noqa: E402
from starlette.responses import JSONResponse                                   # noqa: E402
from starlette.testclient import TestClient                                    # noqa: E402

TMP = Path(tempfile.mkdtemp())
dbx.SQLITE_PATH = TMP / "t.db"

APP_SECRET = "app-secret-for-tests"
VERIFY = "verify-me-123"
PHONE_ID = "1234567890"
TOKEN = "EAAG-test-token"
WA = "2348012345678"


async def _err(request, exc):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


APP = Starlette(routes=[*whatsapp.routes, *whatsapp_admin.routes], exception_handlers={HTTPException: _err})
_seq, _clients = [0], {}
ANON = TestClient(APP)
ANON.__enter__()


def mk_user(tier="free"):
    _seq[0] += 1
    with closing(auth.db()) as con:
        uid = con.insert("INSERT INTO users(email,pw_hash,tier,created_at,blocked) VALUES(?,?,?,?,?)",
                         (f"m{_seq[0]}@t.example", "h", tier, "2026-01-01T00:00:00", 0))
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
    with closing(whatsapp.db()) as con:
        r = con.execute(text, a).fetchall()
        con.commit()
    return [dict(x) for x in r]


def post_inbound(body="First question", mid="wamid.IN1"):
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{
        "field": "messages", "value": {"messaging_product": "whatsapp",
                                        "metadata": {"display_phone_number": "2348000000000", "phone_number_id": PHONE_ID},
                                        "contacts": [{"wa_id": WA, "profile": {"name": "Ada Customer"}}],
                                        "messages": [{"from": WA, "id": mid, "timestamp": str(int(time.time())),
                                                      "type": "text", "text": {"body": body}}]}}]}]}
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return ANON.post("/api/whatsapp/webhook", content=raw, headers={"x-hub-signature-256": sig, "content-type": "application/json"})


class Conversations(unittest.TestCase):
    def setUp(self):
        os.environ.update(WHATSAPP_ACCESS_TOKEN=TOKEN, WHATSAPP_PHONE_NUMBER_ID=PHONE_ID,
                          WHATSAPP_VERIFY_TOKEN=VERIFY, WHATSAPP_APP_SECRET=APP_SECRET)
        for k in ENV_KEYS:
            if k not in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET"):
                os.environ.pop(k, None)
        self.a = mk_user("admin")
        for t in ("wa_messages", "wa_conversations"):
            sql(f"DELETE FROM {t}")
        self.assertEqual(post_inbound().status_code, 200)

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)

    def test_permissions(self):
        u = mk_user("member")
        for m, p in (("get", "/api/admin/whatsapp"), ("get", "/api/admin/whatsapp/status"), ("get", "/api/admin/whatsapp/summary"),
                     ("get", f"/api/admin/whatsapp/{WA}"), ("post", f"/api/admin/whatsapp/{WA}/read"),
                     ("post", "/api/admin/whatsapp/send")):
            kw = {"json": {"wa_id": WA, "body": "hi"}} if m == "post" else {}
            self.assertEqual(getattr(ANON, m)(p, **kw).status_code, 401, p)
            self.assertEqual(getattr(cl(u), m)(p, **kw).status_code, 403, p)

    def test_status_shows_what_is_missing_and_never_leaks_secrets(self):
        d = cl(self.a).get("/api/admin/whatsapp/status").json()
        self.assertEqual((d["ready"], d["missing"], d["dry_run"]), (True, [], False))
        self.assertEqual(d["webhook_url"], "http://testserver/api/whatsapp/webhook")
        text = json.dumps(d)
        for secret in (TOKEN, VERIFY, APP_SECRET):
            self.assertNotIn(secret, text)

    def test_admin_sees_unread_opens_and_marks_it_read(self):
        a = cl(self.a)
        self.assertEqual(a.get("/api/admin/whatsapp/summary").json(), {"unread": 1, "conversations": 1})
        lst = a.get("/api/admin/whatsapp").json()["conversations"]
        self.assertEqual((lst[0]["wa_id"], lst[0]["profile_name"], lst[0]["unread"], lst[0]["last"]["body"]),
                         (WA, "Ada Customer", 1, "First question"))
        self.assertTrue(lst[0]["window_open"])
        t = a.get(f"/api/admin/whatsapp/{WA}").json()
        self.assertEqual([(m["direction"], m["body"]) for m in t["messages"]], [("in", "First question")])
        self.assertEqual(a.post(f"/api/admin/whatsapp/{WA}/read").status_code, 200)
        self.assertEqual(a.get("/api/admin/whatsapp/summary").json()["unread"], 0)
        self.assertEqual(a.get("/api/admin/whatsapp/999999").status_code, 404)

    def test_dry_run_records_the_reply_without_calling_meta(self):
        os.environ["WHATSAPP_DRY_RUN"] = "1"
        os.environ.pop("WHATSAPP_ACCESS_TOKEN")
        a = cl(self.a)
        r = a.post("/api/admin/whatsapp/send", json={"wa_id": WA, "body": "  We are on it  "})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["dry_run"])
        rows = sql("SELECT direction, body, status, admin_id FROM wa_messages ORDER BY id")
        self.assertEqual(rows[-1], {"direction": "out", "body": "We are on it", "status": "dry_run", "admin_id": self.a})
        self.assertEqual(a.get("/api/admin/whatsapp/summary").json()["unread"], 0)   # answering marks the customer message read

    def test_reply_is_sent_through_the_cloud_api_and_stored(self):
        calls = []

        def fake(path, body):
            calls.append((path, body))
            return 200, {"messaging_product": "whatsapp", "messages": [{"id": "wamid.OUT9"}]}

        old, cloud._graph_post = cloud._graph_post, fake
        try:
            r = cl(self.a).post("/api/admin/whatsapp/send", json={"wa_id": WA, "body": "Fixed, please check"})
        finally:
            cloud._graph_post = old
        self.assertEqual((r.status_code, r.json()["status"], r.json()["message_id"]), (200, "sent", "wamid.OUT9"))
        self.assertEqual(calls[0][0], f"{PHONE_ID}/messages")
        self.assertEqual(calls[0][1]["context"]["message_id"], "wamid.IN1")
        out = sql("SELECT * FROM wa_messages WHERE direction='out'")[0]
        self.assertEqual((out["wa_message_id"], out["status"], out["admin_id"]), ("wamid.OUT9", "sent", self.a))

    def test_a_failed_send_is_reported_and_kept_in_the_thread(self):
        old, cloud._graph_post = cloud._graph_post, lambda p, b: (400, {"error": {"code": 131030, "message": "Recipient not in allowed list"}})
        try:
            r = cl(self.a).post("/api/admin/whatsapp/send", json={"wa_id": WA, "body": "Hello"})
        finally:
            cloud._graph_post = old
        self.assertEqual(r.status_code, 502)
        self.assertIn("131030", r.json()["detail"])
        out = sql("SELECT status, error, wa_message_id FROM wa_messages WHERE direction='out'")[0]
        self.assertEqual((out["status"], out["wa_message_id"]), ("failed", None))
        self.assertIn("Recipient not in allowed list", out["error"])
        self.assertEqual(len(cl(self.a).get(f"/api/admin/whatsapp/{WA}").json()["messages"]), 2)

    def test_reply_after_24_hours_needs_an_approved_template(self):
        old = int(time.time()) - 25 * 3600
        sql("UPDATE wa_messages SET created_at=? WHERE direction='in'", old)
        sql("UPDATE wa_conversations SET last_inbound_at=?", old)
        a = cl(self.a)
        r = a.post("/api/admin/whatsapp/send", json={"wa_id": WA, "body": "Still there?"})
        self.assertEqual(r.status_code, 409)
        self.assertIn("24-hour", r.json()["detail"])
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM wa_messages WHERE direction='out'")[0]["c"], 0)
        os.environ.update(WHATSAPP_TEMPLATE_NAME="support_reply", WHATSAPP_TEMPLATE_LANG="en_US")

    def test_sending_without_credentials_is_refused_before_anything_is_stored(self):
        os.environ.pop("WHATSAPP_ACCESS_TOKEN")
        r = cl(self.a).post("/api/admin/whatsapp/send", json={"wa_id": WA, "body": "Hello"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(sql("SELECT COUNT(*) AS c FROM wa_messages WHERE direction='out'")[0]["c"], 0)

    def test_bad_input_is_refused(self):
        a = cl(self.a)
        self.assertEqual(a.post("/api/admin/whatsapp/send", json={"wa_id": WA, "body": "  "}).status_code, 422)
        self.assertEqual(a.post("/api/admin/whatsapp/send", json={"wa_id": WA, "body": "x" * (whatsapp_admin.ADMIN_MAX + 1)}).status_code, 422)
        self.assertEqual(a.post("/api/admin/whatsapp/send", json={"wa_id": "not-a-number", "body": "hi"}).status_code, 422)
        self.assertEqual(a.post("/api/admin/whatsapp/send", json={"wa_id": "2348000000000", "body": "hi"}).status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
