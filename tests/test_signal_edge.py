"""Tests for the signal edge filter (app/signal_feed.py: edge_allowed, drift_note and their use in scan_signals).
Run: python3 tests/test_signal_edge.py   (own process, temp SQLite database, no network)."""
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
os.environ.update(DRIVERLINE_SECRET="s" * 40, DRIVERLINE_MEMBER_KEYS="1")
os.environ.pop("DATABASE_URL", None)

from app import dbx, signal_feed as F, signals as S      # noqa: E402

TMP = Path(tempfile.mkdtemp())
dbx.SQLITE_PATH = TMP / "t.db"
REC = {"rr": 2.0, "n": 999, "hit": 0.4, "be": 0.34, "avg_r": 0.2, "t": 3.0}
COMBOS = {("synthetic", "scalp", "range_breakout"): REC, ("synthetic", "swing", "squeeze_breakout"): {**REC, "rr": 1.5},
          ("synthetic", "day", "range_reversal"): REC}


def candles(per, now, n=260):
    last = (now // per) * per - per               # newest candle is complete and still inside its 3-bar window
    out, px = [], 1000.0
    for k in range(n):
        ep = last - (n - 1 - k) * per
        px += 0.3 if k % 2 else -0.2
        out.append({"epoch": ep, "open": px, "high": px + 1, "low": px - 1, "close": px + 0.1})
    return out


def market_data(now):
    tfs = {"M5": 300, "M15": 900, "H1": 3600, "H4": 14400}
    return {code: {tf: candles(per, now) for tf, per in tfs.items()}
            for code in ("BOOM1000", "CRASH1000", "R_50", "JD25", "stpRNG")}


class Edge(unittest.TestCase):
    def test_rules(self):
        a = F.edge_allowed
        self.assertTrue(a("boom1000", "scalp", "range_breakout", -1))
        self.assertFalse(a("boom1000", "scalp", "range_breakout", 1))
        self.assertTrue(a("crash500", "scalp", "range_breakout", 1))
        self.assertFalse(a("crash500", "scalp", "range_breakout", -1))
        for k in ("v50", "v10_1s", "step"):
            for d in (1, -1):
                self.assertFalse(a(k, "scalp", "range_breakout", d), k)
        for k in ("jump10", "jump25", "jump100"):                          # eased: Jump scalp breakout (+0.04R live, positive in both halves)
            for d in (1, -1):
                self.assertTrue(a(k, "scalp", "range_breakout", d), k)
        self.assertFalse(a("v50", "swing", "squeeze_breakout", 1))
        self.assertTrue(a("boom300", "swing", "squeeze_breakout", -1))     # eased: Boom swing squeeze is not negative in live results
        self.assertTrue(a("jump25", "swing", "squeeze_breakout", 1))
        self.assertFalse(a("crash300", "swing", "squeeze_breakout", 1))     # Crash and Volatility swing squeeze stay blocked (negative)
        self.assertTrue(a("v50", "day", "range_reversal", 1))         # untouched setups stay as they were
        self.assertTrue(a("boom300", "day", "range_breakout", 1))
        self.assertTrue(a("xauusd", "scalp", "range_breakout", 1))    # forex and gold are not judged here
        self.assertTrue(a("eurusd", "swing", "squeeze_breakout", -1))

    def test_the_eased_list_can_be_changed_from_the_config(self):
        saved = list(F.CFG["edge_extra_allow"])
        try:
            F.CFG["edge_extra_allow"] = saved + ["vol:scalp:range_breakout"]
            self.assertTrue(F.edge_allowed("v50", "scalp", "range_breakout", 1))
            self.assertIn("break-even", F.eased_note("v50", "scalp", "range_breakout"))
            F.CFG["edge_extra_allow"] = []
            self.assertFalse(F.edge_allowed("jump25", "scalp", "range_breakout", 1))
            self.assertFalse(F.edge_allowed("boom300", "swing", "squeeze_breakout", -1))
            self.assertEqual(F.eased_note("jump25", "scalp", "range_breakout"), "")
        finally:
            F.CFG["edge_extra_allow"] = saved

    def test_families(self):
        self.assertEqual([F.family(k) for k in ("boom1000", "crash300", "jump25", "step", "v10_1s", "v50", "v100")],
                         ["boom", "crash", "jump", "step", "vol", "vol", "vol"])
        self.assertEqual(F.eased_note("boom1000", "scalp", "range_breakout"), "")      # the drift note covers it

    def test_switch_turns_the_filter_off(self):
        F.CFG["edge_filter"] = False
        try:
            self.assertTrue(F.edge_allowed("v50", "scalp", "range_breakout", 1))
            self.assertTrue(F.edge_allowed("boom1000", "scalp", "range_breakout", 1))
            self.assertEqual(F.drift_note("boom1000", "scalp", "range_breakout"), "")
        finally:
            F.CFG["edge_filter"] = True

    def test_drift_note_only_where_the_edge_was_measured(self):
        self.assertIn("drift", F.drift_note("crash1000", "scalp", "range_breakout"))
        self.assertEqual(F.drift_note("v50", "scalp", "range_breakout"), "")
        self.assertEqual(F.drift_note("boom1000", "day", "range_breakout"), "")


class Scan(unittest.TestCase):
    def setUp(self):
        self.saved = (F.allowed_combos, S._detect, dict(F.CFG))
        F.allowed_combos = lambda force=False: COMBOS
        with closing(F.db()) as con:
            con.execute("DELETE FROM signals")
            con.commit()

    def tearDown(self):
        F.allowed_combos, S._detect = self.saved[0], self.saved[1]
        F.CFG.clear()
        F.CFG.update(self.saved[2])

    def scan(self, direction):
        import asyncio
        S._detect = lambda setup, Fx, ctx, i: direction if setup in ("range_breakout", "squeeze_breakout", "range_reversal") else 0
        F.CFG["paused_instruments"] = ["step"]
        asyncio.run(F.scan_signals(market_data(int(time.time()))))
        with closing(F.db()) as con:
            return {(r["instrument"], r["style"], r["setup"]): dict(r) for r in con.execute("SELECT * FROM signals").fetchall()}

    def test_buy_signals_only_where_buying_has_the_edge(self):
        got = self.scan(1)
        self.assertIn(("crash1000", "scalp", "range_breakout"), got)
        self.assertNotIn(("boom1000", "scalp", "range_breakout"), got)
        self.assertNotIn(("v50", "scalp", "range_breakout"), got)
        self.assertIn(("jump25", "scalp", "range_breakout"), got)         # eased
        self.assertIn("break-even", got[("jump25", "scalp", "range_breakout")]["risk_notes"])
        self.assertNotIn(("v50", "swing", "squeeze_breakout"), got)
        self.assertIn(("v50", "day", "range_reversal"), got)          # other setups still publish
        self.assertIn("drift", got[("crash1000", "scalp", "range_breakout")]["risk_notes"])

    def test_sell_signals_only_where_selling_has_the_edge(self):
        got = self.scan(-1)
        self.assertIn(("boom1000", "scalp", "range_breakout"), got)
        self.assertNotIn(("crash1000", "scalp", "range_breakout"), got)
        self.assertNotIn(("v50", "scalp", "range_breakout"), got)

    def test_switch_off_restores_every_setup(self):
        F.CFG["edge_filter"] = False
        got = self.scan(1)
        for k in ("boom1000", "crash1000", "v50", "jump25"):
            self.assertIn((k, "scalp", "range_breakout"), got)
        self.assertNotIn(("step", "scalp", "range_breakout"), got)    # the older Step pause is separate and still applies

    def test_open_signals_keep_being_tracked_when_filtered_out(self):
        # a v50 scalp signal opened before the filter existed is still evaluated and closed by the scan
        now = int(time.time())
        data = market_data(now)
        bars = data["R_50"]["M5"]
        entry = bars[-3]["close"]
        with closing(F.db()) as con:
            con.insert("INSERT INTO signals(created_at,bar_epoch,instrument,style,setup,direction,entry,stop,target,rr,atr,risk,status,expires_at) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (now, bars[-4]["epoch"], "v50", "scalp", "range_breakout", 1, entry, entry - 0.5, entry + 0.5, 1.0, 1.0, "Low", "open", now + 900))
            con.commit()
        got = self.scan(1)
        self.assertNotEqual(got[("v50", "scalp", "range_breakout")]["status"], "open")


if __name__ == "__main__":
    unittest.main()
