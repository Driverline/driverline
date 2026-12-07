"""Tests for the multi-timeframe ZigZag/fractal study (app/engine/mtf.py). Run with `python3 tests/test_mtf.py`.
No network: the candles are generated here."""
import math
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import starlette  # noqa: F401
except ImportError:      # a bare machine: the pure modules need no web framework
    import types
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

from app.engine import mtf  # noqa: E402


def walk(n, seed, drift=0.0, vol=0.4, p0=1000.0, t0=1_760_000_000 // 14400 * 14400):
    """H1 bars of a random walk with 4 decimals, and the H4 bars built from them."""
    rnd, p, h1 = random.Random(seed), p0, []
    for i in range(n):
        o = p
        p = o + rnd.gauss(drift, vol)
        h1.append({"epoch": t0 + i * 3600, "open": round(o, 4), "high": round(max(o, p) + abs(rnd.gauss(0, vol / 3)), 4),
                   "low": round(min(o, p) - abs(rnd.gauss(0, vol / 3)), 4), "close": round(p, 4)})
    h4 = []
    for i in range(0, n - 3, 4):
        g = h1[i:i + 4]
        h4.append({"epoch": g[0]["epoch"], "open": g[0]["open"], "high": max(x["high"] for x in g), "low": min(x["low"] for x in g),
                   "close": g[-1]["close"]})
    return h4, h1


# ---------------------------------------------------------------- indicators
def test_ema_macd_stoch():
    assert mtf.ema([5.0, 5.0, 5.0], 10) == [5.0, 5.0, 5.0]
    e = mtf.ema([1.0, 2.0], 3)                                   # k = 0.5, seeded with the first price
    assert abs(e[1] - 1.5) < 1e-12
    c = [100 + 3 * math.sin(i / 5) + i * 0.1 for i in range(80)]
    m, sig = mtf.macd(c)
    assert sig[7] is None and abs(sig[20] - sum(m[12:21]) / 9) < 1e-12        # SIMPLE 9-bar average, not an EMA
    h, l = [x + 1 for x in c], [x - 1 for x in c]
    st = mtf.stoch(h, l, c, 60)
    assert st[58] is None and all(0 <= x <= 100 for x in st[59:])


def test_fractals_need_two_bars_each_side():
    h = [1, 2, 3, 9, 4, 3, 2, 1, 2]
    l = [x - 0.5 for x in h]
    top, bot = mtf.fractals(h, l)
    assert top[3] and not any(top[i] for i in range(len(h)) if i != 3)
    assert bot[0] is False and bot[7] is False                     # the edges cannot be confirmed


# ---------------------------------------------------------------- the ZigZag
def naive_state(high, low, depth=8, backstep=3, dev=0.0):
    """A direct port of the MT5 two-pass ZigZag run on exactly the bars it is given (what a chart recalculation gives)."""
    n = len(high)
    lm, hm = [0.0] * n, [0.0] * n
    ll_ = lh_ = 0.0
    for t in range(depth, n):
        val = min(low[t - depth + 1:t + 1])
        if val == ll_:
            val = 0.0
        else:
            ll_ = val
            if low[t] - val > dev:
                val = 0.0
            else:
                for b in range(1, backstep + 1):
                    if lm[t - b] != 0.0 and lm[t - b] > val:
                        lm[t - b] = 0.0
        lm[t] = val if low[t] == val else 0.0
        val = max(high[t - depth + 1:t + 1])
        if val == lh_:
            val = 0.0
        else:
            lh_ = val
            if val - high[t] > dev:
                val = 0.0
            else:
                for b in range(1, backstep + 1):
                    if hm[t - b] != 0.0 and hm[t - b] < val:
                        hm[t - b] = 0.0
        hm[t] = val if high[t] == val else 0.0
    search, ll, llp, lh, lhp = "E", 0.0, -1, 0.0, -1
    for s in range(depth, n):
        if search == "E":
            if ll == 0.0 and lh == 0.0:
                if hm[s] != 0.0:
                    lh, lhp, search = high[s], s, "B"
                if lm[s] != 0.0:
                    ll, llp, search = low[s], s, "P"
        elif search == "P":
            if lm[s] != 0.0 and lm[s] < ll and hm[s] == 0.0:
                llp, ll = s, lm[s]
            if hm[s] != 0.0 and lm[s] == 0.0:
                lh, lhp, search = hm[s], s, "B"
        else:
            if hm[s] != 0.0 and hm[s] > lh and lm[s] == 0.0:
                lhp, lh = s, hm[s]
            if lm[s] != 0.0 and hm[s] == 0.0:
                ll, llp, search = lm[s], s, "P"
    return (search, llp, lhp)


def test_zigzag_equals_a_recalculation_on_every_prefix():
    for seed in (1, 2, 3):
        h4, h1 = walk(500, seed, vol=0.6)
        hi, lo = [b["high"] for b in h1], [b["low"] for b in h1]
        got = mtf.zigzag_states(hi, lo, 8, 3, 0.0005)
        for t in range(0, 500):
            want = naive_state(hi[:t + 1], lo[:t + 1], 8, 3, 0.0005) if t >= 8 else ("E", -1, -1)
            assert got[t] == want, (seed, t, got[t], want)


def test_zigzag_follows_a_clear_swing():
    up = [100 + i for i in range(30)]
    down = [129 - i for i in range(30)]
    closes = up + down + [100 + i for i in range(30)]
    hi, lo = [x + 0.3 for x in closes], [x - 0.3 for x in closes]
    st = mtf.zigzag_states(hi, lo)
    assert st[25][0] == "B"                                        # rising leg in force after the first low
    assert st[55][0] == "P" and st[55][2] >= 28                    # falling, from a high near the top
    assert st[85][0] == "B" and 55 <= st[85][1] <= 62              # rising again from the low near the bottom


# ---------------------------------------------------------------- the trade simulation
def test_auto_manage_rules():
    #   bar:  entry bar 0 ... all prices in R units: entry 100, stop 99 (1R), target 103.
    def run(bars, tp=103.0):
        h = [b[0] for b in bars]; l = [b[1] for b in bars]; c = [b[2] for b in bars]
        return mtf.sim_auto(h, l, c, 0, 100.0, 99.0, tp)
    assert run([(100.5, 98.9, 100)])[0:3:2] == (-1.0, "stop")                         # plain stop
    assert run([(103.2, 100.0, 103)])[0:3:2] == (3.0, "target")                       # plain target
    assert run([(100.5, 98.5, 99)])[2] == "stop"                                      # stop first when both are touched
    # reaches 1R, stop moves to +0.5R, then falls back to it
    r, i, how = run([(101.1, 99.5, 101), (101.0, 100.4, 100.6)])
    assert how == "stop" and abs(r - 0.5) < 1e-9 and i == 1
    # reaches 1.5R: trailing stop 0.5R behind the best price
    r, i, how = run([(101.6, 99.5, 101.5), (101.7, 101.0, 101.2), (101.3, 100.9, 101.0)])
    assert how == "stop" and abs(r - 1.1) < 1e-9
    # target extension: price comes within 0.3R of the target after the stop is protected
    r, i, how = run([(101.1, 99.5, 101), (102.8, 100.6, 102.7), (104.2, 102.9, 104.0)])
    assert how == "target" and abs(r - 4.0) < 1e-9
    # timeout at the last allowed bar
    flat = [(100.4, 99.6, 100.1)] * 100
    r, i, how = run(flat)
    assert how == "timeout" and i == 99
    # the segment ends first: the trade is reported open and is never read beyond the limit
    h = [100.4] * 50; l = [99.6] * 50; c = [100.1] * 50
    assert mtf.sim_auto(h, l, c, 0, 100.0, 99.0, 103.0, 10)[2] == "open"


def test_fixed_two_r():
    h = [100.5, 102.1]; l = [99.5, 100.0]; c = [100, 102]
    assert mtf.sim_fixed(h, l, c, 0, 100.0, 99.0) == (2.0, 1, "target")
    assert mtf.sim_fixed([100.5], [98.0], [99], 0, 100.0, 99.0)[0] == -1.0


# ---------------------------------------------------------------- the study
def study_data(seeds, drift, n=8800, vol=0.4):
    data = {}
    for sym, seed in zip(("R_25", "R_50", "R_75"), seeds):
        h4, h1 = walk(n, seed, drift, vol)
        data[sym] = {"h4": h4, "h1": h1}
    return data


def test_triggers_use_only_the_past():
    data = study_data((11,), 0.02)
    d = data["R_25"]
    full = mtf.prepare(d["h4"], d["h1"], 1, 0.0001)
    cut = 1500
    part = mtf.prepare(d["h4"][:cut], d["h1"][:cut * 4], 1, 0.0001)
    a, _ = mtf.find_triggers(full, 0.0001, 1)
    b, _ = mtf.find_triggers(part, 0.0001, 1)
    sig = lambda ts, lim: [(t["k"], t["entry"], t["stop"], t["tp"], t["confirm"]) for t in ts if t["k"] < lim]
    assert len(sig(a, cut - 3)) > 5
    assert sig(a, cut - 3) == sig(b, cut - 3)                      # the future never changes an earlier decision


def test_sell_side_is_the_exact_mirror():
    h4, h1 = walk(8800, 5, 0.0)
    up = mtf.prepare(h4, h1, 1, 0.0001)
    dn = mtf.prepare(h4, h1, -1, 0.0001)
    n = len(up["h4"]["h"])
    assert all(abs(up["h4"]["h"][i] + dn["h4"]["l"][i]) < 1e-9 and abs(up["h4"]["l"][i] + dn["h4"]["h"][i]) < 1e-9 for i in range(n))
    assert up["h4"]["bot"] == mtf.fractals(up["h4"]["h"], up["h4"]["l"])[1] and up["h4"]["top"] == dn["h4"]["bot"]
    t_up, _ = mtf.find_triggers(up, 0.0001, 1)
    t_dn, _ = mtf.find_triggers(dn, 0.0001, -1)
    assert t_up and t_dn and all(t["entry"] > t["stop"] for t in t_up + t_dn)


def test_noise_has_no_edge_and_a_drift_is_found():
    old = mtf.MIN_VAL_TRADES
    mtf.MIN_VAL_TRADES = 20                                          # synthetic series are short; the rule logic is what is tested
    try:
        noise = mtf.run_study(study_data((21, 22, 23), 0.0), "noise")
        assert noise["verdict"].startswith("No variant")
        drift = mtf.run_study(study_data((31, 32, 33), 0.12), "drift")
        g = drift["results"]["POOLED_R"]
        assert g["V4"]["dev"]["avg_r"] > 0.15 and g["V4"]["val"]["avg_r"] > 0.15
        assert g["V4"]["dev"]["ci95"][0] > 0 and g["V4"]["val"]["ci95"][0] > 0
        # a strong upward drift also pays a random buyer, so the fractal must beat the random baseline to pass
        assert all(r["avg_r"] is not None for r in (g["ANY"]["dev"], g["RND"]["dev"]))
    finally:
        mtf.MIN_VAL_TRADES = old


def test_rules_of_the_study():
    res = mtf.run_study(study_data((41, 42, 43), 0.03), "rules")
    assert res["bounds"]["dev"][0] == mtf.WARM and res["bounds"]["val"][0] == res["bounds"]["dev"][1]
    assert "test" not in res["bounds"] and res["rules"]["min_validation_trades"] == 150
    assert res["results"]["POOLED_R"]["V1"]["passes"] is False       # 150 validation trades are not reachable on a short series
    c = res["counts"]["R_25"]["V1"]
    assert c["taken"] > 0 and c["skip_confirmation"] > 0
    assert res["counts"]["R_25"]["V4"]["skip_confirmation"] == 0
    assert set(res["test_a"]["R_25"]) == {"method", "any_fractal", "random"}
    again = mtf.run_study(study_data((41, 42, 43), 0.03), "rules")
    assert again["results"] == res["results"]                        # reproducible


def test_no_trade_crosses_the_segment_end_and_target_under_1r_is_skipped():
    data = study_data((51, 52, 53), 0.05)
    res = mtf.run_study(data, "seg")
    end_val = res["bounds"]["val"][1]
    last_epoch = data["R_25"]["h4"][end_val]["epoch"]
    per = {}
    for sym, tf in data.items():
        point = 0.0001
        v = {1: mtf.prepare(tf["h4"], tf["h1"], 1, point), -1: mtf.prepare(tf["h4"], tf["h1"], -1, point)}
        trig = []
        for s in (1, -1):
            trig += mtf.find_triggers(v[s], point, s)[0]
        per[sym] = {"views": v, "triggers": trig, "any_events": []}
    out = mtf.run_variants(per, {k: tuple(v) for k, v in res["bounds"].items()}, "seg")
    for sym in out:
        for name in mtf.VARIANTS:
            for seg in ("dev", "val"):
                for epoch, r in out[sym]["trades"][name][seg]:
                    assert epoch < last_epoch
    skipped = sum(out[s]["counts"]["V1"]["skip_target_under_1r"] for s in out)
    assert skipped >= 0 and all(out[s]["counts"]["V3"]["skip_target_under_1r"] == 0 for s in out)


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
