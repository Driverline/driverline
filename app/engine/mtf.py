"""Pre-registered study of the owner's multi-timeframe ZigZag / fractal method (spec: project doc MTF_ZIGZAG_FRACTAL_SPEC.md,
docs/MTF_STUDY.md). Research only: nothing here produces a signal for members.

Method, buy side (the sell side is the exact mirror, computed by negating prices):
  1. H1 ZigZag(8,5,3): the latest vertex is a high that follows a low, so the rising ("blue") leg is in force.
  2. An H4 bottom fractal is confirmed (two bars after its low bar) and its low lies within one H4 bar of that H1 low.
  3. Entry at the open of the next H4 bar. Stop one point below the fractal low. 1R = entry minus stop.
  4. Confirmation (a state at the trigger bar): H4 EMA50 above EMA150 and MACD(12,26,9) above zero.
  5. Target = the most recent confirmed H4 top fractal above the entry. If it is closer than 1R the trade is skipped.
     Auto Manage: break-even after 1R locking 0.5R, trailing stop from 1.5R at 0.5R distance, trailing take-profit
     (extend by 1R) once the stop is protected and price comes within 0.3R of the target. Maximum 100 H4 bars.

Every indicator uses only bars up to the decision bar. The ZigZag is evaluated causally (prefix semantics), so the
newest leg is provisional exactly as it is on a live chart.

Evidence rules (fixed before any result was seen): chronological 60/20/20 split of the bars after a warm-up; this module
evaluates development and validation only (the untouched test is not touched here); a trade must finish inside its own
segment; one position at a time per symbol; 95% block-bootstrap interval of the average R above zero in BOTH segments,
Holm-adjusted one-sided p below 0.05 in both, at least 150 validation trades, and an average R above the two baselines
(any H4 bottom fractal, and random bars with the same stop distance) in both segments."""
import bisect
import random

from . import research as RS

H1, H4, D1 = 3600, 14400, 86400
WARM = 300                       # H4 bars skipped so that EMA150 has settled
MAX_HOLD = 100
AUTO = {"be_at": 1.0, "be_lock": 0.5, "trail_at": 1.5, "trail_dist": 0.5, "tp_near": 0.3, "tp_ext": 1.0}
COST_R = 0.05
MIN_VAL_TRADES = 150
TARGET_LOOKBACK = 300
VARIANTS = {"V1": {"confirm": True, "exit": "auto"}, "V2": {"confirm": False, "exit": "auto"},
            "V3": {"confirm": True, "exit": "fixed2"}, "V4": {"confirm": False, "exit": "fixed2"}}
DESCRIPTIONS = {"V1": "confirmed, target = previous swing high with Auto Manage (skip if target < 1R)",
                "V2": "no confirmation, target = previous swing high with Auto Manage (skip if target < 1R)",
                "V3": "confirmed, fixed 2R target", "V4": "no confirmation, fixed 2R target"}
POOL = ("R_25", "R_50", "R_75")
SYMBOLS = POOL + ("stpRNG",)


# ---------------------------------------------------------------- indicators (MT5 definitions)
def ema(vals: list, n: int) -> list:
    k, out = 2.0 / (n + 1), [vals[0]]
    for v in vals[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def macd(close: list):
    """MACD line (EMA12 - EMA26) and its signal line, which in MT5 is a SIMPLE 9-bar average of the MACD line."""
    m = [a - b for a, b in zip(ema(close, 12), ema(close, 26))]
    sig = [None if i < 8 else sum(m[i - 8:i + 1]) / 9 for i in range(len(m))]
    return m, sig


def stoch(high: list, low: list, close: list, n: int = 60) -> list:
    out = []
    for i in range(len(close)):
        if i < n - 1:
            out.append(None)
            continue
        hh, ll = max(high[i - n + 1:i + 1]), min(low[i - n + 1:i + 1])
        out.append(100.0 * (close[i] - ll) / (hh - ll) if hh > ll else 50.0)
    return out


def fractals(high: list, low: list):
    """Standard 5-bar fractals. A fractal at bar f is only KNOWN once bar f+2 has closed."""
    n = len(high)
    top, bot = [False] * n, [False] * n
    for f in range(2, n - 2):
        if high[f] > max(high[f - 2], high[f - 1], high[f + 1], high[f + 2]):
            top[f] = True
        if low[f] < min(low[f - 2], low[f - 1], low[f + 1], low[f + 2]):
            bot[f] = True
    return top, bot


def zigzag_states(high: list, low: list, depth: int = 8, backstep: int = 3, dev: float = 0.0) -> list:
    """The MT5 standard ZigZag, evaluated causally. Result[t] = (search, low_pos, high_pos) as the indicator would show
    it on a chart whose newest bar is t: search 'B' means the latest vertex is a high (the line is rising from the
    low at low_pos), 'P' means the latest vertex is a low (falling from the high at high_pos), 'E' means undecided.
    Candidate marks can still be cancelled by the next `backstep` bars, so the final pass is committed up to
    t - backstep and replayed over the last few bars, which is exactly what a recalculation on bar t would give."""
    n = len(high)
    lowmap, highmap = [0.0] * n, [0.0] * n
    last_low = last_high = 0.0
    committed = ("E", 0.0, -1, 0.0, -1)          # search, last_low, last_low_pos, last_high, last_high_pos
    done = depth - 1                             # bars processed by the final pass
    out = [("E", -1, -1)] * n

    def step(st, s):
        search, ll, llp, lh, lhp = st
        lm, hm = lowmap[s], highmap[s]
        if search == "E":
            if ll == 0.0 and lh == 0.0:
                if hm != 0.0:
                    lh, lhp, search = high[s], s, "B"
                if lm != 0.0:
                    ll, llp, search = low[s], s, "P"
        elif search == "P":
            if lm != 0.0 and lm < ll and hm == 0.0:
                llp, ll = s, lm
            if hm != 0.0 and lm == 0.0:
                lh, lhp, search = hm, s, "B"
        else:
            if hm != 0.0 and hm > lh and lm == 0.0:
                lhp, lh = s, hm
            if lm != 0.0 and hm == 0.0:
                ll, llp, search = lm, s, "P"
        return (search, ll, llp, lh, lhp)

    for t in range(depth, n):
        val = min(low[t - depth + 1:t + 1])
        if val == last_low:
            val = 0.0
        else:
            last_low = val
            if low[t] - val > dev:
                val = 0.0
            else:
                for back in range(1, backstep + 1):
                    res = lowmap[t - back]
                    if res != 0.0 and res > val:
                        lowmap[t - back] = 0.0
        lowmap[t] = val if low[t] == val else 0.0
        val = max(high[t - depth + 1:t + 1])
        if val == last_high:
            val = 0.0
        else:
            last_high = val
            if val - high[t] > dev:
                val = 0.0
            else:
                for back in range(1, backstep + 1):
                    res = highmap[t - back]
                    if res != 0.0 and res < val:
                        highmap[t - back] = 0.0
        highmap[t] = val if high[t] == val else 0.0
        final = t - backstep                      # entries up to here can no longer change
        while done < final:
            done += 1
            committed = step(committed, done)
        st = committed
        for s in range(max(done + 1, depth), t + 1):
            st = step(st, s)
        out[t] = (st[0], st[2], st[4])
    return out


# ---------------------------------------------------------------- simulation
def sim_auto(h: list, l: list, c: list, i0: int, entry: float, stop: float, tp: float, limit: int = None):
    """Stop first when both are touched in one bar. Levels set after a bar apply from the next bar. Bars at or after
    `limit` (the end of the segment) are never read; a trade still open there comes back as 'open' and is dropped."""
    R = entry - stop
    S, T, best, be = stop, tp, entry, False
    limit = len(c) if limit is None else min(limit, len(c))
    end = min(i0 + MAX_HOLD, limit) - 1
    for i in range(i0, end + 1):
        if l[i] <= S:
            return (S - entry) / R, i, "stop"
        if h[i] >= T:
            return (T - entry) / R, i, "target"
        best = max(best, h[i])
        if not be and best >= entry + AUTO["be_at"] * R:
            S, be = max(S, entry + AUTO["be_lock"] * R), True
        if best >= entry + AUTO["trail_at"] * R:
            S = max(S, best - AUTO["trail_dist"] * R)
        if S >= entry:
            while h[i] >= T - AUTO["tp_near"] * R:
                T += AUTO["tp_ext"] * R
    return (c[end] - entry) / R, end, ("timeout" if end == i0 + MAX_HOLD - 1 else "open")


def sim_fixed(h: list, l: list, c: list, i0: int, entry: float, stop: float, rr: float = 2.0, limit: int = None):
    R = entry - stop
    T = entry + rr * R
    limit = len(c) if limit is None else min(limit, len(c))
    end = min(i0 + MAX_HOLD, limit) - 1
    for i in range(i0, end + 1):
        if l[i] <= stop:
            return -1.0, i, "stop"
        if h[i] >= T:
            return rr, i, "target"
    return (c[end] - entry) / R, end, ("timeout" if end == i0 + MAX_HOLD - 1 else "open")


def reaches_1r(h: list, l: list, i0: int, entry: float, stop: float, limit: int = None):
    """True / False, or None when the segment ends before either happens."""
    R = entry - stop
    limit = len(h) if limit is None else min(limit, len(h))
    for i in range(i0, min(i0 + MAX_HOLD, limit)):
        if l[i] <= stop:
            return False
        if h[i] >= entry + R:
            return True
    return False if limit >= i0 + MAX_HOLD else None


# ---------------------------------------------------------------- the study
def decimals_point(closes: list) -> float:
    sample = closes[:400]
    for d in range(0, 7):
        if all(abs(round(v, d) - v) < 1e-9 for v in sample):
            return 10.0 ** -d
    return 1e-6


def _view(bars: list, sign: int) -> dict:
    """Arrays for one side. For sells every price is negated (high and low swap), so the buy rules apply unchanged."""
    if sign > 0:
        o, h, l, c = ([b[k] for b in bars] for k in ("open", "high", "low", "close"))
    else:
        o, h, l, c = ([-b["open"] for b in bars], [-b["low"] for b in bars], [-b["high"] for b in bars], [-b["close"] for b in bars])
    return {"e": [b["epoch"] for b in bars], "o": o, "h": h, "l": l, "c": c}


def prepare(bars4: list, bars1: list, sign: int, point: float = 0.0) -> dict:
    a, b = _view(bars4, sign), _view(bars1, sign)
    a["top"], a["bot"] = fractals(a["h"], a["l"])
    e50, e150 = ema(a["c"], 50), ema(a["c"], 150)
    m, sig = macd(a["c"])
    a["confirm"] = [e50[i] > e150[i] and m[i] > 0 for i in range(len(e50))]
    a["stoch"] = stoch(a["h"], a["l"], a["c"])
    b["zz"] = zigzag_states(b["h"], b["l"], 8, 3, 5 * point)
    b["end"] = [x + H1 for x in b["e"]]
    return {"h4": a, "h1": b}


def find_triggers(v: dict, point: float, sign: int) -> tuple:
    a, b = v["h4"], v["h1"]
    out, skipped = [], {"gap": 0}
    n4 = len(a["c"])
    for k in range(WARM, n4 - 1):
        f = k - 2
        if not a["bot"][f]:
            continue
        te = a["e"][k] + H4
        j = bisect.bisect_right(b["end"], te) - 1
        if j < 20:
            continue
        search, llp, _ = b["zz"][j]
        if search != "B" or llp < 0:
            continue
        if not (a["e"][f] - H4 <= b["e"][llp] < a["e"][f] + 2 * H4):
            continue
        entry, stop = a["o"][k + 1], a["l"][f] - point
        if entry <= stop:
            skipped["gap"] += 1
            continue
        tp = None
        for f2 in range(k - 2, max(2, k - TARGET_LOOKBACK), -1):
            if a["top"][f2] and a["h"][f2] > entry:
                tp = a["h"][f2]
                break
        out.append({"k": k, "i0": k + 1, "sign": sign, "entry": entry, "stop": stop, "tp": tp, "confirm": a["confirm"][k],
                    "stoch_hi": (a["stoch"][k] or 0) >= 80, "epoch": a["e"][k + 1]})
    return out, skipped


def any_fractal_events(v: dict, point: float, sign: int) -> list:
    a = v["h4"]
    out = []
    for k in range(WARM, len(a["c"]) - 1):
        f = k - 2
        if a["bot"][f]:
            entry, stop = a["o"][k + 1], a["l"][f] - point
            if entry > stop:
                out.append({"k": k, "i0": k + 1, "sign": sign, "entry": entry, "stop": stop, "epoch": a["e"][k + 1]})
    return out


def boot_p(rs: list, seed: int, reps: int = 1000):
    """One-sided bootstrap p-value that the mean is not above zero (block bootstrap). None under 30 trades."""
    n = len(rs)
    if n < 30:
        return None
    blk = max(2, int(round(n ** (1 / 3))))
    rng, le0, nb = random.Random(seed), 0, -(-n // blk)
    for _ in range(reps):
        tot = cnt = 0
        for _ in range(nb):
            s = rng.randrange(0, n - blk + 1)
            tot += sum(rs[s:s + blk])
            cnt += blk
        if tot / cnt <= 0:
            le0 += 1
    return (le0 + 1) / (reps + 1)


def summarize(rs: list, seed: int) -> dict:
    n = len(rs)
    if n == 0:
        return {"n": 0}
    mean = sum(rs) / n
    return {"n": n, "avg_r": mean, "avg_r_cost": mean - COST_R, "ci95": RS.block_bootstrap_ci(rs, seed),
            "p": boot_p(rs, seed + 1), "hit": sum(1 for x in rs if x > 0) / n}


def holm(ps: dict) -> dict:
    items = sorted((p, k) for k, p in ps.items() if p is not None)
    m, out, run = len(items), {}, 0.0
    for i, (p, k) in enumerate(items):
        run = max(run, min(1.0, p * (m - i)))
        out[k] = run
    return out


def _segment(i0: int, bounds: dict):
    for name in ("dev", "val"):
        lo, hi = bounds[name]
        if lo <= i0 < hi:
            return name, hi
    return None, None


def run_variants(per_symbol: dict, bounds: dict, key: str) -> dict:
    """per_symbol[sym] = {'views': {1: prepared, -1: prepared}, 'triggers': [...]}. Returns trades per variant."""
    res = {}
    for sym, d in per_symbol.items():
        trades = {name: {"dev": [], "val": []} for name in VARIANTS}
        counts = {name: {"taken": 0, "skip_no_target": 0, "skip_target_under_1r": 0, "skip_confirmation": 0, "dropped_crossing": 0}
                  for name in VARIANTS}
        for name, spec in VARIANTS.items():
            busy = -1
            for t in sorted(d["triggers"], key=lambda x: x["k"]):
                if t["i0"] <= busy:
                    continue
                if spec["confirm"] and not t["confirm"]:
                    counts[name]["skip_confirmation"] += 1
                    continue
                seg, hi = _segment(t["i0"], bounds)
                if seg is None:
                    continue
                a = d["views"][t["sign"]]["h4"]
                R = t["entry"] - t["stop"]
                if spec["exit"] == "auto":
                    if t["tp"] is None:
                        counts[name]["skip_no_target"] += 1
                        continue
                    if t["tp"] - t["entry"] < R:
                        counts[name]["skip_target_under_1r"] += 1
                        continue
                    r, exit_i, how = sim_auto(a["h"], a["l"], a["c"], t["i0"], t["entry"], t["stop"], t["tp"], hi)
                else:
                    r, exit_i, how = sim_fixed(a["h"], a["l"], a["c"], t["i0"], t["entry"], t["stop"], 2.0, hi)
                if how == "open":
                    counts[name]["dropped_crossing"] += 1
                    continue
                busy = exit_i
                counts[name]["taken"] += 1
                trades[name][seg].append((t["epoch"], r))
        res[sym] = {"trades": trades, "counts": counts}
    return res


def baseline_trades(per_symbol: dict, bounds: dict, key: str) -> dict:
    """Fixed-2R trades for (ANY) every H4 bottom/top fractal, and (RND) random bars with the same stop distance as each
    method trigger. Same non-overlap rule, same segments."""
    out = {}
    for sym, d in per_symbol.items():
        res = {"ANY": {"dev": [], "val": []}, "RND": {"dev": [], "val": []}}
        a_any = sorted(d["any_events"], key=lambda x: x["k"])
        busy = -1
        for t in a_any:
            if t["i0"] <= busy:
                continue
            seg, hi = _segment(t["i0"], bounds)
            if seg is None:
                continue
            a = d["views"][t["sign"]]["h4"]
            r, exit_i, how = sim_fixed(a["h"], a["l"], a["c"], t["i0"], t["entry"], t["stop"], 2.0, hi)
            if how == "open":
                continue
            busy = exit_i
            res["ANY"][seg].append((t["epoch"], r))
        rng = random.Random(RS.seed_for(key, sym, "rnd"))
        busy = -1
        n4 = len(d["views"][1]["h4"]["c"])
        for t in sorted(d["triggers"], key=lambda x: x["k"]):
            sign = t["sign"]
            a = d["views"][sign]["h4"]
            i0 = rng.randrange(WARM + 1, n4 - 1)
            seg, hi = _segment(i0, bounds)
            if seg is None:
                continue
            entry = a["o"][i0]
            stop = entry - (t["entry"] - t["stop"])
            r, exit_i, how = sim_fixed(a["h"], a["l"], a["c"], i0, entry, stop, 2.0, hi)
            if how == "open":
                continue
            res["RND"][seg].append((a["e"][i0], r))
        out[sym] = res
    return out


def test_a(per_symbol: dict, bounds: dict, key: str) -> dict:
    """Does the fractal low hold? Share of entries reaching +1R before the stop (no target, no management)."""
    out = {}
    for sym, d in per_symbol.items():
        rng = random.Random(RS.seed_for(key, sym, "A"))
        n4 = len(d["views"][1]["h4"]["c"])
        rows = {"method": {"dev": [], "val": []}, "any_fractal": {"dev": [], "val": []}, "random": {"dev": [], "val": []}}
        for t in d["triggers"]:
            a = d["views"][t["sign"]]["h4"]
            seg, hi = _segment(t["i0"], bounds)
            if seg:
                x = reaches_1r(a["h"], a["l"], t["i0"], t["entry"], t["stop"], hi)
                if x is not None:
                    rows["method"][seg].append(x)
            i0 = rng.randrange(WARM + 1, n4 - 1)
            seg2, hi2 = _segment(i0, bounds)
            if seg2:
                entry = a["o"][i0]
                x = reaches_1r(a["h"], a["l"], i0, entry, entry - (t["entry"] - t["stop"]), hi2)
                if x is not None:
                    rows["random"][seg2].append(x)
        for t in d["any_events"]:
            a = d["views"][t["sign"]]["h4"]
            seg, hi = _segment(t["i0"], bounds)
            if seg:
                x = reaches_1r(a["h"], a["l"], t["i0"], t["entry"], t["stop"], hi)
                if x is not None:
                    rows["any_fractal"][seg].append(x)
        out[sym] = {name: {seg: {"n": len(v), "share": (sum(v) / len(v)) if v else None} for seg, v in segs.items()}
                    for name, segs in rows.items()}
    return out


def run_study(data: dict, key: str) -> dict:
    """data[sym] = {'h4': bars, 'h1': bars}. Development and validation only."""
    per_symbol, skipped = {}, {}
    n_by = {}
    for sym, tf in data.items():
        point = decimals_point([b["close"] for b in tf["h4"]])
        views = {1: prepare(tf["h4"], tf["h1"], 1, point), -1: prepare(tf["h4"], tf["h1"], -1, point)}
        trig, any_ev, skip = [], [], {"gap": 0}
        for sign in (1, -1):
            t, s = find_triggers(views[sign], point, sign)
            trig += t
            skip["gap"] += s["gap"]
            any_ev += any_fractal_events(views[sign], point, sign)
        per_symbol[sym] = {"views": views, "triggers": trig, "any_events": any_ev}
        skipped[sym] = {"gap": skip["gap"], "triggers": len(trig), "triggers_confirmed": sum(1 for t in trig if t["confirm"]),
                        "triggers_stoch_80": sum(1 for t in trig if t["stoch_hi"]), "any_fractal_events": len(any_ev),
                        "buys": sum(1 for t in trig if t["sign"] > 0), "sells": sum(1 for t in trig if t["sign"] < 0)}
        n_by[sym] = len(tf["h4"])
    n4 = min(n_by.values())
    bounds = {k: (lo + WARM, hi + WARM) for k, (lo, hi) in RS.split_bounds(n4 - WARM).items() if k != "test"}
    var = run_variants(per_symbol, bounds, key)
    base = baseline_trades(per_symbol, bounds, key)
    a_test = test_a(per_symbol, bounds, key)
    groups = {s: {"members": [s]} for s in per_symbol}
    pool = [s for s in POOL if s in per_symbol]
    if len(pool) > 1:
        groups["POOLED_R"] = {"members": pool}
    results, ps = {}, {"dev": {}, "val": {}}
    for g, info in groups.items():
        results[g] = {}
        for name in list(VARIANTS) + ["ANY", "RND"]:
            results[g][name] = {}
            for seg in ("dev", "val"):
                rows = []
                for s in info["members"]:
                    src = var[s]["trades"][name][seg] if name in VARIANTS else base[s][name][seg]
                    rows += src
                rows.sort()
                m = summarize([r for _, r in rows], RS.seed_for(key, g, name, seg))
                results[g][name][seg] = m
                if name in VARIANTS:
                    ps[seg][(g, name)] = m.get("p")
    adj = {seg: holm(ps[seg]) for seg in ps}
    for g in results:
        for name in VARIANTS:
            for seg in ("dev", "val"):
                results[g][name][seg]["p_holm"] = adj[seg].get((g, name))
            dv, vl = results[g][name]["dev"], results[g][name]["val"]
            ok = (vl.get("n", 0) >= MIN_VAL_TRADES and dv.get("ci95") and vl.get("ci95") and dv["ci95"][0] > 0 and vl["ci95"][0] > 0
                  and (dv["p_holm"] or 1) < 0.05 and (vl["p_holm"] or 1) < 0.05)
            beats = all(results[g][name][seg].get("avg_r") is not None and all(
                results[g][b][seg].get("avg_r") is not None and results[g][name][seg]["avg_r"] > results[g][b][seg]["avg_r"]
                for b in ("ANY", "RND")) for seg in ("dev", "val"))
            results[g][name]["passes"] = bool(ok and beats)
            results[g][name]["val_trades_enough"] = vl.get("n", 0) >= MIN_VAL_TRADES
    counts = {s: var[s]["counts"] for s in var}
    passed = [f"{g} {n}" for g in results for n in VARIANTS if results[g][n]["passes"]]
    verdict = ("No variant meets every pre-registered rule." if not passed else
               "Meets the rules on development and validation (not yet the untouched test): " + ", ".join(passed))
    return {"verdict": verdict, "passed": passed, "bounds": {k: list(v) for k, v in bounds.items()}, "warmup_h4_bars": WARM,
            "variants": DESCRIPTIONS, "results": results, "test_a": a_test, "triggers": skipped, "counts": counts,
            "rules": {"min_validation_trades": MIN_VAL_TRADES, "max_hold_h4_bars": MAX_HOLD, "auto_manage": AUTO, "cost_r_sensitivity": COST_R}}
