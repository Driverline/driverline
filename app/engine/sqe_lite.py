"""SQE-Lite: a tick recorder that needs no VPS. It pulls Deriv's recent ticks (the same feed the app already uses) and keeps them,
packed and compressed, one row per symbol and UTC hour, in its own table. Research only: no signals, no trading, nothing shown to members.

Isolation (SQE governing rules): additive tables only (`sqe_tick_chunks`, `sqe_collect_log`); imports nothing from the MT5/EA, copy
trading, billing or signal code; the automatic loop runs only when DRIVERLINE_SQE_LITE=1 and the admin routes are admin only.
This module is storage and checks only. The network part lives in jobs.py (`sqe_job`, `sqe_loop`) next to the other Deriv downloads.

Storage: prices are scaled to integers (price / point, exact or the chunk falls back to 64-bit floats), then the time and price
steps are zig-zag varints inside zlib, then base64 text so SQLite and PostgreSQL treat it the same. About 5 KB per hour per symbol."""
import base64
import hashlib
import os
import struct
import time
import zlib
from contextlib import closing

from .. import dbx

SCHEMA = """
    CREATE TABLE IF NOT EXISTS sqe_tick_chunks(symbol TEXT NOT NULL, hour BIGINT NOT NULL, n INTEGER NOT NULL,
        first_epoch BIGINT NOT NULL, last_epoch BIGINT NOT NULL, max_gap INTEGER NOT NULL, decimals INTEGER NOT NULL,
        mode TEXT NOT NULL, data TEXT NOT NULL, bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, updated_at BIGINT NOT NULL,
        PRIMARY KEY(symbol, hour));
    CREATE TABLE IF NOT EXISTS sqe_collect_log(id {ID}, symbol TEXT NOT NULL, started_at BIGINT NOT NULL, finished_at BIGINT,
        requested_from BIGINT, requested_to BIGINT, ticks INTEGER, new_ticks INTEGER, gap_seconds INTEGER, status TEXT NOT NULL,
        note TEXT);
    CREATE INDEX IF NOT EXISTS ix_sqe_log_symbol ON sqe_collect_log(symbol, id)"""

INITIAL_HOURS = 24            # first collection for a symbol: this far back
MAX_BACKFILL_HOURS = 48       # never ask Deriv for more than this in one go; anything older is recorded as a gap
BIG_GAP_SECONDS = 120         # a hole inside an hour longer than this is reported
DEFAULT_SYMBOLS = ("R_50",)
MAX_SYMBOLS = 4


def db():
    return dbx.connect("sqe", SCHEMA)


def enabled() -> bool:
    return os.environ.get("DRIVERLINE_SQE_LITE", "0") == "1"


def symbols() -> list:
    raw = os.environ.get("DRIVERLINE_SQE_SYMBOLS", "")
    out = [s.strip() for s in raw.split(",") if s.strip()] or list(DEFAULT_SYMBOLS)
    return out[:MAX_SYMBOLS]


def interval() -> int:
    try:
        return max(120, int(os.environ.get("DRIVERLINE_SQE_INTERVAL", "600")))
    except ValueError:
        return 600


def max_bytes() -> int:
    try:
        return int(float(os.environ.get("DRIVERLINE_SQE_MAX_MB", "80")) * 1_000_000)
    except ValueError:
        return 80_000_000


# ---------------------------------------------------------------- packing
def _put(out: bytearray, v: int) -> None:
    v = (v << 1) ^ (v >> 63) if v < 0 else v << 1          # zig-zag
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)


def _get(buf: bytes, i: int):
    shift = v = 0
    while True:
        b = buf[i]
        i += 1
        v |= (b & 0x7F) << shift
        if b < 0x80:
            break
        shift += 7
    return (v >> 1) ^ -(v & 1), i


def decimals_of(prices: list) -> int:
    """Smallest number of decimals (0 to 8) that reproduces every price exactly, or -1 when none does."""
    for d in range(0, 9):
        k = 10 ** d
        if all(round(p * k) / k == p for p in prices):          # exact, so unpack returns the very same floats
            return d
    return -1


def pack(times: list, prices: list) -> dict:
    """times: strictly increasing ints (seconds); prices: floats. Returns the stored fields (without symbol and hour)."""
    n = len(times)
    if n == 0 or n != len(prices) or any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("ticks must be non-empty, equal in length and strictly increasing in time")
    d = decimals_of(prices)
    out = bytearray(struct.pack(">I", n))
    if d >= 0:
        k = 10 ** d
        ints = [int(round(p * k)) for p in prices]
        out += struct.pack(">q", times[0])
        _put(out, ints[0])
        for i in range(1, n):
            _put(out, times[i] - times[i - 1])
            _put(out, ints[i] - ints[i - 1])
        mode = "int"
    else:
        out += struct.pack(">q", times[0])
        for i in range(1, n):
            _put(out, times[i] - times[i - 1])
        out += struct.pack(f">{n}d", *prices)
        mode = "f64"
    raw = zlib.compress(bytes(out), 9)
    return {"n": n, "first_epoch": times[0], "last_epoch": times[-1], "decimals": max(d, 0), "mode": mode,
            "max_gap": max((b - a for a, b in zip(times, times[1:])), default=0),
            "data": base64.b64encode(raw).decode(), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def unpack(row: dict) -> tuple:
    raw = base64.b64decode(row["data"])
    if hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("stored tick chunk failed its checksum")
    buf = zlib.decompress(raw)
    n = struct.unpack(">I", buf[:4])[0]
    t0 = struct.unpack(">q", buf[4:12])[0]
    i = 12
    times, prices = [t0], []
    if row["mode"] == "int":
        k = 10 ** row["decimals"]
        v, i = _get(buf, i)
        cur = v
        prices.append(cur / k)
        for _ in range(n - 1):
            dt, i = _get(buf, i)
            dv, i = _get(buf, i)
            times.append(times[-1] + dt)
            cur += dv
            prices.append(cur / k)
    else:
        for _ in range(n - 1):
            dt, i = _get(buf, i)
            times.append(times[-1] + dt)
        prices = list(struct.unpack(f">{n}d", buf[i:i + 8 * n]))
    return times, prices


# ---------------------------------------------------------------- storage
def hour_of(epoch: int) -> int:
    return int(epoch) // 3600 * 3600


def store_ticks(symbol: str, times: list, prices: list) -> dict:
    """Merge ticks into their hourly chunks (a tick already stored is overwritten by the new value). Returns how many ticks were new."""
    by_hour = {}
    for t, p in zip(times, prices):
        by_hour.setdefault(hour_of(t), {})[int(t)] = float(p)
    new = 0
    now = int(time.time())
    with closing(db()) as con:
        for h, got in sorted(by_hour.items()):
            old = con.execute("SELECT * FROM sqe_tick_chunks WHERE symbol=? AND hour=?", (symbol, h)).fetchone()
            merged = {}
            if old:
                ot, op = unpack(dict(old))
                merged.update(zip(ot, op))
            before = len(merged)
            merged.update(got)
            new += len(merged) - before
            ts = sorted(merged)
            c = pack(ts, [merged[t] for t in ts])
            con.execute("INSERT INTO sqe_tick_chunks(symbol,hour,n,first_epoch,last_epoch,max_gap,decimals,mode,data,bytes,sha256,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol,hour) DO UPDATE SET n=excluded.n, first_epoch=excluded.first_epoch, "
                        "last_epoch=excluded.last_epoch, max_gap=excluded.max_gap, decimals=excluded.decimals, mode=excluded.mode, "
                        "data=excluded.data, bytes=excluded.bytes, sha256=excluded.sha256, updated_at=excluded.updated_at",
                        (symbol, h, c["n"], c["first_epoch"], c["last_epoch"], c["max_gap"], c["decimals"], c["mode"], c["data"],
                         c["bytes"], c["sha256"], now))
        con.commit()
    return {"new": new, "hours": len(by_hour)}


def latest_epoch(symbol: str):
    with closing(db()) as con:
        r = con.execute("SELECT MAX(last_epoch) m FROM sqe_tick_chunks WHERE symbol=?", (symbol,)).fetchone()
    return int(r["m"]) if r and r["m"] is not None else None


def total_bytes() -> int:
    with closing(db()) as con:
        r = con.execute("SELECT COALESCE(SUM(bytes),0) b FROM sqe_tick_chunks").fetchone()
    return int(r["b"])


def load(symbol: str, start: int, end: int) -> tuple:
    """(times, prices) of the stored ticks with start <= time <= end, oldest first."""
    ts, ps = [], []
    with closing(db()) as con:
        rows = con.execute("SELECT * FROM sqe_tick_chunks WHERE symbol=? AND hour>=? AND hour<=? ORDER BY hour",
                           (symbol, hour_of(start), hour_of(end))).fetchall()
    for r in rows:
        t, p = unpack(dict(r))
        for a, b in zip(t, p):
            if start <= a <= end:
                ts.append(a)
                ps.append(b)
    return ts, ps


def plan_window(symbol: str, now: int) -> tuple:
    """(start, end, gap_seconds): what to ask Deriv for. gap_seconds is how much time between the last stored tick and the start of the
    request cannot be recovered (the request was capped at MAX_BACKFILL_HOURS)."""
    last = latest_epoch(symbol)
    floor = now - MAX_BACKFILL_HOURS * 3600
    if last is None:
        return now - INITIAL_HOURS * 3600, now, 0
    start = last + 1
    if start < floor:
        return floor, now, floor - start
    return start, now, 0


def log_start(symbol: str, start: int, end: int) -> int:
    with closing(db()) as con:
        i = con.insert("INSERT INTO sqe_collect_log(symbol,started_at,requested_from,requested_to,status) VALUES(?,?,?,?,'running')",
                       (symbol, int(time.time()), start, end))
        con.commit()
    return i


def log_finish(lid: int, status: str, ticks=None, new=None, gap=0, note="") -> None:
    with closing(db()) as con:
        con.execute("UPDATE sqe_collect_log SET finished_at=?, status=?, ticks=?, new_ticks=?, gap_seconds=?, note=? WHERE id=?",
                    (int(time.time()), status, ticks, new, int(gap or 0), note[:200], lid))
        con.commit()


# ---------------------------------------------------------------- reports
def coverage(symbol: str) -> dict:
    with closing(db()) as con:
        rows = [dict(r) for r in con.execute("SELECT hour, n, first_epoch, last_epoch, max_gap, bytes FROM sqe_tick_chunks WHERE symbol=? "
                                             "ORDER BY hour", (symbol,)).fetchall()]
        log = con.execute("SELECT * FROM sqe_collect_log WHERE symbol=? ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
    if not rows:
        return {"symbol": symbol, "ticks": 0, "chunks": 0, "last_collect": dict(log) if log else None}
    have = {r["hour"] for r in rows}
    first, last = rows[0]["hour"], rows[-1]["hour"]
    missing = [h for h in range(first, last + 1, 3600) if h not in have]
    # the first and last chunk may be partial hours; interior chunks are expected to be near-full
    big = [r["hour"] for r in rows if r["max_gap"] > BIG_GAP_SECONDS]
    return {"symbol": symbol, "ticks": sum(r["n"] for r in rows), "chunks": len(rows), "first": rows[0]["first_epoch"],
            "last": rows[-1]["last_epoch"], "hours_spanned": (last - first) // 3600 + 1, "missing_hours": len(missing),
            "missing_hours_list": missing[:12], "hours_with_big_gaps": len(big), "bytes": sum(r["bytes"] for r in rows),
            "last_collect": dict(log) if log else None}


def check_against_candles(symbol: str, hours: int = 6) -> dict:
    """Rebuild one-minute candles from the stored ticks and compare them with the candles already stored by the research engine
    (Deriv's own candles): proves the recorder captured the same market."""
    end = latest_epoch(symbol)
    if end is None:
        return {"compared": 0}
    start = max(hour_of(end) - hours * 3600, 0)
    ts, ps = load(symbol, start, end)
    bars = {}
    for t, p in zip(ts, ps):
        m = t // 60 * 60
        b = bars.get(m)
        if b is None:
            bars[m] = [p, p, p, p]
        else:
            b[1], b[2], b[3] = max(b[1], p), min(b[2], p), p
    try:
        with closing(db()) as con:
            rows = con.execute("SELECT epoch, open, high, low, close FROM market_candles WHERE symbol=? AND tf=60 AND epoch>=? AND epoch<=?",
                               (symbol, start + 60, end - 120)).fetchall()
    except Exception:
        return {"compared": 0}
    n = close_ok = high_ok = low_ok = 0
    for r in rows:
        b = bars.get(int(r["epoch"]))
        if not b:
            continue
        n += 1
        close_ok += abs(b[3] - r["close"]) < 1e-6
        high_ok += abs(b[1] - r["high"]) < 1e-6
        low_ok += abs(b[2] - r["low"]) < 1e-6
    return {"compared": n, "close_match": (close_ok / n) if n else None, "high_match": (high_ok / n) if n else None,
            "low_match": (low_ok / n) if n else None}


def summary() -> dict:
    with closing(db()) as con:
        syms = [r["symbol"] for r in con.execute("SELECT DISTINCT symbol FROM sqe_tick_chunks ORDER BY symbol").fetchall()]
    cfg = symbols()
    out = {"enabled": enabled(), "configured_symbols": cfg, "interval_seconds": interval(), "cap_mb": max_bytes() / 1e6,
           "stored_mb": round(total_bytes() / 1e6, 2), "symbols": []}
    for s in dict.fromkeys(list(cfg) + syms):
        c = coverage(s)
        try:
            c["check"] = check_against_candles(s)
        except Exception:
            c["check"] = {"compared": 0}
        out["symbols"].append(c)
    return out
