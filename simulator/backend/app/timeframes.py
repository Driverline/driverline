"""Causal higher-timeframe candle aggregation from closed base bars.

Aggregation only uses bars that are already released by the session clock.
Only complete buckets are returned, so a higher-timeframe candle never changes
after it is shown and never includes future bars.
"""
from __future__ import annotations

from datetime import timezone
from typing import Any

from .market_data import TIMEFRAME_SECONDS


class TimeframeError(ValueError):
    """Raised when a requested timeframe cannot be built from the base data."""


def validate_target_timeframe(base_timeframe: str, target_timeframe: str) -> None:
    if target_timeframe not in TIMEFRAME_SECONDS:
        raise TimeframeError(
            f"Unsupported timeframe {target_timeframe!r}. Use one of: {', '.join(TIMEFRAME_SECONDS)}."
        )
    base_seconds = TIMEFRAME_SECONDS[base_timeframe]
    target_seconds = TIMEFRAME_SECONDS[target_timeframe]
    if target_seconds < base_seconds or target_seconds % base_seconds != 0:
        raise TimeframeError(
            f"Timeframe {target_timeframe} cannot be built from {base_timeframe} bars."
        )


def aggregate_rows(
    rows: list[dict[str, Any]],
    *,
    base_timeframe: str,
    target_timeframe: str,
) -> list[dict[str, Any]]:
    """Aggregate ascending base rows into complete target-timeframe candles."""
    validate_target_timeframe(base_timeframe, target_timeframe)
    base_seconds = TIMEFRAME_SECONDS[base_timeframe]
    target_seconds = TIMEFRAME_SECONDS[target_timeframe]
    if target_seconds == base_seconds:
        return [
            {
                "time": int(row["open_time"].astimezone(timezone.utc).timestamp()),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
            }
            for row in rows
        ]

    ratio = target_seconds // base_seconds
    buckets: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    current_start: int | None = None
    count = 0
    last_open: int | None = None

    def finish() -> None:
        nonlocal current, current_start, count, last_open
        # A bucket is complete only when it has every base bar and ends on time.
        if (
            current is not None
            and current_start is not None
            and count == ratio
            and last_open is not None
            and last_open + base_seconds == current_start + target_seconds
        ):
            buckets.append(current)
        current = None
        current_start = None
        count = 0
        last_open = None

    for row in rows:
        open_time = row["open_time"]
        stamp = int(open_time.astimezone(timezone.utc).timestamp())
        bucket_start = (stamp // target_seconds) * target_seconds
        if current_start is not None and bucket_start != current_start:
            finish()
        if current is None:
            current = {
                "time": bucket_start,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
            }
            current_start = bucket_start
            count = 0
        else:
            current["high"] = max(current["high"], float(row["high"]))
            current["low"] = min(current["low"], float(row["low"]))
            current["close"] = float(row["close"])
        count += 1
        last_open = stamp
    finish()
    return buckets

