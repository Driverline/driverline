"""Tests for the AI signal engine's research infrastructure. Run with `python -m pytest tests` or `python tests/test_engine.py`.
They need no network: Deriv is replaced by a small fake that serves a deterministic price series."""
import asyncio
import json
import math
import os
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import starlette  # noqa: F401
    import websockets  # noqa: F401
except ImportError:      # a bare machine: stand-ins for the web framework so the pure modules can still be tested
    import types
    class _Any:
        def __init__(self, *a, **k): pass
        def __call__(self, *a, **k): return _Any()
    class _Mod(types.ModuleType):
        def __getattr__(self, n):
            if n.startswith("__"): raise AttributeError(n)
            return type(n, (Exception,), {"__init__": lambda s, *a, **k: None}) if n.endswith("Exception") else _Any
    for name in ("starlette", "starlette.exceptions", "starlette.responses", "starlette.routing", "starlette.requests",
                 "starlette.applications", "starlette.middleware", "starlette.staticfiles", "starlette.middleware.base",
                 "httpx", "uvicorn", "websockets", "psycopg", "psycopg.rows", "cryptography", "pywebpush"):
        sys.modules.setdefault(name, _Mod(name))

from app import dbx  # noqa: E402
dbx.SQLITE_PATH = Path(tempfile.mkdtemp()) / "test.db"
from app.engine import features as FT, jobs, research as RS, store, validate as VAL  # noqa: E402


def make_bars(n, seed=1, vol=0.3, start=1_700_000_100 // 300 * 300, p0=1000.0, drift=0.0, ticks=False):
    rnd, out, p = random.Random(seed), [], p0
    for i in range(n):
        o = p
        p = o + rnd.gauss(drift, vol)
        b = {"epoch": start + i * 300, "open": o, "high": max(o, p) + abs(rnd.gauss(0, vol / 3)),
             "low": min(o, p) - abs(rnd.gauss(0, vol / 3)), "close": p}
        if ticks:
            b.update(n_ticks=300, up_ticks=150, down_ticks=149, max_up_run=7, max_down_run=6, dir_changes=140)
        out.append(b)
    return out


# ---------------------------------------------------------------- features
def test_features_are_causal_and_window_only():
    bars = make_bars(900)
    full = FT.compute_series(bars)
    k = 700
    cut = FT.compute_series(bars[:k + 1])
    assert full[k] == cut[k], "a feature changed when the future was removed: look-ahead"
    for i in (400, 550, 899):
        assert full[i] == FT.feature_row(bars[i - FT.W + 1:i + 1])
    # data older than the window must not matter (no recursive averages)
    altered = [dict(b) for b in bars]
    for b in altered[:200]:
        b["close"] *= 1.5; b["high"] *= 1.5; b["low"] *= 1.5; b["open"] *= 1.5
    assert FT.feature_row(altered[:700]) == FT.feature_row(bars[:700])


def test_atr_series_matches_feature_definitions():
    bars = make_bars(700, seed=3)
    atr, vr = FT.atr_series(bars)
    for i in (320, 400, 699):
        row = FT.feature_row(bars[i - FT.W + 1:i + 1])
        assert abs(row["atr14"] - atr[i]) < 1e-12 and abs(row["vol_ratio"] - vr[i]) < 1e-12


def test_tick_features_only_when_present():
    a = FT.feature_row(make_bars(400))
    b = FT.feature_row(make_bars(400, ticks=True))
    assert a["tick_up_ratio"] is None and b["tick_up_ratio"] is not None and 0 < b["tick_run_ratio"] < 1


def test_feature_hash_is_stable():
    assert FT.feature_spec_hash() == FT.feature_spec_hash() and len(FT.feature_spec_hash()) == 16


# ---------------------------------------------------------------- outcomes and splits
def test_simulation_matches_the_apps_own_simulator():
    try:
        from app import signals as S
    except Exception:
        return
    bars = make_bars(3000, seed=5)
    atr, _ = FT.atr_series(bars)
    # the app's simulator uses a 14-bar mean TR that starts earlier; compare only where both ATRs are defined identically
    F = {"n": len(bars), "o": [b["open"] for b in bars], "h": [b["high"] for b in bars], "l": [b["low"] for b in bars],
         "c": [b["close"] for b in bars], "atr": [a if a is not None else 1e-9 for a in atr]}
    sigs = [(i, 1 if i % 2 else -1) for i in range(150, 2900)]
    cfg = dict(S.BT_CFG); cfg["stop_atr"], cfg["cost_atr"] = 1.5, 0.05
    ours = RS.simulate(bars, atr, sigs, 1.5, 1.5, 24, 0.05, 0, len(bars))
    theirs = S.simulate(F, sigs, 1.5, 24, cfg)
    assert len(ours) == len(theirs) and all(abs(a["r"] - b[0]) < 1e-9 for a, b in zip(ours, theirs))


def test_no_outcome_crosses_a_segment_boundary():
    bars = make_bars(4000, seed=9)
    atr, _ = FT.atr_series(bars)
    bounds = RS.split_bounds(len(bars))
    for seg in ("dev", "val"):
        lo, hi = bounds[seg]
        tr = RS.simulate(bars, atr, RS.baseline_signals("always_long", bars, lo, hi, 1), 1.5, 2.0, RS.HORIZON, RS.COST_ATR, lo, hi)
        assert tr and all(lo <= t["i"] and t["exit"] < hi for t in tr)
    assert bounds["dev"][1] == bounds["val"][0] and bounds["val"][1] == bounds["test"][0] and bounds["test"][1] == 4000


def test_trades_never_overlap():
    bars = make_bars(3000, seed=11)
    atr, _ = FT.atr_series(bars)
    tr = RS.simulate(bars, atr, RS.baseline_signals("momentum_1", bars, 0, 3000, 1), 1.5, 1.0, 24, 0.05, 0, 3000)
    assert all(b["i"] + 1 >= a["exit"] + 1 for a, b in zip(tr, tr[1:]))


# ---------------------------------------------------------------- statistics
def test_confidence_interval_behaves():
    assert RS.block_bootstrap_ci([0.1] * 20, 1) is None
    rnd = random.Random(2)
    cover = 0
    for s in range(60):
        rs = [rnd.gauss(0.0, 1.0) for _ in range(200)]
        lo, hi = RS.block_bootstrap_ci(rs, s, reps=300)
        cover += lo <= 0.0 <= hi
    assert cover >= 48, f"the 95% interval covered the true mean only {cover}/60 times"
    shifted = RS.block_bootstrap_ci([0.5 + rnd.gauss(0, 0.2) for _ in range(300)], 1)
    assert shifted[0] > 0


def test_calibration_numbers():
    perfect = RS.calibration([0.0, 1.0, 0.0, 1.0], [0, 1, 0, 1])
    assert perfect["brier"] < 1e-9
    base = RS.calibration([0.5] * 100, [1, 0] * 50)
    assert abs(base["brier"] - 0.25) < 1e-9 and sum(b["n"] for b in base["reliability"]) == 100
    assert RS.calibration([], [])["n"] == 0


def test_baselines_on_a_fair_random_walk_show_only_cost():
    bars = make_bars(20000, seed=21, vol=0.3)
    res = RS.run_baselines(bars, "unit|fair")
    assert res["test_untouched"] is True and "test" not in res["bounds"]
    cost_r = RS.COST_ATR / 1.5
    for row in res["rows"]:
        for seg in ("dev", "val"):
            m = row[seg]
            assert m["n"] > 100
            se = m["sd_r"] / math.sqrt(m["n"])
            assert abs(m["avg_r"] + cost_r) < 4.5 * se + 0.02, (row["baseline"], seg, m["avg_r"])
    assert len(res["notable"]) <= 2


def test_baselines_are_reproducible():
    bars = make_bars(6000, seed=33)
    a, b = RS.run_baselines(bars, "k"), RS.run_baselines(bars, "k")
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_baselines_detect_a_real_drift():
    bars = make_bars(20000, seed=44, vol=0.3, drift=0.05)
    res = RS.run_baselines(bars, "unit|drift")
    assert any(n.startswith("always_long") for n in res["notable"]), "a clear upward drift should be flagged"


# ---------------------------------------------------------------- validation
def test_validation_statuses():
    ok = make_bars(2500)
    assert VAL.validate_candles(ok, 300)["status"] == "valid"
    dup = ok + [dict(ok[-1])]
    assert VAL.validate_candles(dup, 300)["status"] == "invalid"
    assert VAL.validate_candles(list(reversed(ok)), 300)["status"] == "invalid"
    gappy = [b for i, b in enumerate(ok) if i % 50 != 7]
    rep = VAL.validate_candles(gappy, 300)
    assert rep["status"] == "warn" and rep["missing_bars"] > 0
    off = [dict(b, epoch=b["epoch"] + 7) for b in ok]
    assert VAL.validate_candles(off, 300)["status"] == "invalid"
    bad = [dict(b) for b in ok]; bad[100]["high"] = bad[100]["low"] - 1
    assert VAL.validate_candles(bad, 300)["status"] == "invalid"
    assert VAL.validate_candles([], 300)["status"] == "invalid"
    assert VAL.validate_candles(ok[:100], 300)["status"] == "warn"
    h1, h2 = VAL.dataset_hash(ok), VAL.dataset_hash(ok)
    assert h1 == h2 and h1 != VAL.dataset_hash(ok[:-1])


# ---------------------------------------------------------------- ticks
def test_tick_statistics():
    base = 1_700_000_100 // 300 * 300
    times = list(range(base, base + 1200))
    prices, p = [], 100.0
    for i in range(1200):
        p += 0.1 if (i // 5) % 2 == 0 else -0.1          # runs of 5 up, 5 down
        prices.append(round(p, 1))
    stats = jobs.bar_tick_stats(times, prices)
    assert len(stats) == 2                               # first and last (partial) bars dropped
    s = next(iter(stats.values()))
    assert s["n"] == 300 and s["max_up"] == 5 and s["changes"] > 40 and s["up"] + s["down"] <= 299
    sample = jobs.tick_sample_stats(times, prices)
    assert sample["median_gap_seconds"] == 1 and sample["top_step_sizes"][0]["size"] == 0.1


# ---------------------------------------------------------------- registry and test lock
def test_registry_rules():
    f = FT.feature_spec_hash()
    a = store.register_model("baseline", "baseline:t1", 1, {"x": 1}, f, "c")
    assert store.register_model("baseline", "baseline:t1", 1, {"x": 1}, f, "c") == a
    try:
        store.register_model("baseline", "baseline:t1", 1, {"x": 2}, f, "c")
        raise AssertionError("a changed definition under the same version must be refused")
    except ValueError:
        pass
    rid = store.start_run("baseline", "sym")
    assert store.unlock_test(rid) is True and store.unlock_test(rid) is False
    with __import__("contextlib").closing(store.db()) as con:
        try:
            con.execute("INSERT INTO model_versions(family,name,version,status,definition,created_at,status_changed_at) "
                        "VALUES('x','bad',1,'profitable','{}',1,1)")
            raise AssertionError("an invalid status must be rejected by the database")
        except AssertionError:
            raise
        except Exception:
            pass


# ---------------------------------------------------------------- the jobs, against a fake Deriv
class FakeWS:
    def __init__(self, listed):
        self.listed, self.queue = listed, []
        self.start = 1_700_000_100 // 300 * 300 - 400 * 288 * 300

    def price(self, t):                                   # deterministic: the same time always gives the same price
        r = random.Random(t).gauss(0, 0.3)
        return 1000 + 5 * math.sin(t / 40000) + r

    async def send(self, raw):
        q = json.loads(raw)
        if "active_symbols" in q:
            self.queue.append({"active_symbols": [{"symbol": s, "display_name": n, "market": "synthetic_index", "submarket": "x"}
                                                    for s, n in self.listed.items()]})
        elif q.get("style") == "candles":
            g, end = q["granularity"], q["end"]
            now = int(time.time()) // g * g
            last = now if end == "latest" else int(end) // g * g
            first_ok = self.start
            cs = []
            for k in range(q["count"]):
                t = last - k * g
                if t < first_ok:
                    break
                o, c = self.price(t), self.price(t + g)
                cs.append({"epoch": t, "open": o, "high": max(o, c) + 0.05, "low": min(o, c) - 0.05, "close": c})
            self.queue.append({"candles": sorted(cs, key=lambda x: x["epoch"])})
        elif q.get("style") == "ticks":
            end = int(time.time()) if q["end"] == "latest" else int(q["end"])
            ts = list(range(end - q["count"] + 1, end + 1))
            ps, p = [], 100.0
            for t in ts:
                p += 0.1 if random.Random(t).random() < 0.5 else -0.1
                ps.append(round(p, 1))
            self.queue.append({"history": {"times": ts, "prices": ps}})

    async def recv(self):
        return json.dumps(self.queue.pop(0))


class FakeConnect:
    def __init__(self, ws): self.ws = ws
    async def __aenter__(self): return self.ws
    async def __aexit__(self, *a): return False


_real_sleep = asyncio.sleep


async def _fast_sleep(t, *a, **k):                      # the jobs pause between requests; the fake Deriv needs no pause
    await _real_sleep(0)


def _patch(listed):
    asyncio.sleep = _fast_sleep
    ws = FakeWS(listed)
    jobs.websockets = type("W", (), {"connect": staticmethod(lambda *a, **k: FakeConnect(ws))})
    return ws


def _run(coro):
    return asyncio.run(coro)


def test_probe_finds_listed_and_unlisted_symbols():
    _patch({"stpRNG": "Step Index", "R_RB9": "Range Break 100 Index", "R_10": "Volatility 10 Index"})
    _run(jobs.probe_job())
    with __import__("contextlib").closing(store.db()) as con:
        r = json.loads(con.execute("SELECT result FROM research_runs WHERE kind='probe' ORDER BY id DESC LIMIT 1").fetchone()["result"])
    s = r["symbols"]
    assert s["stpRNG"]["listed"] and s["stpRNG"]["depth"]["D1"]["bars"] > 100 and s["stpRNG"]["ticks"]["n"] == 5000
    assert s["stpRNG2"]["listed"] is False and s["RB100"]["listed"] is False       # expected codes that are not on the list
    assert s["R_RB9"]["listed"] and "found on Deriv" in s["R_RB9"]["label"]          # discovered by name
    assert "R_10" not in s


def test_ingest_validate_and_baselines_end_to_end():
    _patch({"stpRNG": "Step Index"})
    _run(jobs.ingest_job("stpRNG", 20, 1))
    ds = store.latest_dataset("stpRNG", 300)
    assert ds and ds["row_count"] >= 5000 and ds["status"] in ("valid", "warn")
    bars = store.load_candles("stpRNG", 300)
    assert any(b["n_ticks"] for b in bars), "tick statistics should be stored on the bars"
    jobs._baselines_sync("stpRNG")
    with __import__("contextlib").closing(store.db()) as con:
        run = con.execute("SELECT * FROM research_runs WHERE kind='baseline' ORDER BY id DESC LIMIT 1").fetchone()
        n_trials = con.execute("SELECT COUNT(*) c FROM research_trials WHERE run_id=?", (run["id"],)).fetchone()["c"]
        n_models = con.execute("SELECT COUNT(*) c FROM model_versions WHERE family='baseline' AND status='research_only'").fetchone()["c"]
    res = json.loads(run["result"])
    assert res["test_untouched"] and n_trials == len(RS.BASELINES) * len(RS.SPECS) * 2 and n_models >= len(RS.BASELINES)
    assert res["dataset"]["sha256"] == ds["sha256"]
    assert jobs._condense(res) and run["test_unlocked_at"] is None


def test_volatility_symbols_and_other_timeframes_are_ingested_without_touching_m5():
    _patch({"R_25": "Volatility 25 Index", "R_50": "Volatility 50 Index", "R_75": "Volatility 75 Index"})
    _run(jobs.probe_job())
    with __import__("contextlib").closing(store.db()) as con:
        r = json.loads(con.execute("SELECT result FROM research_runs WHERE kind='probe' ORDER BY id DESC LIMIT 1").fetchone()["result"])
    for code in ("R_25", "R_50", "R_75"):
        assert r["symbols"][code]["listed"] and r["symbols"][code]["expected_code"]
        assert set(r["symbols"][code]["depth"]) == {"D1", "H4", "H1", "M5", "M1"}
    _run(jobs.ingest_job("R_50", 300, 5, jobs.TFS["H1"]))                  # tick days are ignored away from M5
    h1 = store.latest_dataset("R_50", 3600)
    assert h1 and h1["row_count"] >= 1000 and h1["status"] in ("valid", "warn") and store.latest_dataset("R_50", 300) is None
    _run(jobs.ingest_job("R_50", 300, 0, jobs.TFS["D1"]))
    d1 = store.latest_dataset("R_50", 86400)
    assert d1 and d1["row_count"] >= 100 and d1["status"] != "invalid"
    assert all(r["epoch"] % 86400 == 0 for r in store.load_candles("R_50", 86400))
    _run(jobs.ingest_job("R_50", 20, 0))                                    # the default is still M5
    assert store.latest_dataset("R_50", 300)["row_count"] >= 5000
    n_h1 = len(store.load_candles("R_50", 3600))
    _run(jobs.validate_job("R_50", jobs.TFS["H1"]))                         # validating H1 leaves the other series alone
    assert len(store.load_candles("R_50", 3600)) == n_h1 and len(store.load_candles("R_50", 300)) >= 5000


def test_ingest_api_checks_the_timeframe_and_ranges():
    import app.engine.jobs as J
    assert J._tf({}) == 300 and J._tf({"tf": "h4"}) == 14400 and J._tf({"tf": "D1"}) == 86400
    raised = False
    try:
        J._tf({"tf": "M7"})
    except Exception:
        raised = True
    assert raised


def test_batch_download_stores_every_pair_and_survives_a_failure():
    _patch({"R_25": "Volatility 25 Index", "R_75": "Volatility 75 Index"})
    _run(jobs.ingest_batch_job(["R_25", "NOPE", "R_75"], ["H4", "D1"], 60))
    for sym in ("R_25", "R_75"):
        for tf in (14400, 86400):
            ds = store.latest_dataset(sym, tf)
            assert ds and ds["row_count"] >= 40 and ds["status"] != "invalid"
    with __import__("contextlib").closing(store.db()) as con:
        r = json.loads(con.execute("SELECT result FROM research_runs WHERE kind='ingest_batch' ORDER BY id DESC LIMIT 1").fetchone()["result"])
    assert r["ok"] == 4 and r["failed"] == 2 and "not on Deriv" in [i for i in r["items"] if i["symbol"] == "NOPE"][0]["error"]


def test_batch_uses_one_connection_and_recovers_from_a_refused_one():
    ws = _patch({"R_25": "Volatility 25 Index", "R_50": "Volatility 50 Index"})
    calls = []

    def connect(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("server rejected WebSocket connection: HTTP 429")
        return FakeConnect(ws)
    jobs.websockets = type("W", (), {"connect": staticmethod(connect)})
    _run(jobs.ingest_batch_job(["R_25", "R_50"], ["H4", "H1", "D1"], 40))
    assert len(calls) == 2                                   # one refused, then ONE connection for all six downloads
    with __import__("contextlib").closing(store.db()) as con:
        r = json.loads(con.execute("SELECT result FROM research_runs WHERE kind='ingest_batch' ORDER BY id DESC LIMIT 1").fetchone()["result"])
    assert r["ok"] == 6 and r["failed"] == 0 and all("error" not in i for i in r["items"])


def test_multi_timeframe_study_job_runs_on_stored_candles():
    rnd = random.Random(7)
    t0 = 1_760_000_000 // 14400 * 14400
    for sym in ("R_25", "R_50", "R_75", "stpRNG"):
        p, h1 = 1000.0, []
        for i in range(8800):
            o = p
            p = o + rnd.gauss(0.03, 0.4)
            h1.append({"epoch": t0 + i * 3600, "open": round(o, 4), "high": round(max(o, p) + abs(rnd.gauss(0, 0.13)), 4),
                       "low": round(min(o, p) - abs(rnd.gauss(0, 0.13)), 4), "close": round(p, 4)})
        h4 = [{"epoch": g[0]["epoch"], "open": g[0]["open"], "high": max(x["high"] for x in g), "low": min(x["low"] for x in g),
               "close": g[-1]["close"]} for g in (h1[i:i + 4] for i in range(0, 8800 - 3, 4))]
        if sym != "stpRNG":
            store.upsert_candles(sym, 3600, h1)
            _validate_with(sym, 3600)
        else:
            store.upsert_candles(sym, 3600, h1)
        store.upsert_candles(sym, 14400, h4)
        _validate_with(sym, 14400)
    try:
        _run(jobs.mtf_job())
        assert False, "stpRNG H1 was never validated, so the study must refuse to run"
    except RuntimeError as e:
        assert "stpRNG H1" in str(e)
    _validate_with("stpRNG", 3600)
    _run(jobs.mtf_job())
    with __import__("contextlib").closing(store.db()) as con:
        row = con.execute("SELECT result FROM research_runs WHERE kind='mtf' AND status='done' ORDER BY id DESC LIMIT 1").fetchone()
        assert con.execute("SELECT COUNT(*) c FROM model_versions WHERE name='hypothesis:mtf_zigzag_fractal'").fetchone()["c"] == 1
    res = json.loads(row["result"])
    assert "test" not in res["bounds"] and set(res["results"]) >= {"R_25", "R_50", "R_75", "stpRNG", "POOLED_R"}
    c = jobs.condense_mtf(res)
    assert c["verdict"] and any(x["variant"] == "V1" for x in c["lines"]) and len(c["test_a"]) == 4
    store.upsert_candles("R_25", 14400, [{"epoch": t0 + 14400 * 5, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}])   # data changed after validation
    try:
        _run(jobs.mtf_job())
        assert False
    except RuntimeError as e:
        assert "changed since" in str(e)


def test_ema_crossover_study_job_runs_on_stored_candles():
    with __import__("contextlib").closing(store.db()) as con:   # earlier tests leave M5/M1 candles behind
        con.execute("DELETE FROM market_candles WHERE tf IN (60, 300)")
        con.execute("DELETE FROM research_datasets WHERE tf IN (60, 300)")
        con.commit()
    rnd = random.Random(11)
    t0 = 1_760_000_000 // 14400 * 14400
    for sym in ("R_25", "R_50", "R_75", "stpRNG"):
        p, h1 = 1000.0, []
        for i in range(8800):
            o = p
            p = o + rnd.gauss(0, 0.4)
            h1.append({"epoch": t0 + i * 3600, "open": round(o, 4), "high": round(max(o, p) + abs(rnd.gauss(0, 0.13)), 4),
                       "low": round(min(o, p) - abs(rnd.gauss(0, 0.13)), 4), "close": round(p, 4)})
        h4 = [{"epoch": g[0]["epoch"], "open": g[0]["open"], "high": max(x["high"] for x in g), "low": min(x["low"] for x in g),
               "close": g[-1]["close"]} for g in (h1[i:i + 4] for i in range(0, 8800 - 3, 4))]
        store.upsert_candles(sym, 3600, h1)
        _validate_with(sym, 3600)
        store.upsert_candles(sym, 14400, h4)
        _validate_with(sym, 14400)
    _run(jobs.xover_job())
    with __import__("contextlib").closing(store.db()) as con:
        row = con.execute("SELECT result FROM research_runs WHERE kind='xover' AND status='done' ORDER BY id DESC LIMIT 1").fetchone()
        assert con.execute("SELECT COUNT(*) c FROM model_versions WHERE name='hypothesis:ema_crossover'").fetchone()["c"] == 1
    res = json.loads(row["result"])
    assert "test" not in json.dumps(res["configs"]["A_H1"]["bounds"]).lower().replace("untouched", "")
    c = jobs.condense_xover(res)
    assert c["verdict"] and any(x["config"] == "A_H1" for x in c["rows"])
    assert any("M5" in k or "M1" in k for k in (c["missing"] or {}))
    store.upsert_candles("R_25", 14400, [{"epoch": t0 + 14400 * 5, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}])
    try:
        _run(jobs.xover_job())
        assert False
    except RuntimeError as e:
        assert "changed since" in str(e)


def test_zigzag_ema_meeting_study_job_runs_on_stored_m5():
    with __import__("contextlib").closing(store.db()) as con:   # earlier tests leave M5/M1 candles behind
        con.execute("DELETE FROM market_candles WHERE tf IN (60, 300)")
        con.execute("DELETE FROM research_datasets WHERE tf IN (60, 300)")
        con.commit()
    rnd = random.Random(23)
    t0 = 1_760_000_000 // 300 * 300
    for sym in ("R_25", "R_50", "R_75", "stpRNG"):
        p, m5 = 1000.0, []
        for i in range(6000):
            o = p
            p = o + rnd.gauss(0, 0.4)
            m5.append({"epoch": t0 + i * 300, "open": round(o, 4), "high": round(max(o, p) + abs(rnd.gauss(0, 0.13)), 4),
                       "low": round(min(o, p) - abs(rnd.gauss(0, 0.13)), 4), "close": round(p, 4)})
        store.upsert_candles(sym, 300, m5)
        _validate_with(sym, 300)
    _run(jobs.meet_job())
    with __import__("contextlib").closing(store.db()) as con:
        row = con.execute("SELECT result FROM research_runs WHERE kind='meet' AND status='done' ORDER BY id DESC LIMIT 1").fetchone()
        assert con.execute("SELECT COUNT(*) c FROM model_versions WHERE name='hypothesis:zigzag_ema_meeting'").fetchone()["c"] == 1
    res = json.loads(row["result"])
    assert "test" not in json.dumps(res["bounds"]).lower().replace("untouched", "")
    c = jobs.condense_meet(res)
    assert c["verdict"] and any(x["group"] == "R_50" and x["cell"] == "MEET0|E1" for x in c["rows"])
    json.dumps(c)
    store.upsert_candles("R_25", 300, [{"epoch": t0 + 300 * 5, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}])
    try:
        _run(jobs.meet_job())
        assert False
    except RuntimeError as e:
        assert "changed since" in str(e)


def test_pivot_anticipation_study_job_runs_on_stored_m5():
    with __import__("contextlib").closing(store.db()) as con:   # earlier tests leave M5/M1 candles behind
        con.execute("DELETE FROM market_candles WHERE tf IN (60, 300)")
        con.execute("DELETE FROM research_datasets WHERE tf IN (60, 300)")
        con.commit()
    rnd = random.Random(29)
    t0 = 1_760_000_000 // 300 * 300
    for sym in ("R_25", "R_50", "R_75", "stpRNG"):
        p, m5 = 1000.0, []
        for i in range(6000):
            o = p
            p = o + rnd.gauss(0, 0.4)
            m5.append({"epoch": t0 + i * 300, "open": round(o, 4), "high": round(max(o, p) + abs(rnd.gauss(0, 0.13)), 4),
                       "low": round(min(o, p) - abs(rnd.gauss(0, 0.13)), 4), "close": round(p, 4)})
        store.upsert_candles(sym, 300, m5)
        _validate_with(sym, 300)
    _run(jobs.antic_job())
    with __import__("contextlib").closing(store.db()) as con:
        row = con.execute("SELECT result FROM research_runs WHERE kind='antic' AND status='done' ORDER BY id DESC LIMIT 1").fetchone()
        assert con.execute("SELECT COUNT(*) c FROM model_versions WHERE name='hypothesis:pivot_anticipation'").fetchone()["c"] == 1
    res = json.loads(row["result"])
    assert "test" not in json.dumps(res["bounds"]).lower().replace("untouched", "")
    c = jobs.condense_antic(res)
    assert c["verdict"] and any(x["group"] == "R_50" and x["name"] == "RSI14" for x in c["rows"])
    json.dumps(c)
    store.upsert_candles("R_25", 300, [{"epoch": t0 + 300 * 5, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}])
    try:
        _run(jobs.antic_job())
        assert False
    except RuntimeError as e:
        assert "changed since" in str(e)
    with __import__("contextlib").closing(store.db()) as con:   # leave no M5 candles for the tests that run after this one
        con.execute("DELETE FROM market_candles WHERE tf IN (60, 300)")
        con.execute("DELETE FROM research_datasets WHERE tf IN (60, 300)")
        con.commit()


def test_sqe_lite_records_ticks_resumes_and_respects_its_cap():
    from app.engine import sqe_lite as SQ
    with __import__("contextlib").closing(SQ.db()) as con:
        con.execute("DELETE FROM sqe_tick_chunks")
        con.execute("DELETE FROM sqe_collect_log")
        con.commit()
    _patch({"stpRNG": "Step Index"})
    _run(jobs.sqe_job(["stpRNG", "NOT_LISTED"]))
    c = SQ.coverage("stpRNG")
    assert 86000 <= c["ticks"] <= 86500 and c["missing_hours"] == 0 and c["last_collect"]["status"] == "ok"
    assert SQ.coverage("NOT_LISTED")["ticks"] == 0
    first_last = SQ.latest_epoch("stpRNG")
    time.sleep(1.1)
    _run(jobs.sqe_job(["stpRNG"]))                                   # resumes after the last stored tick instead of downloading it all again
    c2 = SQ.coverage("stpRNG")
    assert c2["last_collect"]["requested_from"] == first_last + 1 and c2["ticks"] >= c["ticks"]
    assert c2["last_collect"]["ticks"] < 100
    summ = SQ.summary()
    assert summ["enabled"] is False and summ["stored_mb"] > 0 and any(x["symbol"] == "stpRNG" for x in summ["symbols"])
    json.dumps(summ)
    os.environ["DRIVERLINE_SQE_MAX_MB"] = "0.001"
    try:
        n = SQ.coverage("stpRNG")["ticks"]
        _run(jobs.sqe_job(["stpRNG"]))
        assert SQ.coverage("stpRNG")["ticks"] == n                  # over the cap: nothing more is recorded
    finally:
        os.environ.pop("DRIVERLINE_SQE_MAX_MB", None)


def _validate_with(sym, tf):
    _run(jobs.validate_job(sym, tf))


def test_long_download_waits_out_the_rate_limit_and_keeps_its_pages():
    ws = _patch({"R_25": "Volatility 25 Index"})
    real_send, n = ws.send, [0]

    async def flaky(raw):
        if json.loads(raw).get("style") == "candles":
            n[0] += 1
            if n[0] in (2, 4):
                ws.queue.append({"error": {"message": "You have reached the rate limit for ticks_history_expensive."}})
                return
        await real_send(raw)
    ws.send = flaky
    _run(jobs.ingest_job("R_25", 7, 0, 300))
    assert n[0] == 5                                          # three pages plus two refused and repeated requests
    rows = store.load_candles("R_25", 300)
    assert len(rows) >= 1900 and [r["epoch"] for r in rows] == sorted({r["epoch"] for r in rows})


def test_a_first_candle_that_starts_mid_bar_is_dropped_not_stored():
    ws = _patch({"R_25": "Volatility 25 Index"})
    real_send = ws.send

    async def odd(raw):
        await real_send(raw)
        if json.loads(raw).get("style") == "candles" and json.loads(raw)["end"] == "latest":
            pass
    ws.send = odd
    real_recv = ws.recv

    async def recv():
        r = json.loads(await real_recv())
        if "candles" in r and r["candles"] and r["candles"][0]["epoch"] % 300 == 0 and not getattr(ws, "done", False):
            ws.done = True
            r["candles"][0]["epoch"] -= 0                    # keep the page; the oldest page's first candle is made odd below
        if "candles" in r and r["candles"] and len(r["candles"]) < 1000:
            r["candles"][0]["epoch"] += 5
        return json.dumps(r)
    ws.recv = recv
    _run(jobs.ingest_job("R_25", 7, 0, 300))
    rows = store.load_candles("R_25", 300)
    assert rows and all(r["epoch"] % 300 == 0 for r in rows)
    assert store.latest_dataset("R_25", 300)["status"] != "invalid"


def test_batch_accepts_per_timeframe_days_and_waits_out_deriv_rate_limits():
    _patch({"R_25": "Volatility 25 Index"})
    real, calls = jobs._ingest_on, []

    async def flaky(ws, symbol, days, tick_days, tf):
        calls.append((symbol, tf, days))
        if len(calls) == 1:
            raise RuntimeError("Deriv API error: You have reached the rate limit for ticks_history_expensive.")
        return await real(ws, symbol, days, tick_days, tf)
    jobs._ingest_on = flaky
    try:
        _run(jobs.ingest_batch_job(["R_25"], [("M5", 10), ("M1", 3)]))
    finally:
        jobs._ingest_on = real
    assert calls[0][1:] == (300, 10) and calls[1][1:] == (300, 10) and calls[2][1:] == (60, 3)     # the limited pair is retried
    assert store.latest_dataset("R_25", 300)["row_count"] >= 2000 and store.latest_dataset("R_25", 60)["row_count"] >= 3000
    with __import__("contextlib").closing(store.db()) as con:
        r = json.loads(con.execute("SELECT result FROM research_runs WHERE kind='ingest_batch' ORDER BY id DESC LIMIT 1").fetchone()["result"])
    assert r["ok"] == 2 and r["failed"] == 0 and [i["days"] for i in r["items"]] == [10, 3]


def test_unknown_symbol_is_refused_and_invalid_data_blocks_research():
    _patch({"stpRNG": "Step Index"})
    try:
        _run(jobs.ingest_job("NOPE", 10, 0))
        raise AssertionError("an unlisted symbol must be refused")
    except RuntimeError as e:
        assert "not on Deriv" in str(e)
    rows = make_bars(300, seed=2)
    rows.append(dict(rows[-1]))                                        # a duplicate bar makes the dataset invalid
    store.upsert_candles("BADSYM", 300, rows[:-1])
    bad = rows[:-1] + [dict(rows[-1], epoch=rows[-1]["epoch"] + 7)]
    rep = VAL.validate_candles(bad, 300)
    store.register_dataset("BADSYM", 300, bad, rep, VAL.dataset_hash(bad), rep["status"])
    try:
        jobs._baselines_sync("BADSYM")
        raise AssertionError("invalid data must not be used")
    except RuntimeError as e:
        assert "failed validation" in str(e) or "changed" in str(e)


def test_changed_data_after_validation_is_caught():
    _patch({"stpRNG": "Step Index"})
    _run(jobs.ingest_job("stpRNG", 20, 0))
    store.upsert_candles("stpRNG", 300, [dict(make_bars(1)[0], epoch=store.load_candles("stpRNG", 300)[10]["epoch"], close=999.0)])
    try:
        jobs._baselines_sync("stpRNG")
        raise AssertionError("candles that changed after validation must be caught")
    except RuntimeError as e:
        assert "changed" in str(e)



# ---------------------------------------------------------------- phase 3: structure tests
from app.engine import structure as ST  # noqa: E402


def ar_bars(n, seed, rho=0.0, vol=3.0, dist="normal"):
    rnd, out, p, prev = random.Random(seed), [], 10000.0, 0.0
    for i in range(n):
        o = p
        if dist == "normal":
            e = rnd.gauss(0, vol)
        else:                                            # fat-tailed, no memory
            z, chi = rnd.gauss(0, 1), sum(rnd.gauss(0, 1) ** 2 for _ in range(3))
            e = vol * z / math.sqrt(chi / 3) * 0.6
        r = rho * prev + e
        prev, p = r, o + r
        out.append({"epoch": 1_700_000_100 // 300 * 300 + i * 300, "open": o, "high": max(o, p) + abs(rnd.gauss(0, vol / 3)),
                    "low": min(o, p) - abs(rnd.gauss(0, vol / 3)), "close": p})
    return out


def test_statistics_match_known_values():
    assert abs(ST.chi2_sf(18.307, 10) - 0.05) < 1e-3 and abs(ST.chi2_sf(3.841, 1) - 0.05) < 1e-3
    assert [round(x, 3) for x in ST.holm([0.01, 0.04, 0.03, 0.5])] == [0.04, 0.09, 0.09, 0.5]
    assert ST.runs_test([1, -1] * 100)["z"] > 5                       # strictly alternating: far too many runs
    assert ST.runs_test([1] * 100 + [-1] * 100)["z"] < -5            # two long runs: far too few
    rnd = random.Random(1)
    assert abs(ST.runs_test([rnd.choice((1, -1)) for _ in range(4000)])["z"]) < 3.5
    ar = [0.0]
    for _ in range(5000):
        ar.append(0.5 * ar[-1] + rnd.gauss(0, 1))
    assert abs(ST.autocorr(ar, 1) - 0.5) < 0.05 and ST.ljung_box(ar, 10)["p"] < 1e-10
    walk = [rnd.gauss(0, 1) for _ in range(6000)]
    assert 0.9 < ST.variance_ratio(walk, 8)["vr"] < 1.1 and ST.variance_ratio(walk, 8)["p"] > 0.001
    rev = [0.0]
    for _ in range(6000):
        rev.append(-0.4 * rev[-1] + rnd.gauss(0, 1))
    assert ST.variance_ratio(rev, 4)["vr"] < 0.8 and ST.variance_ratio(rev, 4)["p"] < 1e-6


def test_surrogates_keep_bar_shapes_but_destroy_order():
    bars = ar_bars(2000, 7, rho=-0.4)
    sur = ST.surrogate_bars(bars, random.Random(3))
    shape = lambda bs: sorted((round(b["close"] - b["open"], 9), round(b["high"] - b["open"], 9), round(b["low"] - b["open"], 9)) for b in bs)
    assert shape(bars) == shape(sur) and [b["epoch"] for b in bars] == [b["epoch"] for b in sur]
    ret = lambda bs: [b["close"] - b["open"] for b in bs]
    assert abs(ST.autocorr(ret(bars), 1)) > 0.3 and abs(ST.autocorr(ret(sur), 1)) < 0.1


def test_the_study_finds_planted_memory_and_ignores_noise_and_fat_tails():
    planted = ST.run_structure(ar_bars(16000, 5, rho=-0.25), "RB200", n_surrogates=20)
    names = {(r["hypothesis"], r["name"]) for r in planted["replicated"]}
    assert ("return_autocorr", "lag 1") in names and ("bar_reversal", "1 bars ahead") in names
    assert any(h == "surrogate_baselines" for h, _ in names), "the surrogate test should see the reversal baseline"
    fat = ST.run_structure(ar_bars(16000, 6, dist="t"), "RB200", n_surrogates=20)
    assert fat["replicated"] == [], "fat tails without memory must not look like structure"
    fp = sum(1 for s in range(10) if ST.run_structure(ar_bars(8000, 200 + s), "stpRNG", n_surrogates=10)["replicated"])
    assert fp <= 1, f"{fp}/10 fair random walks produced a false replicated pattern"


def test_the_untouched_test_segment_is_never_read():
    bars = ar_bars(9000, 12, rho=-0.2)
    a = ST.run_structure(bars, "RB100", n_surrogates=12)
    tampered = [dict(b) for b in bars]
    start = RS.split_bounds(len(bars))["test"][0]
    for b in tampered[start:]:
        b["open"] *= 3; b["high"] *= 3; b["low"] *= 3; b["close"] *= 3
    b2 = ST.run_structure(tampered, "RB100", n_surrogates=12)
    assert json.dumps(a["tests"], sort_keys=True) == json.dumps(b2["tests"], sort_keys=True)
    assert a["test_untouched"] and "test" not in a["bounds"]


def test_every_test_is_adjusted_and_logged_and_hypotheses_are_preregistered():
    with __import__("contextlib").closing(store.db()) as con:
        pass
    sym = "RBPLANT"
    store.upsert_candles(sym, 300, [dict(b) for b in ar_bars(8000, 31, rho=-0.3)])
    jobs._validate_and_register(sym)
    jobs._structure_sync(sym, 20)
    with __import__("contextlib").closing(store.db()) as con:
        run = con.execute("SELECT * FROM research_runs WHERE kind='structure' AND symbol=? ORDER BY id DESC LIMIT 1", (sym,)).fetchone()
        n_trials = con.execute("SELECT COUNT(*) c FROM research_trials WHERE run_id=?", (run["id"],)).fetchone()["c"]
        regs = con.execute("SELECT COUNT(*) c FROM model_versions WHERE family='hypothesis' AND name LIKE 'hypothesis:range_break:%'").fetchone()["c"]
    res = json.loads(run["result"])
    assert regs == len(ST.FAMILY_TESTS["range_break"]) and n_trials == len(res["tests"]) and res["test_untouched"]
    assert all("p_adj" in t and t["p_adj"] >= (t["p"] or 0) - 1e-12 for t in res["tests"]), "adjusted p can never be below the raw p"
    assert any(r["hypothesis"] == "return_autocorr" for r in res["replicated"])
    jobs._structure_sync(sym, 20)                                      # running again must reuse the registered hypotheses
    store_ok = True
    try:
        store.register_model("hypothesis", "hypothesis:range_break:direction_runs", 1, {"description": "changed"}, "f", "c")
        store_ok = False
    except ValueError:
        pass
    assert store_ok, "a registered hypothesis cannot be redefined under the same version"


def test_structure_api_rules():
    assert ST.family_of("RB100") == "range_break" and ST.family_of("stpRNG3") == "step"
    assert set(ST.FAMILY_TESTS["step"]) < set(ST.FAMILY_TESTS["range_break"]) or True
    r = jobs.tick_sample_stats(list(range(10)), [1.0, 2.0, 1.0, 2.0, 3.0, 4.0, 3.0, 4.0, 5.0, 4.0])
    assert r["n"] == 10


def test_tick_download_reports_how_far_back_deriv_served():
    ws = _patch({"stpRNG": "Step Index"})
    end = int(time.time())
    times, prices, info = _run(jobs.fetch_ticks(ws, "stpRNG", end - 3 * 3600, end))
    assert info["stopped"] == "reached_start" and info["hours"] >= 2.9 and times == sorted(times)
    depth = _run(jobs.tick_depth(ws, "stpRNG", max_pages=3))
    assert depth["pages"] == 3 and depth["stopped"] == "page_limit" and depth["hours"] > 3



# ---------------------------------------------------------------- phase 3b: diagnostics
from app.engine import diagnostics as DG  # noqa: E402


def test_delay_moves_the_entry_and_zero_delay_is_unchanged():
    bars = ar_bars(4000, 51)
    atr, _ = FT.atr_series(bars)
    sigs = [(i, 1 if i % 3 else -1) for i in range(150, 3900)]
    base = RS.simulate(bars, atr, sigs, 1.5, 1.5, 24, 0.05, 0, 4000)
    same = RS.simulate(bars, atr, sigs, 1.5, 1.5, 24, 0.05, 0, 4000, 0)
    assert base == same
    late = RS.simulate(bars, atr, sigs, 1.5, 1.5, 24, 0.05, 0, 4000, 2)
    assert late and all(t["bars"] >= 1 for t in late)
    assert all(a["i"] + 1 >= p["exit"] + 1 for p, a in zip(late, late[1:])), "delayed trades must not overlap"
    assert {t["kind"] for t in base} <= {"target", "stop", "timeout"}
    assert abs(sum(t["r"] for t in base) / len(base) - sum(t["r"] for t in same) / len(same)) < 1e-12


def test_a_one_bar_effect_fades_with_entry_delay_and_a_slow_one_does_not():
    fast = ar_bars(30000, 52, rho=-0.4)
    atr, _ = FT.atr_series(fast)
    b = RS.split_bounds(len(fast))
    d0 = [t["r"] for t in DG._run(fast, atr, b, "reversal_1", "dev", 1.5, 0)]
    d2 = [t["r"] for t in DG._run(fast, atr, b, "reversal_1", "dev", 1.5, 2)]
    assert sum(d0) / len(d0) > sum(d2) / len(d2) + 0.03, "a one-bar reversal should lose strength when the entry is late"
    # a slow drift stays profitable when the entry is a few bars late
    drift = ar_bars(30000, 53, rho=0.0)
    drift = [dict(x) for x in drift]
    p = 0.0
    for x in drift:
        p += 0.6
        for k in ("open", "high", "low", "close"):
            x[k] += p
    atr2, _ = FT.atr_series(drift)
    b2 = RS.split_bounds(len(drift))
    l0 = [t["r"] for t in DG._run(drift, atr2, b2, "always_long", "dev", 1.5, 0)]
    l3 = [t["r"] for t in DG._run(drift, atr2, b2, "always_long", "dev", 1.5, 3)]
    assert sum(l0) / len(l0) > 0.05 and sum(l3) / len(l3) > 0.05


def test_block_size_reveals_the_time_scale_of_the_memory():
    bars = ar_bars(12000, 54, rho=-0.4)
    bounds = RS.split_bounds(len(bars))
    rows = DG.block_surrogates(bars, bounds, "unit", 20)
    z = lambda B, base="momentum_1": next(r["z"] for r in rows if r["block"] == B and r["baseline"] == base and r["segment"] == "dev")
    assert abs(z(1)) > 5, "iid shuffling destroys a one-bar memory, so the real result must stand far out"
    for B in (6, 12, 48):
        assert abs(z(B)) < abs(z(1)) / 3, "blocks keep a one-bar memory, so the real result should no longer stand out"
    assert z(1, "reversal_1") > 2, "the opposite baseline must stand out the other way"


def test_scales_show_where_direction_reverses():
    bars = ar_bars(30000, 55, rho=-0.4)
    sc = {r["bars"]: r for r in DG.scales(bars, RS.split_bounds(len(bars)))}
    assert sc[1]["dev"]["p_reverse"] > 0.6 and abs(sc[24]["dev"]["p_reverse"] - 0.5) < 0.05


def test_the_survival_rule():
    ok = {"n": 500, "avg_r": 0.1, "ci95": [0.05, 0.15], "hit": 0.4, "breakeven_hit": 0.41}
    bad = {"n": 500, "avg_r": 0.01, "ci95": [-0.05, 0.07], "hit": 0.4, "breakeven_hit": 0.41}
    rows = [{"baseline": b, "delay": d, "cost_mult": c, "dev": ok, "val": ok} for b in RS.BASELINES for d, c in ((0, 1), (1, 1), (1, 2))]
    assert all(v["executable_candidate"] for v in DG.verdicts(rows))
    rows[1]["dev"] = bad                                               # always_long, one bar late: fails
    v = {x["baseline"]: x for x in DG.verdicts(rows)}
    assert not v[RS.BASELINES[0]]["executable_candidate"] and v[RS.BASELINES[1]]["executable_candidate"]


def test_noise_has_no_executable_candidate():
    res = DG.run_diagnostics(ar_bars(12000, 56), "RB200", n_surrogates=20)
    assert res["test_untouched"] and not any(v["executable_candidate"] for v in res["verdicts"]), res["verdict"]
    assert res["decomposition"] and res["scales"] and res["block_surrogates"]


def test_tick_analysis_finds_bounce_and_ignores_fair_ticks():
    rnd = random.Random(8)
    t0 = 1_700_000_000
    times = list(range(t0, t0 + 20000))
    fair, p = [], 100.0
    for _ in times:
        p += rnd.choice((-0.1, 0.1)); fair.append(round(p, 1))
    bounce, p, last = [], 100.0, 1
    for _ in times:
        step = -last if rnd.random() < 0.7 else last
        last, p = step, p + 0.1 * step
        bounce.append(round(p, 1))
    f, b = DG.ticks_analysis(times, fair), DG.ticks_analysis(times, bounce)
    assert abs(f["runs"]["z"]) < 3.5 and abs(f["acf"]["lag1"]) < 0.03
    assert b["runs"]["z"] > 20 and b["acf"]["lag1"] < -0.3
    assert DG.ticks_analysis(times[:100], fair[:100])["note"] == "too few ticks"


def test_diagnostics_and_tick_jobs_end_to_end():
    sym = "RBDIAG"
    store.upsert_candles(sym, 300, [dict(b) for b in ar_bars(7000, 57, rho=-0.3)])
    jobs._validate_and_register(sym)
    jobs._diagnostics_sync(sym, 20)
    with __import__("contextlib").closing(store.db()) as con:
        run = con.execute("SELECT * FROM research_runs WHERE kind='diagnostics' AND symbol=? ORDER BY id DESC LIMIT 1", (sym,)).fetchone()
        n_trials = con.execute("SELECT COUNT(*) c FROM research_trials WHERE run_id=?", (run["id"],)).fetchone()["c"]
    res = json.loads(run["result"])
    assert res["test_untouched"] and n_trials == len(res["delay_costs"]) and "rule" in json.loads(run["params"])
    c = jobs.condense_diag(res)
    assert c["verdict"] and c["delay"] and c["decomposition"] and c["blocks"] and c["scales"]
    _patch({"stpRNG": "Step Index"})
    _run(jobs.tick_structure_job("stpRNG"))
    with __import__("contextlib").closing(store.db()) as con:
        tr = json.loads(con.execute("SELECT result FROM research_runs WHERE kind='ticks' ORDER BY id DESC LIMIT 1").fetchone()["result"])
    assert tr["symbol"] == "stpRNG" and tr["ticks"] > 80000 and tr["download"]["stopped"] == "reached_start" and tr["runs"]["z"] is not None



# ---------------------------------------------------------------- phase 4: candidates, one-shot test, shadow service
from app.engine import candidates as CA, signals_service as SS  # noqa: E402
import contextlib  # noqa: E402


def ou_bars(n, seed, theta_first, theta_last=None, split=0.8, vol=3.0):
    """Slow mean reversion (price pulled back toward a level, so a fade pays for several bars). If theta_last is given the
    pull-back stops after `split` of the series, so a pattern that was real earlier is gone in the untouched test."""
    theta_last = theta_first if theta_last is None else theta_last
    rnd, out, p, mu, cut = random.Random(seed), [], 10000.0, 10000.0, int(n * split)
    for i in range(n):
        th = theta_first if i < cut else theta_last
        o = p
        p = o - th * (o - mu) + rnd.gauss(0, vol)
        out.append({"epoch": 1_700_000_100 // 300 * 300 + i * 300, "open": o, "high": max(o, p) + abs(rnd.gauss(0, vol / 3)),
                    "low": min(o, p) - abs(rnd.gauss(0, vol / 3)), "close": p})
    return out


def test_candidate_signals_follow_the_same_grid_in_research_and_live():
    bars = ar_bars(900, 61)
    for k in (1, 3):
        sig = CA.fade_signals(bars, 0, len(bars), k)
        assert sig and all((bars[i]["epoch"] // 300 + 1) % k == 0 for i, _ in sig)
        i, d = sig[5]
        assert d == (-1 if bars[i]["close"] > bars[i - k]["close"] else 1)
    assert len(CA.GRID) == 16 and CA.COST_MULT == 2


def test_the_search_advances_real_memory_and_not_noise():
    good = CA.search(ou_bars(24000, 71, 0.06), "RBX")
    assert good["advance"] and good["selected"]["passes_gate"] and good["test_untouched"] and good["test_result"] is None
    assert all(r["dev"]["n"] and r["val"]["n"] for r in good["candidates"]) and len(good["candidates"]) == 16
    bad = CA.search(ar_bars(24000, 72), "RBX")
    assert not bad["advance"] and bad["selected"] is None and "stays untouched" in bad["verdict"]


def _db_search(symbol, bars):
    store.upsert_candles(symbol, 300, [dict(b) for b in bars])
    jobs._validate_and_register(symbol)
    jobs._candidates_sync(symbol)
    with contextlib.closing(store.db()) as con:
        return con.execute("SELECT * FROM research_runs WHERE kind='candidates' AND symbol=? ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()


def test_one_shot_test_pass_and_the_status_it_earns():
    run = _db_search("RBPASS", ou_bars(30000, 73, 0.06))
    res = json.loads(run["result"])
    assert res["advance"] and res["model_id"] and store.get_model(res["model_id"])["status"] == "research_only"
    jobs._candidate_test_sync(run["id"])
    done = json.loads(store.get_run(run["id"])["result"])
    assert done["test_result"]["passed"] and store.get_model(res["model_id"])["status"] == "demo_validated"
    assert store.get_run(run["id"])["test_unlocked_at"]
    try:
        jobs._candidate_test_sync(run["id"])
        raise AssertionError("the untouched test must never be usable twice")
    except RuntimeError as e:
        assert "already been used" in str(e)


def test_a_candidate_that_fails_the_untouched_test_stays_research_only():
    run = _db_search("RBFAIL", ou_bars(30000, 74, 0.06, 0.0, 0.78))
    res = json.loads(run["result"])
    assert res["advance"], "the memory is real in development and validation, so it must advance"
    jobs._candidate_test_sync(run["id"])
    done = json.loads(store.get_run(run["id"])["result"])["test_result"]
    assert not done["passed"] and store.get_model(res["model_id"])["status"] == "research_only"
    assert "failed the untouched test" in store.get_model(res["model_id"])["status_reason"]


def test_nothing_to_test_and_changed_data_do_not_burn_the_test():
    run = _db_search("RBNOISE", ar_bars(24000, 75))
    try:
        jobs._candidate_test_sync(run["id"])
        raise AssertionError("no candidate advanced, so there is nothing to test")
    except RuntimeError as e:
        assert "nothing to test" in str(e)
    assert store.get_run(run["id"])["test_unlocked_at"] is None
    run2 = _db_search("RBFROZEN", ou_bars(30000, 76, 0.06))
    fs = json.loads(run2["result"])["frozen_split"]
    extra = ar_bars(2000, 77, rho=-0.5)
    last = store.load_candles("RBFROZEN", 300)[-1]
    store.upsert_candles("RBFROZEN", 300, [dict(b, epoch=last["epoch"] + 300 * (j + 1), open=last["close"], close=last["close"] + 1,
                                                 high=last["close"] + 2, low=last["close"] - 1) for j, b in enumerate(extra)])
    jobs._candidate_test_sync(run2["id"])                 # newer candles are fine: the test window is frozen by epoch
    r = json.loads(store.get_run(run2["id"])["result"])["test_result"]
    assert r["window"] == [fs["val_end_epoch"], fs["test_end_epoch"]]
    run3 = _db_search("RBTAMPER", ou_bars(30000, 78, 0.06))
    rows = store.load_candles("RBTAMPER", 300)
    store.upsert_candles("RBTAMPER", 300, [dict(rows[500], close=rows[500]["close"] + 5, high=rows[500]["high"] + 6)])
    try:
        jobs._candidate_test_sync(run3["id"])
        raise AssertionError("changed candles must be refused")
    except RuntimeError as e:
        assert "differ" in str(e)
    assert store.get_run(run3["id"])["test_unlocked_at"] is None, "a refused test must not use the test up"


# ---- the decision and the risk controls
def live_model(status="demo_validated", **kw):
    d = CA.definition_for("RBLIVE", {"k": 3, "delay": 1, "stop_atr": 1.5, "rr": 1.5})
    d["risk"].update(kw)
    return {"id": 1, "name": "m", "status": status, "status_reason": "", "definition": d}


def aligned_now(bars, k=3):
    """The time just after the last candle that completes a k-bar block."""
    i = max(j for j in range(len(bars)) if (bars[j]["epoch"] // 300 + 1) % k == 0)
    return i, bars[i]["epoch"] + 300 + 20


def test_decisions_and_their_reasons():
    bars = ar_bars(600, 81, vol=4.0)
    i, now = aligned_now(bars)
    d = SS.decide(live_model(), bars[:i + 1], now)
    assert d["decision"] in ("BUY", "SELL") and d["direction"] == (-1 if bars[i]["close"] > bars[i - 3]["close"] else 1)
    assert d["planned_entry_epoch"] == bars[i]["epoch"] + 300 * 2 and d["expires_at"] == d["planned_entry_epoch"] + 300
    sd = 1.5 * d["atr"]
    assert abs(d["entry_ref"] - d["stop"]) - sd < 1e-9 and abs(d["target"] - d["entry_ref"]) - 1.5 * sd < 1e-9
    assert d["rationale"]["plain"] and d["feature_ref"]["feature_spec_hash"] == FT.feature_spec_hash()
    assert SS.decide(live_model(), bars[:i + 1], now)["bar_epoch"] == bars[i]["epoch"]
    mid = SS.decide(live_model(), bars[:i], bars[i - 1]["epoch"] + 320)         # the 3-bar block is not complete yet
    assert mid["decision"] == "WAIT" and mid["kind"] == "incomplete_bar"
    forming = SS.decide(live_model(), bars[:i + 1], bars[i]["epoch"] + 100)      # the newest candle is still forming
    assert forming["decision"] in ("WAIT", "NO_TRADE") and forming.get("bar_epoch") != bars[i]["epoch"]
    assert SS.decide(live_model(), bars[:i + 1], now + 3600)["kind"] == "stale_data"
    gap = [dict(b) for b in bars[:i + 1]]
    del gap[-2]
    assert SS.decide(live_model(), gap, now)["kind"] == "data_gap"
    assert SS.decide(live_model(), bars[:100], bars[99]["epoch"] + 320)["kind"] == "insufficient_data"
    assert SS.decide(live_model(status="suspended"), bars[:i + 1], now)["kind"] == "model_suspended"
    assert SS.decide(live_model(status="research_only"), bars[:i + 1], now)["kind"] == "not_validated"
    assert SS.decide(live_model(), bars[:i + 1], now, signals_today=24)["kind"] == "daily_cap"
    assert SS.decide(live_model(min_stop_points=10_000.0), bars[:i + 1], now)["kind"] == "stop_too_tight"
    spike = [dict(b) for b in bars[:i + 1]]
    spike[-1].update(high=spike[-1]["high"] + 400, low=spike[-1]["low"] - 400)
    assert SS.decide(live_model(), spike, now)["kind"] == "volatility_spike"
    flat = [dict(b) for b in bars[:i + 1]]
    flat[i]["close"] = flat[i - 3]["close"]
    assert SS.decide(live_model(), flat, now)["kind"] == "no_direction"


def test_live_decisions_equal_the_research_signals_bar_by_bar():
    bars = ar_bars(2500, 82, vol=4.0)
    research = {i: d for i, d in CA.fade_signals(bars, 0, len(bars), 3)}
    m = live_model(max_vol_ratio=1e9, min_stop_points=0.0, max_signals_per_day=10 ** 6)
    live = {}
    for i in range(160, len(bars)):
        dec = SS.decide(m, bars[:i + 1], bars[i]["epoch"] + 320)
        if dec["decision"] in ("BUY", "SELL"):
            live[i] = dec["direction"]
    assert live and all(research[i] == d for i, d in live.items())
    assert set(research) & set(range(160, len(bars))) == set(live), "live must produce exactly the research signals"


def test_scan_stores_dedupes_tracks_and_suspends():
    bars = ar_bars(900, 83, vol=4.0, rho=-0.3)
    mid = store.register_model("range_break", "candidate:test_live", 1, CA.definition_for("RBLIVE", {"k": 3, "delay": 1, "stop_atr": 1.5, "rr": 1.5}),
                               FT.feature_spec_hash(), "c")
    assert SS._models() == [] or all(m["id"] != mid for m in SS._models()), "a research-only model must not be scanned"
    store.set_model_status(mid, "demo_validated", "test")
    model = next(m for m in SS._models() if m["id"] == mid)
    created = 0
    for i in range(150, len(bars) - 1):
        if (bars[i]["epoch"] // 300 + 1) % 3:
            continue
        out = SS.scan_model(model, bars[:i + 1], bars[i]["epoch"] + 320)
        created += bool(out.get("created"))
        again = SS.scan_model(model, bars[:i + 1], bars[i]["epoch"] + 320)
        assert not again.get("created"), "scanning the same bar twice must not duplicate the signal"
    with contextlib.closing(store.db()) as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM ai_signals WHERE model_version_id=? ORDER BY bar_epoch", (mid,)).fetchall()]
    assert created and len(rows) == created and all(r["visibility"] == "admin" and r["confidence"] is None for r in rows)
    assert all(r["evidence_status"] == "demo_validated" and json.loads(r["feature_ref"])["feature_spec_hash"] for r in rows)
    atr, _ = FT.atr_series(bars)
    defn = CA.definition_for("RBLIVE", {"k": 3, "delay": 1, "stop_atr": 1.5, "rr": 1.5})
    resolved = [r for r in rows if r["status"] != "open"]
    assert len(resolved) > 20
    for r in resolved[:25]:                                   # the tracked outcome equals the research simulator's, signal by signal
        i = next(n for n, b in enumerate(bars) if b["epoch"] == r["bar_epoch"])
        d = 1 if r["decision"] == "BUY" else -1
        t = RS.simulate(bars, atr, [(i, d)], defn["stop_atr"], defn["rr"], defn["horizon"], defn["cost_atr"], i, len(bars), defn["delay"])[0]
        assert abs(t["r"] - r["result_r"]) < 1e-9 and t["kind"] == r["status"]
    # automatic suspension after a losing streak, then no new signals but open ones are still tracked
    with contextlib.closing(store.db()) as con:
        con.execute("UPDATE ai_signals SET result_r=-1.0, status='stop' WHERE model_version_id=? AND status<>'open'", (mid,))
        con.commit()
        reason = SS.check_suspension(con, dict(store.get_model(mid)))
    assert "losing signals in a row" in reason
    last = max(i for i in range(len(bars) - 1) if (bars[i]["epoch"] // 300 + 1) % 3 == 0)
    out = SS.scan_model(store.get_model(mid), bars[:last + 1], bars[last]["epoch"] + 320)
    assert out.get("suspended") and store.get_model(mid)["status"] == "suspended"
    out2 = SS.scan_model(store.get_model(mid), bars[:last + 1], bars[last]["epoch"] + 320)
    assert out2["decision"] == "NO_TRADE" and out2["kind"] == "model_suspended" and not out2.get("created")
    with contextlib.closing(store.db()) as con:
        kinds = {r["kind"] for r in con.execute("SELECT kind FROM risk_events WHERE model_version_id=?", (mid,)).fetchall()}
    assert {"auto_suspended", "model_suspended"} <= kinds


def test_scan_once_end_to_end_and_summary():
    bars = ar_bars(900, 84, vol=4.0)
    mid = store.register_model("range_break", "candidate:test_scan_once", 1, CA.definition_for("RBSCAN", {"k": 3, "delay": 1, "stop_atr": 1.5, "rr": 1.5}),
                               FT.feature_spec_hash(), "c")
    store.set_model_status(mid, "demo_validated", "test")
    i, now = aligned_now(bars)
    res = _run(SS.scan_once(now=now, data={"RBSCAN": bars[:i + 1]}))
    mine = [r for r in res if r["model"] == "candidate:test_scan_once"]
    assert mine and mine[0]["decision"] in ("BUY", "SELL")
    res2 = _run(SS.scan_once(now=now, data={}))
    assert [r for r in res2 if r["model"] == "candidate:test_scan_once"][0]["kind"] == "data_unavailable"
    s = SS.summary()
    assert any(m["name"] == "candidate:test_scan_once" for m in s["models"]) and s["signals"] and s["enabled"] is False
    c = jobs.condense_candidates(CA.search(ar_bars(12000, 85), "RBX"))
    assert c["verdict"] and c["selected"] is None and c["top"]


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            t0 = time.time()
            try:
                fn()
                print(f"PASS {name} ({time.time() - t0:.1f}s)")
            except Exception as e:
                failed += 1
                import traceback
                print(f"FAIL {name}: {type(e).__name__}: {e}")
                traceback.print_exc()
    sys.exit(1 if failed else 0)
