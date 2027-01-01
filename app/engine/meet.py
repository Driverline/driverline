"""Pre-registered study: does an EMA 10/21 cross that coincides with a ZigZag 8/5/3 and ZigZag 150 meeting point mark tradable
turns? (Spec: project doc ZZ_EMA_MEETING_SPEC.md, docs/MEET_STUDY.md.) Research only: nothing here produces a signal.

The owner's observation: at a low where ZigZag 150 and ZigZag 8/5/3 meet there is usually an up cross of EMA 10 and EMA 21,
after which a rise runs to the next high where the zigzags meet again with a down cross, and so on.

Causal rule: everything at bar t uses bars up to t only. The ZigZag vertices are the ones an MT5 chart would show with bar t
as the newest bar (`mtf.zigzag_states`). A cross is known at the close of bar t; the trade enters at the open of bar t+1.
Stage 1 has NO stop-loss and NO take-profit. Results are in ATR(14) units at the signal bar. Chronological 60/20/20 after a
warm-up; development and validation only (the untouched test is never read); a trade must start and finish in its segment."""
import bisect
import random

from . import mtf as MT, research as RS, xover as XO

SYMBOLS = MT.SYMBOLS
POOL = MT.POOL
MAIN = ("R_50", "R_25")
WARM = 600
WINDOW = 12                                   # bars after a pivot within which a cross counts (sensitivity: 6 and 24)
FILTERS = ("ALL", "Z8", "Z150", "MEET0", "MEET3")
EXITS = ("E1", "E2")
PRIMARY = ("MEET0", "E1")
FAMILY = ("R_50", "R_25", "POOLED_R")
MIN_VAL_TRADES = 150
MIN_TRADES_FOR_STAGE2 = 30
FULL_STATS = (("MEET0", "E1"), ("MEET0", "E2"))   # bootstrap intervals only for these; the other cells are n / average / hit / PF
Z8 = (8, 3, 5)                                # depth, backstep, deviation in points
Z150 = (150, 150, 150)
STRUCT_BUFFERS = (0.0, 0.5)                   # ATR beyond the pivot extreme
STRUCT_TARGETS = (1.0, 2.0, 3.0)              # multiples of R (entry to the structural stop)
INF = XO.INF


def prepare(bars: list) -> dict:
    o, h, l, c = ([b[k] for b in bars] for k in ("open", "high", "low", "close"))
    pt = MT.decimals_point(c)
    d = {"o": o, "h": h, "l": l, "c": c, "e": [b["epoch"] for b in bars], "point": pt, "n": len(c)}
    d["atr"] = XO.atr_series(h, l, c)
    d["z8"] = MT.zigzag_states(h, l, Z8[0], Z8[1], Z8[2] * pt)
    d["z150"] = MT.zigzag_states(h, l, Z150[0], Z150[1], Z150[2] * pt)
    d["cross"] = XO.crossovers(c, 10, 21)
    return d


def pivot_pos(state, side: int) -> int:
    """Latest vertex bar a ZigZag shows: the low vertex for a buy (up cross), the high vertex for a sell."""
    return state[1] if side > 0 else state[2]


def signals(d: dict, flt: str, window: int = WINDOW) -> list:
    """[(t, side, pivot_bar)] for the crosses that pass the filter. pivot_bar is None for ALL."""
    out = []
    for t, s in d["cross"]:
        if t < WARM or t + 2 >= d["n"] or not d["atr"][t]:
            continue
        p8, p150 = pivot_pos(d["z8"][t], s), pivot_pos(d["z150"][t], s)
        ok8 = p8 >= 0 and 0 <= t - p8 <= window
        ok150 = p150 >= 0 and 0 <= t - p150 <= window
        pv = None
        if flt == "ALL":
            ok = True
        elif flt == "Z8":
            ok, pv = ok8, p8
        elif flt == "Z150":
            ok, pv = ok150, p150
        else:
            k = 0 if flt == "MEET0" else 3
            ok = ok8 and ok150 and abs(p8 - p150) <= k
            if ok:                                           # the more extreme of the two pivot bars
                pv = min((p8, p150), key=lambda p: d["l"][p]) if s > 0 else max((p8, p150), key=lambda p: d["h"][p])
        if ok:
            out.append((t, s, pv))
    return out


def _trade(d: dict, t: int, side: int, pv, ent: int, ex: int) -> dict:
    o, h, l = d["o"], d["h"], d["l"]
    a, entry = d["atr"][t], o[ent]
    if side > 0:
        mae, mfe = max(0.0, entry - min(l[ent:ex])), max(0.0, max(h[ent:ex]) - entry)
    else:
        mae, mfe = max(0.0, max(h[ent:ex]) - entry), max(0.0, entry - min(l[ent:ex]))
    fs, ft = XO.first_touches(h, l, ent, ex, side, entry, a)
    tr = {"t": t, "ent": ent, "ex": ex, "side": side, "atr": a, "entry": entry, "epoch": d["e"][ent],
          "pnl": side * (o[ex] - entry) / a, "pct": side * (o[ex] - entry) / entry * 100.0, "mae": mae / a, "mfe": mfe / a,
          "bars": ex - ent, "fs": fs, "ft": ft, "pivot": pv, "struct": None}
    if pv is not None:                                       # stop beyond the pivot extreme (the fractal), targets in R
        st = {}
        for b in STRUCT_BUFFERS:
            stop = (l[pv] - b * a) if side > 0 else (h[pv] + b * a)
            r = (entry - stop) if side > 0 else (stop - entry)
            if r <= 0:
                st[b] = None
                continue
            s_at, t_at = INF, [INF] * len(STRUCT_TARGETS)
            for i in range(ent, ex):
                if s_at == INF and ((l[i] <= stop) if side > 0 else (h[i] >= stop)):
                    s_at = i
                for j, k in enumerate(STRUCT_TARGETS):
                    if t_at[j] == INF and ((h[i] >= entry + k * r) if side > 0 else (l[i] <= entry - k * r)):
                        t_at[j] = i
                if s_at < INF and all(x < INF for x in t_at):
                    break
            st[b] = {"r_atr": r / a, "stop_at": s_at, "tgt_at": t_at}
        tr["struct"] = st
    return tr


def build_trades(d: dict, sigs: list, exit_rule: str) -> list:
    trades, pos = [], None                                   # pos = (t, side, pivot)
    if exit_rule == "E1":
        for t, s, pv in sigs:
            if pos is None:
                pos = (t, s, pv)
            elif pos[1] == s:
                continue
            else:
                trades.append(_trade(d, pos[0], pos[1], pos[2], pos[0] + 1, t + 1))
                pos = (t, s, pv)
        return trades
    by_t = {t: (s, pv) for t, s, pv in sigs}
    for t, s in d["cross"]:
        if t < WARM or t + 2 >= d["n"]:
            continue
        if pos is not None and pos[1] == -s:
            trades.append(_trade(d, pos[0], pos[1], pos[2], pos[0] + 1, t + 1))
            pos = None
        if pos is None and t in by_t:
            pos = (t, s, by_t[t][1])
    return trades


def _has_fractal(d: dict, p: int, kind: str) -> bool:
    if p < 2 or p + 2 >= d["n"]:
        return False
    a = d["l"] if kind == "L" else d["h"]
    if kind == "L":
        return all(a[p] < a[p + k] for k in (-2, -1, 1, 2))
    return all(a[p] > a[p + k] for k in (-2, -1, 1, 2))


def observation(d: dict, limit: int, key: str) -> dict:
    """Descriptive checks with hindsight allowed (NOT the tradable test), limited to bars before `limit` (end of validation)."""
    ups = sorted(t for t, s in d["cross"] if s > 0 and t < limit)
    dns = sorted(t for t, s in d["cross"] if s < 0 and t < limit)
    def hit(times, a, b):
        i = bisect.bisect_left(times, a)
        return i < len(times) and times[i] <= b

    piv = []                                                  # (kind, pivot bar, bar at which the chart first shows it as turned)
    z = d["z150"]
    for t in range(WARM, min(limit, d["n"])):
        prev, cur = z[t - 1][0], z[t][0]
        if prev == "P" and cur == "B" and z[t - 1][1] >= 0:
            piv.append(("L", z[t - 1][1], t))
        elif prev == "B" and cur == "P" and z[t - 1][2] >= 0:
            piv.append(("H", z[t - 1][2], t))
    piv = [p for p in piv if p[1] >= WARM and p[1] + WINDOW + 2 < limit]
    res = {"zz150_pivots": len(piv)}
    if not piv:
        return res
    own = lambda kind, p: hit(ups if kind == "L" else dns, p, p + WINDOW)
    near = lambda kind, p: hit(ups if kind == "L" else dns, p - WINDOW, p + WINDOW)
    res["cross_within_12_after"] = sum(1 for k, p, _ in piv if own(k, p)) / len(piv)
    res["cross_within_pm12"] = sum(1 for k, p, _ in piv if near(k, p)) / len(piv)
    rng = random.Random(RS.seed_for(key, "obs"))
    ch, ch2, draws = 0.0, 0.0, 60
    for _ in range(draws):
        a = b = 0
        for k, _, _ in piv:
            r = rng.randrange(WARM, limit - WINDOW - 3)
            a += own(k, r)
            b += near(k, r)
        ch += a / len(piv)
        ch2 += b / len(piv)
    res["chance_within_12_after"], res["chance_within_pm12"] = ch / draws, ch2 / draws
    lags = sorted(t - p for _, p, t in piv)
    moved = sorted(abs(d["c"][t] - (d["l"][p] if k == "L" else d["h"][p])) / d["atr"][p] for k, p, t in piv if d["atr"][p])
    res["bars_until_shown_median"] = lags[len(lags) // 2]
    res["bars_until_shown_p90"] = lags[int(0.9 * len(lags))]
    res["atr_moved_by_then_median"] = moved[len(moved) // 2] if moved else None
    res["fractal_on_pivot"] = sum(1 for k, p, _ in piv if _has_fractal(d, p, k)) / len(piv)
    meet = [(s, pv) for t, s, pv in signals(d, "MEET0") if t < limit]
    res["meet_signals"] = len(meet)
    if meet:
        res["meet_fractal_on_pivot"] = sum(1 for s, pv in meet if _has_fractal(d, pv, "L" if s > 0 else "H")) / len(meet)
    return res


def study_symbol(bars: list, sym: str, key: str) -> dict:
    d = prepare(bars)
    n = d["n"]
    b = {k: (lo + WARM, hi + WARM) for k, (lo, hi) in RS.split_bounds(n - WARM).items() if k != "test"}
    out = {"bounds": b, "n_bars": n, "trades": {}, "baseline": {}, "obs": observation(d, b["val"][1], key + "|" + sym),
           "point": d["point"]}
    for flt in FILTERS:
        sigs = signals(d, flt)
        for ex in EXITS:
            if flt == "ALL" and ex == "E2":
                continue                                      # identical to E1 for the plain cross
            trs = [t for t in build_trades(d, sigs, ex) if XO.in_segment(t, b)]
            out["trades"][(flt, ex)] = trs
            rb = XO.random_baseline(d, trs, b, RS.seed_for(key, sym, flt, ex, "rnd"))
            out["baseline"][(flt, ex)] = rb
    return out


def struct_pnl(tr: dict, buf: float, k):
    """Result with a stop beyond the pivot extreme and a target of k R (None = no target); None if the trade has no valid stop."""
    st = (tr.get("struct") or {}).get(buf)
    if not st:
        return None
    s_at = st["stop_at"]
    t_at = st["tgt_at"][STRUCT_TARGETS.index(k)] if k is not None else INF
    if s_at < INF and s_at <= t_at:
        return -st["r_atr"]
    if t_at < INF:
        return k * st["r_atr"]
    return tr["pnl"]


def stage2(pairs: dict, key: str, label: str) -> dict:
    """pairs[seg] = trades. Fixed grid; the cell is chosen on development only and measured once on validation."""
    grid, rs_by = {"dev": {}, "val": {}}, {"dev": {}, "val": {}}
    for seg in ("dev", "val"):
        for st in XO.STOPS:
            for tp in XO.TARGETS:
                rs = [XO.cell_pnl(t, st, tp) for t in pairs[seg]]
                k = f"{st}|{tp}"
                rs_by[seg][k] = rs
                grid[seg][k] = {"stop": st, "target": tp, "kind": "atr", **XO.quick(rs)}
        for buf in STRUCT_BUFFERS:
            for tp in (None,) + STRUCT_TARGETS:
                rs = [x for x in (struct_pnl(t, buf, tp) for t in pairs[seg]) if x is not None]
                k = f"S{buf}|{tp}"
                rs_by[seg][k] = rs
                grid[seg][k] = {"stop": f"pivot+{buf}ATR", "target": (f"{tp}R" if tp else None), "kind": "pivot", **XO.quick(rs)}
    base = "None|None"
    cands = [(v["avg_r"], k) for k, v in grid["dev"].items() if v.get("n", 0) >= MIN_TRADES_FOR_STAGE2 and k != base]
    chosen = max(cands)[1] if cands else None

    def full(seg, k):
        if k is None:
            return None
        return {"stop": grid[seg][k]["stop"], "target": grid[seg][k]["target"], **XO.stats(rs_by[seg][k], RS.seed_for(key, label, seg, k))}
    return {"grid": grid, "chosen": chosen, "chosen_dev": full("dev", chosen), "chosen_val": full("val", chosen),
            "base_dev": full("dev", base), "base_val": full("val", base)}


def run_study(data: dict, key: str) -> dict:
    """data[sym] = list of M5 bars, or any object with .get('M5') that loads them on demand (one symbol in memory at a time)."""
    per, missing = {}, {}
    for sym in SYMBOLS:
        src = data.get(sym) if hasattr(data, "get") else None
        bars = (src.get("M5") if hasattr(src, "get") and not isinstance(src, list) else src) if src is not None else None
        if not bars or len(bars) < WARM + 3000:
            missing[sym] = "no usable M5 candles stored"
            continue
        per[sym] = study_symbol(bars, sym, key)
        bars = None
    groups = {s: [s] for s in per}
    pool = [s for s in POOL if s in per]
    if len(pool) > 1:
        groups["POOLED_R"] = pool
    out = {"groups": {}, "missing": missing, "bounds": {s: {k: list(v) for k, v in p["bounds"].items()} for s, p in per.items()},
           "observation": {s: p["obs"] for s, p in per.items()}, "window": WINDOW, "min_validation_trades": MIN_VAL_TRADES,
           "primary": list(PRIMARY)}
    ps = {"dev": {}, "val": {}}
    for g, members in groups.items():
        gres = {}
        for (flt, ex) in per[members[0]]["trades"]:
            seg_tr, base = {"dev": [], "val": []}, {"dev": [], "val": []}
            for s in members:
                b = per[s]["bounds"]
                for t in per[s]["trades"][(flt, ex)]:
                    seg_tr[XO.in_segment(t, b)].append(t)
                for seg in base:
                    base[seg] += per[s]["baseline"][(flt, ex)][seg]
            cell = {"stage1": {}, "baseline": {}, "direction": {}}
            for seg in ("dev", "val"):
                trs = sorted(seg_tr[seg], key=lambda t: t["epoch"])
                rs = [t["pnl"] for t in trs]
                if (flt, ex) in FULL_STATS:
                    st = XO.stats(rs, RS.seed_for(key, g, flt, ex, seg))
                    st["avg_bars"] = (sum(t["bars"] for t in trs) / len(trs)) if trs else None
                    cell["direction"][seg] = {"buy": XO.quick([t["pnl"] for t in trs if t["side"] > 0]),
                                              "sell": XO.quick([t["pnl"] for t in trs if t["side"] < 0])}
                else:
                    st = XO.quick(rs)
                cell["stage1"][seg] = st
                cell["baseline"][seg] = {"n": len(base[seg]), "avg_r": (sum(base[seg]) / len(base[seg])) if base[seg] else None}
                if (flt, ex) == PRIMARY:
                    cell.setdefault("excursions", {})[seg] = XO.excursions(trs)
                    if g in FAMILY:
                        ps[seg][g] = st.get("p")
            if flt == "MEET0":
                cell["stage2"] = stage2(seg_tr, key, f"{g}|{flt}|{ex}")
            gres[f"{flt}|{ex}"] = cell
        out["groups"][g] = gres
    adj = {seg: MT.holm(ps[seg]) for seg in ps}
    passed = []
    for g in FAMILY:
        if g not in out["groups"]:
            continue
        cell = out["groups"][g][f"{PRIMARY[0]}|{PRIMARY[1]}"]
        dv, vl = cell["stage1"]["dev"], cell["stage1"]["val"]
        dv["p_holm"], vl["p_holm"] = adj["dev"].get(g), adj["val"].get(g)
        ok = bool(vl.get("n", 0) >= MIN_VAL_TRADES and dv.get("ci95") and vl.get("ci95") and dv["ci95"][0] > 0 and vl["ci95"][0] > 0
                  and (dv["p_holm"] or 1) < 0.05 and (vl["p_holm"] or 1) < 0.05
                  and all(cell["baseline"][s]["avg_r"] is not None and cell["stage1"][s]["avg_r"] > cell["baseline"][s]["avg_r"]
                          for s in ("dev", "val")))
        cell["meets_rules"] = ok
        if ok:
            passed.append(g)
    out["passed"] = passed
    out["verdict"] = ("The primary hypothesis (MEET0, E1) does not meet every pre-registered rule." if not passed else
                      "Meets the rules on development and validation (not yet the untouched test): " + ", ".join(passed))
    return out
