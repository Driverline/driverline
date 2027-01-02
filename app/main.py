import asyncio
import contextlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import academy, admin, admin_alerts, auth, credits, deriv_login, deriv_trade, ea, journal, push, radar, signal_feed, track, partner, perks, chat, nowpay, naira, wallet, expiry_reminders, rewards, commission, prizes, partners, pending_orders, tg_bot, connect, connect_controls, copy_trading, copy_plan, autotrade, price_alerts, mt5_requests, inbox, recap, deriv_options, simulator_sso, execclub, execclub_billing, execclub_events, execclub_mt5, whatsapp, whatsapp_admin, telegram_support, telegram_support_admin, app_support
from .engine import jobs as engine_jobs
from .engine import signals_service as engine_signals
from .engine import sqe_lite
from .config import INSTRUMENTS, market
from .deriv import fetch_candles, fetch_active_symbols
from .indicators import analyze_all
from .summary import summarize_facts
from .trade_card import generate_trade_card, redact

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
CACHE_TTL = int(os.environ.get("DRIVERLINE_CACHE_SECONDS", 300))
_cache: dict[str, tuple[float, dict]] = {}   # instrument key -> (time, successful card payload)
_locks: dict[str, asyncio.Lock] = {}


async def _facts(key: str):
    if key not in INSTRUMENTS:
        raise HTTPException(404, f"Unknown instrument. Available: {list(INSTRUMENTS)}")
    symbol, name = INSTRUMENTS[key]
    try:
        candles = await fetch_candles(symbol)
    except Exception as e:
        raise HTTPException(502, f"Deriv: {e}")
    return symbol, name, analyze_all(candles), candles


def _closed_note(key: str, candles: dict):
    """Forex and gold close at weekends. If the newest candle is old, say so instead of analysing stale prices."""
    if market(key) == "synthetic":
        return None
    last = max((c[-1]["epoch"] for c in candles.values() if c), default=0)
    if time.time() - last > 3 * 3600:
        return "This market looks closed right now (no new prices for several hours). Analysis resumes when it reopens. No analysis credit was used."
    return None


def _friendly(msg: str) -> str:
    msg = redact(msg)
    low = msg.lower()
    if "claude api 401" in low or "invalid x-api-key" in low or "authentication" in low:
        return "AI analysis is not set up correctly on the server (the Claude key was rejected)."
    if "stray characters" in low:
        return "AI analysis is not set up correctly on the server (the Claude key has stray characters)."
    if "credit balance" in msg:
        return "AI analysis is temporarily unavailable. Computed facts are shown instead."
    if "ANTHROPIC_API_KEY" in msg:
        return "AI analysis is not configured on the server."
    if "structured answer" in msg or "cut off" in msg or "declined" in msg:
        return "The AI could not give an answer this time. Please try again."
    return "AI analysis is temporarily unavailable. Computed facts are shown instead."


def _fresh(key):
    hit = _cache.get(key)
    return hit[1] if hit and time.time() - hit[0] < CACHE_TTL else None


async def healthz(request):
    """Liveness check for the hosting platform. No sign-in and no database read."""
    return JSONResponse({"status": "ok"})


async def instruments(request):
    auth.require_user(request)
    return JSONResponse([{"key": k, "name": v[1]} for k, v in INSTRUMENTS.items()])


async def verify(request):
    auth.require_admin(request)
    try:
        live = await fetch_active_symbols()
    except Exception as e:
        raise HTTPException(502, f"Deriv: {e}")
    return JSONResponse({k: {"code": v[0], "found": v[0] in live} for k, v in INSTRUMENTS.items()})


async def analysis(request):
    auth.require_user(request)
    symbol, name, facts, _ = await _facts(request.path_params["key"])
    return JSONResponse({"symbol": symbol, "name": name, "facts": facts})


async def tradecard(request):
    user = auth.require_user(request)
    key = request.path_params["key"]
    out = _fresh(key)
    if out:
        return JSONResponse({**out, "cached": True})
    async with _locks.setdefault(key, asyncio.Lock()):
        out = _fresh(key)  # another member may have filled the cache while we waited
        if out:
            return JSONResponse({**out, "cached": True})
        symbol, name, facts, candles = await _facts(key)
        out = {"symbol": symbol, "name": name, "facts": facts, "summary": summarize_facts(facts), "card": None}
        closed = _closed_note(key, candles)
        if closed:
            out["card_error"], out["market_closed"] = closed, True
        elif not auth.reserve_quota(user):          # atomic: parallel requests cannot pass the daily limit
            used, limit = auth.quota(user)
            out["card_error"] = f"Daily AI limit reached ({used}/{limit}). Showing computed facts only."
        else:
            try:
                out["card"] = await generate_trade_card(name, facts, real_market=market(key) != "synthetic")
                try:                       # a picture of what would change a NO TRADE (watch_chart.py); never blocks the card
                    from . import watch_chart
                    out["watch"] = watch_chart.build_watch(facts, out["card"], candles)
                except Exception as e:
                    print(f"[watch] could not build the picture: {type(e).__name__}", flush=True)
                try:                       # pending-order options for the same NO TRADE card (pending_orders.py); never blocks the card
                    out["pending"] = pending_orders.build_pending(facts, out["card"], candles, key)
                except Exception as e:
                    print(f"[pending] could not build the orders: {type(e).__name__}: {e}", flush=True)
                if market(key) == "synthetic":
                    radar.record_analysis(key, out["card"])  # feeds Smart Analysis Timing; never raises
                _cache[key] = (time.time(), dict(out))
            except Exception as e:  # fall back to computed facts only
                auth.release_quota(user)               # the analysis was not given: give the credit back
                print(f"[ai] {type(e).__name__}: {redact(str(e))[:300]}", flush=True)
                out["card_error"] = _friendly(str(e))
    return JSONResponse(out)


async def radar_view(request):
    """Smart Analysis Timing. Never calls Claude and never uses an analysis credit."""
    user = auth.require_user(request)
    try:
        return JSONResponse(await radar.get_radar(user, fresh_fn=lambda k: bool(_fresh(k))))
    except Exception as e:
        print(f"[radar] {e}", flush=True)
        return JSONResponse({"status": "unavailable",
                             "message": "Smart Analysis Timing is not available right now. You can still analyse manually."})


@contextlib.asynccontextmanager
async def lifespan(app):
    # A larger worker pool: blocking database work runs in threads (asyncio.to_thread), so it never blocks the main loop
    # and `/healthz` answers fast even when several MT5 programs poll at the same time.
    try:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=24, thread_name_prefix="dl"))
    except Exception as e:
        print(f"[startup] worker pool setup failed: {type(e).__name__}", flush=True)
    try:
        auth.bootstrap_admin()
    except Exception as e:
        print(f"[startup] admin bootstrap failed: {e}", flush=True)
    for _name, _db in (("commission retirement guard", commission.db), ("partner tables", partners.db), ("academy tables", academy.db),
                       ("executive club tables", execclub.db), ("billing tables", credits.db)):   # additive; idempotent
        try:
            await asyncio.to_thread(lambda f=_db: f().close())
        except Exception as e:
            print(f"[startup] {_name} failed: {type(e).__name__}: {e}", flush=True)
    try:                                   # paid users are members while their plan runs, and free after it expires
        await asyncio.to_thread(credits.sync_member_tiers)
    except Exception as e:
        print(f"[startup] member tier sync failed: {type(e).__name__}: {e}", flush=True)
    tasks = await radar.background_loops() if os.environ.get("DRIVERLINE_RADAR", "1") != "0" else []
    if os.environ.get("DRIVERLINE_SIGNALS", "1") != "0":
        tasks.append(asyncio.create_task(signal_feed.signal_loop()))
    if os.environ.get("DRIVERLINE_SIGNALS", "1") != "0" and price_alerts.enabled():     # price alerts: watches only symbols that have an active alert
        tasks.append(asyncio.create_task(price_alerts.alert_loop()))
    if engine_signals.enabled():           # shadow signals for validated research models only; off unless DRIVERLINE_ENGINE_SHADOW=1
        tasks.append(asyncio.create_task(engine_signals.engine_loop()))
    if sqe_lite.enabled():                 # SQE-Lite tick recorder: only when DRIVERLINE_SQE_LITE=1 (engine/sqe_lite.py); research only
        tasks.append(asyncio.create_task(engine_jobs.sqe_loop()))
    if os.environ.get("NOWPAYMENTS_API_KEY"):   # re-checks open crypto orders with NOWPayments, so a lost notification only delays
        tasks.append(asyncio.create_task(nowpay.reconcile_loop()))
    if expiry_reminders.enabled():         # reminders 3 days and 1 day before a plan ends, and a notice when it has ended (expiry_reminders.py)
        tasks.append(asyncio.create_task(expiry_reminders.loop()))
    if recap.enabled():                    # the daily Telegram recap: only when DAILY_RECAP=1 and the bot token and channel are set (recap.py)
        tasks.append(asyncio.create_task(recap.loop()))
    if deriv_options.enabled():            # AutoTrading sessions for Deriv options: only when DERIV_OPTIONS=1 (deriv_options.py)
        tasks.append(asyncio.create_task(deriv_options.auto_loop()))
    yield
    for t in tasks:
        t.cancel()


async def http_error(request, exc):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


routes = [
    Route("/healthz", healthz),
    Route("/api/instruments", instruments),
    Route("/api/verify", verify),
    Route("/api/analysis/{key}", analysis),
    Route("/api/tradecard/{key}", tradecard),
    Route("/api/radar", radar_view),
    *auth.routes,
    *admin.routes,
    *ea.routes,
    *signal_feed.routes,
    *push.routes,
    *credits.routes,
    *nowpay.routes,
    *naira.routes,
    *wallet.routes,
    *expiry_reminders.routes,
    *tg_bot.routes,
    *connect.routes,
    *connect_controls.routes,
    *deriv_login.routes,
    *deriv_trade.routes,
    *deriv_options.routes,
    *partner.routes,
    *perks.routes,
    *chat.routes,
    *track.routes,
    *engine_jobs.routes,
    *journal.routes,
    *pending_orders.routes,
    *copy_trading.routes,
    *autotrade.routes,
    *price_alerts.routes,
    *copy_plan.routes,
    *mt5_requests.routes,
    *inbox.routes,
    *whatsapp.routes,
    *whatsapp_admin.routes,
    *telegram_support.routes,
    *telegram_support_admin.routes,
    *app_support.routes,
    *admin_alerts.routes,
    *recap.routes,
    *rewards.routes,
    *commission.routes,
    *partners.routes,
    *academy.routes,
    *simulator_sso.routes,
    *prizes.routes,
    *execclub.routes,
    *execclub_billing.routes,
    *execclub_events.routes,
    *execclub_mt5.routes,
    Mount("/", app=StaticFiles(directory=str(STATIC_DIR), html=True), name="static"),
]

class _SecurityHeaders:
    """Adds browser security headers to every HTTP response."""
    _HEADERS = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"strict-origin-when-cross-origin"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
        (b"strict-transport-security", b"max-age=31536000"),
        (b"content-security-policy", b"frame-ancestors 'none'"),
    ]

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in self._HEADERS if k not in present]
                message = {**message, "headers": headers}
            await send(message)

        await self.inner(scope, receive, send_with_headers)


app = _SecurityHeaders(Starlette(routes=routes, exception_handlers={HTTPException: http_error}, lifespan=lifespan))
