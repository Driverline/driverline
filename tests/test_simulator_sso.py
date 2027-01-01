"""Tests for the flag-disabled TradeLens -> simulator SSO bridge (app/simulator_sso.py)."""
import os
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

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
os.environ.pop("SIMULATOR_SSO", None)
os.environ.pop("SIMULATOR_SSO_PRIVATE_KEY", None)
os.environ.pop("SIMULATOR_SSO_RETURN_TO", None)

from app import auth, dbx  # noqa: E402

dbx.SQLITE_PATH = Path(tempfile.mkdtemp()) / "t.db"
from starlette.testclient import TestClient  # noqa: E402
from app import main, simulator_sso  # noqa: E402

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:  # pragma: no cover
    serialization = None
    Ed25519PrivateKey = None


def _keys():
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


class SimulatorSsoBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.uid = None
        with closing(auth.db()) as con:
            cls.uid = con.insert(
                "INSERT INTO users(email,pw_hash,tier,created_at) VALUES(?,?,?,?)",
                ("sso@t.example", "h", "member", "2026-01-01T00:00:00"),
            )
            con.commit()
        cls.client = TestClient(main.app)
        cls.client.cookies.set(auth.COOKIE, auth.make_token(cls.uid, "h"))
        cls.anon = TestClient(main.app)

    def tearDown(self):
        for key in ("SIMULATOR_SSO", "SIMULATOR_SSO_PRIVATE_KEY", "SIMULATOR_SSO_RETURN_TO"):
            os.environ.pop(key, None)

    def test_route_exists_and_is_disabled_by_default(self):
        self.assertIn("/simulator/sso/start", {r.path for r in simulator_sso.routes})
        r = self.client.get(
            "/simulator/sso/start", params={"return_to": "https://sim.example/api/auth/sso/callback", "state": "x" * 20}
        )
        self.assertEqual(r.status_code, 404)
        self.assertFalse(simulator_sso.enabled())

    def test_enabled_route_rejects_non_allowlisted_return_to_and_bad_state(self):
        os.environ["SIMULATOR_SSO"] = "1"
        os.environ["SIMULATOR_SSO_RETURN_TO"] = "https://sim.example/api/auth/sso/callback"
        r = self.client.get(
            "/simulator/sso/start", params={"return_to": "https://evil.example/cb", "state": "x" * 20}
        )
        self.assertEqual(r.status_code, 400)
        r = self.client.get(
            "/simulator/sso/start",
            params={"return_to": "https://sim.example/api/auth/sso/callback", "state": "short"},
        )
        self.assertEqual(r.status_code, 400)

    def test_signed_out_user_is_sent_to_existing_login(self):
        os.environ["SIMULATOR_SSO"] = "1"
        os.environ["SIMULATOR_SSO_RETURN_TO"] = "https://sim.example/api/auth/sso/callback"
        r = self.anon.get(
            "/simulator/sso/start",
            params={"return_to": "https://sim.example/api/auth/sso/callback", "state": "state-12345678"},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["location"], "/login.html")

    def test_enabled_route_returns_autosubmitting_post_form_with_verifiable_assertion(self):
        if Ed25519PrivateKey is None:
            self.skipTest("cryptography is not installed")
        private_pem, public_pem = _keys()
        os.environ["SIMULATOR_SSO"] = "1"
        os.environ["SIMULATOR_SSO_RETURN_TO"] = "https://sim.example/api/auth/sso/callback"
        os.environ["SIMULATOR_SSO_PRIVATE_KEY"] = private_pem
        state = "state-" + "a" * 20
        r = self.client.get(
            "/simulator/sso/start",
            params={"return_to": "https://sim.example/api/auth/sso/callback", "state": state},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn("method=\"post\"", r.text)
        self.assertIn("https://sim.example/api/auth/sso/callback", r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(r.headers["referrer-policy"], "no-referrer")
        # Fetch the signed assertion by calling the issuer function for this user, then verify independently.
        with closing(auth.db()) as con:
            user = dict(con.execute("SELECT * FROM users WHERE id=?", (self.uid,)).fetchone())
        assertion = simulator_sso.issue_assertion(user, state)
        from simulator.backend.app.sso import verify_assertion  # independent simulator verifier

        claims = verify_assertion(
            assertion, public_pem, issuer="tradelens", audience="tradelens-simulator"
        )
        self.assertEqual(claims["sub"], str(self.uid))
        self.assertEqual(claims["state"], state)
        self.assertEqual(claims["name"], "sso")
        self.assertNotIn("sso@t.example", str(claims))
        self.assertNotIn("pw_hash", claims)
        self.assertLessEqual(claims["exp"] - claims["iat"], 120)

    def test_display_name_claim_is_sanitized_and_never_contains_full_email(self):
        self.assertEqual(simulator_sso._display_name({"email": "  Ada <x>\n@example.com"}), "Ada x")
        self.assertEqual(simulator_sso._display_name({"email": "a" * 100 + "@example.com"}), "a" * 40)
        self.assertIsNone(simulator_sso._display_name({"email": "  @example.com"}))
        self.assertIsNone(simulator_sso._display_name({}))

    def test_missing_key_returns_503_and_hides_details(self):
        os.environ["SIMULATOR_SSO"] = "1"
        os.environ["SIMULATOR_SSO_RETURN_TO"] = "https://sim.example/api/auth/sso/callback"
        r = self.client.get(
            "/simulator/sso/start",
            params={"return_to": "https://sim.example/api/auth/sso/callback", "state": "state-12345678"},
        )
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("PRIVATE_KEY", r.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
