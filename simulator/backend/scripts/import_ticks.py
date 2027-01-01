"""Attach validated tick data to an existing simulator dataset version.

Run from simulator/backend:
    .venv/bin/python scripts/import_ticks.py \\
        --instrument eurusd --timeframe M1 --version deriv-eurusd-2025-01 \\
        --file /path/to/eurusd_ticks.csv

The CSV must have a time column (open_time, timestamp, time, or date) and a
price column, or both bid and ask columns. Timestamps must be timezone-aware
ISO 8601 or Unix seconds. Ticks are immutable and belong to one dataset
version. Ticks must fall inside the dataset start and end time and be in
strict chronological order. When ticks exist for a dataset bar, replay uses
the tick order for pending orders, trailing stops, stop loss, and take profit.
Bars without ticks keep the conservative OHLC rule.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.dataset_import import (  # noqa: E402
    DatasetImportError,
    import_tick_csv_file,
)
from app.db import SessionLocal, init_db  # noqa: E402
from app.market_data import TIMEFRAME_SECONDS, ensure_instruments  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Import validated ticks for a simulator dataset.")
    parser.add_argument("--instrument", required=True, help="Pilot instrument key: v10 or eurusd")
    parser.add_argument(
        "--timeframe",
        required=True,
        type=str.upper,
        choices=list(TIMEFRAME_SECONDS),
        help="Candle timeframe of the dataset version",
    )
    parser.add_argument("--version", required=True, help="Existing immutable dataset version name")
    parser.add_argument("--file", required=True, help="Path to the tick CSV file")
    parser.add_argument(
        "--checksum",
        default=None,
        help="Optional expected SHA-256 checksum. The import fails if it does not match.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    if settings.database_url.startswith("sqlite:///"):
        db_path = Path(settings.database_url.replace("sqlite:///", "", 1))
        db_path.parent.mkdir(parents=True, exist_ok=True)
    if settings.auto_create_tables:
        init_db()

    with SessionLocal() as db:
        try:
            ensure_instruments(db)
            dataset = import_tick_csv_file(
                db,
                args.file,
                instrument_key=args.instrument,
                timeframe=args.timeframe,
                version=args.version,
                expected_checksum=args.checksum,
            )
            db.commit()
        except DatasetImportError as exc:
            db.rollback()
            print(f"Tick import failed: {exc}", file=sys.stderr)
            return 2
        except Exception:
            db.rollback()
            raise

    print(
        f"Attached {dataset.tick_count} ticks to {args.instrument} {dataset.timeframe} "
        f"{dataset.version}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
