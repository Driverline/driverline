"""Tests for SQE-Lite (app/engine/sqe_lite.py). Run with `python3 tests/test_sqe_lite.py`. Own temp database, no network."""
import ast
import os
import random
import sys
import tempfile
import time
import types
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _n in ("starlette", "starlette.exceptions", "starlette.responses", "starlette.routing", "starlette.requests", "httpx", "websockets",
           "psycopg", "psycopg.rows", "cryptography", "pywebpush"):
    try:
        __import__(_n)
    except ImportError:
        sys.modules.setdefault(_n, types.ModuleType(_n))
os.environ.pop("DATABASE_URL", None)
from app import dbx  # noqa: E402

TMP = Path(tempfile.mkdtemp())
dbx.SQLITE_PATH = TMP / "t.db"
from app.engine import sqe_lite as SQ  # noqa: E402

H0 = 1_760_000_000 // 3600 * 3600


def walk(n, seed, t0=H0, step=1, dec=3, gaps=()):
    rnd, p, ts, ps, t = random.Random(seed), 81.0, [], [], t0
    for i in range(n):
        p += rnd.gauss(0, 0.02)
        if i not in gaps:
            ts.append(t)
            ps.append(round(p, dec))
        t += step
    return ts, ps


def test_pack_round_trips_exactly_and_is_small():
    ts, ps = walk(3600, 1)
    c = SQ.pack(ts, ps)
    assert c["mode"] == "int" and c["decimals"] <= 3 and c["n"] == 3600 and c["max_gap"] == 1
    assert SQ.unpack(c) == (ts, ps)
    assert c["bytes"] < 8000, c["bytes"]                               # about 2 bytes per tick, not 16
    c2 = SQ.pack([5, 9, 10], [1.0, 2.5, -0.5])                         # negative moves and irregular steps
    assert SQ.unpack(c2) == ([5, 9, 10], [1.0, 2.5, -0.5])


def test_prices_that_do_not_fit_a_decimal_grid_fall_back_to_floats_without_loss():
    ps = [81.123456789012, 81.1234567890123, 80.5]
    c = SQ.pack([1, 2, 3], ps)
    assert c["mode"] == "f64" and SQ.unpack(c) == ([1, 2, 3], ps)
    for bad in (([], []), ([1, 1], [1.0, 2.0]), ([2, 1], [1.0, 2.0]), ([1, 2], [1.0])):
        try:
            SQ.pack(*bad)
            assert False
        except ValueError:
            pass


def test_a_damaged_chunk_is_refused():
    c = SQ.pack(*walk(50, 2))
    c["data"] = c["data"][:-8] + ("AAAAAAAA" if not c["data"].endswith("AAAAAAAA") else "BBBBBBBB")
    try:
        SQ.unpack(c)
        assert False
    except Exception:
        pass


def test_store_merges_hours_without_duplicates_and_load_returns_ordered_ticks():
    ts, ps = walk(7000, 3, t0=H0 + 1800)                               # crosses two hour boundaries
    r = SQ.store_ticks("T1", ts, ps)
    assert r["new"] == 7000 and r["hours"] == 3
    assert SQ.store_ticks("T1", ts, ps)["new"] == 0                    # collecting the same ticks again adds nothing
    ts2, ps2 = walk(100, 4, t0=ts[-1] + 1)
    assert SQ.store_ticks("T1", ts2, ps2)["new"] == 100
    lt, lp = SQ.load("T1", ts[0], ts2[-1])
    assert lt == ts + ts2 and lp == ps + ps2
    a, b = SQ.load("T1", ts[10], ts[20])
    assert a == ts[10:21]
    assert SQ.latest_epoch("T1") == ts2[-1] and SQ.latest_epoch("NOPE") is None


def test_coverage_reports_missing_hours_and_holes():
    ts, ps = walk(3600, 5, t0=H0, gaps=range(1000, 1300))               # 300 s hole inside hour 0
    ts3, ps3 = walk(3600, 6, t0=H0 + 3 * 3600)                          # hours 1 and 2 are missing
    SQ.store_ticks("T2", ts + ts3, ps + ps3)
    c = SQ.coverage("T2")
    assert c["chunks"] == 2 and c["missing_hours"] == 2 and c["hours_spanned"] == 4 and c["hours_with_big_gaps"] == 1
    assert SQ.coverage("EMPTY")["ticks"] == 0


def test_plan_window_resumes_and_records_a_gap_when_the_silence_is_too_long():
    now = int(time.time())
    s, e, g = SQ.plan_window("NEW", now)
    assert (s, e, g) == (now - SQ.INITIAL_HOURS * 3600, now, 0)
    SQ.store_ticks("T3", *walk(10, 7, t0=now - 600))
    last = SQ.latest_epoch("T3")
    assert SQ.plan_window("T3", now) == (last + 1, now, 0)
    SQ.store_ticks("T4", *walk(10, 8, t0=now - 100 * 3600))
    s, e, g = SQ.plan_window("T4", now)
    assert s == now - SQ.MAX_BACKFILL_HOURS * 3600 and g > 40 * 3600


def test_candle_check_matches_minutes_built_from_the_ticks():
    t0 = H0 + 7200
    ts, ps = walk(3600, 9, t0=t0)
    SQ.store_ticks("T5", ts, ps)
    with closing(SQ.db()) as con:
        con.execute("CREATE TABLE IF NOT EXISTS market_candles(symbol TEXT, tf INTEGER, epoch BIGINT, open DOUBLE PRECISION, high DOUBLE PRECISION, "
                    "low DOUBLE PRECISION, close DOUBLE PRECISION, PRIMARY KEY(symbol,tf,epoch))")
        for m in range(t0, t0 + 3600, 60):
            w = [p for t, p in zip(ts, ps) if m <= t < m + 60]
            con.execute("INSERT INTO market_candles VALUES(?,?,?,?,?,?,?)", ("T5", 60, m, w[0], max(w), min(w), w[-1]))
        con.execute("UPDATE market_candles SET close=close+1 WHERE symbol='T5' AND epoch=?", (t0 + 600,))
        con.commit()
    r = SQ.check_against_candles("T5")
    assert r["compared"] >= 50 and r["high_match"] == 1.0 and r["low_match"] == 1.0 and 0.9 < r["close_match"] < 1.0


def test_off_by_default_and_the_limits_are_read_from_the_environment():
    for k in ("DRIVERLINE_SQE_LITE", "DRIVERLINE_SQE_SYMBOLS", "DRIVERLINE_SQE_INTERVAL", "DRIVERLINE_SQE_MAX_MB"):
        os.environ.pop(k, None)
    assert SQ.enabled() is False and SQ.symbols() == ["R_50"] and SQ.interval() == 600 and SQ.max_bytes() == 80_000_000
    os.environ.update(DRIVERLINE_SQE_LITE="1", DRIVERLINE_SQE_SYMBOLS="R_50, R_25,R_75,R_100,R_10", DRIVERLINE_SQE_INTERVAL="5",
                      DRIVERLINE_SQE_MAX_MB="1.5")
    try:
        assert SQ.enabled() and SQ.symbols() == ["R_50", "R_25", "R_75", "R_100"] and SQ.interval() == 120 and SQ.max_bytes() == 1_500_000
    finally:
        for k in ("DRIVERLINE_SQE_LITE", "DRIVERLINE_SQE_SYMBOLS", "DRIVERLINE_SQE_INTERVAL", "DRIVERLINE_SQE_MAX_MB"):
            os.environ.pop(k, None)


def test_the_module_is_isolated_from_mt5_copy_billing_and_signals():
    tree = ast.parse((ROOT / "app" / "engine" / "sqe_lite.py").read_text())
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            mods.add(("." * n.level) + (n.module or ""))
            mods |= {("." * n.level) + a.name for a in n.names if not n.module}
    assert mods <= {"base64", "hashlib", "os", "struct", "time", "zlib", "contextlib", "..", "..dbx"}, mods


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("ok  ", name)
            except Exception as e:
                import traceback; traceback.print_exc(); fails += 1; print("FAIL", name, e)
    sys.exit(1 if fails else 0)
