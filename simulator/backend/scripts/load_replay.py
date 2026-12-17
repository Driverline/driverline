"""Measure the replay/clock path on a local test database.

This is a smoke load check, not a benchmark of production hardware. It advances a
session through the sample M1 dataset and reports elapsed time and bars/sec.
Run from simulator/backend after dependencies are installed:

  .venv/bin/python scripts/load_replay.py --bars 2880
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.clock import advance_session  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.execution import snapshot_account  # noqa: E402
from app.market_data import seed_if_empty  # noqa: E402
from app.risk import create_default_rules  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test replay throughput.")
    parser.add_argument("--bars", type=int, default=2880)
    args = parser.parse_args()

    Base.metadata.create_all(bind=engine)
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
        user = db.scalar(
            select(models.SimUser).where(
                models.SimUser.provider == "load",
                models.SimUser.external_subject == "load-replay",
            )
        )
        if user is None:
            user = models.SimUser(
                provider="load", external_subject="load-replay", display_name="Load replay", status="active"
            )
            db.add(user)
            db.flush()
        session = models.SimSession(
            user_id=user.id,
            instrument_id=instrument.id,
            dataset_id=dataset.id,
            name="Load replay session",
            status="running",
            rate=1.0,
            base_sim_time=dataset.start_time,
            base_server_time=datetime(2026, 1, 5, tzinfo=timezone.utc),
            cursor_time=dataset.start_time,
            start_time=dataset.start_time,
            end_time=dataset.end_time,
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
        create_default_rules(db, session.id)
        snapshot_account(db, session, account)
        db.commit()

        base = datetime(2026, 1, 5, tzinfo=timezone.utc)
        session.rate = 60.0
        session.base_server_time = base
        start = time.perf_counter()
        # At rate 60, one real second releases one M1 bar (60 simulated seconds).
        processed = advance_session(db, session, now=base + timedelta(seconds=args.bars))
        db.commit()
        elapsed = time.perf_counter() - start
        rate = processed / elapsed if elapsed > 0 else 0.0
        print(f"processed={processed} bars elapsed={elapsed:.3f}s bars_per_sec={rate:.1f}")
        if processed < min(args.bars, dataset.row_count):
            print("Replay did not process the requested bars.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
