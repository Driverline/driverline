"""Tests for the EMA crossover study (app/engine/xover.py). Run with `python3 tests/test_xover.py`. No network."""
import random
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import starlette  # noqa: F401
except ImportError:
    class _Any:
        def __init__(self, *a, **k): pass
        def __call__(self, *a, **k): return _Any()
    class _Mod(types.ModuleType):
        def __getattr__(self, n):
            if n.startswith("__"): raise AttributeError(n)
            return _Any
    for name in ("starlette", "starlette.exceptions", "starlette.responses", "starlette.routing", "starlette.requests",
                 "httpx", "websockets", "psycopg", "psycopg.rows", "cryptography", "pywebpush"):
        sys.modules.setdefault(name, _Mod(name))

from app.engine import xover as XO  # noqa: E402


def series(n, seed, secs, drift=0.0, vol=0.4, regime=0, p0=1000.0, t0=1_760_000_000 // 14400 * 14400):
    """Random-walk bars. regime > 0 makes the drift flip sign every `regime` bars (trends exist); regime = 0 is pure noise."""
    rnd, p, out, d = random.Random(seed), p0, [], drift
    for i in range(n):
        if regime and i % regime == 0:
            d = abs(drift) * (1 if (i // regime) % 2 == 0 else -1)
        o = p
        p = o + rnd.gauss(d, vol)
        out.append({"epoch": t0 + i * secs, "open": round(o, 4), "high": round(max(o, p) + abs(rnd.gauss(0, vol / 3)), 4),
                    "low": round(min(o, p) - abs(rnd.gauss(0, vol / 3)), 4), "close": round(p, 4)})
    return out


def test_crossovers_alternate_and_use_closed_bars():
    c = [100 + i for i in range(120)] + [220 - 2 * i for i in range(120)] + [-20 + 2 * i for i in range(120)]
    xs = XO.crossovers([float(x) for x in c], 10, 21)
    assert [s for _, s in xs] == [-1, 1] or [s for _, s in xs] == [1, -1, 1] or all(xs[i][1] != xs[i + 1][1] for i in range(len(xs) - 1))
    assert len(xs) >= 2 and all(xs[i][1] != xs[i + 1][1] for i in range(len(xs) - 1))
    part = XO.crossovers([float(x) for x in c[:200]], 10, 21)
    assert [x for x in xs if x[0] < 195] == [x for x in part if x[0] < 195]           # the future never changes a crossover


def test_trades_run_from_crossover_to_crossover():
    bars = series(3000, 3, 300, drift=0.1, regime=150)
    d = XO.build_trades(bars, 10, 21, 100)
    tr = d["trades"]
    assert len(tr) > 10
    for a, b in zip(tr, tr[1:]):
        assert a["side"] != b["side"] and a["ex"] == b["ent"]                       # a flip closes one trade and opens the next
    t = tr[3]
    assert t["entry"] == d["o"][t["ent"]] and t["bars"] == t["ex"] - t["ent"]
    assert abs(t["pnl"] - t["side"] * (d["o"][t["ex"]] - d["o"][t["ent"]]) / t["atr"]) < 1e-9
    assert t["mae"] >= 0 and t["mfe"] >= max(0.0, t["pnl"]) - 1e-9


def test_stop_and_target_simulation():
    bars = [{"epoch": i, "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0} for i in range(20)]
    d = {"o": [b["open"] for b in bars], "h": [b["high"] for b in bars], "l": [b["low"] for b in bars], "c": [100.0] * 20}
    tr = {"ent": 2, "ex": 10, "side": 1, "atr": 1.0, "entry": 100.0, "pnl": 0.3}
    assert XO.sim_stop_target(d, tr, None, None) == 0.3
    assert XO.sim_stop_target(d, tr, 0.4, None) == -0.4                            # low 99.5 reaches the 0.4 stop
    assert XO.sim_stop_target(d, tr, 2.0, 0.4) == 0.4                              # high 100.5 reaches the 0.4 target
    assert XO.sim_stop_target(d, tr, 0.4, 0.4) == -0.4                             # both in one bar: stop first
    assert XO.sim_stop_target(d, tr, 2.0, 2.0) == 0.3                              # neither: the crossover exit
    sell = dict(tr, side=-1)
    assert XO.sim_stop_target(d, sell, 0.4, None) == -0.4


def test_first_touch_grid_equals_the_bar_by_bar_simulation():
    bars = series(4000, 5, 300, drift=0.1, regime=120)
    d = XO.build_trades(bars, 10, 21, 100)
    checked = 0
    for t in d["trades"]:
        for st in XO.STOPS:
            for tp in XO.TARGETS:
                assert abs(XO.cell_pnl(t, st, tp) - XO.sim_stop_target(d, t, st, tp)) < 1e-9, (st, tp)
                checked += 1
    assert checked > 3000


def test_aggregate_keeps_complete_buckets_only():
    m5 = series(100, 1, 300, t0=900 * 1000)
    m15 = XO.aggregate(m5, 900, 300)
    assert len(m15) == 33 and m15[0]["open"] == m5[0]["open"] and m15[0]["close"] == m5[2]["close"]
    assert m15[0]["high"] == max(b["high"] for b in m5[:3])
    assert XO.aggregate(m5[1:], 900, 300)[0]["epoch"] == m5[3]["epoch"]               # a partial first bucket is dropped


def data(seeds, drift, regime, n_h1=9000):
    out = {}
    for sym, seed in zip(("R_25", "R_50", "R_75"), seeds):
        out[sym] = {"H1": series(n_h1, seed, 3600, drift, regime=regime), "H4": series(2200, seed + 100, 14400, drift * 4, regime=max(1, regime // 4) if regime else 0),
                    "M5": series(30000, seed + 200, 300, drift / 4, regime=regime * 6 if regime else 0)}
    return out


def test_noise_has_no_edge_and_trends_are_found():
    old = XO.MIN_VAL_TRADES
    XO.MIN_VAL_TRADES = 30
    try:
        noise = XO.run_study(data((1, 2, 3), 0.0, 0), "noise")
        assert noise["verdict"].startswith("No configuration")
        trend = XO.run_study(data((11, 12, 13), 0.25, 600, 60000), "trend")
        g = trend["configs"]["A_H1"]["groups"]["POOLED_R"]
        assert g["stage1"]["dev"]["avg_r"] > 0 and g["stage1"]["val"]["avg_r"] > 0
        assert g["stage1"]["dev"]["ci95"][0] > 0 and g["stage1"]["val"]["ci95"][0] > 0
    finally:
        XO.MIN_VAL_TRADES = old


def test_stage_one_has_no_stops_and_stage_two_is_chosen_on_development_only():
    res = XO.run_study(data((21, 22, 23), 0.2, 150), "stage2")
    assert "M1" in " ".join(res["missing"].values())                                  # M1 candles were not supplied: reported, not guessed
    g = res["configs"]["B_M5"]["groups"]["POOLED_R"]
    s2 = g["stage2"]
    assert abs(s2["grid"]["dev"]["None|None"]["avg_r"] - g["stage1"]["dev"]["avg_r"]) < 1e-12       # the grid's base cell is the plain crossover system
    assert abs(s2["grid"]["val"]["None|None"]["avg_r"] - g["stage1"]["val"]["avg_r"]) < 1e-12
    best = max((v["avg_r"], k) for k, v in s2["grid"]["dev"].items() if v.get("n", 0) >= XO.MIN_TRADES_FOR_STAGE2 and k != "None|None")[1]
    assert s2["chosen"] == best and abs(s2["chosen_val"]["avg_r"] - s2["grid"]["val"][best]["avg_r"]) < 1e-12
    assert set(g["baseline"]) == {"dev", "val"} and g["excursions"]["dev"]["winners"]["n"] > 0
    again = XO.run_study(data((21, 22, 23), 0.2, 150), "stage2")
    assert again["configs"] == res["configs"]                                            # reproducible


def test_loading_candles_on_demand_gives_the_same_study():
    class Lazy:
        def __init__(self, d): self.d, self.loads = d, 0
        def get(self, name):
            self.loads += 1
            return self.d.get(name)
    eager = data((21, 22, 23), 0.2, 150)
    lazy = {k: Lazy(v) for k, v in eager.items()}
    a, b = XO.run_study(eager, "lazy"), XO.run_study(lazy, "lazy")
    assert a["configs"] == b["configs"] and a["missing"] == b["missing"]
    assert all(v.loads > 0 for v in lazy.values()) and "B_M15" in b["configs"]      # M15 was derived from M5 through the loader


def test_trades_stay_inside_their_segment():
    bars = series(6000, 9, 300, drift=0.1, regime=200)
    d = XO.build_trades(bars, 10, 21, 300)
    bounds = {"dev": (300, 3500), "val": (3500, 4700)}
    for t in d["trades"]:
        seg = XO.in_segment(t, bounds)
        if seg:
            lo, hi = bounds[seg]
            assert lo <= t["ent"] and t["ex"] < hi
    assert any(XO.in_segment(t, bounds) is None for t in d["trades"])                    # crossing trades are dropped, not clipped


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
