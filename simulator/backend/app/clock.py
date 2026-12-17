from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .execution import apply_swap_rollovers, process_bar, snapshot_account
from .market_data import TIMEFRAME_SECONDS
from .timeutil import as_utc, utcnow


class ClockError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def advance_session(db: Session, session: models.SimSession, now: datetime | None = None) -> int:
    """Advance a running session to the current server time and release closed bars.

    Returns the number of candles processed. The server clock is authoritative.
    Only bars whose close time is at or before the new simulated time are released.
    """
    now = as_utc(now or utcnow())
    if session.status != "running":
        return 0

    dataset = db.get(models.SimDataset, session.dataset_id)
    tf = TIMEFRAME_SECONDS[dataset.timeframe]
    elapsed = max(0.0, (now - as_utc(session.base_server_time)).total_seconds())
    target = as_utc(session.base_sim_time) + timedelta(seconds=elapsed * float(session.rate))
    end_time = as_utc(session.end_time)
    if target > end_time:
        target = end_time

    stmt = select(models.SimCandle).where(
        models.SimCandle.dataset_id == session.dataset_id,
        models.SimCandle.open_time >= session.start_time,
        models.SimCandle.open_time <= target - timedelta(seconds=tf),
    )
    if session.last_bar_time is not None:
        stmt = stmt.where(models.SimCandle.open_time > session.last_bar_time)
    bars = list(db.scalars(stmt.order_by(models.SimCandle.open_time.asc())))

    account = db.scalar(select(models.SimAccount).where(models.SimAccount.session_id == session.id))
    for bar in bars:
        bar_close = as_utc(bar.open_time) + timedelta(seconds=tf)
        previous_time = as_utc(session.cursor_time)
        if account is not None:
            apply_swap_rollovers(db, session, account, previous_time, bar_close)
        session.cursor_time = bar_close
        session.last_bar_time = as_utc(bar.open_time)
        process_bar(db, session, bar)

    session.cursor_time = target
    processed = len(bars)
    if account is not None and processed:
        snapshot_account(db, session, account)

    if target >= end_time:
        session.cursor_time = end_time
        session.status = "finished"
        session.updated_at = utcnow()
        db.add(
            models.SimClockEvent(
                session_id=session.id,
                event_type="auto_stop",
                actor_id=None,
                server_time=now,
                sim_time_before=as_utc(session.base_sim_time),
                sim_time_after=end_time,
                rate_before=float(session.rate),
                rate_after=0.0,
                reason="Dataset end reached. The simulator does not invent future prices.",
                request_id=None,
            )
        )
    db.flush()
    return processed


def command_clock(
    db: Session,
    session: models.SimSession,
    action: str,
    *,
    rate: float | None = None,
    request_id: str | None = None,
    actor_id: str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> models.SimClockEvent:
    """Apply a clock command idempotently and append an immutable clock event."""
    now = as_utc(now or utcnow())
    if request_id:
        existing = db.scalar(
            select(models.SimClockEvent).where(
                models.SimClockEvent.session_id == session.id,
                models.SimClockEvent.request_id == request_id,
            )
        )
        if existing is not None:
            return existing

    action = action.lower()
    if action not in {"pause", "resume", "set_rate", "finish"}:
        raise ClockError("Clock action must be pause, resume, set_rate or finish.")
    if session.status == "finished" and action != "finish":
        raise ClockError("The session is finished. Start a new session to continue.")

    # Bring state to the current server time before changing the anchor.
    if action != "finish":
        advance_session(db, session, now)
    else:
        advance_session(db, session, now)

    before_time = as_utc(session.cursor_time)
    before_rate = float(session.rate)
    event_type = action

    if action == "pause":
        session.status = "paused"
        session.base_sim_time = before_time
        session.base_server_time = now
        after_rate = 0.0
    elif action == "resume":
        if session.status == "finished":
            raise ClockError("The session is finished and cannot be resumed.")
        session.status = "running"
        session.base_sim_time = before_time
        session.base_server_time = now
        after_rate = before_rate
    elif action == "set_rate":
        if rate is None:
            raise ClockError("A rate is required for set_rate.")
        if not (1.0 <= float(rate) <= 86400.0):
            raise ClockError("Rate must be between 1 and 86400 simulated seconds per real second.")
        session.rate = float(rate)
        session.base_sim_time = before_time
        session.base_server_time = now
        after_rate = float(rate)
    else:
        session.status = "finished"
        session.base_sim_time = before_time
        session.base_server_time = now
        after_rate = 0.0

    session.updated_at = now
    session.version = int(session.version) + 1
    event = models.SimClockEvent(
        session_id=session.id,
        event_type=event_type,
        actor_id=actor_id,
        server_time=now,
        sim_time_before=before_time,
        sim_time_after=before_time,
        rate_before=before_rate,
        rate_after=after_rate,
        reason=reason,
        request_id=request_id,
    )
    db.add(event)
    db.flush()
    return event
