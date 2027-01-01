from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from . import models
from .market_calendar import get_instrument_calendar
from .market_data import TIMEFRAME_SECONDS, candles_checksum
from .market_data_providers import (
    default_licence_reference_for_category,
    default_permitted_usage_for_category,
    default_retention_for_category,
    source_type_to_provider_category,
    validate_dataset_licence_metadata,
)
from .object_storage import ObjectStorageError, archive_dataset

VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CHECKSUM_RE = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_SOURCE_TYPES = frozenset({"deriv_history", "broker_export", "imported"})
TIME_COLUMNS = ("open_time", "timestamp", "time", "date")
PRICE_COLUMNS = ("open", "high", "low", "close")


class DatasetImportError(ValueError):
    """Raised when an imported dataset fails validation or version checks."""


def _parse_time(value: Any, line_no: int) -> datetime:
    if value is None or not str(value).strip():
        raise DatasetImportError(f"CSV row {line_no}: missing timestamp.")
    text = str(value).strip()
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None:
        if not math.isfinite(numeric):
            raise DatasetImportError(f"CSV row {line_no}: invalid timestamp {text!r}.")
        try:
            return datetime.fromtimestamp(numeric, tz=timezone.utc)
        except (OverflowError, OSError, ValueError) as exc:
            raise DatasetImportError(f"CSV row {line_no}: invalid timestamp {text!r}.") from exc
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise DatasetImportError(f"CSV row {line_no}: invalid timestamp {text!r}.") from exc
    if parsed.tzinfo is None:
        raise DatasetImportError(f"CSV row {line_no}: timestamp must include a timezone.")
    return parsed.astimezone(timezone.utc)


def read_csv_rows(path: str | Path) -> list[dict[str, Any]]:
    """Read OHLC candles from a CSV file. Rows are validated later, before any write."""
    csv_path = Path(path)
    try:
        text = csv_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise DatasetImportError(f"Cannot read CSV file {csv_path}: {exc}") from exc
    return parse_csv_text(text)


def parse_csv_text(text: str) -> list[dict[str, Any]]:
    """Parse OHLC candles from CSV text. Rows are validated later, before any write."""
    with io.StringIO(text) as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise DatasetImportError("CSV file has no header row.")
        normalized = {raw: raw.strip().lower() for raw in reader.fieldnames if raw is not None}
        time_column = next(
            (raw for raw, name in normalized.items() if name in TIME_COLUMNS),
            None,
        )
        if time_column is None:
            raise DatasetImportError(
                "CSV must have a time column named open_time, timestamp, time, or date."
            )
        missing = [name for name in PRICE_COLUMNS if name not in normalized.values()]
        if missing:
            raise DatasetImportError(f"CSV is missing required columns: {', '.join(missing)}.")
        price_columns = {
            name: next(raw for raw, norm in normalized.items() if norm == name)
            for name in PRICE_COLUMNS
        }

        rows: list[dict[str, Any]] = []
        for line_no, raw_row in enumerate(reader, start=2):
            values = [raw_row.get(column) for column in normalized]
            if all(value is None or not str(value).strip() for value in values):
                continue
            row: dict[str, Any] = {
                "open_time": _parse_time(raw_row.get(time_column), line_no)
            }
            for name, column in price_columns.items():
                raw_value = raw_row.get(column)
                if raw_value is None or not str(raw_value).strip():
                    raise DatasetImportError(f"CSV row {line_no}: missing {name} price.")
                try:
                    price = float(str(raw_value).strip())
                except ValueError as exc:
                    raise DatasetImportError(
                        f"CSV row {line_no}: {name} price is not a number."
                    ) from exc
                if not math.isfinite(price):
                    raise DatasetImportError(f"CSV row {line_no}: {name} price is not finite.")
                row[name] = price
            rows.append(row)
    if not rows:
        raise DatasetImportError("CSV file has no candle rows.")
    return rows


def validate_and_normalize_rows(
    rows: list[dict[str, Any]],
    timeframe: str,
    spec: dict[str, Any],
    instrument_key: str,
) -> list[dict[str, Any]]:
    """Validate candles and return UTC-normalized copies. Raises DatasetImportError."""
    if timeframe not in TIMEFRAME_SECONDS:
        raise DatasetImportError(
            f"Unsupported timeframe {timeframe!r}. Use one of: {', '.join(TIMEFRAME_SECONDS)}."
        )
    if not rows:
        raise DatasetImportError("Dataset has no candles.")

    tf = TIMEFRAME_SECONDS[timeframe]
    tick = float(spec["tick_size"])
    calendar = get_instrument_calendar(instrument_key)
    normalized: list[dict[str, Any]] = []
    previous: datetime | None = None

    for index, row in enumerate(rows):
        label = f"Row {index + 1}"
        if not isinstance(row, dict):
            raise DatasetImportError(f"{label}: candle must be an object.")
        open_time = row.get("open_time")
        if not isinstance(open_time, datetime) or open_time.tzinfo is None:
            raise DatasetImportError(f"{label}: open_time must be a timezone-aware datetime.")
        open_time = open_time.astimezone(timezone.utc)
        stamp = open_time.timestamp()
        if abs(stamp - round(stamp)) > 1e-6 or int(round(stamp)) % tf != 0:
            raise DatasetImportError(
                f"{label}: open_time {open_time.isoformat()} is not aligned to the {timeframe} boundary."
            )

        prices: dict[str, float] = {}
        for field in PRICE_COLUMNS:
            try:
                value = float(row[field])
            except (KeyError, TypeError, ValueError) as exc:
                raise DatasetImportError(f"{label}: {field} price is missing or not a number.") from exc
            if not math.isfinite(value) or value <= 0:
                raise DatasetImportError(f"{label}: {field} price must be finite and positive.")
            if tick > 0 and abs(value / tick - round(value / tick)) > 1e-5:
                raise DatasetImportError(
                    f"{label}: {field} price {value:g} is not aligned to tick size {tick:g}."
                )
            prices[field] = value

        open_price, high, low, close = (
            prices["open"],
            prices["high"],
            prices["low"],
            prices["close"],
        )
        if high < max(open_price, close) or low > min(open_price, close) or high < low:
            raise DatasetImportError(
                f"{label}: invalid OHLC values. High must be >= open/close and low <= open/close."
            )

        if previous is not None:
            delta = (open_time - previous).total_seconds()
            if delta == 0:
                raise DatasetImportError(f"{label}: duplicate candle time {open_time.isoformat()}.")
            if delta < 0:
                raise DatasetImportError(f"{label}: candles are not in chronological order.")
            if abs(delta - tf) > 1e-6 and not calendar.closes_gap(
                previous + timedelta(seconds=tf), open_time
            ):
                raise DatasetImportError(
                    f"{label}: gap in candle timeline between {previous.isoformat()} and {open_time.isoformat()} "
                    "outside a known market closure."
                )
        previous = open_time
        normalized.append(
            {
                "open_time": open_time,
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
            }
        )
    return normalized


def _canonical_csv(rows: list[dict[str, Any]]) -> bytes:
    lines = ["open_time,open,high,low,close"]
    for row in rows:
        lines.append(
            ",".join(
                [
                    row["open_time"].astimezone(timezone.utc).isoformat(),
                    repr(row["open"]),
                    repr(row["high"]),
                    repr(row["low"]),
                    repr(row["close"]),
                ]
            )
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def import_rows(
    db: Session,
    *,
    instrument_key: str,
    timeframe: str,
    version: str,
    rows: list[dict[str, Any]],
    source_type: str = "imported",
    source_label: str,
    expected_checksum: str | None = None,
    provider_category: str | None = None,
    licence_reference: str | None = None,
    permitted_usage: str | None = None,
    retention_classification: str | None = None,
    retention_expires_at: datetime | None = None,
) -> models.SimDataset:
    """Validate and insert an immutable dataset version. The caller commits."""
    instrument = db.scalar(
        select(models.SimInstrument).where(models.SimInstrument.source_key == instrument_key.strip().lower())
    )
    if instrument is None:
        raise DatasetImportError(f"Instrument {instrument_key!r} is not a loaded pilot instrument.")
    if not instrument.active or not instrument.tradable:
        raise DatasetImportError(f"Instrument {instrument_key!r} is not an active, tradable pilot instrument.")

    timeframe = timeframe.strip().upper()
    version = version.strip()
    source_type = source_type.strip().lower()
    source_label = source_label.strip()
    if not VERSION_RE.fullmatch(version):
        raise DatasetImportError(
            "Version must be 1-64 characters and use only letters, digits, dots, dashes, and underscores."
        )
    if timeframe not in TIMEFRAME_SECONDS:
        raise DatasetImportError(
            f"Unsupported timeframe {timeframe!r}. Use one of: {', '.join(TIMEFRAME_SECONDS)}."
        )
    if source_type not in ALLOWED_SOURCE_TYPES:
        raise DatasetImportError(
            f"Unsupported source type {source_type!r}. Use one of: {', '.join(sorted(ALLOWED_SOURCE_TYPES))}."
        )
    if not source_label:
        raise DatasetImportError("A source label is required.")
    if len(source_label) > 255:
        raise DatasetImportError("Source label must be at most 255 characters.")

    normalized = validate_and_normalize_rows(
        rows, timeframe, instrument.spec, instrument_key=instrument.source_key
    )
    checksum = candles_checksum(normalized)
    if expected_checksum is not None:
        expected = expected_checksum.strip().lower()
        if not CHECKSUM_RE.fullmatch(expected):
            raise DatasetImportError("Expected checksum must be a 64-character SHA-256 hex value.")
        if expected != checksum:
            raise DatasetImportError(
                f"Checksum mismatch. Expected {expected}, computed {checksum}."
            )

    existing = db.scalar(
        select(models.SimDataset).where(
            models.SimDataset.instrument_id == instrument.id,
            models.SimDataset.timeframe == timeframe,
            models.SimDataset.version == version,
        )
    )
    if existing is not None:
        raise DatasetImportError(
            f"Dataset version {version!r} already exists for {instrument.source_key} {timeframe}. "
            "Dataset versions are immutable; import a new version instead."
        )

    resolved_category = (provider_category or source_type_to_provider_category(source_type)).strip().lower()
    resolved_licence = (licence_reference or default_licence_reference_for_category(resolved_category, source_type)).strip()
    resolved_usage = (permitted_usage or default_permitted_usage_for_category(resolved_category)).strip()
    resolved_retention = (retention_classification or default_retention_for_category(resolved_category)).strip()
    try:
        validate_dataset_licence_metadata(
            provider_category=resolved_category,
            source_type=source_type,
            licence_reference=resolved_licence,
            permitted_usage=resolved_usage,
            retention_classification=resolved_retention,
        )
    except ValueError as exc:
        raise DatasetImportError(str(exc)) from exc

    tf = TIMEFRAME_SECONDS[timeframe]
    archive_key = f"datasets/{instrument.source_key}/{timeframe}/{version}.csv"
    try:
        storage_uri = archive_dataset(archive_key, _canonical_csv(normalized))
    except ObjectStorageError as exc:
        raise DatasetImportError(f"Dataset archive upload failed. Nothing was imported: {exc}") from exc
    dataset = models.SimDataset(
        instrument_id=instrument.id,
        timeframe=timeframe,
        version=version,
        source_type=source_type,
        source_label=source_label,
        checksum=checksum,
        start_time=normalized[0]["open_time"],
        end_time=normalized[-1]["open_time"] + timedelta(seconds=tf),
        row_count=len(normalized),
        validation_state="valid",
        storage_uri=storage_uri,
        provider_category=resolved_category,
        licence_reference=resolved_licence,
        permitted_usage=resolved_usage,
        retention_classification=resolved_retention,
        retention_expires_at=retention_expires_at,
    )
    db.add(dataset)
    db.flush()
    db.bulk_insert_mappings(
        models.SimCandle,
        [
            {
                "dataset_id": dataset.id,
                "timeframe": timeframe,
                "open_time": row["open_time"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
            }
            for row in normalized
        ],
    )
    db.flush()
    return dataset


def parse_tick_csv_text(text: str) -> list[dict[str, Any]]:
    """Parse ticks from CSV text. Columns: time column and price, or bid and ask."""
    with io.StringIO(text) as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise DatasetImportError("CSV file has no header row.")
        normalized = {raw: raw.strip().lower() for raw in reader.fieldnames if raw is not None}
        time_column = next(
            (raw for raw, name in normalized.items() if name in TIME_COLUMNS),
            None,
        )
        if time_column is None:
            raise DatasetImportError(
                "CSV must have a time column named open_time, timestamp, time, or date."
            )
        price_column = next((raw for raw, name in normalized.items() if name == "price"), None)
        bid_column = next((raw for raw, name in normalized.items() if name == "bid"), None)
        ask_column = next((raw for raw, name in normalized.items() if name == "ask"), None)
        if price_column is None and (bid_column is None or ask_column is None):
            raise DatasetImportError("Tick CSV must have a price column, or both bid and ask columns.")

        rows: list[dict[str, Any]] = []
        for line_no, raw_row in enumerate(reader, start=2):
            values = [raw_row.get(column) for column in normalized]
            if all(value is None or not str(value).strip() for value in values):
                continue

            def number(column: str, label: str) -> float:
                raw_value = raw_row.get(column)
                if raw_value is None or not str(raw_value).strip():
                    raise DatasetImportError(f"CSV row {line_no}: missing {label} price.")
                try:
                    value = float(str(raw_value).strip())
                except ValueError as exc:
                    raise DatasetImportError(
                        f"CSV row {line_no}: {label} price is not a number."
                    ) from exc
                if not math.isfinite(value) or value <= 0:
                    raise DatasetImportError(f"CSV row {line_no}: {label} price must be finite and positive.")
                return value

            if price_column is not None:
                price = number(price_column, "price")
            else:
                bid = number(bid_column, "bid")
                ask = number(ask_column, "ask")
                if bid > ask:
                    raise DatasetImportError(f"CSV row {line_no}: bid price is greater than ask price.")
                price = (bid + ask) / 2.0
            rows.append(
                {
                    "tick_time": _parse_time(raw_row.get(time_column), line_no),
                    "price": price,
                }
            )
    if not rows:
        raise DatasetImportError("CSV file has no tick rows.")
    return rows


def read_tick_csv_rows(path: str | Path) -> list[dict[str, Any]]:
    csv_path = Path(path)
    try:
        text = csv_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise DatasetImportError(f"Cannot read CSV file {csv_path}: {exc}") from exc
    return parse_tick_csv_text(text)


def validate_tick_rows(
    rows: list[dict[str, Any]],
    spec: dict[str, Any],
    *,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> list[dict[str, Any]]:
    """Validate ticks and return UTC-normalized copies. Raises DatasetImportError."""
    if not rows:
        raise DatasetImportError("Dataset has no ticks.")
    tick = float(spec["tick_size"])
    normalized: list[dict[str, Any]] = []
    previous: datetime | None = None
    for index, row in enumerate(rows):
        label = f"Tick row {index + 1}"
        if not isinstance(row, dict):
            raise DatasetImportError(f"{label}: tick must be an object.")
        tick_time = row.get("tick_time")
        if not isinstance(tick_time, datetime) or tick_time.tzinfo is None:
            raise DatasetImportError(f"{label}: tick_time must be a timezone-aware datetime.")
        tick_time = tick_time.astimezone(timezone.utc)
        try:
            price = float(row["price"])
        except (KeyError, TypeError, ValueError) as exc:
            raise DatasetImportError(f"{label}: price is missing or not a number.") from exc
        if not math.isfinite(price) or price <= 0:
            raise DatasetImportError(f"{label}: price must be finite and positive.")
        if tick > 0 and abs(price / tick - round(price / tick)) > 1e-5:
            raise DatasetImportError(f"{label}: price {price:g} is not aligned to tick size {tick:g}.")
        if start_time is not None and tick_time < start_time.astimezone(timezone.utc):
            raise DatasetImportError(f"{label}: tick time {tick_time.isoformat()} is before the dataset start.")
        if end_time is not None and tick_time >= end_time.astimezone(timezone.utc):
            raise DatasetImportError(f"{label}: tick time {tick_time.isoformat()} is at or after the dataset end.")
        if previous is not None:
            delta = (tick_time - previous).total_seconds()
            if delta == 0:
                raise DatasetImportError(f"{label}: duplicate tick time {tick_time.isoformat()}.")
            if delta < 0:
                raise DatasetImportError(f"{label}: ticks are not in chronological order.")
        previous = tick_time
        normalized.append({"tick_time": tick_time, "price": price})
    return normalized


def ticks_checksum(rows: list[dict[str, Any]]) -> str:
    payload = [
        [row["tick_time"].astimezone(timezone.utc).isoformat(), round(float(row["price"]), 8)]
        for row in rows
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def _canonical_tick_csv(rows: list[dict[str, Any]]) -> bytes:
    lines = ["timestamp,price"]
    for row in rows:
        lines.append(
            ",".join(
                [
                    row["tick_time"].astimezone(timezone.utc).isoformat(),
                    repr(row["price"]),
                ]
            )
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def import_tick_rows(
    db: Session,
    *,
    instrument_key: str,
    timeframe: str,
    version: str,
    rows: list[dict[str, Any]],
    expected_checksum: str | None = None,
) -> models.SimDataset:
    """Attach immutable tick data to an existing non-sample dataset version."""
    instrument = db.scalar(
        select(models.SimInstrument).where(models.SimInstrument.source_key == instrument_key.strip().lower())
    )
    if instrument is None:
        raise DatasetImportError(f"Instrument {instrument_key!r} is not a loaded pilot instrument.")
    timeframe = timeframe.strip().upper()
    version = version.strip()
    if timeframe not in TIMEFRAME_SECONDS:
        raise DatasetImportError(
            f"Unsupported timeframe {timeframe!r}. Use one of: {', '.join(TIMEFRAME_SECONDS)}."
        )
    dataset = db.scalar(
        select(models.SimDataset).where(
            models.SimDataset.instrument_id == instrument.id,
            models.SimDataset.timeframe == timeframe,
            models.SimDataset.version == version,
        )
    )
    if dataset is None:
        raise DatasetImportError(
            f"Dataset {version!r} does not exist for {instrument.source_key} {timeframe}. Import the candles first."
        )
    if dataset.source_type == "sample":
        raise DatasetImportError("Ticks cannot be attached to a generated sample dataset.")
    if int(dataset.tick_count or 0) > 0:
        raise DatasetImportError(
            f"Ticks already exist for dataset version {version!r}. Import a new dataset version instead."
        )
    normalized = validate_tick_rows(
        rows,
        instrument.spec,
        start_time=dataset.start_time,
        end_time=dataset.end_time,
    )
    checksum = ticks_checksum(normalized)
    if expected_checksum is not None:
        expected = expected_checksum.strip().lower()
        if not CHECKSUM_RE.fullmatch(expected):
            raise DatasetImportError("Expected checksum must be a 64-character SHA-256 hex value.")
        if expected != checksum:
            raise DatasetImportError(f"Checksum mismatch. Expected {expected}, computed {checksum}.")
    archive_key = f"datasets/{instrument.source_key}/{timeframe}/{version}.ticks.csv"
    try:
        storage_uri = archive_dataset(archive_key, _canonical_tick_csv(normalized))
    except ObjectStorageError as exc:
        raise DatasetImportError(f"Tick archive upload failed. Nothing was imported: {exc}") from exc
    db.bulk_insert_mappings(
        models.SimTick,
        [
            {
                "dataset_id": dataset.id,
                "tick_time": row["tick_time"],
                "price": row["price"],
            }
            for row in normalized
        ],
    )
    dataset.tick_count = len(normalized)
    dataset.tick_storage_uri = storage_uri
    db.flush()
    return dataset


def import_tick_csv_file(
    db: Session,
    path: str | Path,
    *,
    instrument_key: str,
    timeframe: str,
    version: str,
    expected_checksum: str | None = None,
) -> models.SimDataset:
    rows = read_tick_csv_rows(path)
    return import_tick_rows(
        db,
        instrument_key=instrument_key,
        timeframe=timeframe,
        version=version,
        rows=rows,
        expected_checksum=expected_checksum,
    )


def latest_dataset(db: Session, instrument_id: str) -> models.SimDataset | None:
    """Return the dataset a new session should use: newest real data, else sample."""
    return db.scalar(
        select(models.SimDataset)
        .where(
            models.SimDataset.instrument_id == instrument_id,
            models.SimDataset.validation_state == "valid",
        )
        .order_by(
            case((models.SimDataset.source_type == "sample", 1), else_=0),
            models.SimDataset.created_at.desc(),
            models.SimDataset.id.desc(),
        )
        .limit(1)
    )


def import_csv_file(
    db: Session,
    path: str | Path,
    *,
    instrument_key: str,
    timeframe: str,
    version: str,
    source_type: str = "imported",
    source_label: str | None = None,
    expected_checksum: str | None = None,
    provider_category: str | None = None,
    licence_reference: str | None = None,
    permitted_usage: str | None = None,
    retention_classification: str | None = None,
    retention_expires_at: datetime | None = None,
) -> models.SimDataset:
    csv_path = Path(path)
    rows = read_csv_rows(csv_path)
    label = (source_label or f"Imported from {csv_path.name}").strip()
    return import_rows(
        db,
        instrument_key=instrument_key,
        timeframe=timeframe,
        version=version,
        rows=rows,
        source_type=source_type,
        source_label=label,
        expected_checksum=expected_checksum,
        provider_category=provider_category,
        licence_reference=licence_reference,
        permitted_usage=permitted_usage,
        retention_classification=retention_classification,
        retention_expires_at=retention_expires_at,
    )
