"""The picture behind a published signal (read-only, additive).

A signal says "entry, stop, target". This module gives the member the same kind of picture the Analysis page draws: the candles
around the setup, the lines the setup is based on (the averages, the bands or the range), the signal candle, and the entry,
stop and target as a coloured zone, with a few plain sentences about what the signal is saying.

Nothing here writes to the database or places a trade. The numbers come from the signal row (already published) and from the
candles of the same instrument, using the same indicator code the scanner used (signals.build). The access rule is the one the
signal list already applies: the levels are only shown once the member has opened the setup, or when the setup has finished."""
import time

from . import radar
from . import signals as S
from .config import INSTRUMENTS

BEFORE = 35            # candles drawn before the signal candle
MAX_BARS = 95          # most candles in the picture
TTL = 45               # seconds a candle download is reused: many members opening the same signal cost Deriv one request
_cache: dict = {}      # (symbol code, timeframe) -> (time, candles)
TF_LABEL = {"M5": "5-minute", "M15": "15-minute", "H1": "1-hour", "H4": "4-hour", "D1": "daily"}
SETUP_NAME = {"ema_pullback": "Trend pullback", "trend_pullback": "Trend pullback", "squeeze_breakout": "Squeeze breakout",
              "range_breakout": "20-bar breakout", "range_reversal": "Range reversal"}


def _r(x):
    return None if x is None else round(float(x), 6)


def _fmt(x):
    x = float(x)
    d = 2 if abs(x) >= 1000 else 3 if abs(x) >= 50 else 4 if abs(x) >= 1 else 5
    return f"{x:,.{d}f}"


async def _series(code: str, tfs: tuple) -> dict:
    """{tf: candles} for one symbol, from the short-lived cache or from Deriv."""
    now, out, need = time.time(), {}, []
    for tf in tfs:
        hit = _cache.get((code, tf))
        if hit and now - hit[0] < TTL:
            out[tf] = hit[1]
        else:
            need.append(tf)
    if need:
        from . import deriv
        got = (await deriv.fetch_multi([code], tuple(need), 300)).get(code) or {}
        for tf in need:
            if got.get(tf):
                _cache[(code, tf)] = (now, got[tf])
                out[tf] = got[tf]
    return out


def _story(setup: str, buy: bool, row: dict, ctx_dir: int, ctx_tf: str) -> list:
    """Plain sentences: what price did, why that is a signal, and what the stop means."""
    side, word = ("BUY", "up") if buy else ("SELL", "down")
    sd = abs(row["entry"] - row["stop"])
    trend = ""
    if ctx_dir:
        agrees = (ctx_dir > 0) == buy
        trend = (f" The {TF_LABEL.get(ctx_tf, ctx_tf)} trend is {'up' if ctx_dir > 0 else 'down'}, "
                 f"{'the same way as this trade.' if agrees else 'against this trade, so take extra care.'}")
    if setup in ("ema_pullback", "trend_pullback"):
        what = (f"Price was trending {word}, pulled back to the fast average (purple), then closed a strong candle back in the "
                f"trend direction.")
        why = f"A pullback that ends in the direction of the trend is a classic point to join it.{trend}"
    elif setup == "squeeze_breakout":
        what = "Price had been squeezed into a tight band (the two lines close together), then one large candle closed outside it."
        why = f"A tight squeeze often ends in a move, and a big close outside the band is the start of it.{trend}"
    elif setup == "range_breakout":
        what = f"Price closed {'above the highest high' if buy else 'below the lowest low'} of the last 20 candles (the dashed level)."
        why = f"A close beyond a 20-candle range means price is leaving the range in the trend direction.{trend}"
    elif setup == "range_reversal":
        what = (f"Price was moving sideways, stretched to the {'lower' if buy else 'upper'} band, and then turned back "
                f"{'up' if buy else 'down'}.")
        why = "In a sideways market, a stretch to the edge followed by a turn often returns toward the middle."
    else:
        what, why = "A rule-based setup was detected on the candle marked on the chart.", trend.strip()
    out = [{"kind": "buy" if buy else "sell", "text": what}, {"kind": "wait", "text": why},
           {"kind": "stop", "text": f"{side} near the entry, stop {_fmt(row['stop'])} ({_fmt(sd)} away), target {_fmt(row['target'])} "
                                    f"({row['rr']:g}R). If price reaches the stop, the idea was wrong, and the loss is already limited "
                                    f"to that distance."}]
    return [s for s in out if s["text"]]


async def build(row: dict) -> dict:
    """The picture for one signal row. Never raises: when the candles cannot be had, {'available': False, 'message': ...}."""
    from . import signal_feed as FEED
    key, style, setup = row["instrument"], row["style"], row["setup"]
    st = FEED.ALL_STYLES.get(style)
    if not st or key not in INSTRUMENTS:
        return {"available": False, "message": "No picture is available for this setup."}
    tf, ctx_tf, per = st["tf"], st["ctx"], FEED.PERIOD[st["tf"]]
    try:
        data = await _series(INSTRUMENTS[key][0], (tf, ctx_tf))
    except Exception as e:
        print(f"[chart] candles failed for {key}: {type(e).__name__}", flush=True)
        data = {}
    series = data.get(tf) or []
    if len(series) < 60:
        return {"available": False, "message": "The chart is not available right now. The levels above are still correct."}
    spiky = radar.family(key) in ("spike", "jump")
    F = S.build(series, spiky)
    idx = next((k for k, e in enumerate(F["epoch"]) if e == row["bar_epoch"]), None)
    if idx is None:
        return {"available": False, "message": "This setup is too old to draw from the live candles."}
    start = max(0, idx - BEFORE)
    end = min(F["n"], idx + 1 + st["horizon"] + 1, start + MAX_BARS)
    win = range(start, end)
    ctx_dir = 0
    if data.get(ctx_tf) and len(data[ctx_tf]) >= 80:
        try:
            ctx_dir = S.ctx_direction(F, S.build(data[ctx_tf], spiky), per, FEED.PERIOD[ctx_tf])[idx]
        except Exception:
            ctx_dir = 0
    buy = row["direction"] > 0
    lines, levels = [], []
    if setup in ("ema_pullback", "trend_pullback"):
        lines = [{"label": "Fast average", "kind": "ema", "vals": [_r(F["e20"][k]) for k in win]},
                 {"label": "Slow average", "kind": "ema2", "vals": [_r(F["e50"][k]) for k in win]}]
    elif setup in ("squeeze_breakout", "range_reversal"):
        lines = [{"label": "Upper band", "kind": "band", "vals": [_r(F["up"][k]) for k in win]},
                 {"label": "Lower band", "kind": "band", "vals": [_r(F["lo"][k]) for k in win]}]
    elif setup == "range_breakout" and idx >= 20:
        lvl = max(F["h"][idx - 20:idx]) if buy else min(F["l"][idx - 20:idx])
        levels.append({"label": "20-bar high" if buy else "20-bar low", "price": _r(lvl), "kind": "ceiling" if buy else "floor"})
    levels += [{"label": "Target", "price": _r(row["target"]), "kind": "tp"},
               {"label": "Entry", "price": _r(row["entry"]), "kind": "entry"},
               {"label": "Stop", "price": _r(row["stop"]), "kind": "sl"}]
    chips = [{"tf": ctx_tf, "label": TF_LABEL.get(ctx_tf, ctx_tf), "dir": "up" if ctx_dir > 0 else "down"}] if ctx_dir else []
    return {"available": True, "id": row["id"], "tf": tf, "tf_label": TF_LABEL.get(tf, tf), "status": row["status"],
            "direction": "BUY" if buy else "SELL", "setup": SETUP_NAME.get(setup, setup), "price": _r(F["c"][end - 1]),
            "candles": [[F["epoch"][k], _r(F["o"][k]), _r(F["h"][k]), _r(F["l"][k]), _r(F["c"][k])] for k in win],
            "marker": idx - start, "lines": lines, "levels": levels, "chips": chips,
            "story": _story(setup, buy, row, ctx_dir, ctx_tf),
            "note": "Drawn from the same candles the setup was detected on. A picture to help you decide, not advice. You decide whether to trade."}


def allowed(row: dict, opened: bool, now: int) -> bool:
    """Same rule as the signal list: levels (and so the picture) once the member opened it, or once the setup is no longer actionable."""
    return opened or not (row["status"] == "open" and now <= row["expires_at"])
