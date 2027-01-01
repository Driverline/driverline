"""Pre-registered study of plain EMA crossover systems (spec: project doc EMA_CROSSOVER_SPEC.md, docs/XOVER_STUDY.md).
Research only: nothing here produces a signal for members.

The systems (owner's definition, 7 Dec 2026):
  A) EMA50 / EMA150 crossovers for longer trades (day and swing): timeframes M15, H1, H4.
  B) EMA10 / EMA21 crossovers for short trades (scalps): timeframes M1, M5, M15.
  Every trade runs from one crossover to the next. An upward crossover opens a buy and closes any sell; a downward
  crossover opens a sell and closes any buy. NO stop-loss and NO take-profit in stage 1.

Causal rule: a crossover is known at the close of bar t (EMAs use bars up to t); the trade is entered at the open of bar t+1
and closed at the open of the bar after the next opposite crossover. A trade must finish inside its own segment.
The result of a trade is measured in ATR(14) units at the crossover bar, so instruments and timeframes are comparable.

Stage 1 asks: are the crossover trades profitable on average? (Chronological 60/20/20 split after a warm-up; development and
validation only; 95% block-bootstrap interval of the average above zero in BOTH segments, Holm-adjusted one-sided p below
0.05 in both, at least 150 validation trades, and an average above the random-entry baseline in both segments. The family
for Holm is the pooled R_25/R_50/R_75 group and stpRNG, across the configurations.)

Stage 2 looks at the winners and losers: how far each trade moved against and for it before it ended (MAE/MFE), and then
tests a FIXED grid of stop-loss and take-profit distances (in ATR). The best cell is chosen on DEVELOPMENT data only and is
then measured once on validation. Nothing is tuned on validation."""
import bisect
import random

from . import mtf as MT, research as RS

POOL = MT.POOL
SYMBOLS = MT.SYMBOLS
CONFIGS = {                                   # id: (fast, slow, timeframe name, seconds)
    "A_M15": (50, 150, "M15", 900), "A_H1": (50, 150, "H1", 3600), "A_H4": (50, 150, "H4", 14400),
    "B_M1": (10, 21, "M1", 60), "B_M5": (10, 21, "M5", 300), "B_M15": (10, 21, "M15", 900),
}
ATR_N = 14
MIN_VAL_TRADES = 150
MIN_TRADES_FOR_STAGE2 = 30
COST_SENS = (0.05, 0.10)                      # ATR units, round trip, sensitivity only
STOPS = (None, 1.0, 1.5, 2.0, 3.0, 4.0)       # in ATR; None = no stop
TARGETS = (None, 1.0, 2.0, 3.0, 4.0, 6.0)     # in ATR; None = no take-profit
FAMILY_GROUPS = ("POOLED_R", "stpRNG")


def warmup(fast_slow: tuple) -> int:
    return max(300, 4 * fast_slow[1])


def aggregate(bars: list, seconds: int, base: int) -> list:
    """Builds a coarser timeframe from base-timeframe bars; only complete buckets are kept."""
    k = seconds // base
    out, cur, key = [], [], None
    for b in bars:
        kk = b["epoch"] // seconds
        if kk != key:
            if len(cur) == k:
                out.append({"epoch": cur[0]["epoch"], "open": cur[0]["open"], "high": max(x["high"] for x in cur),
                            "low": min(x["low"] for x in cur), "close": cur[-1]["close"]})
            cur, key = [], kk
        cur.append(b)
    if len(cur) == k:
        out.append({"epoch": cur[0]["epoch"], "open": cur[0]["open"], "high": max(x["high"] for x in cur),
                    "low": min(x["low"] for x in cur), "close": cur[-1]["close"]})
    return out


def atr_series(h: list, l: list, c: list, n: int = ATR_N) -> list:
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    out, run = [None] * len(c), 0.0
    for i in range(len(c)):
        run += tr[i]
        if i >= n:
            run -= tr[i - n]
        if i >= n - 1:
            out[i] = run / n
    return out


def crossovers(c: list, fast: int, slow: int) -> list:
    """[(t, +1 or -1)]: +1 when the fast EMA moves above the slow one at the close of bar t, -1 when it moves below."""
    ef, es = MT.ema(c, fast), MT.ema(c, slow)
    out = []
    for t in range(1, len(c)):
        if ef[t - 1] <= es[t - 1] and ef[t] > es[t]:
            out.append((t, 1))
        elif ef[t - 1] >= es[t - 1] and ef[t] < es[t]:
            out.append((t, -1))
    return out


def build_trades(bars: list, fast: int, slow: int, warm: int) -> dict:
    """All crossover-to-crossover trades with their path statistics. Costs are not applied here."""
    o, h, l, c = ([b[k] for b in bars] for k in ("open", "high", "low", "close"))
    e = [b["epoch"] for b in bars]
    atr = atr_series(h, l, c)
    xs = [x for x in crossovers(c, fast, slow) if x[0] + 1 < len(c) and x[0] >= warm and atr[x[0]]]
    trades = []
    for i, (t, side) in enumerate(xs):
        if i + 1 >= len(xs):
            break                                   # the last crossover has no closing crossover yet
        ent, ex = t + 1, xs[i + 1][0] + 1
        if ex >= len(c):
            break
        a = atr[t]
        entry, exit_ = o[ent], o[ex]
        if side > 0:
            mae = max(0.0, entry - min(l[ent:ex])) if ex > ent else 0.0
            mfe = max(0.0, max(h[ent:ex]) - entry) if ex > ent else 0.0
        else:
            mae = max(0.0, max(h[ent:ex]) - entry) if ex > ent else 0.0
            mfe = max(0.0, entry - min(l[ent:ex])) if ex > ent else 0.0
        fs, ft = first_touches(h, l, ent, ex, side, entry, a)
        trades.append({"ent": ent, "ex": ex, "side": side, "atr": a, "entry": entry, "epoch": e[ent],
                       "pnl": side * (exit_ - entry) / a, "pct": side * (exit_ - entry) / entry * 100.0,
                       "mae": mae / a, "mfe": mfe / a, "bars": ex - ent, "fs": fs, "ft": ft})
    return {"o": o, "h": h, "l": l, "c": c, "e": e, "trades": trades, "n": len(c)}


INF = 10 ** 9


def first_touches(h: list, l: list, ent: int, ex: int, side: int, entry: float, a: float):
    """One pass over the trade's bars: the first bar at which price has moved against it by each stop distance, and in its
    favour by each target distance (distances in ATR from the grid)."""
    stops = [x for x in STOPS if x is not None]
    targets = [x for x in TARGETS if x is not None]
    fs, ft = [INF] * len(stops), [INF] * len(targets)
    i_s = i_t = 0
    for i in range(ent, ex):
        if side > 0:
            adv, fav = (entry - l[i]) / a, (h[i] - entry) / a
        else:
            adv, fav = (h[i] - entry) / a, (entry - l[i]) / a
        while i_s < len(stops) and adv >= stops[i_s]:
            fs[i_s] = i
            i_s += 1
        while i_t < len(targets) and fav >= targets[i_t]:
            ft[i_t] = i
            i_t += 1
        if i_s == len(stops) and i_t == len(targets):
            break
    return fs, ft


def cell_pnl(tr: dict, stop, target) -> float:
    """The trade's result with a stop and/or target (ATR), from its first-touch bars. Stop first when both are touched in one bar."""
    if stop is None and target is None:
        return tr["pnl"]
    s_at = tr["fs"][STOPS.index(stop) - 1] if stop is not None else INF
    t_at = tr["ft"][TARGETS.index(target) - 1] if target is not None else INF
    if s_at < INF and s_at <= t_at:
        return -stop
    if t_at < INF:
        return target
    return tr["pnl"]


def in_segment(tr: dict, bounds: dict):
    for name in ("dev", "val"):
        lo, hi = bounds[name]
        if lo <= tr["ent"] and tr["ex"] < hi:
            return name
    return None


def sim_stop_target(d: dict, tr: dict, stop, target) -> float:
    """The same trade with a stop and/or target (in ATR). Stop first when both are touched in one bar."""
    if stop is None and target is None:
        return tr["pnl"]
    side, entry, a = tr["side"], tr["entry"], tr["atr"]
    sl = None if stop is None else entry - side * stop * a
    tp = None if target is None else entry + side * target * a
    for i in range(tr["ent"], tr["ex"]):
        if side > 0:
            if sl is not None and d["l"][i] <= sl:
                return -stop
            if tp is not None and d["h"][i] >= tp:
                return target
        else:
            if sl is not None and d["h"][i] >= sl:
                return -stop
            if tp is not None and d["l"][i] <= tp:
                return target
    return tr["pnl"]


def pct(values: list, q: float):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(q * len(v)))]


def stats(rs: list, seed: int) -> dict:
    n = len(rs)
    if n == 0:
        return {"n": 0}
    m = MT.summarize(rs, seed)
    wins, losses = [x for x in rs if x > 0], [x for x in rs if x <= 0]
    gl = -sum(losses)
    m.update({"avg_win": (sum(wins) / len(wins)) if wins else None, "avg_loss": (sum(losses) / len(losses)) if losses else None,
              "profit_factor": (sum(wins) / gl) if gl > 0 else None,
              "net_cost_05": m["avg_r"] - COST_SENS[0], "net_cost_10": m["avg_r"] - COST_SENS[1]})
    return m


def quick(rs: list) -> dict:
    n = len(rs)
    if not n:
        return {"n": 0}
    gl = -sum(x for x in rs if x <= 0)
    return {"n": n, "avg_r": sum(rs) / n, "hit": sum(1 for x in rs if x > 0) / n,
            "profit_factor": (sum(x for x in rs if x > 0) / gl) if gl > 0 else None}


def random_baseline(d: dict, trades: list, bounds: dict, seed: int) -> dict:
    """For each trade, a random entry bar in the same segment with the same side and the same holding time."""
    rng, out = random.Random(seed), {"dev": [], "val": []}
    atr = atr_series(d["h"], d["l"], d["c"])
    for tr in trades:
        seg = in_segment(tr, bounds)
        if seg is None:
            continue
        lo, hi = bounds[seg]
        if hi - lo <= tr["bars"] + 2:
            continue
        ent = rng.randrange(lo, hi - tr["bars"] - 1)
        ex = ent + tr["bars"]
        a = atr[ent - 1] if ent > 0 else None
        if not a:
            continue
        out[seg].append(tr["side"] * (d["o"][ex] - d["o"][ent]) / a)
    return out


def excursions(trs: list) -> dict:
    win = [t for t in trs if t["pnl"] > 0]
    lose = [t for t in trs if t["pnl"] <= 0]
    f = lambda xs, q: pct(xs, q)
    return {"winners": {"n": len(win), "mae_median": f([t["mae"] for t in win], 0.5), "mae_p75": f([t["mae"] for t in win], 0.75),
                        "mae_p90": f([t["mae"] for t in win], 0.9), "mfe_median": f([t["mfe"] for t in win], 0.5),
                        "bars_median": f([t["bars"] for t in win], 0.5)},
            "losers": {"n": len(lose), "mae_median": f([t["mae"] for t in lose], 0.5), "mae_p75": f([t["mae"] for t in lose], 0.75),
                       "mfe_median": f([t["mfe"] for t in lose], 0.5), "mfe_p75": f([t["mfe"] for t in lose], 0.75),
                       "bars_median": f([t["bars"] for t in lose], 0.5)},
            "pnl_percentiles": {str(q): f([t["pnl"] for t in trs], q) for q in (0.05, 0.25, 0.5, 0.75, 0.95)}}


def run_config(cfg_id: str, per_symbol: dict, key: str) -> dict:
    """per_symbol[sym] = bars of this configuration's timeframe. Development and validation only."""
    fast, slow, tfname, secs = CONFIGS[cfg_id]
    warm = warmup((fast, slow))
    built = {}
    for s, src in per_symbol.items():                       # one symbol's candles in memory at a time
        bars = src() if callable(src) else src
        if bars and len(bars) > warm + 300:
            built[s] = build_trades(bars, fast, slow, warm)
        bars = None
    if not built:
        return None
    n_min = min(d["n"] for d in built.values())
    bounds = {k: (lo + warm, hi + warm) for k, (lo, hi) in RS.split_bounds(n_min - warm).items() if k != "test"}
    groups = {s: [s] for s in built}
    pool = [s for s in POOL if s in built]
    if len(pool) > 1:
        groups["POOLED_R"] = pool
    res = {"timeframe": tfname, "fast": fast, "slow": slow, "bounds": {k: list(v) for k, v in bounds.items()}, "groups": {}}
    for g, members in groups.items():
        gres = {"stage1": {}, "baseline": {}, "direction": {}, "excursions": {}}
        seg_trades = {"dev": [], "val": []}
        base = {"dev": [], "val": []}
        for s in members:
            d = built[s]
            for tr in d["trades"]:
                seg = in_segment(tr, bounds)
                if seg:
                    seg_trades[seg].append((tr["epoch"], s, tr))
            rb = random_baseline(d, d["trades"], bounds, RS.seed_for(key, cfg_id, s, "rnd"))
            for seg in base:
                base[seg] += rb[seg]
        for seg in ("dev", "val"):
            rows = sorted(seg_trades[seg], key=lambda x: (x[0], x[1]))
            trs = [t for _, _, t in rows]
            gres["stage1"][seg] = stats([t["pnl"] for t in trs], RS.seed_for(key, cfg_id, g, seg))
            gres["stage1"][seg]["avg_pct"] = (sum(t["pct"] for t in trs) / len(trs)) if trs else None
            gres["stage1"][seg]["avg_bars"] = (sum(t["bars"] for t in trs) / len(trs)) if trs else None
            gres["direction"][seg] = {"buy": stats([t["pnl"] for t in trs if t["side"] > 0], RS.seed_for(key, cfg_id, g, seg, "b")),
                                      "sell": stats([t["pnl"] for t in trs if t["side"] < 0], RS.seed_for(key, cfg_id, g, seg, "s"))}
            gres["baseline"][seg] = {"n": len(base[seg]), "avg_r": (sum(base[seg]) / len(base[seg])) if base[seg] else None}
            gres["excursions"][seg] = excursions(trs)
            gres.setdefault("_trades", {})[seg] = [(s, t) for _, s, t in rows]
        res["groups"][g] = gres
        res["groups"][g]["_members"] = members
    for d in built.values():                                # the price arrays are only needed for the baselines above
        for k in ("o", "h", "l", "c", "e"):
            d[k] = None
    res["_built"] = built
    res["_bounds"] = bounds
    return res


def stage2(res: dict, key: str) -> None:
    """Fixed grid of stops and targets. The cell is chosen on development; validation is measured once."""
    for g, gres in res["groups"].items():
        grid, rs_by = {"dev": {}, "val": {}}, {"dev": {}, "val": {}}
        for seg in ("dev", "val"):
            pairs = gres["_trades"][seg]
            for st in STOPS:
                for tp in TARGETS:
                    rs = [cell_pnl(t, st, tp) for s, t in pairs]
                    rs_by[seg][f"{st}|{tp}"] = rs
                    grid[seg][f"{st}|{tp}"] = {"stop": st, "target": tp, **quick(rs)}
        base_key = "None|None"
        cands = [(v["avg_r"], k) for k, v in grid["dev"].items() if v.get("n", 0) >= MIN_TRADES_FOR_STAGE2 and k != base_key]
        chosen = max(cands)[1] if cands else None

        def full(seg, k):
            if k is None:
                return None
            return {"stop": grid[seg][k]["stop"], "target": grid[seg][k]["target"],
                    **stats(rs_by[seg][k], RS.seed_for(key, res["timeframe"], g, seg, k))}
        gres["stage2"] = {"grid": grid, "chosen": chosen, "chosen_dev": full("dev", chosen), "chosen_val": full("val", chosen),
                          "base_dev": full("dev", base_key), "base_val": full("val", base_key)}


def holm_family(res_by_cfg: dict) -> dict:
    ps = {"dev": {}, "val": {}}
    for cid, res in res_by_cfg.items():
        for g in FAMILY_GROUPS:
            if g in res["groups"]:
                for seg in ("dev", "val"):
                    ps[seg][(cid, g)] = res["groups"][g]["stage1"][seg].get("p")
    return {seg: MT.holm(ps[seg]) for seg in ps}


def run_study(data: dict, key: str) -> dict:
    """data[sym] = {'M1': bars, 'M5': bars, 'M15': bars (optional), 'H1': bars, 'H4': bars}, or any object with .get(name) that
    loads a series on demand (so only one series is held in memory at a time). Missing series are reported, not guessed."""
    res_by_cfg, missing = {}, {}
    for cid, (fast, slow, tfname, secs) in CONFIGS.items():
        def loader(tf, tfname=tfname):
            def get():
                bars = tf.get(tfname)
                if bars is None and tfname == "M15":
                    m5 = tf.get("M5")
                    bars = aggregate(m5, 900, 300) if m5 else None
                return bars
            return get
        per = {sym: loader(tf) for sym, tf in data.items()}
        r = run_config(cid, per, key)
        if r is None:
            missing[cid] = f"no {tfname} candles stored"
            continue
        res_by_cfg[cid] = r
        stage2(r, key)
    adj = holm_family(res_by_cfg)
    passed = []
    for cid, res in res_by_cfg.items():
        for g, gres in res["groups"].items():
            dv, vl = gres["stage1"]["dev"], gres["stage1"]["val"]
            gres["stage1"]["dev"]["p_holm"] = adj["dev"].get((cid, g))
            gres["stage1"]["val"]["p_holm"] = adj["val"].get((cid, g))
            ok = bool(g in FAMILY_GROUPS and vl.get("n", 0) >= MIN_VAL_TRADES and dv.get("ci95") and vl.get("ci95")
                      and dv["ci95"][0] > 0 and vl["ci95"][0] > 0 and (dv["p_holm"] or 1) < 0.05 and (vl["p_holm"] or 1) < 0.05
                      and all(gres["baseline"][s]["avg_r"] is not None and gres["stage1"][s]["avg_r"] > gres["baseline"][s]["avg_r"]
                              for s in ("dev", "val")))
            gres["meets_rules"] = ok
            if ok:
                passed.append(f"{g} {cid}")
    out = {"configs": {}, "missing": missing, "passed": passed, "min_validation_trades": MIN_VAL_TRADES,
           "grid": {"stops_atr": list(STOPS), "targets_atr": list(TARGETS)}}
    for cid, res in res_by_cfg.items():
        groups = {}
        for g, gres in res["groups"].items():
            groups[g] = {k: v for k, v in gres.items() if k not in ("_trades",)}
        out["configs"][cid] = {k: v for k, v in res.items() if not k.startswith("_") and k != "groups"}
        out["configs"][cid]["groups"] = groups
    out["verdict"] = ("No configuration meets every pre-registered rule." if not passed else
                      "Meets the rules on development and validation (not yet the untouched test): " + ", ".join(passed))
    return out
