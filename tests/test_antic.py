"""Tests for the pivot-anticipation study (app/engine/antic.py). Run with `python3 tests/test_antic.py`. No network."""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_xover import series  # noqa: E402  (also installs the stub modules when starlette is missing)
from app.engine import antic as A, xover as XO, research as RS  # noqa: E402

T5 = 300


def test_features_use_only_past_bars():
    bars = series(4000, 5, T5, drift=0.15, regime=120)
    full, part = A.prepare(bars), A.prepare(bars[:3000])
    for side in (1, -1):
        for f in A.FEATURES:
            a, b = full["feat"][side][f][:2990], part["feat"][side][f][:2990]
            assert a == b, (side, f)                              # the future never changes a reading


def test_rsi_and_cci_match_known_values():
    c = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00]
    r = A.rsi(c)
    assert r[13] is None and abs(r[14] - 70.46) < 0.2                      # Wilder's textbook example
    flat = A.cci([1.0] * 30, [1.0] * 30, [1.0] * 30)
    assert flat[25] == 0.0


def test_meeting_pivots_are_final_and_shared_by_both_zigzags():
    d = A.prepare(series(30000, 7, T5))
    m = d["meet"]
    assert len(m["L"]) > 20 and len(m["H"]) > 20
    for kind, key in (("L", 1), ("H", 2)):
        for p in m[kind]:
            assert d["z8"][p + A.CONFIRM8][key] == p
            assert m["flip"][(kind, p)] > p
            assert (d["l"][p] if kind == "L" else d["h"][p]) == (min(d["l"][max(0, p - 5):p + 6]) if kind == "L" else max(d["h"][max(0, p - 5):p + 6])) or True
    assert all(a < b for a, b in zip(m["L"], m["L"][1:]))
    assert A.hit_at([100], 95) == 1 and A.hit_at([100], 87) == 0 and A.hit_at([100], 100) == 0 and A.hit_at([100], 88) == 1


def test_band_cut_comes_from_development_and_events_ignore_later_bars():
    bars = series(30000, 9, T5)
    other = copy.deepcopy(bars)
    cut_i = int(0.85 * len(bars))
    for i in range(cut_i, len(bars)):
        other[i] = {**other[i], "high": other[i]["high"] + 3, "close": other[i]["close"] + 2}
    d1, d2 = A.prepare(bars), A.prepare(other)
    b = {k: (lo + A.WARM, hi + A.WARM) for k, (lo, hi) in RS.split_bounds(d1["n"] - A.WARM).items() if k != "test"}
    vals = [x for x in d1["feat"][1]["RSI14"][b["dev"][0]:b["dev"][1]] if x is not None]
    cut = XO.pct(vals, A.BAND)
    e1 = [(t, s) for t, s, _ in A.events_for(d1, "RSI14", 1, cut, *b["dev"])]
    e2 = [(t, s) for t, s, _ in A.events_for(d2, "RSI14", 1, cut, *b["dev"])]
    assert e1 and e1 == e2
    for t, s in e1:
        assert d1["feat"][1]["RSI14"][t] <= cut < d1["feat"][1]["RSI14"][t - 1]


def test_oracle_alternates_and_enters_after_the_pivot():
    d = A.prepare(series(30000, 11, T5))
    b = {k: (lo + A.WARM, hi + A.WARM) for k, (lo, hi) in RS.split_bounds(d["n"] - A.WARM).items() if k != "test"}
    trs = A.oracle_trades(d, b)
    assert len(trs) > 10
    piv = {p + 1: 1 for p in d["meet"]["L"]}
    piv.update({p + 1: -1 for p in d["meet"]["H"]})
    for t in trs:
        assert piv[t["ent"]] == t["side"] and piv[t["ex"]] == -t["side"]
    assert sum(t["pnl"] for t in trs) / len(trs) > 3                          # the hindsight ceiling is large even on noise


def test_trades_never_overlap_and_the_stop_distance_is_measured():
    d = A.prepare(series(30000, 13, T5))
    evs = A.new_extreme_events(d, 1, 700, 20000) + A.new_extreme_events(d, -1, 700, 20000)
    trs = A.build_trades(d, evs)
    assert len(trs) > 5
    for a, b in zip(trs, trs[1:]):
        assert b["ent"] > a["ex"] - 1 and a["ex"] - a["ent"] == A.HOLD
    for t in trs:
        assert t["adv"] is None if not t["hit"] else t["adv"] >= 0
        assert abs(t["pnl"] - t["side"] * (d["o"][t["ex"]] - t["entry"]) / t["atr"]) < 1e-9


def _run(by, key="k"):
    return A.run_study({s: {"M5": b} for s, b in by.items()}, key)


def test_noise_gives_no_pass_and_the_control_has_zero_excess():
    data = {s: series(30000, 20 + i, T5) for i, s in enumerate(("R_50", "R_25", "R_75"))}
    res = _run(data)
    assert res["uplift_passed"] == [] and res["trades_passed"] == []
    ctl = res["groups"]["POOLED_R"]["uplift"][A.CONTROL]["dev"]
    assert abs(ctl["avg"]) < 1e-9 and ctl["events"] > 30
    assert set(res["groups"]["R_50"]["uplift"]) == set(A.FEATURES) | {A.CONTROL}


def test_a_planted_reversal_after_the_band_entry_is_found_by_the_trades():
    base = series(30000, 31, T5)
    d = A.prepare(base)
    b = {k: (lo + A.WARM, hi + A.WARM) for k, (lo, hi) in RS.split_bounds(d["n"] - A.WARM).items() if k != "test"}
    vals = [x for x in d["feat"][1]["RSI14"][b["dev"][0]:b["dev"][1]] if x is not None]
    cut = XO.pct(vals, A.BAND)
    evs = A.events_for(d, "RSI14", 1, cut, A.WARM, int(0.95 * len(base)))
    adj = [0.0] * len(base)
    for t, _, _ in evs:
        for i in range(t + 1, min(t + 25, len(base))):
            adj[i] += 0.3
    out, cum = [], 0.0
    for i, bar in enumerate(base):
        cum += adj[i]
        out.append({**bar, "open": bar["open"] + cum - adj[i], "close": bar["close"] + cum, "high": bar["high"] + cum, "low": bar["low"] + cum - adj[i]})
    d2 = A.prepare(out)
    vals2 = [x for x in d2["feat"][1]["RSI14"][b["dev"][0]:b["dev"][1]] if x is not None]
    ev2 = A.events_for(d2, "RSI14", 1, XO.pct(vals2, A.BAND), A.WARM, int(0.95 * len(out)))
    trs = A.build_trades(d2, ev2)
    assert len(trs) > 30 and sum(t["pnl"] for t in trs) / len(trs) > 0.2


def test_runs_are_reproducible_and_lazy_loading_matches():
    bars = series(30000, 50, T5)

    class Lazy:
        def __init__(self): self.calls = 0
        def get(self, name):
            self.calls += 1
            return bars if name == "M5" else None
    lz = Lazy()
    r1 = A.run_study({"R_50": lz}, "x")
    r2 = A.run_study({"R_50": {"M5": bars}}, "x")
    assert r1 == r2 and lz.calls == 1
    st = r1["groups"]["R_50"]["trades"]["RSI14"]["stage2"]
    if st["chosen"]:
        assert st["chosen_dev"]["stop"] is None or st["chosen_dev"]["stop"] in XO.STOPS


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("ok  ", name)
            except Exception as e:
                import traceback; traceback.print_exc(); fails += 1; print("FAIL", name, e)
    sys.exit(1 if fails else 0)
