"""Pre-registered study: can an oscillator reading anticipate a ZigZag 150 / ZigZag 8/5/3 "meeting" pivot, early enough to enter
before it forms? (Spec: project doc PIVOT_ANTICIPATION_SPEC.md, docs/ANTIC_STUDY.md.) Research only: nothing here produces a signal.

Features at bar t use bars up to t only. The meeting pivots are used ONLY as hindsight labels to score the features.
Chronological 60/20/20 after a warm-up; development and validation only (the untouched test is never read); a trade must start
and finish inside its segment. Price results are in ATR(14) units at the signal bar."""
import bisect
import random

from . import mtf as MT, research as RS, xover as XO

SYMBOLS = MT.SYMBOLS
POOL = MT.POOL
WARM = 600
H = 12                                         # anticipation horizon in bars
CONFIRM8 = 8                                   # the ZigZag 8/5/3 vertex is read as shown at bar p + 8
TAIL = 200                                     # bars at the end of a segment that are not used as events (labels need the flip)
BAND = 0.20
HOLD = 48
CONTROL = "NEW150"                              # control: simply a new 150-bar extreme, no oscillator
FEATURES = ("RSI14", "STO14", "STO60", "MACDH", "CCI20", "MOM10", "DEMA21", "RUN150")
FAMILY_GROUPS = ("R_50", "R_25", "POOLED_R")
MIN_VAL_EVENTS = 150
MIN_VAL_TRADES = 150
MIN_TRADES_FOR_STAGE2 = 30
Z8 = (8, 3, 5)
Z150 = (150, 150, 150)
INF = XO.INF


# ---------------------------------------------------------------- indicators
def rsi(c: list, n: int = 14) -> list:
    out = [None] * len(c)
    if len(c) <= n:
        return out
    up = dn = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]
        up += max(d, 0.0)
        dn += max(-d, 0.0)
    up, dn = up / n, dn / n
    out[n] = 100.0 if dn == 0 else 100.0 - 100.0 / (1 + up / dn)
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        up = (up * (n - 1) + max(d, 0.0)) / n
        dn = (dn * (n - 1) + max(-d, 0.0)) / n
        out[i] = 100.0 if dn == 0 else 100.0 - 100.0 / (1 + up / dn)
    return out


def cci(h: list, l: list, c: list, n: int = 20) -> list:
    tp = [(a + b + d) / 3.0 for a, b, d in zip(h, l, c)]
    out = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = tp[i - n + 1:i + 1]
        m = sum(w) / n
        md = sum(abs(x - m) for x in w) / n
        out[i] = (tp[i] - m) / (0.015 * md) if md > 0 else 0.0
    return out


def prepare(bars: list) -> dict:
    o, h, l, c = ([b[k] for b in bars] for k in ("open", "high", "low", "close"))
    pt = MT.decimals_point(c)
    n = len(c)
    d = {"o": o, "h": h, "l": l, "c": c, "e": [b["epoch"] for b in bars], "point": pt, "n": n}
    a = XO.atr_series(h, l, c)
    d["atr"] = a
    d["z8"] = MT.zigzag_states(h, l, Z8[0], Z8[1], Z8[2] * pt)
    z = d["z150"] = MT.zigzag_states(h, l, Z150[0], Z150[1], Z150[2] * pt)
    m, sig = MT.macd(c)
    e21 = MT.ema(c, 21)
    s14, s60 = MT.stoch(h, l, c, 14), MT.stoch(h, l, c, 60)
    r, cc = rsi(c), cci(h, l, c)
    raw = {k: [None] * n for k in FEATURES}                      # buy-side orientation: LOW = stretched down
    sell = {k: [None] * n for k in FEATURES}
    for i in range(n):
        at = a[i]
        if not at:
            continue
        if r[i] is not None:
            raw["RSI14"][i], sell["RSI14"][i] = r[i], 100.0 - r[i]
        if s14[i] is not None:
            raw["STO14"][i], sell["STO14"][i] = s14[i], 100.0 - s14[i]
        if s60[i] is not None:
            raw["STO60"][i], sell["STO60"][i] = s60[i], 100.0 - s60[i]
        if sig[i] is not None:
            v = (m[i] - sig[i]) / at
            raw["MACDH"][i], sell["MACDH"][i] = v, -v
        if cc[i] is not None:
            raw["CCI20"][i], sell["CCI20"][i] = cc[i], -cc[i]
        if i >= 10:
            v = (c[i] - c[i - 10]) / at
            raw["MOM10"][i], sell["MOM10"][i] = v, -v
        v = (c[i] - e21[i]) / at
        raw["DEMA21"][i], sell["DEMA21"][i] = v, -v
        _, lp, hp = z[i]
        if hp >= 0:
            raw["RUN150"][i] = (c[i] - h[hp]) / at                # fallen since the last 150-high
        if lp >= 0:
            sell["RUN150"][i] = (l[lp] - c[i]) / at               # risen since the last 150-low, sign flipped
    d["feat"] = {1: raw, -1: sell}
    d["meet"] = meeting_pivots(d)
    return d


def meeting_pivots(d: dict) -> dict:
    """{'L': [bar,...], 'H': [bar,...]} of FINAL ZigZag 150 pivots that are also the latest ZigZag 8/5/3 vertex at bar p+8, with the
    bar at which the ZigZag 150 finalised them (the flip)."""
    z, z8, n = d["z150"], d["z8"], d["n"]
    out = {"L": [], "H": [], "flip": {}}
    for t in range(WARM, n):
        prev, cur = z[t - 1][0], z[t][0]
        if prev == "P" and cur == "B" and z[t - 1][1] >= 0:
            kind, p = "L", z[t - 1][1]
        elif prev == "B" and cur == "P" and z[t - 1][2] >= 0:
            kind, p = "H", z[t - 1][2]
        else:
            continue
        if p < WARM or p + CONFIRM8 >= n:
            continue
        v = z8[p + CONFIRM8][1 if kind == "L" else 2]
        if v == p:
            out[kind].append(p)
            out["flip"][(kind, p)] = t
    out["L"].sort()
    out["H"].sort()
    return out


def hit_at(pivots: list, t: int) -> int:
    i = bisect.bisect_right(pivots, t)
    return 1 if i < len(pivots) and pivots[i] <= t + H else 0


# ---------------------------------------------------------------- stage 0
def oracle_trades(d: dict, bounds: dict) -> list:
    """Hindsight ceiling: buy after each meeting low, flip after the next meeting high (exact pivot bars)."""
    ev = sorted([(p, 1) for p in d["meet"]["L"]] + [(p, -1) for p in d["meet"]["H"]])
    o, a = d["o"], d["atr"]
    out, pos = [], None
    for p, s in ev:
        if pos is None:
            pos = (p, s)
        elif pos[1] == s:
            continue
        else:
            ent, ex = pos[0] + 1, p + 1
            at = a[pos[0]]
            if at and ex < d["n"]:
                out.append({"ent": ent, "ex": ex, "side": pos[1], "pnl": pos[1] * (o[ex] - o[ent]) / at,
                            "bars": ex - ent, "epoch": d["e"][ent]})
            pos = (p, s)
    return [t for t in out if XO.in_segment(t, bounds)]


# ---------------------------------------------------------------- stage 1
def events_for(d: dict, feat: str, side: int, cut: float, lo: int, hi: int) -> list:
    v = d["feat"][side][feat]
    piv = d["meet"]["L" if side > 0 else "H"]
    out = []
    for t in range(max(lo, WARM) + 1, hi - TAIL):
        x, y = v[t], v[t - 1]
        if x is None or y is None or d["atr"][t] is None:
            continue
        if x <= cut < y:
            out.append((t, side, hit_at(piv, t)))
    return out


def new_extreme_events(d: dict, side: int, lo: int, hi: int, n: int = 150) -> list:
    """Control events: the bar whose low (buy) / high (sell) is the first new extreme of the previous n bars."""
    a = d["l"] if side > 0 else d["h"]
    piv = d["meet"]["L" if side > 0 else "H"]
    out, prev = [], False
    for t in range(max(lo, WARM, n), hi - TAIL):
        w = a[t - n:t]
        now = a[t] < min(w) if side > 0 else a[t] > max(w)
        if now and not prev and d["atr"][t]:
            out.append((t, side, hit_at(piv, t)))
        prev = now
    return out


def base_rate(d: dict, side: int, lo: int, hi: int) -> float:
    piv = d["meet"]["L" if side > 0 else "H"]
    ts = range(max(lo, WARM) + 1, hi - TAIL)
    return sum(hit_at(piv, t) for t in ts) / max(1, len(ts))


def fast_boot(rs: list, seed: int, reps: int = 1000) -> dict:
    """Mean, block-bootstrap 95% interval and one-sided p (mean not above 0), using prefix sums so that big lists are cheap."""
    n = len(rs)
    if n == 0:
        return {"n": 0}
    mean = sum(rs) / n
    if n < 30:
        return {"n": n, "avg": mean, "ci95": None, "p": None}
    pre = [0.0]
    for x in rs:
        pre.append(pre[-1] + x)
    blk = max(2, int(round(n ** (1 / 3))))
    nb = -(-n // blk)
    rng, means, le0 = random.Random(seed), [], 0
    for _ in range(reps):
        tot = 0.0
        for _ in range(nb):
            s = rng.randrange(0, n - blk + 1)
            tot += pre[s + blk] - pre[s]
        m = tot / (nb * blk)
        means.append(m)
        if m <= 0:
            le0 += 1
    means.sort()
    return {"n": n, "avg": mean, "ci95": [means[int(0.025 * reps)], means[int(0.975 * reps) - 1]], "p": (le0 + 1) / (reps + 1)}


# ---------------------------------------------------------------- stage 2
def _trade(d: dict, t: int, side: int, ev_hit: bool, piv: list) -> dict:
    o, h, l = d["o"], d["h"], d["l"]
    a, ent = d["atr"][t], t + 1
    ex = ent + HOLD
    entry = o[ent]
    fs, ft = XO.first_touches(h, l, ent, ex, side, entry, a)
    adv = None
    if ev_hit:                                               # how far price fell before the pivot printed
        i = bisect.bisect_right(piv, t)
        p = piv[i]
        seg_l = min(l[ent:p + 1]) if side > 0 else None
        seg_h = max(h[ent:p + 1]) if side < 0 else None
        adv = max(0.0, (entry - seg_l) / a) if side > 0 else max(0.0, (seg_h - entry) / a)
    return {"t": t, "ent": ent, "ex": ex, "side": side, "atr": a, "entry": entry, "epoch": d["e"][ent],
            "pnl": side * (o[ex] - entry) / a, "bars": HOLD, "fs": fs, "ft": ft, "hit": bool(ev_hit), "adv": adv}


def build_trades(d: dict, events: list) -> list:
    out, busy = [], -1
    for t, side, hit in sorted(events):
        if t < busy or t + 1 + HOLD >= d["n"]:
            continue
        tr = _trade(d, t, side, hit, d["meet"]["L" if side > 0 else "H"])
        out.append(tr)
        busy = tr["ex"]
    return out


def stage2(pairs: dict, key: str, label: str) -> dict:
    grid, rs_by = {"dev": {}, "val": {}}, {"dev": {}, "val": {}}
    for seg in ("dev", "val"):
        for st in XO.STOPS:
            for tp in XO.TARGETS:
                rs = [XO.cell_pnl(t, st, tp) for t in pairs[seg]]
                k = f"{st}|{tp}"
                rs_by[seg][k] = rs
                grid[seg][k] = {"stop": st, "target": tp, **XO.quick(rs)}
    base = "None|None"
    cands = [(v["avg_r"], k) for k, v in grid["dev"].items() if v.get("n", 0) >= MIN_TRADES_FOR_STAGE2 and k != base]
    chosen = max(cands)[1] if cands else None

    def full(seg, k):
        if k is None:
            return None
        return {"stop": grid[seg][k]["stop"], "target": grid[seg][k]["target"], **XO.stats(rs_by[seg][k], RS.seed_for(key, label, seg, k))}
    return {"chosen": chosen, "chosen_dev": full("dev", chosen), "chosen_val": full("val", chosen),
            "base_dev": full("dev", base), "base_val": full("val", base)}


# ---------------------------------------------------------------- driver
def study_symbol(bars: list, sym: str, key: str) -> dict:
    d = prepare(bars)
    n = d["n"]
    b = {k: (lo + WARM, hi + WARM) for k, (lo, hi) in RS.split_bounds(n - WARM).items() if k != "test"}
    out = {"bounds": b, "n_bars": n, "oracle": oracle_trades(d, b), "base": {}, "base_all": {}, "events": {}, "trades": {}, "baseline": {},
           "meeting": {"low": len(d["meet"]["L"]), "high": len(d["meet"]["H"])}}
    naive = {"dev": [], "val": []}
    for side in (1, -1):
        for seg in ("dev", "val"):
            ne = new_extreme_events(d, side, *b[seg])
            naive[seg] += ne
            out["base_all"][(side, seg)] = base_rate(d, side, *b[seg])
            out["base"][(side, seg)] = (sum(h for _, _, h in ne) / len(ne)) if len(ne) >= 30 else out["base_all"][(side, seg)]
    for f in FEATURES + (CONTROL,):
        evs = {"dev": [], "val": []}
        if f == CONTROL:
            evs = naive
        for side in (1, -1):
            if f == CONTROL:
                break
            vals = [x for x in d["feat"][side][f][b["dev"][0]:b["dev"][1]] if x is not None]
            if len(vals) < 100:
                continue
            cut = XO.pct(vals, BAND)
            for seg in ("dev", "val"):
                evs[seg] += events_for(d, f, side, cut, *b[seg])
        out["events"][f] = evs
        trs = {}
        for seg in ("dev", "val"):
            trs[seg] = [t for t in build_trades(d, evs[seg]) if XO.in_segment(t, b) == seg]
        out["trades"][f] = trs
        allt = trs["dev"] + trs["val"]
        rb = XO.random_baseline(d, allt, b, RS.seed_for(key, sym, f, "rnd"))
        out["baseline"][f] = rb
    return out


def run_study(data: dict, key: str) -> dict:
    """data[sym] = list of M5 bars, or an object with .get('M5') that loads them on demand (one symbol in memory at a time)."""
    per, missing = {}, {}
    for sym in SYMBOLS:
        src = data.get(sym) if hasattr(data, "get") else None
        bars = (src.get("M5") if hasattr(src, "get") and not isinstance(src, list) else src) if src is not None else None
        if not bars or len(bars) < WARM + 3000:
            missing[sym] = "no usable M5 candles stored"
            continue
        r = study_symbol(bars, sym, key)
        per[sym] = r
        bars = None
    groups = {s: [s] for s in per}
    pool = [s for s in POOL if s in per]
    if len(pool) > 1:
        groups["POOLED_R"] = pool
    out = {"groups": {}, "missing": missing, "bounds": {s: {k: list(v) for k, v in p["bounds"].items()} for s, p in per.items()},
           "horizon": H, "band": BAND, "hold": HOLD, "meeting_pivots": {s: p["meeting"] for s, p in per.items()},
           "features": list(FEATURES)}
    ps = {"dev": {}, "val": {}}
    for g, members in groups.items():
        gres = {"oracle": {}, "uplift": {}, "trades": {}}
        for seg in ("dev", "val"):
            rs = sorted((t for s in members for t in per[s]["oracle"] if XO.in_segment(t, per[s]["bounds"]) == seg), key=lambda t: t["epoch"])
            gres["oracle"][seg] = XO.stats([t["pnl"] for t in rs], RS.seed_for(key, g, "oracle", seg))
        for f in FEATURES + (CONTROL,):
            up, tr_res = {}, {}
            for seg in ("dev", "val"):
                ex, hits, n_ev, base_sum = [], 0, 0, 0.0
                for s in members:
                    for t, side, h in sorted(per[s]["events"][f][seg]):
                        br = per[s]["base"][(side, seg)]
                        ex.append(h - br)
                        hits += h
                        n_ev += 1
                        base_sum += br
                st = fast_boot(ex, RS.seed_for(key, g, f, seg, "uplift"))
                st.update(events=n_ev, hit_share=(hits / n_ev) if n_ev else None, base_share=(base_sum / n_ev) if n_ev else None)
                st["lift"] = (st["hit_share"] / st["base_share"]) if n_ev and st["base_share"] else None
                st["all_bars_share"] = (sum(per[s]["base_all"][(sd, seg)] for s in members for sd in (1, -1)) / (2 * len(members)))
                up[seg] = st
                if g in FAMILY_GROUPS and f != CONTROL:
                    ps[seg][f"{g}|{f}"] = st.get("p")
            seg_tr = {s: [t for m in members for t in per[m]["trades"][f][s]] for s in ("dev", "val")}
            base = {s: [x for m in members for x in per[m]["baseline"][f][s]] for s in ("dev", "val")}
            cell = {"stage1": {}, "baseline": {}, "pivot_follow": {}}
            for seg in ("dev", "val"):
                trs = sorted(seg_tr[seg], key=lambda t: t["epoch"])
                cell["stage1"][seg] = XO.quick([t["pnl"] for t in trs])
                cell["baseline"][seg] = {"n": len(base[seg]), "avg_r": (sum(base[seg]) / len(base[seg])) if base[seg] else None}
                hitt = [t for t in trs if t["hit"]]
                advs = sorted(t["adv"] for t in hitt)
                cell["pivot_follow"][seg] = {"trades": len(trs), "followed_by_pivot": (len(hitt) / len(trs)) if trs else None,
                                             "fall_before_pivot_median": XO.pct(advs, 0.5), "fall_before_pivot_p90": XO.pct(advs, 0.9)}
            cell["stage2"] = stage2(seg_tr, key, f"{g}|{f}")
            gres["uplift"][f] = up
            gres["trades"][f] = cell
        out["groups"][g] = gres
    adj = {seg: MT.holm(ps[seg]) for seg in ps}
    up_pass = []
    for g in FAMILY_GROUPS:
        if g not in out["groups"]:
            continue
        for f in FEATURES:
            dv, vl = out["groups"][g]["uplift"][f]["dev"], out["groups"][g]["uplift"][f]["val"]
            dv["p_holm"], vl["p_holm"] = adj["dev"].get(f"{g}|{f}"), adj["val"].get(f"{g}|{f}")
            ok = bool(vl.get("events", 0) >= MIN_VAL_EVENTS and dv.get("ci95") and vl.get("ci95") and dv["ci95"][0] > 0
                      and vl["ci95"][0] > 0 and (dv["p_holm"] or 1) < 0.05 and (vl["p_holm"] or 1) < 0.05)
            out["groups"][g]["uplift"][f]["passes"] = ok
            if ok:
                up_pass.append(f"{g}|{f}")
    out["uplift_passed"] = up_pass
    tr_pass = []
    cand = []
    for key_ in up_pass:
        g, f = key_.split("|")
        s2 = out["groups"][g]["trades"][f]["stage2"]
        dvs, vls = s2.get("chosen_dev"), s2.get("chosen_val")
        cell = out["groups"][g]["trades"][f]
        cand.append((key_, dvs, vls, cell))
    pv = {"dev": {k: (c[1] or {}).get("p") for k, c in ((x[0], x) for x in cand)},
          "val": {k: (c[2] or {}).get("p") for k, c in ((x[0], x) for x in cand)}}
    hd, hv = MT.holm(pv["dev"]), MT.holm(pv["val"])
    for key_, dvs, vls, cell in cand:
        ok = bool(dvs and vls and (vls.get("n") or 0) >= MIN_VAL_TRADES and dvs.get("ci95") and vls.get("ci95") and dvs["ci95"][0] > 0
                  and vls["ci95"][0] > 0 and (hd.get(key_) or 1) < 0.05 and (hv.get(key_) or 1) < 0.05
                  and all(cell["baseline"][s]["avg_r"] is not None and (dvs if s == "dev" else vls)["avg_r"] > cell["baseline"][s]["avg_r"]
                          for s in ("dev", "val")))
        cell["meets_rules"] = ok
        if ok:
            tr_pass.append(key_)
    out["trades_passed"] = tr_pass
    if not up_pass:
        out["verdict"] = "No oscillator reading raises the chance of a meeting pivot above the base rate in both periods (Holm-adjusted)."
    elif not tr_pass:
        out["verdict"] = "Some readings raise the pivot chance (" + ", ".join(up_pass) + ") but the trades from them do not meet the rules."
    else:
        out["verdict"] = "Meets the rules on development and validation (not yet the untouched test): " + ", ".join(tr_pass)
    return out
