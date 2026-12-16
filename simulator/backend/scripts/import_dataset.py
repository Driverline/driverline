"""Import and validate a historical candle dataset for a pilot instrument.

Run from simulator/backend:
    .venv/bin/python scripts/import_dataset.py \\
        --instrument eurusd --timeframe M1 --version deriv-eurusd-2025-01 \\
        --source-type deriv_history --source-label "Deriv M1 export" \\
        --file /path/to/eurusd_m1.csv

The CSV must have columns open_time (or timestamp/time/date), open, high, low,
close. Timestamps must be timezone-aware ISO 8601 or Unix seconds. The import is
all-or-nothing and immutable: a version cannot be overwritten. Timeline gaps are
skipped only when the whole gap lies inside a closure window for that instrument in
app/catalogue/closure_calendar.json (for example forex weekends and holidays). Other
gaps are rejected. Edit that calendar file to add or remove closure windows; it is
simulator validation policy, not broker-confirmed trading hours.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.dataset_import import (  # noqa: E402
    ALLOWED_SOURCE_TYPES,
    DatasetImportError,
    import_csv_file,
)
from app.db import SessionLocal, init_db  # noqa: E402
from app.market_data import TIMEFRAME_SECONDS, ensure_instruments  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Import a validated OHLC dataset for the simulator.")
    parser.add_argument("--instrument", required=True, help="Pilot instrument key: v10 or eurusd")
    parser.add_argument(
        "--timeframe",
        required=True,
        type=str.upper,
        choices=list(TIMEFRAME_SECONDS),
        help="Candle timeframe",
    )
    parser.add_argument("--version", required=True, help="Immutable dataset version name")
    parser.add_argument(
        "--source-type",
        default="imported",
        choices=sorted(ALLOWED_SOURCE_TYPES),
        help="Source category stored with the dataset",
    )
    parser.add_argument("--source-label", default=None, help="Human-readable source description")
    parser.add_argument("--file", required=True, help="Path to the CSV file")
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
            dataset = import_csv_file(
                db,
                args.file,
                instrument_key=args.instrument,
                timeframe=args.timeframe,
                version=args.version,
                source_type=args.source_type,
                source_label=args.source_label,
                expected_checksum=args.checksum,
            )
            db.commit()
        except DatasetImportError as exc:
            db.rollback()
            print(f"Import failed: {exc}", file=sys.stderr)
            return 2
        except Exception:
            db.rollback()
            raise

    print(
        f"Imported {dataset.instrument_id} {dataset.timeframe} {dataset.version}: "
        f"{dataset.row_count} bars, checksum {dataset.checksum}, "
        f"{dataset.start_time.isoformat()} to {dataset.end_time.isoformat()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
