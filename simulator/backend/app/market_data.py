from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .catalogue.pilot import pilot_records

TIMEFRAME_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
SAMPLE_START = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
SAMPLE_BARS = 2880  # 2 days of M1
SAMPLE_VERSION = "sample-2026-12-16"


def ensure_instruments(db: Session) -> list[models.SimInstrument]:
    out = []
    for record in pilot_records():
        instrument = db.scalar(select(models.SimInstrument).where(models.SimInstrument.source_key == record["source_key"]))
        if instrument is None:
            instrument = models.SimInstrument(**record)
            db.add(instrument)
            db.flush()
        out.append(instrument)
    db.commit()
    return out


def build_sample_candles(spec: dict, bars: int = SAMPLE_BARS, start: datetime = SAMPLE_START) -> list[dict]:
    rng = random.Random(int(spec["sample_seed"]))
    vol = float(spec["sample_minute_vol"])
    precision = int(spec["price_precision"])
    tick = float(spec["tick_size"])
    price = float(spec["sample_start_price"])
    rows = []
    for i in range(bars):
        open_time = start + timedelta(minutes=i)
        drift = 0.000002 * math.sin(i / 240.0)
        change = rng.gauss(drift, vol)
        close = max(tick, price * (1.0 + change))
        wick = max(tick, price * vol * (0.25 + rng.random() * 1.1))
        hi = max(price, close) + wick
        lo = min(price, close) - wick
        o = round(price, precision)
        h = round(max(hi, o, close), precision)
        l = round(max(tick, min(lo, o, close)), precision)
        c = round(close, precision)
        rows.append(
            {
                "open_time": open_time,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
            }
        )
        price = c
    return rows


def validate_candles(rows: list[dict], timeframe: str) -> tuple[bool, str]:
    if not rows:
        return False, "dataset has no candles"
    tf = TIMEFRAME_SECONDS.get(timeframe)
    if not tf:
        return False, "unsupported timeframe"
    previous = None
    for row in rows:
        o, h, l, c = row["open"], row["high"], row["low"], row["close"]
        if min(o, h, l, c) <= 0:
            return False, "non-positive price"
        if h < max(o, c) or l > min(o, c) or h < l:
            return False, "invalid high/low"
        if previous is not None and (row["open_time"] - previous).total_seconds() != tf:
            return False, "gap or duplicate in candle timeline"
        previous = row["open_time"]
    return True, "ok"


def candles_checksum(rows: list[dict]) -> str:
    payload = [
        [
            r["open_time"].astimezone(timezone.utc).isoformat(),
            round(r["open"], 8),
            round(r["high"], 8),
            round(r["low"], 8),
            round(r["close"], 8),
        ]
        for r in rows
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def ensure_sample_datasets(db: Session) -> list[models.SimDataset]:
    instruments = ensure_instruments(db)
    out = []
    for instrument in instruments:
        existing = db.scalar(
            select(models.SimDataset).where(
                models.SimDataset.instrument_id == instrument.id,
                models.SimDataset.timeframe == "M1",
                models.SimDataset.version == SAMPLE_VERSION,
            )
        )
        if existing is not None:
            out.append(existing)
            continue
        rows = build_sample_candles(instrument.spec)
        valid, reason = validate_candles(rows, "M1")
        if not valid:
            raise ValueError(f"Sample dataset validation failed for {instrument.source_key}: {reason}")
        start = rows[0]["open_time"]
        end = rows[-1]["open_time"] + timedelta(seconds=TIMEFRAME_SECONDS["M1"])
        dataset = models.SimDataset(
            instrument_id=instrument.id,
            timeframe="M1",
            version=SAMPLE_VERSION,
            source_type="sample",
            source_label="Generated sample data for local development. Not historical market data.",
            checksum=candles_checksum(rows),
            start_time=start,
            end_time=end,
            row_count=len(rows),
            validation_state="valid",
            storage_uri=None,
            provider_category="synthetic_fixture",
            licence_reference="internal-generated-sample",
            permitted_usage="development_testing",
            retention_classification="permanent_internal",
        )
        db.add(dataset)
        db.flush()
        db.bulk_insert_mappings(
            models.SimCandle,
            [
                {
                    "dataset_id": dataset.id,
                    "timeframe": "M1",
                    "open_time": r["open_time"],
                    "open": r["open"],
                    "high": r["high"],
                    "low": r["low"],
                    "close": r["close"],
                }
                for r in rows
            ],
        )
        db.commit()
        out.append(dataset)
    return out


def seed_if_empty(db: Session) -> None:
    if db.scalar(select(models.SimInstrument).limit(1)) is None:
        ensure_sample_datasets(db)
