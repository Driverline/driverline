"""Admin-only research jobs and their API: probe Deriv's data, ingest and validate history, run the baselines.
Jobs run one at a time in the background. Nothing here is visible to members."""
import asyncio
import json
import re
import time
from contextlib import closing

import websockets
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from .. import auth, deriv
from ..config import DERIV_WS_URL
from . import features as FT
from . import research as RS
from . import antic as AN, sqe_lite as SQ, candidates as CA, diagnostics as DG, meet as ME, mtf as MTF, xover as XO, signals_service as SS, store, structure as ST, validate as VAL

TF = 300      # the stored timeframe: M5
# Symbols we expect to exist. The codes are NOT confirmed: the probe checks them against Deriv's live symbol list, and
# also finds anything on the list whose name contains "Step" or "Range Break".
EXPECTED = {"stpRNG": "Step Index 100", "stpRNG2": "Step Index 200", "stpRNG3": "Step Index 300",
            "stpRNG4": "Step Index 400", "stpRNG5": "Step Index 500", "RB100": "Range Break 100", "RB200": "Range Break 200",
            "R_25": "Volatility 25 Index", "R_50": "Volatility 50 Index", "R_75": "Volatility 75 Index"}
# Timeframes the ingest job can store. M5 stays the default, so every existing call behaves as before.
TFS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
MAX_BARS = 120000
NAME_RE = re.compile(r"step|range\s*break", re.I)
SYMBOL_RE = re.compile(r"^[A-Za-z0-9_]{2,24}$")
_state = {"running": False, "job": None, "detail": "", "error": None, "started": None}


# ---------------------------------------------------------------- tick helpers (pure, tested)
def tick_sample_stats(times: list, prices: list) -> dict:
    n = len(prices)
    if n < 3:
        return {"n": n}
    gaps = sorted(b - a for a, b in zip(times, times[1:]))
    diffs = [round(abs(b - a), 8) for a, b in zip(prices, prices[1:])]
    flat = sum(1 for d in diffs if d == 0)
    counts = {}
    for d in diffs:
        counts[d] = counts.get(d, 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:3]
    return {"n": n, "span_seconds": times[-1] - times[0], "median_gap_seconds": gaps[len(gaps) // 2],
            "flat_share": flat / len(diffs), "top_step_sizes": [{"size": k, "share": v / len(diffs)} for k, v in top]}


def bar_tick_stats(times: list, prices: list, bar: int = TF) -> dict:
    """Per-bar tick statistics: {bar start: {n, up, down, max_up, max_down, changes}}. The first and last bars of the
    sample are dropped because they are usually partial."""
    groups = {}
    for t, p in zip(times, prices):
        groups.setdefault(t - t % bar, []).append(p)
    keys = sorted(groups)
    out = {}
    for k in keys[1:-1]:
        ps = groups[k]
        up = down = max_up = max_down = ru = rd = changes = 0
        last_sign = 0
        for a, b in zip(ps, ps[1:]):
            s = (b > a) - (b < a)
            if s > 0:
                up += 1; ru += 1; rd = 0
            elif s < 0:
                down += 1; rd += 1; ru = 0
            else:
                ru = rd = 0
            max_up, max_down = max(max_up, ru), max(max_down, rd)
            if s and last_sign and s != last_sign:
                changes += 1
            if s:
                last_sign = s
        out[k] = {"n": len(ps), "up": up, "down": down, "max_up": max_up, "max_down": max_down, "changes": changes}
    return out


async def fetch_ticks(ws, symbol: str, start: int, end: int) -> tuple:
    """All ticks between start and end, oldest first, paged backwards from `end`. Returns (times, prices, info), where
    info says how far back Deriv actually served and why the download stopped."""
    got, cur, pages, reason = {}, end, 0, "reached_start"
    while True:
        try:
            resp = await deriv._request(ws, {"ticks_history": symbol, "end": cur, "count": 5000, "style": "ticks"}, expect="history")
        except Exception as e:
            reason = f"error: {str(e)[:80]}"
            break
        pages += 1
        h = resp["history"]
        times, prices = h.get("times") or [], h.get("prices") or []
        before = len(got)
        for t, p in zip(times, prices):
            if t >= start:
                got[int(t)] = float(p)
        if not times:
            reason = "deriv_returned_no_older_ticks"
            break
        if min(times) <= start:
            break
        if len(got) == before:
            reason = "no_progress"
            break
        cur = int(min(times)) - 1
        await asyncio.sleep(0.15)
    ts = sorted(got)
    info = {"pages": pages, "ticks": len(ts), "oldest": ts[0] if ts else None, "newest": ts[-1] if ts else None,
            "hours": round((ts[-1] - ts[0]) / 3600, 1) if len(ts) > 1 else 0, "stopped": reason}
    return ts, [got[t] for t in ts], info


async def tick_depth(ws, symbol: str, max_pages: int = 40) -> dict:
    """How far back Deriv serves ticks for this symbol (pages of 5,000)."""
    cur, oldest, newest, pages, total, reason = "latest", None, None, 0, 0, "page_limit"
    while pages < max_pages:
        try:
            r = await deriv._request(ws, {"ticks_history": symbol, "end": cur, "count": 5000, "style": "ticks"}, expect="history")
        except Exception as e:
            reason = f"error: {str(e)[:80]}"
            break
        times = r["history"].get("times") or []
        if not times:
            reason = "no_more_data"
            break
        pages += 1
        total += len(times)
        lo, hi = int(min(times)), int(max(times))
        newest = hi if newest is None else newest
        if oldest is not None and lo >= oldest:
            reason = "no_progress"
            break
        oldest, cur = lo, lo - 1
        await asyncio.sleep(0.1)
    return {"pages": pages, "ticks": total, "hours": round((newest - oldest) / 3600, 1) if oldest and newest else 0,
            "stopped": reason}


# ---------------------------------------------------------------- jobs
async def _active(ws) -> dict:
    resp = await deriv._request(ws, {"active_symbols": "brief"}, expect="active_symbols")
    out = {}
    for s in resp["active_symbols"]:
        code = s.get("symbol") or s.get("underlying_symbol")
        if code:
            out[code] = s
    return out


async def probe_job():
    result = {"checked_at": int(time.time()), "symbols": {}}
    async with websockets.connect(DERIV_WS_URL, open_timeout=15, ping_interval=20) as ws:
        active = await _active(ws)
        targets = dict(EXPECTED)
        for code, s in active.items():
            nm = s.get("display_name") or s.get("symbol_name") or ""
            if NAME_RE.search(nm) and code not in targets:
                targets[code] = nm + " (found on Deriv's list)"
        for code, label in targets.items():
            s = active.get(code)
            rec = {"label": label, "expected_code": code in EXPECTED, "listed": s is not None,
                   "display": (s or {}).get("display_name") or (s or {}).get("symbol_name"), "market": (s or {}).get("market"),
                   "submarket": (s or {}).get("submarket"), "depth": {}, "ticks": None}
            _state["detail"] = f"probing {code}"
            if s is not None:
                for tf, gran, count in (("D1", 86400, 5000), ("H4", 14400, 5000), ("H1", 3600, 8000), ("M5", 300, 30000), ("M1", 60, 30000)):
                    try:
                        c = sorted(await deriv._candles(ws, code, gran, count), key=lambda x: int(x["epoch"]))
                        rec["depth"][tf] = {"bars": len(c), "first": int(c[0]["epoch"]) if c else None,
                                            "last": int(c[-1]["epoch"]) if c else None,
                                            "days": round((int(c[-1]["epoch"]) - int(c[0]["epoch"])) / 86400, 1) if c else 0,
                                            "capped_by_request": len(c) >= count}
                    except Exception as e:
                        rec["depth"][tf] = {"error": str(e)[:120]}
                try:
                    r = await deriv._request(ws, {"ticks_history": code, "count": 5000, "end": "latest", "style": "ticks"}, expect="history")
                    rec["ticks"] = tick_sample_stats([int(t) for t in r["history"]["times"]], [float(p) for p in r["history"]["prices"]])
                except Exception as e:
                    rec["ticks"] = {"error": str(e)[:120]}
                try:
                    rec["tick_depth"] = await tick_depth(ws, code)
                except Exception as e:
                    rec["tick_depth"] = {"error": str(e)[:120]}
            result["symbols"][code] = rec
            await asyncio.sleep(0.3)
    rid = store.start_run("probe", params={"expected": list(EXPECTED)})
    store.finish_run(rid, result)


def _validate_and_register(symbol: str, tf: int = TF) -> dict:
    rows = store.load_candles(symbol, tf)
    report = VAL.validate_candles(rows, tf)
    sha = VAL.dataset_hash(rows)
    did = store.register_dataset(symbol, tf, rows, report, sha, report["status"])
    return {"dataset_id": did, "status": report["status"], "reasons": report["reasons"], "rows": len(rows)}


PAGE_PAUSE = 1.2          # seconds between history pages: Deriv limits bulk history ("ticks_history_expensive")
RATE_WAIT = 30            # seconds to wait when Deriv says the limit is reached, then carry on from the same page
RATE_WAITS = 40           # about 20 minutes of waiting per download before giving up


async def _candles_patient(ws, symbol: str, tf: int, count: int) -> list:
    """Like deriv._candles, but paced for long downloads: a rate-limit answer makes it wait and retry the SAME page,
    keeping every page already received, instead of failing the whole download."""
    got, end, waits = {}, "latest", 0
    while len(got) < count:
        try:
            resp = await deriv._request(ws, {"ticks_history": symbol, "adjust_start_time": 1, "count": min(1000, count - len(got)),
                                             "end": end, "style": "candles", "granularity": tf}, expect="candles")
        except RuntimeError as e:
            if "rate limit" in str(e).lower() and waits < RATE_WAITS:
                waits += 1
                _state["detail"] = f"downloading {symbol}: {len(got)} of {count} candles (waiting out Deriv's rate limit)"
                await asyncio.sleep(RATE_WAIT)
                continue
            raise
        page = resp["candles"]
        before = len(got)
        for c in page:
            got[int(c["epoch"])] = c
        if not page or len(got) == before:
            break
        end = int(page[0]["epoch"]) - 1
        _state["detail"] = f"downloading {symbol}: {len(got)} of {count} candles"
        await asyncio.sleep(PAGE_PAUSE)
    return [got[k] for k in sorted(got)][-count:]


async def _ingest_on(ws, symbol: str, days: int, tick_days: int, tf: int):
    """Downloads one symbol and timeframe over an open connection, then validates and registers it."""
    if symbol not in await _active(ws):
        raise RuntimeError(f"{symbol} is not on Deriv's active symbol list. Run the probe to see the real codes.")
    _state["detail"] = f"downloading {symbol} candles"
    candles = await _candles_patient(ws, symbol, tf, min(MAX_BARS, days * 86400 // tf))
    rows = [{"epoch": int(c["epoch"]), "open": float(c["open"]), "high": float(c["high"]), "low": float(c["low"]),
             "close": float(c["close"])} for c in candles]
    while rows and rows[0]["epoch"] % tf:                    # Deriv's first candle can start mid-bar (adjust_start_time)
        rows.pop(0)
    if rows and rows[-1]["epoch"] + tf > time.time():
        rows.pop()                                           # the newest candle is still forming
    await asyncio.to_thread(store.upsert_candles, symbol, tf, rows)
    tick_info = None
    if tick_days:
        _state["detail"] = f"downloading {symbol} ticks ({tick_days} days)"
        end = int(time.time())
        times, prices, tick_info = await fetch_ticks(ws, symbol, end - tick_days * 86400, end)
        stats = await asyncio.to_thread(bar_tick_stats, times, prices)
        await asyncio.to_thread(store.update_tick_stats, symbol, TF, stats)
    _state["detail"] = f"validating {symbol}"
    res = await asyncio.to_thread(_validate_and_register, symbol, tf)
    if tick_info:
        res["ticks"] = tick_info
    rid = store.start_run("ingest", symbol, res["dataset_id"], params={"days": days, "tick_days": tick_days, "tf": tf})
    store.finish_run(rid, res)


async def ingest_job(symbol: str, days: int, tick_days: int, tf: int = TF):
    if tf != TF:
        tick_days = 0                                        # tick statistics are stored for M5 bars only
    async with websockets.connect(DERIV_WS_URL, open_timeout=15, ping_interval=20) as ws:
        await _ingest_on(ws, symbol, days, tick_days, tf)


STUDY_SYMBOLS = ("R_25", "R_50", "R_75", "stpRNG")
STUDY_TFS = ("H4", "H1", "D1")


async def ingest_batch_job(symbols: list, plan: list, days: int = 365):
    """Downloads and validates every symbol/timeframe pair one after the other over ONE connection (Deriv refuses
    bursts of new connections with HTTP 429). `plan` is a list of timeframe names (all using `days`) or of
    (timeframe, days) pairs. A failed pair is recorded and the rest carry on; a refused or dropped connection is
    reopened after a pause, and Deriv's rate limit on bulk history is waited out. Admin-only research data."""
    plan = [(p, days) if isinstance(p, str) else (p[0], p[1]) for p in plan]
    done, total = [], len(symbols) * len(plan)
    cm, ws = None, None
    try:
        for sym in symbols:
            for name, d_days in plan:
                _state["detail"] = f"batch {len(done) + 1} of {total}: {sym} {name}"
                item = {"symbol": sym, "tf": name, "days": d_days}
                for attempt in range(4):
                    try:
                        if ws is None:
                            cm = websockets.connect(DERIV_WS_URL, open_timeout=15, ping_interval=20)
                            ws = await cm.__aenter__()
                        await _ingest_on(ws, sym, d_days, 0, TFS[name])
                        ds = store.latest_dataset(sym, TFS[name])
                        item.pop("error", None)
                        item.update(ok=True, status=ds["status"], rows=ds["row_count"], first=ds["first_epoch"], last=ds["last_epoch"])
                        break
                    except RuntimeError as e:                 # a real answer from Deriv
                        item.update(ok=False, error=f"{type(e).__name__}: {str(e)[:120]}")
                        if "rate limit" in str(e).lower():    # wait the limit out and try the same pair again
                            _state["detail"] = f"batch {len(done) + 1} of {total}: {sym} {name} (waiting out Deriv's rate limit)"
                            await asyncio.sleep(30 * (attempt + 1))
                            continue
                        break
                    except Exception as e:                    # refused, dropped or timed out: reconnect after a pause
                        item.update(ok=False, error=f"{type(e).__name__}: {str(e)[:120]}")
                        if cm is not None and ws is not None:
                            try:
                                await cm.__aexit__(None, None, None)
                            except Exception:
                                pass
                        cm = ws = None
                        await asyncio.sleep(15 * (attempt + 1))
                done.append(item)
                await asyncio.sleep(0.5)
    finally:
        if cm is not None and ws is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                pass
    rid = store.start_run("ingest_batch", params={"symbols": symbols, "plan": plan})
    store.finish_run(rid, {"items": done, "ok": sum(1 for i in done if i["ok"]), "failed": sum(1 for i in done if not i["ok"])})


async def validate_job(symbol: str, tf: int = TF):
    res = await asyncio.to_thread(_validate_and_register, symbol, tf)
    rid = store.start_run("validate", symbol, res["dataset_id"], params={"tf": tf})
    store.finish_run(rid, res)


def _baselines_sync(symbol: str):
    ds = store.latest_dataset(symbol, TF)
    if not ds:
        raise RuntimeError("There is no validated dataset for this symbol. Ingest it first.")
    if ds["status"] == "invalid":
        raise RuntimeError("The latest dataset failed validation, so it cannot be used. See the reasons and re-ingest.")
    bars = store.load_candles(symbol, TF)
    if VAL.dataset_hash(bars) != ds["sha256"]:
        raise RuntimeError("The stored candles changed since they were validated. Validate again first.")
    fh, ch = FT.feature_spec_hash(), store.file_hash(RS.__file__)
    for b in RS.BASELINES:
        store.register_model("baseline", f"baseline:{b}", 1, {"description": RS.BASELINE_DEFINITIONS[b], **{
            "specs": RS.SPECS, "horizon": RS.HORIZON, "cost_atr": RS.COST_ATR, "shares": RS.SHARES}}, fh, ch)
    run_id = store.start_run("baseline", symbol, ds["id"], split=RS.split_bounds(len(bars)), params=RS.config())
    try:
        res = RS.run_baselines(bars, f"{symbol}|{ds['sha256']}",
                               lambda label, seg, params, metrics: store.log_trial(run_id, label, seg, params, metrics))
        res["dataset"] = {"id": ds["id"], "sha256": ds["sha256"], "status": ds["status"]}
        res["feature_spec_hash"] = fh
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


async def baselines_job(symbol: str):
    await asyncio.to_thread(_baselines_sync, symbol)


def _structure_sync(symbol: str, n_surrogates: int):
    ds = store.latest_dataset(symbol, TF)
    if not ds:
        raise RuntimeError("There is no validated dataset for this symbol. Ingest it first.")
    if ds["status"] == "invalid":
        raise RuntimeError("The latest dataset failed validation, so it cannot be used.")
    bars = store.load_candles(symbol, TF)
    if VAL.dataset_hash(bars) != ds["sha256"]:
        raise RuntimeError("The stored candles changed since they were validated. Validate again first.")
    fam = ST.family_of(symbol)
    fh, ch = FT.feature_spec_hash(), store.file_hash(ST.__file__)
    for hyp in ST.FAMILY_TESTS[fam]:        # pre-registration: the hypotheses are on record before any test runs
        store.register_model("hypothesis", f"hypothesis:{fam}:{hyp}", 1, {
            "description": ST.HYPOTHESES[hyp], "family": fam, "alpha": ST.ALPHA, "segments": ["dev", "val"],
            "horizons": ST.EVENT_H.get(hyp), "multiplicity": "Holm within each segment",
            "replication_rule": "significant after adjustment in development AND validation, same direction"}, fh, ch)
    bounds = RS.split_bounds(len(bars))
    run_id = store.start_run("structure", symbol, ds["id"], split={k: list(v) for k, v in bounds.items() if k != "test"},
                             params={"n_surrogates": n_surrogates, "family": fam, "dataset_sha": ds["sha256"]})
    try:
        res = ST.run_structure(bars, symbol, n_surrogates,
                               lambda label, seg, params, metrics: store.log_trial(run_id, label, seg, params, metrics),
                               lambda i, n: _state.update(detail=f"surrogate {i} of {n}"))
        res["dataset"] = {"id": ds["id"], "sha256": ds["sha256"], "status": ds["status"]}
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


async def structure_job(symbol: str, n_surrogates: int):
    await asyncio.to_thread(_structure_sync, symbol, n_surrogates)


def _diagnostics_sync(symbol: str, n_surrogates: int):
    ds = store.latest_dataset(symbol, TF)
    if not ds:
        raise RuntimeError("There is no validated dataset for this symbol. Ingest it first.")
    if ds["status"] == "invalid":
        raise RuntimeError("The latest dataset failed validation, so it cannot be used.")
    bars = store.load_candles(symbol, TF)
    if VAL.dataset_hash(bars) != ds["sha256"]:
        raise RuntimeError("The stored candles changed since they were validated. Validate again first.")
    bounds = RS.split_bounds(len(bars))
    run_id = store.start_run("diagnostics", symbol, ds["id"], split={k: list(v) for k, v in bounds.items() if k != "test"},
                             params={"n_surrogates": n_surrogates, "dataset_sha": ds["sha256"], "stop_atr": DG.STOP_ATR,
                                     "delays": DG.DELAYS, "cost_multiples": DG.COST_MULTS, "blocks": DG.BLOCKS,
                                     "rule": "executable candidate only if the 95% interval is above zero in development and "
                                             "validation with a normal entry, one bar late, and one bar late with doubled costs"})
    try:
        res = DG.run_diagnostics(bars, symbol, n_surrogates, lambda i, n: _state.update(detail=f"block surrogate {i} of {n}"))
        res["dataset"] = {"id": ds["id"], "sha256": ds["sha256"], "status": ds["status"]}
        for r in res["delay_costs"]:
            store.log_trial(run_id, f"{r['baseline']}|delay{r['delay']}|cost{r['cost_mult']}x", "dev+val",
                            {k: r[k] for k in ("baseline", "delay", "cost_mult")}, {"dev": r["dev"], "val": r["val"]})
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


async def diagnostics_job(symbol: str, n_surrogates: int):
    await asyncio.to_thread(_diagnostics_sync, symbol, n_surrogates)


def _mtf_sync():
    data, shas = {}, {}
    for sym in MTF.SYMBOLS:
        tfs = {}
        for name, tf in (("h4", TFS["H4"]), ("h1", TFS["H1"])):
            ds = store.latest_dataset(sym, tf)
            if not ds or ds["status"] == "invalid":
                raise RuntimeError(f"{sym} {name.upper()} has no usable dataset. Use 'Download all for the multi-timeframe study' first.")
            bars = store.load_candles(sym, tf)
            if VAL.dataset_hash(bars) != ds["sha256"]:
                raise RuntimeError(f"The stored {sym} {name.upper()} candles changed since they were validated. Validate again first.")
            tfs[name] = bars
            shas[f"{sym}|{name}"] = ds["sha256"][:12]
        data[sym] = tfs
    key = "|".join(f"{k}={v}" for k, v in sorted(shas.items()))
    store.register_model("hypothesis", "hypothesis:mtf_zigzag_fractal", 1, {
        "description": MTF.__doc__.split("\n\n")[0] if MTF.__doc__ else "", "variants": MTF.DESCRIPTIONS, "auto_manage": MTF.AUTO,
        "min_validation_trades": MTF.MIN_VAL_TRADES, "max_hold_h4_bars": MTF.MAX_HOLD, "warmup_h4_bars": MTF.WARM,
        "segments": ["dev", "val"], "multiplicity": "Holm across symbol groups and variants within each segment",
        "baselines": ["any H4 fractal, fixed 2R", "random bars with the same stop distance, fixed 2R"]},
        FT.feature_spec_hash(), store.file_hash(MTF.__file__))
    run_id = store.start_run("mtf", None, None, params={"datasets": shas, "symbols": list(MTF.SYMBOLS)})
    try:
        res = MTF.run_study(data, key)
        res["datasets"] = shas
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


class _Lazy:
    """Candles of one symbol, loaded from the database only when asked for and never kept: the whole study holds well
    over a million candles, which does not fit in the memory of a small server all at once."""
    def __init__(self, sym, have):
        self.sym, self.have = sym, have

    def get(self, name):
        return store.load_candles(self.sym, TFS[name]) if name in self.have else None


def _xover_sync():
    data, shas = {}, {}
    for sym in XO.SYMBOLS:
        have = set()
        for name in ("M1", "M5", "H1", "H4"):
            ds = store.latest_dataset(sym, TFS[name])
            if not ds or ds["status"] == "invalid":
                continue
            bars = store.load_candles(sym, TFS[name])        # check now, one series at a time, then let it go
            if VAL.dataset_hash(bars) != ds["sha256"]:
                raise RuntimeError(f"The stored {sym} {name} candles changed since they were validated. Validate again first.")
            bars = None
            have.add(name)
            shas[f"{sym}|{name}"] = ds["sha256"][:12]
        if have:
            data[sym] = _Lazy(sym, have)
    if not data:
        raise RuntimeError("No usable candles are stored. Download H1/H4 (and M5/M1 for the scalps) first.")
    key = "|".join(f"{k}={v}" for k, v in sorted(shas.items()))
    store.register_model("hypothesis", "hypothesis:ema_crossover", 1, {
        "description": XO.__doc__.split("\n\n")[0], "configs": {k: list(v) for k, v in XO.CONFIGS.items()},
        "stage1": "crossover to crossover, no stops or targets", "stage2_grid": {"stops_atr": list(XO.STOPS), "targets_atr": list(XO.TARGETS)},
        "min_validation_trades": XO.MIN_VAL_TRADES, "segments": ["dev", "val"], "chosen_on": "development only",
        "baseline": "random entries, same side and holding time"}, FT.feature_spec_hash(), store.file_hash(XO.__file__))
    run_id = store.start_run("xover", None, None, params={"datasets": shas})
    try:
        res = XO.run_study(data, key)
        res["datasets"] = shas
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


async def xover_job():
    _state["detail"] = "running the EMA crossover study"
    await asyncio.to_thread(_xover_sync)


def condense_xover(res: dict) -> dict:
    f = lambda m: "no trades" if not m.get("n") else (f"n={m['n']} {m['avg_r']:+.3f} ATR" + (
        f" [{m['ci95'][0]:+.3f}, {m['ci95'][1]:+.3f}]" if m.get("ci95") else "") + f" win {m['hit'] * 100:.0f}%" + (
        f" PF {m['profit_factor']:.2f}" if m.get("profit_factor") else ""))
    rows = []
    for cid, c in res.get("configs", {}).items():
        for g, gr in c["groups"].items():
            s1, s2, ex = gr["stage1"], gr.get("stage2") or {}, gr["excursions"]["dev"]
            cell = lambda m: "-" if not m else f"stop {m.get('stop')} / target {m.get('target')}"
            rows.append({"config": cid, "group": g, "dev": f(s1["dev"]), "val": f(s1["val"]),
                         "random_dev": gr["baseline"]["dev"].get("avg_r"), "random_val": gr["baseline"]["val"].get("avg_r"),
                         "buy_val": f(gr["direction"]["val"]["buy"]), "sell_val": f(gr["direction"]["val"]["sell"]),
                         "avg_bars": s1["dev"].get("avg_bars"), "meets": gr.get("meets_rules"),
                         "win_mae_median": ex["winners"]["mae_median"], "win_mae_p90": ex["winners"]["mae_p90"],
                         "lose_mfe_median": ex["losers"]["mfe_median"],
                         "stage2": {"chosen": cell(s2.get("chosen_dev")), "chosen_dev": f(s2.get("chosen_dev") or {}),
                                    "chosen_val": f(s2.get("chosen_val") or {}), "base_val": f(s2.get("base_val") or {})}})
    return {"verdict": res.get("verdict"), "rows": rows, "missing": res.get("missing"), "bounds": {k: v["bounds"] for k, v in res.get("configs", {}).items()}}


async def _sqe_collect(symbols: list) -> list:
    """Record Deriv's recent ticks for each symbol (SQE-Lite). Resumes from the last stored tick; a long silence is logged as a gap."""
    out = []
    if await asyncio.to_thread(SQ.total_bytes) >= SQ.max_bytes():
        return [{"status": "capped", "note": f"stored ticks reached the {SQ.max_bytes() / 1e6:.0f} MB cap; nothing recorded"}]
    async with websockets.connect(DERIV_WS_URL, open_timeout=15, ping_interval=20) as ws:
        active = await _active(ws)
        for sym in symbols:
            if sym not in active:
                out.append({"symbol": sym, "status": "not_listed"})
                continue
            start, end, gap = await asyncio.to_thread(SQ.plan_window, sym, int(time.time()))
            lid = await asyncio.to_thread(SQ.log_start, sym, start, end)
            try:
                times, prices, info = await fetch_ticks(ws, sym, start, end)
                new = (await asyncio.to_thread(SQ.store_ticks, sym, times, prices))["new"] if times else 0
                status = "partial" if str(info["stopped"]).startswith("error") else "ok"
                await asyncio.to_thread(SQ.log_finish, lid, status, len(times), new, gap, info["stopped"])
                out.append({"symbol": sym, "status": status, "ticks": len(times), "new": new, "gap_seconds": gap})
            except Exception as e:
                await asyncio.to_thread(SQ.log_finish, lid, "failed", None, None, gap, f"{type(e).__name__}: {str(e)[:100]}")
                out.append({"symbol": sym, "status": "failed", "note": f"{type(e).__name__}"})
            await asyncio.sleep(0.3)
    return out


async def sqe_job(symbols: list):
    _state["detail"] = "recording ticks (SQE-Lite)"
    await _sqe_collect(symbols)


async def sqe_loop():
    """Background recorder, started only when DRIVERLINE_SQE_LITE=1. Never raises; a failed round is retried at the next interval."""
    await asyncio.sleep(90)
    while True:
        try:
            await _sqe_collect(SQ.symbols())
        except Exception as e:
            print(f"[sqe] collection failed: {type(e).__name__}: {str(e)[:100]}", flush=True)
        await asyncio.sleep(SQ.interval())


def _antic_sync():
    data, shas = {}, {}
    for sym in AN.SYMBOLS:
        ds = store.latest_dataset(sym, TFS["M5"])
        if not ds or ds["status"] == "invalid":
            continue
        bars = store.load_candles(sym, TFS["M5"])            # check now, one series at a time, then let it go
        if VAL.dataset_hash(bars) != ds["sha256"]:
            raise RuntimeError(f"The stored {sym} M5 candles changed since they were validated. Validate again first.")
        bars = None
        data[sym] = _Lazy(sym, {"M5"})
        shas[f"{sym}|M5"] = ds["sha256"][:12]
    if not data:
        raise RuntimeError("No usable M5 candles are stored. Download M5 first.")
    key = "|".join(f"{k}={v}" for k, v in sorted(shas.items()))
    store.register_model("hypothesis", "hypothesis:pivot_anticipation", 1, {
        "description": AN.__doc__.split("\n\n")[0], "features": list(AN.FEATURES), "control": AN.CONTROL, "band": AN.BAND,
        "horizon_bars": AN.H, "hold_bars": AN.HOLD, "stage1": "excess hit share over a new-150-bar-extreme control, Holm over features x groups",
        "stage2_grid": {"stops_atr": list(XO.STOPS), "targets_atr": list(XO.TARGETS)}, "min_validation_events": AN.MIN_VAL_EVENTS,
        "min_validation_trades": AN.MIN_VAL_TRADES, "segments": ["dev", "val"]},
        FT.feature_spec_hash(), store.file_hash(AN.__file__))
    run_id = store.start_run("antic", None, None, params={"datasets": shas})
    try:
        res = AN.run_study(data, key)
        res["datasets"] = shas
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


async def antic_job():
    _state["detail"] = "running the pivot anticipation study"
    await asyncio.to_thread(_antic_sync)


def condense_antic(res: dict) -> dict:
    f = lambda m: "no trades" if not m or not m.get("n") else (f"n={m['n']} {m['avg_r']:+.3f} ATR" + (
        f" [{m['ci95'][0]:+.3f}, {m['ci95'][1]:+.3f}]" if m.get("ci95") else "") + f" win {m['hit'] * 100:.0f}%")
    u = lambda m: "-" if not m or not m.get("events") else (
        f"{m['events']} events, pivot follows {m['hit_share'] * 100:.1f}% vs {m['base_share'] * 100:.1f}% at a new 150-bar extreme"
        + (f" (all bars {m['all_bars_share'] * 100:.1f}%)" if m.get("all_bars_share") is not None else "")
        + (f", excess {m['avg'] * 100:+.2f} pts [{m['ci95'][0] * 100:+.2f}, {m['ci95'][1] * 100:+.2f}]" if m.get("ci95") else ""))
    rows = []
    for g, gr in res.get("groups", {}).items():
        rows.append({"group": g, "kind": "oracle", "name": "hindsight ceiling", "dev": f(gr["oracle"]["dev"]), "val": f(gr["oracle"]["val"])})
        for name, c in gr["trades"].items():
            up = gr["uplift"].get(name) or {}
            s2, pf = c.get("stage2") or {}, c.get("pivot_follow") or {}
            cell = lambda m: "-" if not m else f"stop {m.get('stop')} / target {m.get('target')}"
            rows.append({"group": g, "kind": "feature", "name": name, "uplift_dev": u(up.get("dev")), "uplift_val": u(up.get("val")),
                         "passes": up.get("passes"), "meets": c.get("meets_rules"), "dev": f(c["stage1"]["dev"]), "val": f(c["stage1"]["val"]),
                         "random_dev": c["baseline"]["dev"].get("avg_r"), "random_val": c["baseline"]["val"].get("avg_r"),
                         "followed": (pf.get("val") or {}).get("followed_by_pivot"),
                         "fall_median": (pf.get("val") or {}).get("fall_before_pivot_median"),
                         "fall_p90": (pf.get("val") or {}).get("fall_before_pivot_p90"),
                         "stage2": {"chosen": cell(s2.get("chosen_dev")), "chosen_dev": f(s2.get("chosen_dev")),
                                    "chosen_val": f(s2.get("chosen_val")), "base_val": f(s2.get("base_val"))}})
    return {"verdict": res.get("verdict"), "rows": rows, "missing": res.get("missing"), "meeting_pivots": res.get("meeting_pivots"),
            "bounds": res.get("bounds")}


def _meet_sync():
    data, shas = {}, {}
    for sym in ME.SYMBOLS:
        ds = store.latest_dataset(sym, TFS["M5"])
        if not ds or ds["status"] == "invalid":
            continue
        bars = store.load_candles(sym, TFS["M5"])            # check now, one series at a time, then let it go
        if VAL.dataset_hash(bars) != ds["sha256"]:
            raise RuntimeError(f"The stored {sym} M5 candles changed since they were validated. Validate again first.")
        bars = None
        data[sym] = _Lazy(sym, {"M5"})
        shas[f"{sym}|M5"] = ds["sha256"][:12]
    if not data:
        raise RuntimeError("No usable M5 candles are stored. Download M5 first.")
    key = "|".join(f"{k}={v}" for k, v in sorted(shas.items()))
    store.register_model("hypothesis", "hypothesis:zigzag_ema_meeting", 1, {
        "description": ME.__doc__.split("\n\n")[0], "zigzags": {"z8": list(ME.Z8), "z150": list(ME.Z150)}, "ema": [10, 21],
        "window_bars": ME.WINDOW, "filters": list(ME.FILTERS), "exits": list(ME.EXITS), "primary": list(ME.PRIMARY),
        "stage2": "ATR grid plus pivot stops, chosen on development only", "min_validation_trades": ME.MIN_VAL_TRADES,
        "segments": ["dev", "val"], "baseline": "random entries, same side and holding time"},
        FT.feature_spec_hash(), store.file_hash(ME.__file__))
    run_id = store.start_run("meet", None, None, params={"datasets": shas})
    try:
        res = ME.run_study(data, key)
        res["datasets"] = shas
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


async def meet_job():
    _state["detail"] = "running the ZigZag/EMA meeting study"
    await asyncio.to_thread(_meet_sync)


def condense_meet(res: dict) -> dict:
    f = lambda m: "no trades" if not m or not m.get("n") else (f"n={m['n']} {m['avg_r']:+.3f} ATR" + (
        f" [{m['ci95'][0]:+.3f}, {m['ci95'][1]:+.3f}]" if m.get("ci95") else "") + f" win {m['hit'] * 100:.0f}%" + (
        f" PF {m['profit_factor']:.2f}" if m.get("profit_factor") else ""))
    rows = []
    for g, cells in res.get("groups", {}).items():
        for name, c in cells.items():
            s1, s2 = c["stage1"], c.get("stage2") or {}
            row = {"group": g, "cell": name, "dev": f(s1["dev"]), "val": f(s1["val"]),
                   "random_dev": c["baseline"]["dev"].get("avg_r"), "random_val": c["baseline"]["val"].get("avg_r"),
                   "meets": c.get("meets_rules")}
            if c.get("direction"):
                row["buy_val"], row["sell_val"] = f(c["direction"]["val"]["buy"]), f(c["direction"]["val"]["sell"])
            ex = (c.get("excursions") or {}).get("dev")
            if ex:
                row["win_mae_median"], row["win_mae_p90"] = ex["winners"]["mae_median"], ex["winners"]["mae_p90"]
                row["lose_mfe_median"] = ex["losers"]["mfe_median"]
            if s2:
                cell = lambda m: "-" if not m else f"stop {m.get('stop')} / target {m.get('target')}"
                row["stage2"] = {"chosen": cell(s2.get("chosen_dev")), "chosen_dev": f(s2.get("chosen_dev")),
                                 "chosen_val": f(s2.get("chosen_val")), "base_val": f(s2.get("base_val"))}
            rows.append(row)
    return {"verdict": res.get("verdict"), "rows": rows, "missing": res.get("missing"), "observation": res.get("observation"),
            "bounds": res.get("bounds"), "window": res.get("window")}


async def mtf_job():
    _state["detail"] = "running the multi-timeframe study"
    await asyncio.to_thread(_mtf_sync)


def condense_mtf(res: dict) -> dict:
    f = lambda m: "no trades" if not m.get("n") else (f"n={m['n']} {m['avg_r']:+.3f}R" + (
        f" [{m['ci95'][0]:+.3f}, {m['ci95'][1]:+.3f}]" if m.get("ci95") else ""))
    lines = []
    for g, v in res.get("results", {}).items():
        for name in list(MTF.VARIANTS) + ["ANY", "RND"]:
            lines.append({"group": g, "variant": name, "dev": f(v[name]["dev"]), "val": f(v[name]["val"]),
                          "passes": v[name].get("passes") if name in MTF.VARIANTS else None})
    pct = lambda m: "-" if not m.get("n") or m.get("share") is None else f"{m['share'] * 100:.0f}% (n={m['n']})"
    a = [{"symbol": s, "dev": {k: pct(x["dev"]) for k, x in rows.items()}, "val": {k: pct(x["val"]) for k, x in rows.items()}}
         for s, rows in res.get("test_a", {}).items()]
    return {"verdict": res.get("verdict"), "lines": lines, "test_a": a, "triggers": res.get("triggers"), "counts": res.get("counts"),
            "variants": res.get("variants"), "bounds": res.get("bounds")}


async def tick_structure_job(symbol: str):
    async with websockets.connect(DERIV_WS_URL, open_timeout=15, ping_interval=20) as ws:
        if symbol not in await _active(ws):
            raise RuntimeError(f"{symbol} is not on Deriv's active symbol list.")
        _state["detail"] = f"downloading {symbol} ticks (last 24 hours)"
        end = int(time.time())
        times, prices, info = await fetch_ticks(ws, symbol, end - 86400, end)
    _state["detail"] = "analysing ticks"
    res = await asyncio.to_thread(DG.ticks_analysis, times, prices)
    res.update(symbol=symbol, download=info)
    rid = store.start_run("ticks", symbol, params={"window_hours": 24})
    store.finish_run(rid, res)


def _candidates_sync(symbol: str):
    ds = store.latest_dataset(symbol, TF)
    if not ds:
        raise RuntimeError("There is no validated dataset for this symbol. Ingest it first.")
    if ds["status"] == "invalid":
        raise RuntimeError("The latest dataset failed validation, so it cannot be used.")
    bars = store.load_candles(symbol, TF)
    if VAL.dataset_hash(bars) != ds["sha256"]:
        raise RuntimeError("The stored candles changed since they were validated. Validate again first.")
    run_id = store.start_run("candidates", symbol, ds["id"], split={k: list(v) for k, v in RS.split_bounds(len(bars)).items() if k != "test"},
                             params={"grid": CA.GRID, "cost_multiple": CA.COST_MULT, "dataset_sha": ds["sha256"],
                                     "advance_gate": "95% interval above zero in development AND validation, late entry, doubled costs, "
                                                     f"at least {CA.MIN_VAL_TRADES} validation trades",
                                     "test_rule": f"one shot; at least {CA.MIN_TEST_TRADES} trades, interval above zero after doubled "
                                                  "costs, beats the random baseline with the same delay and costs, positive in two of "
                                                  "three time-thirds"})
    try:
        res = CA.search(bars, symbol, lambda label, seg, params, metrics: store.log_trial(run_id, label, seg, params, metrics))
        res["dataset"] = {"id": ds["id"], "sha256": ds["sha256"], "status": ds["status"]}
        if res["advance"]:
            sel = res["selected"]
            res["model_id"] = store.register_model("range_break", f"candidate:{sel['name']}", 1, CA.definition_for(symbol, sel),
                                                   FT.feature_spec_hash(), store.file_hash(CA.__file__))
        store.finish_run(run_id, res)
    except Exception:
        store.finish_run(run_id, {"error": "run failed"}, ok=False)
        raise


async def candidates_job(symbol: str):
    await asyncio.to_thread(_candidates_sync, symbol)


def _candidate_test_sync(run_id: int):
    run = store.get_run(run_id)
    if not run or run["kind"] != "candidates" or run["status"] != "done":
        raise RuntimeError("That candidate search does not exist or has not finished.")
    res = json.loads(run["result"])
    if res.get("test_result") is not None or run["test_unlocked_at"]:
        raise RuntimeError("The untouched test for this search has already been used. It can never be run twice.")
    bars = store.load_candles(run["symbol"], TF)
    result = CA.evaluate_test(bars, res, run_id)           # takes the one-shot lock only after it has a result
    res["test_result"] = result
    store.set_run_result(run_id, res)
    CA.apply_outcome(res["model_id"], result)
    rid = store.start_run("candidate_test", run["symbol"], run["dataset_id"], model_version_id=res["model_id"], params={"search_run": run_id})
    store.finish_run(rid, result)


async def candidate_test_job(run_id: int):
    await asyncio.to_thread(_candidate_test_sync, run_id)


def condense_candidates(res: dict) -> dict:
    rows = sorted([r for r in res.get("candidates", []) if r.get("worst_lower") is not None], key=lambda r: -r["worst_lower"])[:6]
    f = lambda m: "no trades" if not m.get("n") else f"n={m['n']} {m['avg_r']:+.3f} [{m['ci95'][0]:+.3f}, {m['ci95'][1]:+.3f}]" if m.get("ci95") else f"n={m['n']}"
    return {"verdict": res.get("verdict"), "advance": res.get("advance"), "selected": (res.get("selected") or {}).get("name"),
            "model_id": res.get("model_id"), "grid_size": res.get("grid_size"), "test_result": res.get("test_result"),
            "top": [{"name": r["name"], "dev": f(r["dev"]), "val": f(r["val"]), "passes": r["passes_gate"]} for r in rows]}


def condense_diag(res: dict) -> dict:
    """What the Admin page shows: the verdict, delay lines, outcome breakdown, block z-scores and scales."""
    f = lambda m: "-" if not m or m.get("avg_r") is None else (
        f"{m['avg_r']:+.3f}" + ("*" if m.get("ci95") and m["ci95"][0] > 0 else ""))
    delay = []
    for b in DG.FOCUS:
        for r in res.get("delay_costs", []):
            if r["baseline"] == b and r["cost_mult"] == 1:
                delay.append({"baseline": b, "delay": r["delay"], "dev": f(r["dev"]), "val": f(r["val"])})
    dec = []
    for r in res.get("decomposition", []):
        if r["rr"] == 1.5 and r["baseline"] in DG.FOCUS:
            g = lambda m, k: "-" if m.get(f"{k}_share") is None else f"{m[f'{k}_share'] * 100:.0f}% ({'-' if m[f'{k}_avg'] is None else format(m[f'{k}_avg'], '+.2f')})"
            dec.append({"baseline": r["baseline"], "dev": {k: g(r["dev"], k) for k in ("target", "stop", "timeout")} | {"avg_bars": r["dev"].get("avg_bars")},
                        "val": {k: g(r["val"], k) for k in ("target", "stop", "timeout")} | {"avg_bars": r["val"].get("avg_bars")}})
    blk = [{"block": r["block"], "baseline": r["baseline"], "segment": r["segment"], "z": r["z"]} for r in res.get("block_surrogates", [])]
    sc = []
    for r in res.get("scales", []):
        sc.append({"minutes": r["minutes"], "dev": r["dev"].get("p_reverse"), "val": r["val"].get("p_reverse")})
    return {"verdict": res.get("verdict"), "executable": [v["baseline"] for v in res.get("verdicts", []) if v["executable_candidate"]],
            "checks": res.get("verdicts"), "delay": delay, "decomposition": dec, "blocks": blk, "scales": sc,
            "n_surrogates": res.get("n_surrogates")}


# ---------------------------------------------------------------- job runner and API
def _start(coro, job: str, detail: str) -> bool:
    if _state["running"]:
        coro.close()
        return False
    _state.update(running=True, job=job, detail=detail, error=None, started=int(time.time()))

    async def wrapper():
        try:
            await coro
        except Exception as e:
            _state["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            print(f"[engine] {job} failed: {_state['error']}", flush=True)
        finally:
            _state["running"] = False
            _state["detail"] = ""

    asyncio.create_task(wrapper())
    return True


def _symbol(d: dict) -> str:
    s = str(d.get("symbol", "")).strip()
    if not SYMBOL_RE.match(s):
        raise HTTPException(422, "Enter a Deriv symbol code, for example stpRNG")
    return s


def _tf(d: dict) -> int:
    name = str(d.get("tf") or "M5").upper()
    if name not in TFS:
        raise HTTPException(422, "tf must be one of " + ", ".join(TFS))
    return TFS[name]


async def api_probe(request):
    auth.require_admin(request)
    return JSONResponse({"started": _start(probe_job(), "probe", "starting")})


async def api_ingest(request):
    auth.require_admin(request)
    d = await auth._json(request)
    sym = _symbol(d)
    try:
        days, tick_days = int(d.get("days", 180)), int(d.get("tick_days", 0))
    except (TypeError, ValueError):
        raise HTTPException(422, "days must be a whole number")
    tf = _tf(d)
    if tf == TF:
        if not 7 <= days <= 365 or not 0 <= tick_days <= 30:
            raise HTTPException(422, "Use 7 to 365 days of candles and 0 to 30 days of ticks")
    elif not 7 <= days <= 6000:
        raise HTTPException(422, "Use 7 to 6000 days of candles for this timeframe")
    return JSONResponse({"started": _start(ingest_job(sym, days, tick_days, tf), "ingest", f"{sym} {d.get('tf') or 'M5'}")})


async def api_ingest_batch(request):
    auth.require_admin(request)
    d = await auth._json(request)
    symbols = [str(x).strip() for x in (d.get("symbols") or STUDY_SYMBOLS)]
    if not 1 <= len(symbols) <= 6 or not all(SYMBOL_RE.match(x) for x in symbols):
        raise HTTPException(422, "Give 1 to 6 Deriv symbol codes")
    if d.get("plan"):                                          # [{"tf": "M5", "days": 365}, {"tf": "M1", "days": 83}]
        try:
            plan = [(str(x["tf"]).upper(), int(x["days"])) for x in d["plan"]]
        except (TypeError, ValueError, KeyError):
            raise HTTPException(422, "plan must be a list of {tf, days}")
    else:
        try:
            days = int(d.get("days", 365))
        except (TypeError, ValueError):
            raise HTTPException(422, "days must be a whole number")
        plan = [(str(t).upper(), days) for t in (d.get("tfs") or STUDY_TFS)]
    if not 1 <= len(plan) <= 6 or not all(t in TFS for t, _ in plan):
        raise HTTPException(422, "tf must be one of " + ", ".join(TFS))
    for t, dd in plan:
        if not (7 <= dd <= (365 if t == "M5" else 6000)):
            raise HTTPException(422, "Use 7 to 365 days for M5 and 7 to 6000 days for the other timeframes")
    return JSONResponse({"started": _start(ingest_batch_job(symbols, plan), "ingest_batch", f"{len(symbols) * len(plan)} downloads")})


async def api_xover(request):
    auth.require_admin(request)
    return JSONResponse({"started": _start(xover_job(), "xover", "EMA crossover study")})


async def api_sqe(request):
    auth.require_admin(request)
    try:
        d = await request.json()
    except Exception:
        d = {}
    syms = d.get("symbols") if isinstance(d, dict) else None
    syms = [str(x).strip() for x in syms] if isinstance(syms, list) and syms else SQ.symbols()
    if not 1 <= len(syms) <= SQ.MAX_SYMBOLS or not all(SYMBOL_RE.match(x) for x in syms):
        raise HTTPException(422, f"Enter 1 to {SQ.MAX_SYMBOLS} Deriv symbol codes, for example R_50")
    return JSONResponse({"started": _start(sqe_job(syms), "sqe", "SQE-Lite tick recorder: " + ", ".join(syms))})


async def api_antic(request):
    auth.require_admin(request)
    return JSONResponse({"started": _start(antic_job(), "antic", "Pivot anticipation study")})


async def api_meet(request):
    auth.require_admin(request)
    return JSONResponse({"started": _start(meet_job(), "meet", "ZigZag/EMA meeting study")})


async def api_mtf(request):
    auth.require_admin(request)
    return JSONResponse({"started": _start(mtf_job(), "mtf", "multi-timeframe study")})


async def api_validate(request):
    auth.require_admin(request)
    d = await auth._json(request)
    sym = _symbol(d)
    return JSONResponse({"started": _start(validate_job(sym, _tf(d)), "validate", sym)})


async def api_structure(request):
    auth.require_admin(request)
    d = await auth._json(request)
    sym = _symbol(d)
    try:
        n = int(d.get("n_surrogates", ST.SURROGATES_DEFAULT))
    except (TypeError, ValueError):
        raise HTTPException(422, "n_surrogates must be a whole number")
    if not 20 <= n <= 200:
        raise HTTPException(422, "Use 20 to 200 surrogates")
    return JSONResponse({"started": _start(structure_job(sym, n), "structure", sym)})


async def api_diagnostics(request):
    auth.require_admin(request)
    d = await auth._json(request)
    sym = _symbol(d)
    try:
        n = int(d.get("n_surrogates", DG.SURROGATES_DEFAULT))
    except (TypeError, ValueError):
        raise HTTPException(422, "n_surrogates must be a whole number")
    if not 20 <= n <= 100:
        raise HTTPException(422, "Use 20 to 100 surrogates per block size")
    return JSONResponse({"started": _start(diagnostics_job(sym, n), "diagnostics", sym)})


async def api_ticks(request):
    auth.require_admin(request)
    sym = _symbol(await auth._json(request))
    return JSONResponse({"started": _start(tick_structure_job(sym), "ticks", sym)})


async def api_candidates(request):
    auth.require_admin(request)
    sym = _symbol(await auth._json(request))
    return JSONResponse({"started": _start(candidates_job(sym), "candidates", sym)})


async def api_candidate_test(request):
    auth.require_admin(request)
    d = await auth._json(request)
    try:
        run_id = int(d.get("run_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "run_id must be a number")
    if d.get("confirm") is not True:
        raise HTTPException(422, "The untouched test can only be used once. Confirm that you want to use it now.")
    return JSONResponse({"started": _start(candidate_test_job(run_id), "candidate_test", str(run_id))})


async def api_shadow_scan(request):
    auth.require_admin(request)
    if _state["running"]:
        return JSONResponse({"started": False})
    res = await SS.scan_once()
    return JSONResponse({"started": True, "results": res})


async def api_model(request):
    u = auth.require_admin(request)
    d = await auth._json(request)
    try:
        mid = int(d.get("model_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "model_id must be a number")
    action, reason = d.get("action"), str(d.get("reason", "")).strip()[:200]
    m = store.get_model(mid)
    if not m:
        raise HTTPException(404, "No such model")
    if action == "suspend":
        store.set_model_status(mid, "suspended", f"manual by admin {u['id']}: {reason or 'no reason given'}")
    elif action == "resume":
        if m["status"] != "suspended":
            raise HTTPException(409, "Only a suspended model can be resumed")
        if not reason:
            raise HTTPException(422, "Say why it is safe to resume")
        # back to the status it earned: it passed the untouched test, so demo_validated (never approved by resuming)
        store.set_model_status(mid, "demo_validated", f"resumed by admin {u['id']}: {reason}")
    else:
        raise HTTPException(422, "action must be suspend or resume")
    return JSONResponse({"ok": True})


async def api_baselines(request):
    auth.require_admin(request)
    sym = _symbol(await auth._json(request))
    return JSONResponse({"started": _start(baselines_job(sym), "baselines", sym)})


def _condense(res: dict) -> list:
    """Short lines per baseline at the 1.5R target: sample, average result and interval for development and validation."""
    out = []
    for r in res.get("rows", []):
        if r["rr"] != 1.5:
            continue
        f = lambda m: "no trades" if not m.get("n") else (
            f"n={m['n']} avg {m['avg_r']:+.3f}R" + (f" [{m['ci95'][0]:+.3f}, {m['ci95'][1]:+.3f}]" if m.get("ci95") else ""))
        out.append({"baseline": r["baseline"], "dev": f(r["dev"]), "val": f(r["val"])})
    return out


async def api_status(request):
    auth.require_admin(request)

    def read():
        with closing(store.db()) as con:
            probe = con.execute("SELECT result, finished_at FROM research_runs WHERE kind='probe' AND status='done' "
                                "ORDER BY id DESC LIMIT 1").fetchone()
            ds = con.execute("SELECT d.* FROM research_datasets d JOIN (SELECT symbol, tf, MAX(id) mid FROM research_datasets "
                             "GROUP BY symbol, tf) m ON m.mid=d.id ORDER BY d.symbol").fetchall()
            runs = con.execute("SELECT id, symbol, result, finished_at FROM research_runs WHERE kind='baseline' "
                               "AND status='done' ORDER BY id DESC LIMIT 4").fetchall()
            structure = con.execute("SELECT id, symbol, result, finished_at FROM research_runs WHERE kind='structure' "
                                    "AND status='done' ORDER BY id DESC LIMIT 4").fetchall()
            diag = con.execute("SELECT id, symbol, result, finished_at FROM research_runs WHERE kind='diagnostics' "
                               "AND status='done' ORDER BY id DESC LIMIT 3").fetchall()
            tickruns = con.execute("SELECT id, symbol, result, finished_at FROM research_runs WHERE kind='ticks' "
                                   "AND status='done' ORDER BY id DESC LIMIT 3").fetchall()
            cands = con.execute("SELECT id, symbol, result, finished_at, test_unlocked_at FROM research_runs WHERE kind='candidates' "
                                "AND status='done' ORDER BY id DESC LIMIT 2").fetchall()
            mtfrun = con.execute("SELECT id, result, finished_at FROM research_runs WHERE kind='mtf' AND status='done' "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
            xorun = con.execute("SELECT id, result, finished_at FROM research_runs WHERE kind='xover' AND status='done' "
                                "ORDER BY id DESC LIMIT 1").fetchone()
            merun = con.execute("SELECT id, result, finished_at FROM research_runs WHERE kind='meet' AND status='done' "
                                "ORDER BY id DESC LIMIT 1").fetchone()
            anrun = con.execute("SELECT id, result, finished_at FROM research_runs WHERE kind='antic' AND status='done' "
                                "ORDER BY id DESC LIMIT 1").fetchone()
        return probe, ds, runs, structure, diag, tickruns, cands, mtfrun, xorun, merun, anrun

    probe, ds, runs, structure, diag, tickruns, cands, mtfrun, xorun, merun, anrun = await asyncio.to_thread(read)
    datasets = []
    for d in ds:
        rep = json.loads(d["report"])
        datasets.append({"id": d["id"], "symbol": d["symbol"], "status": d["status"], "rows": d["row_count"],
                         "tf": d["tf"], "first": d["first_epoch"], "last": d["last_epoch"], "reasons": rep.get("reasons", []),
                         "tick_stats_share": rep.get("tick_stats_share"), "sha": d["sha256"][:12]})
    out_runs = []
    for r in runs:
        res = json.loads(r["result"])
        out_runs.append({"id": r["id"], "symbol": r["symbol"], "finished_at": r["finished_at"], "notable": res.get("notable", []),
                         "lines": _condense(res), "bounds": res.get("bounds")})
    out_struct = []
    for r in structure:
        res = json.loads(r["result"])
        out_struct.append({"id": r["id"], "symbol": r["symbol"], "family": res.get("family"), "finished_at": r["finished_at"],
                           "verdict": res.get("verdict"), "tests_per_segment": res.get("tests_per_segment"),
                           "n_surrogates": res.get("n_surrogates"),
                           "replicated": [{k: x[k] for k in ("hypothesis", "name", "dev", "val", "dev_p_adj", "val_p_adj")}
                                          for x in res.get("replicated", [])[:10]]})
    out_diag = [{"id": r["id"], "symbol": r["symbol"], "finished_at": r["finished_at"], **condense_diag(json.loads(r["result"]))}
                for r in diag]
    out_ticks = []
    for r in tickruns:
        res = json.loads(r["result"])
        out_ticks.append({"id": r["id"], "symbol": r["symbol"], "finished_at": r["finished_at"], "ticks": res.get("ticks"),
                          "hours": res.get("hours"), "runs_z": (res.get("runs") or {}).get("z"), "acf": res.get("acf"),
                          "variance_ratio": {k: v.get("vr") for k, v in (res.get("variance_ratio") or {}).items()},
                          "scales": res.get("scales"), "note": res.get("note")})
    return JSONResponse({"state": dict(_state), "probe": json.loads(probe["result"]) if probe else None,
                         "datasets": datasets, "runs": out_runs, "structure": out_struct, "diagnostics": out_diag,
                         "tick_runs": out_ticks,
                         "candidates": [{"id": r["id"], "symbol": r["symbol"], "finished_at": r["finished_at"],
                                         "test_used": bool(r["test_unlocked_at"]), **condense_candidates(json.loads(r["result"]))} for r in cands],
                         "mtf": ({"id": mtfrun["id"], "finished_at": mtfrun["finished_at"], **condense_mtf(json.loads(mtfrun["result"]))}
                                 if mtfrun else None),
                         "xover": ({"id": xorun["id"], "finished_at": xorun["finished_at"], **condense_xover(json.loads(xorun["result"]))}
                                   if xorun else None),
                         "meet": ({"id": merun["id"], "finished_at": merun["finished_at"], **condense_meet(json.loads(merun["result"]))}
                                  if merun else None),
                         "antic": ({"id": anrun["id"], "finished_at": anrun["finished_at"], **condense_antic(json.loads(anrun["result"]))}
                                   if anrun else None),
                         "sqe": await asyncio.to_thread(SQ.summary),
                         "shadow": await asyncio.to_thread(SS.summary)})


routes = [
    Route("/api/admin/engine", api_status, methods=["GET"]),
    Route("/api/admin/engine/probe", api_probe, methods=["POST"]),
    Route("/api/admin/engine/ingest", api_ingest, methods=["POST"]),
    Route("/api/admin/engine/ingest/batch", api_ingest_batch, methods=["POST"]),
    Route("/api/admin/engine/mtf", api_mtf, methods=["POST"]),
    Route("/api/admin/engine/xover", api_xover, methods=["POST"]),
    Route("/api/admin/engine/meet", api_meet, methods=["POST"]),
    Route("/api/admin/engine/antic", api_antic, methods=["POST"]),
    Route("/api/admin/engine/sqe", api_sqe, methods=["POST"]),
    Route("/api/admin/engine/validate", api_validate, methods=["POST"]),
    Route("/api/admin/engine/baselines", api_baselines, methods=["POST"]),
    Route("/api/admin/engine/structure", api_structure, methods=["POST"]),
    Route("/api/admin/engine/diagnostics", api_diagnostics, methods=["POST"]),
    Route("/api/admin/engine/ticks", api_ticks, methods=["POST"]),
    Route("/api/admin/engine/candidates", api_candidates, methods=["POST"]),
    Route("/api/admin/engine/candidates/test", api_candidate_test, methods=["POST"]),
    Route("/api/admin/engine/shadow/scan", api_shadow_scan, methods=["POST"]),
    Route("/api/admin/engine/model", api_model, methods=["POST"]),
]
