"""Tests for the ZigZag/EMA meeting study (app/engine/meet.py). Run with `python3 tests/test_meet.py`. No network."""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_xover import series  # noqa: E402  (also installs the stub modules when starlette is missing)
from app.engine import meet as ME, xover as XO, research as RS  # noqa: E402

T5 = 300


def test_signals_are_causal():
    bars = series(4000, 5, T5, drift=0.15, regime=120)
    full = ME.prepare(bars)
    cut = 3000
    part = ME.prepare(bars[:cut])
    for flt in ME.FILTERS:
        a = [x for x in ME.signals(full, flt) if x[0] < cut - 5]
        b = [x for x in ME.signals(part, flt) if x[0] < cut - 5]
        assert a == b, flt                                    # the future never changes an earlier decision


def test_filters_are_nested_and_meeting_needs_both_zigzags():
    d = ME.prepare(series(5000, 7, T5, drift=0.15, regime=150))
    n = {f: len(ME.signals(d, f)) for f in ME.FILTERS}
    assert n["ALL"] >= n["Z8"] >= n["MEET3"] >= n["MEET0"]
    assert n["ALL"] >= n["Z150"] >= n["MEET3"]
    for t, s, pv in ME.signals(d, "MEET0"):
        p8, p150 = ME.pivot_pos(d["z8"][t], s), ME.pivot_pos(d["z150"][t], s)
        assert p8 == p150 == pv and 0 <= t - pv <= ME.WINDOW


def test_e1_flips_and_e2_exits_on_the_opposite_cross():
    d = ME.prepare(series(6000, 9, T5, drift=0.15, regime=150))
    sg = ME.signals(d, "Z8")
    e1 = ME.build_trades(d, sg, "E1")
    assert len(e1) > 5
    for a, b in zip(e1, e1[1:]):
        assert a["side"] != b["side"] and a["ex"] == b["ent"]
    for t in e1:
        assert t["entry"] == d["o"][t["ent"]] and t["ent"] == t["t"] + 1 and t["ex"] > t["ent"]
        assert abs(t["pnl"] - t["side"] * (d["o"][t["ex"]] - t["entry"]) / t["atr"]) < 1e-9
    e2 = ME.build_trades(d, sg, "E2")
    crosses = {t: s for t, s in d["cross"]}
    for t in e2:
        assert crosses[t["ex"] - 1] == -t["side"]             # leaves on the opposite EMA cross
    for a, b in zip(e2, e2[1:]):
        assert a["ex"] <= b["ent"]


def test_pivot_stop_is_beyond_the_pivot_extreme():
    d = ME.prepare(series(6000, 11, T5, drift=0.15, regime=150))
    trs = ME.build_trades(d, ME.signals(d, "MEET3"), "E1")
    trs = [t for t in trs if t["struct"]]
    assert trs
    for t in trs:
        for buf, st in t["struct"].items():
            if st:
                assert st["r_atr"] > 0
        assert ME.struct_pnl(t, 0.0, None) is None or isinstance(ME.struct_pnl(t, 0.0, None), float)


def _run(bars_by_sym, key="k"):
    return ME.run_study({s: {"M5": b} for s, b in bars_by_sym.items()}, key)


def test_noise_has_no_edge_and_a_report_is_produced():
    data = {s: series(30000, 20 + i, T5) for i, s in enumerate(("R_50", "R_25", "R_75"))}
    res = _run(data)
    assert set(res["groups"]) >= {"R_50", "R_25", "POOLED_R"}
    assert res["passed"] == [] and "does not meet" in res["verdict"]
    cell = res["groups"]["POOLED_R"]["MEET0|E1"]
    assert cell["stage1"]["dev"].get("n", 0) > 0
    assert "stage2" in cell and "observation" not in cell
    assert res["observation"]["R_50"]["zz150_pivots"] > 0


def test_a_planted_trend_after_the_meeting_is_found():
    """Plant a drift that starts right after each meeting buy and each meeting sell: the study must see it."""
    base = series(30000, 31, T5)
    d = ME.prepare(base)
    sg = ME.signals(d, "MEET3")
    assert len(sg) > 40
    bars = copy.deepcopy(base)
    shift = 0.0
    adj = [0.0] * len(bars)
    for (t, s, _), nxt in zip(sg, sg[1:] + [(len(bars) - 3, 0, 0)]):
        for i in range(t + 1, min(nxt[0] + 1, len(bars))):
            adj[i] = s * 0.25
    out, cum = [], 0.0
    for i, b in enumerate(base):
        cum += adj[i]
        out.append({**b, "open": b["open"] + cum - adj[i], "close": b["close"] + cum,
                    "high": b["high"] + cum, "low": b["low"] + cum - adj[i]})
    d2 = ME.prepare(out)
    trs = ME.build_trades(d2, ME.signals(d2, "MEET3"), "E1")
    assert trs and sum(t["pnl"] for t in trs) / len(trs) > 0.3


def test_stage2_chosen_on_development_only_and_reproducible():
    data = {s: series(30000, 40 + i, T5) for i, s in enumerate(("R_50", "R_25"))}
    a, b = _run(data, "same"), _run(data, "same")
    assert a == b
    st = a["groups"]["R_50"]["MEET0|E1"]["stage2"]
    if st["chosen"]:
        assert st["chosen_dev"]["avg_r"] == max(v["avg_r"] for k, v in st["grid"]["dev"].items()
                                                if v.get("n", 0) >= ME.MIN_TRADES_FOR_STAGE2 and k != "None|None")


def test_trades_stay_inside_their_segment_and_lazy_loading_matches():
    bars = series(30000, 50, T5)

    class Lazy:
        def __init__(self): self.calls = 0
        def get(self, name):
            self.calls += 1
            return bars if name == "M5" else None
    lz = Lazy()
    r1 = ME.run_study({"R_50": lz}, "x")
    r2 = ME.run_study({"R_50": {"M5": bars}}, "x")
    assert r1 == r2 and lz.calls == 1
    d = ME.prepare(bars)
    b = {k: (lo + ME.WARM, hi + ME.WARM) for k, (lo, hi) in RS.split_bounds(d["n"] - ME.WARM).items() if k != "test"}
    for flt in ("MEET3", "Z8"):
        for t in ME.build_trades(d, ME.signals(d, flt), "E1"):
            seg = XO.in_segment(t, b)
            if seg:
                lo, hi = b[seg]
                assert lo <= t["ent"] and t["ex"] < hi


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("ok  ", name)
            except Exception as e:
                import traceback; traceback.print_exc(); fails += 1; print("FAIL", name, e)
    sys.exit(1 if fails else 0)
