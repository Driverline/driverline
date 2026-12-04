"""Tests for app/signal_chart.py (the picture behind a signal). Run: python3 tests/test_signal_chart.py"""
import asyncio
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(DRIVERLINE_SECRET="s" * 40)
os.environ.pop("DATABASE_URL", None)

from app import dbx                                                # noqa: E402

dbx.SQLITE_PATH = Path(tempfile.mkdtemp()) / "t.db"
from app import signal_chart as C                                  # noqa: E402
from app.config import INSTRUMENTS                                 # noqa: E402

KEY = next(k for k, v in INSTRUMENTS.items() if "Volatility 50 Index" in v[1] or k)      # any known instrument
PER = {"M5": 300, "M15": 900, "H1": 3600, "H4": 14400, "D1": 86400}


def candles(n, per, end):
    out, p = [], 1000.0
    for i in range(n):
        p += math.sin(i / 7.0) * 3 + 0.4
        o = p
        c = p + math.sin(i / 3.0) * 2
        out.append({"epoch": end - (n - i) * per, "open": o, "high": max(o, c) + 1.5, "low": min(o, c) - 1.5, "close": c})
    return out


def row(setup="ema_pullback", style="day", d=1, bar_epoch=None, status="open", expires=None):
    now = int(time.time())
    tf = {"scalp": "M5", "day": "M15", "swing": "H1", "h4": "H4"}[style]
    be = bar_epoch if bar_epoch is not None else (now // PER[tf]) * PER[tf] - 2 * PER[tf]
    return {"id": 7, "instrument": KEY, "style": style, "setup": setup, "direction": d, "bar_epoch": be, "entry": 1000.0,
            "stop": 1000.0 - d * 12, "target": 1000.0 + d * 24, "rr": 2.0, "status": status,
            "expires_at": expires or now + 600}


def fake(per_tf):
    async def fm(symbols, tfs, count):
        now = int(time.time())
        return {symbols[0]: {tf: candles(300, PER[tf], (now // PER[tf]) * PER[tf] + PER[tf]) for tf in tfs}}
    return fm


class T(unittest.TestCase):
    def setUp(self):
        C._cache.clear()

    def run_build(self, r):
        with patch("app.deriv.fetch_multi", fake(None)):
            return asyncio.run(C.build(r))

    def test_every_setup_draws(self):
        for setup, style in (("ema_pullback", "day"), ("squeeze_breakout", "scalp"), ("range_breakout", "swing"),
                             ("range_reversal", "day"), ("trend_pullback", "h4")):
            for d in (1, -1):
                v = self.run_build(row(setup, style, d))
                self.assertTrue(v["available"], (setup, d, v))
                n = len(v["candles"])
                self.assertTrue(0 <= v["marker"] < n)
                self.assertEqual(v["candles"][v["marker"]][0], row(setup, style, d)["bar_epoch"])
                kinds = {l["kind"] for l in v["levels"]}
                self.assertTrue({"entry", "sl", "tp"} <= kinds)
                for ln in v["lines"]:
                    self.assertEqual(len(ln["vals"]), n)
                self.assertEqual(len(v["story"]), 3)
                self.assertEqual(v["direction"], "BUY" if d > 0 else "SELL")

    def test_old_signal_has_no_picture_not_an_error(self):
        v = self.run_build(row(bar_epoch=1000))
        self.assertFalse(v["available"])
        self.assertIn("too old", v["message"])

    def test_candles_down_is_a_message_not_a_crash(self):
        async def boom(*a, **k):
            raise RuntimeError("no network")
        with patch("app.deriv.fetch_multi", boom):
            v = asyncio.run(C.build(row()))
        self.assertFalse(v["available"])

    def test_cache_reuses_download(self):
        calls = []
        base = fake(None)

        async def counting(symbols, tfs, count):
            calls.append(tfs)
            return await base(symbols, tfs, count)
        with patch("app.deriv.fetch_multi", counting):
            asyncio.run(C.build(row()))
            asyncio.run(C.build(row()))
        self.assertEqual(len(calls), 1)

    def test_unknown_style_or_instrument(self):
        r = row()
        r["style"] = "nope"
        self.assertFalse(self.run_build(r)["available"])
        r = row()
        r["instrument"] = "does_not_exist"
        self.assertFalse(self.run_build(r)["available"])

    def test_access_rule_matches_the_signal_list(self):
        now = int(time.time())
        live = row()
        self.assertFalse(C.allowed(live, False, now))          # not opened and still actionable: no levels, no picture
        self.assertTrue(C.allowed(live, True, now))
        self.assertTrue(C.allowed(row(status="target"), False, now))                  # finished: shown openly as track record
        self.assertTrue(C.allowed(row(expires=now - 5), False, now))                   # no longer actionable

    def test_numbers_are_plain_json(self):
        import json
        json.dumps(self.run_build(row()))


if __name__ == "__main__":
    unittest.main()
