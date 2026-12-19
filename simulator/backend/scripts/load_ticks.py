"""Measure tick replay speed on a temporary local SQLite database.

This is a smoke check, not a benchmark of production hardware. It seeds the
generated sample M1 data, attaches synthetic ticks to every bar for one open
position, advances one session over the ticks, and reports throughput.

Run from simulator/backend:

  .venv/bin/python scripts/load_ticks.py --bars 2880 --ticks-per-bar 60
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test tick replay throughput.")
    parser.add_argument("--bars", type=int, default=2880)
    parser.add_argument("--ticks-per-bar", type=int, default=60)
    parser.add_argument("--keep-db", action="store_true", help="Keep the temporary SQLite file.")
    args = parser.parse_args()

    backend_dir = Path(__file__).resolve().parents[1]
    db_path = backend_dir / "data" / "load_ticks.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    os.environ["SIM_DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["SIM_AUTO_SEED"] = "1"
    os.environ["SIM_AUTO_CREATE_TABLES"] = "1"
    sys.path.insert(0, str(backend_dir))

    from sqlalchemy import select  # noqa: E402

    from app import models  # noqa: E402
    from app.clock import advance_session  # noqa: E402
    from app.db import Base, SessionLocal, engine  # noqa: E402
    from app.execution import snapshot_account  # noqa: E402
    from app.market_data import TIMEFRAME_SECONDS, seed_if_empty  # noqa: E402
    from app.timeutil import as_utc  # noqa: E402

    Base.metadata.create_all(bind=engine)
    ticks_per_bar = max(1, args.ticks_per_bar)
    with SessionLocal() as db:
        seed_if_empty(db)
        instrument = db.scalar(
            select(models.SimInstrument).where(models.SimInstrument.source_key == "v10")
        )
        dataset = db.scalar(
            select(models.SimDataset).where(
                models.SimDataset.instrument_id == instrument.id,
                models.SimDataset.source_type == "sample",
            )
        )
        bars = list(
            db.scalars(
                select(models.SimCandle)
                .where(models.SimCandle.dataset_id == dataset.id)
                .order_by(models.SimCandle.open_time.asc())
                .limit(args.bars)
            )
        )
        bar_count = len(bars)
        tf = TIMEFRAME_SECONDS[dataset.timeframe]
        step_us = max(1, (tf * 1_000_000) // (ticks_per_bar + 1))
        tick_rows = []
        for bar in bars:
            open_time = as_utc(bar.open_time)
            base_price = round(float(bar.close), int(instrument.spec["price_precision"]))
            for index in range(ticks_per_bar):
                price = round(base_price + (0.001 if index % 2 == 0 else -0.001), 3)
                tick_rows.append(
                    {
                        "dataset_id": dataset.id,
                        "tick_time": open_time + timedelta(microseconds=step_us * (index + 1)),
                        "price": max(0.001, price),
                    }
                )
        db.bulk_insert_mappings(models.SimTick, tick_rows)
        dataset.tick_count = len(tick_rows)
        db.flush()

        user = models.SimUser(
            provider="load", external_subject="load-ticks", display_name="Load ticks", status="active"
        )
        db.add(user)
        db.flush()
        session = models.SimSession(
            user_id=user.id,
            instrument_id=instrument.id,
            dataset_id=dataset.id,
            name="Load ticks session",
            status="running",
            rate=60.0,
            base_sim_time=as_utc(dataset.start_time),
            base_server_time=as_utc(dataset.start_time),
            cursor_time=as_utc(dataset.start_time),
            start_time=as_utc(dataset.start_time),
            end_time=as_utc(dataset.start_time) + timedelta(seconds=bar_count * tf),
        )
        db.add(session)
        db.flush()
        account = models.SimAccount(
            user_id=user.id,
            session_id=session.id,
            currency="USD",
            initial_balance=10000.0,
            balance=10000.0,
            high_water_mark=10000.0,
        )
        db.add(account)
        db.flush()
        first_price = float(bars[0].close)
        db.add(
            models.SimPosition(
                session_id=session.id,
                account_id=account.id,
                instrument_id=instrument.id,
                side="buy",
                volume=0.1,
                entry_price=first_price,
                stop_loss=1.0,
                take_profit=1_000_000.0,
                status="open",
                opened_at=as_utc(dataset.start_time),
            )
        )
        snapshot_account(db, session, account)
        db.commit()

        base = as_utc(dataset.start_time)
        start = time.perf_counter()
        processed = advance_session(db, session, now=base + timedelta(seconds=bar_count))
        db.commit()
        elapsed = time.perf_counter() - start
        processed_ticks = processed * ticks_per_bar
        tick_rate = processed_ticks / elapsed if elapsed > 0 else 0.0
        bar_rate = processed / elapsed if elapsed > 0 else 0.0
        print(
            f"processed_bars={processed} processed_ticks={processed_ticks} "
            f"elapsed={elapsed:.3f}s ticks_per_sec={tick_rate:.1f} bars_per_sec={bar_rate:.1f}"
        )
        if processed != bar_count:
            print("Tick replay did not process all requested bars.", file=sys.stderr)
            return 1

    if not args.keep_db and db_path.exists():
        db_path.unlink()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
