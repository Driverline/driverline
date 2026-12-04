"""Tests for the alert preview picture (app/signal_image.py) and its use in app/connect_alerts.py. Run: python3 tests/test_signal_image.py"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(DRIVERLINE_SECRET="s" * 40)
os.environ.pop("DATABASE_URL", None)
from app import dbx                                                # noqa: E402

dbx.SQLITE_PATH = Path(tempfile.mkdtemp()) / "t.db"
import test_signal_chart as TC                                     # noqa: E402
from app import connect_alerts as CA, signal_image as SI           # noqa: E402


def data(setup="ema_pullback", style="day", d=1):
    TC.C._cache.clear()
    with patch("app.deriv.fetch_multi", TC.fake(None)):
        return asyncio.run(TC.C.build(TC.row(setup, style, d)))


class T(unittest.TestCase):
    def test_draws_a_png_for_every_setup(self):
        for setup, style in (("ema_pullback", "day"), ("squeeze_breakout", "scalp"), ("range_breakout", "swing"), ("range_reversal", "day")):
            for d in (1, -1):
                png = SI.draw(data(setup, style, d), "Volatility 50 Index", style)
                self.assertTrue(png.startswith(b"\x89PNG"), setup)

    def test_no_picture_when_no_chart(self):
        self.assertIsNone(SI.draw({"available": False}, "x", "day"))
        self.assertIsNone(SI.draw(None, "x", "day"))

    def test_levels_never_reach_the_picture_code(self):
        """The drawing reads candles, lines, marker and the breakout level only: entry, stop and target are ignored."""
        a, b = data(), data()
        for lv in b["levels"]:
            if lv["kind"] in ("entry", "sl", "tp"):
                lv["price"] = lv["price"] * 3 + 500            # wildly different trade levels
        self.assertEqual(SI.draw(a, "n", "day"), SI.draw(b, "n", "day"))

    def test_render_is_safe_when_candles_fail(self):
        async def boom(*a, **k):
            raise RuntimeError("x")
        TC.C._cache.clear()
        with patch("app.deriv.fetch_multi", boom):
            self.assertIsNone(SI.render(TC.row(), "n"))

    def test_send_uses_photo_then_reuses_file_id(self):
        calls = []

        def post(url, **kw):
            calls.append((url.rsplit("/", 1)[1], "files" in kw))
            r = MagicMock(status_code=200)
            r.json.return_value = {"result": {"photo": [{"file_id": "A"}, {"file_id": "BIG"}]}}
            return r
        CA._photo_ids.clear()
        with patch("app.connect._bot_token", return_value="1:t"), patch("httpx.post", post):
            self.assertTrue(CA._send(1, "hi", 9, b"png"))
            self.assertTrue(CA._send(2, "hi", 9, b"png"))
        self.assertEqual(calls, [("sendPhoto", True), ("sendPhoto", False)])         # uploaded once, then the file_id

    def test_send_falls_back_to_text_when_photo_refused(self):
        calls = []

        def post(url, **kw):
            calls.append(url.rsplit("/", 1)[1])
            return MagicMock(status_code=400 if url.endswith("sendPhoto") else 200)
        CA._photo_ids.clear()
        with patch("app.connect._bot_token", return_value="1:t"), patch("httpx.post", post):
            self.assertTrue(CA._send(1, "hi", 9, b"png"))
        self.assertEqual(calls, ["sendPhoto", "sendMessage"])

    def test_no_image_sends_text_exactly_as_before(self):
        calls = []
        with patch("app.connect._bot_token", return_value="1:t"), patch("httpx.post", lambda u, **k: calls.append(u.rsplit("/", 1)[1]) or MagicMock(status_code=200)):
            self.assertTrue(CA._send(1, "hi", 9))
        self.assertEqual(calls, ["sendMessage"])

    def test_switch_is_off_by_default(self):
        os.environ.pop("CONNECT_ALERT_IMAGE", None)
        self.assertFalse(CA.images_on())


if __name__ == "__main__":
    unittest.main()
