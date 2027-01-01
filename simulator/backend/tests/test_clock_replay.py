from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from app import models
from app.clock import advance_session, command_clock
from app.timeutil import as_utc, utcnow
from tests.conftest import make_session


def test_advance_releases_only_closed_bars(db):
    _, session, _, _ = make_session(db, "eurusd")
    session.status = "running"
    base = utcnow()
    session.base_sim_time = session.start_time
    session.base_server_time = base
    db.commit()

    target = as_utc(session.start_time) + timedelta(seconds=60 * 365)
    processed = advance_session(db, session, now=base + timedelta(seconds=60))
    db.commit()

    assert processed == 365
    assert as_utc(session.cursor_time) == target
    visible = list(
        db.scalars(
            select(models.SimCandle).where(
                models.SimCandle.dataset_id == session.dataset_id,
                models.SimCandle.open_time <= target - timedelta(seconds=60),
            )
        )
    )
    assert len(visible) == 365
    for bar in visible:
        assert as_utc(bar.open_time) + timedelta(seconds=60) <= as_utc(session.cursor_time)
    future_count = db.scalar(
        select(func.count()).select_from(models.SimCandle).where(
            models.SimCandle.dataset_id == session.dataset_id,
            models.SimCandle.open_time >= target,
        )
    )
    assert future_count == 2880 - 365


def test_repeat_advance_does_not_duplicate_bars(db):
    _, session, _, _ = make_session(db, "eurusd")
    session.status = "running"
    base = utcnow()
    session.base_server_time = base
    db.commit()
    first = advance_session(db, session, now=base + timedelta(seconds=10))
    second = advance_session(db, session, now=base + timedelta(seconds=10))
    db.commit()
    assert first > 0
    assert second == 0
    assert session.last_bar_time is not None


def test_pause_freezes_clock_and_resume_continues(db):
    _, session, _, _ = make_session(db, "eurusd")
    session.status = "running"
    base = utcnow()
    session.base_server_time = base
    db.commit()
    advance_session(db, session, now=base + timedelta(seconds=10))
    event = command_clock(db, session, "pause", request_id="pause-1", now=base + timedelta(seconds=11))
    db.commit()
    assert event.event_type == "pause"
    assert session.status == "paused"
    paused_at = as_utc(session.cursor_time)

    assert advance_session(db, session, now=base + timedelta(seconds=500)) == 0
    assert as_utc(session.cursor_time) == paused_at

    # Idempotent retry returns the stored event and does not add a second row.
    again = command_clock(db, session, "pause", request_id="pause-1", now=base + timedelta(seconds=600))
    db.commit()
    assert again.id == event.id
    count = db.scalar(
        select(func.count()).select_from(models.SimClockEvent).where(
            models.SimClockEvent.session_id == session.id
        )
    )
    assert count == 1

    command_clock(db, session, "resume", request_id="resume-1", now=base + timedelta(seconds=700))
    db.commit()
    assert session.status == "running"
    assert as_utc(session.cursor_time) == paused_at


def test_rate_change_and_auto_stop_at_dataset_end(db):
    _, session, _, _ = make_session(db, "v10")
    session.status = "running"
    base = utcnow()
    session.base_server_time = base
    db.commit()
    event = command_clock(db, session, "set_rate", rate=3600.0, request_id="rate-1", now=base)
    db.commit()
    assert event.rate_after == 3600.0

    # 2 days at 3600 simulated seconds per real second takes 48 real seconds.
    processed = advance_session(db, session, now=base + timedelta(seconds=120))
    db.commit()
    assert processed == 2880
    assert session.status == "finished"
    assert as_utc(session.cursor_time) == as_utc(session.end_time)
    stop = db.scalar(
        select(models.SimClockEvent).where(
            models.SimClockEvent.session_id == session.id,
            models.SimClockEvent.event_type == "auto_stop",
        )
    )
    assert stop is not None
    # Further advance does not invent bars or move time.
    assert advance_session(db, session, now=base + timedelta(seconds=500)) == 0
    assert as_utc(session.cursor_time) == as_utc(session.end_time)
