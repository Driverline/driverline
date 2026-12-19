from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .execution import (
    TickReplayState,
    apply_swap_rollovers,
    process_bar,
    process_ticks,
    snapshot_account,
)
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

    tf_delta = timedelta(seconds=tf)
    tick_state: TickReplayState | None = None
    ticks_by_bar: dict[datetime, list[models.SimTick]] = {}
    if int(dataset.tick_count or 0) > 0 and bars:
        instrument = db.get(models.SimInstrument, session.instrument_id)
        tick_state = TickReplayState(db, session, account, instrument)
        first_open = as_utc(bars[0].open_time)
        last_close = as_utc(bars[-1].open_time) + tf_delta
        all_ticks = db.scalars(
            select(models.SimTick)
            .where(
                models.SimTick.dataset_id == session.dataset_id,
                models.SimTick.tick_time >= first_open,
                models.SimTick.tick_time < last_close,
            )
            .order_by(models.SimTick.tick_time.asc())
        )
        bar_opens = [as_utc(bar.open_time) for bar in bars]
        bar_index = 0
        for tick in all_ticks:
            tick_time = as_utc(tick.tick_time)
            while bar_index < len(bars):
                bar_open = bar_opens[bar_index]
                if tick_time < bar_open:
                    break
                if tick_time < bar_open + tf_delta:
                    ticks_by_bar.setdefault(bar_open, []).append(tick)
                    break
                bar_index += 1

    dirty_ticks = False
    state_stale = False
    for bar in bars:
        bar_open = as_utc(bar.open_time)
        bar_close = bar_open + tf_delta
        previous_time = as_utc(session.cursor_time)
        if account is not None:
            # Use in-memory positions while they are current so unflushed tick trades get the right swap.
            swap_positions = (
                tick_state.positions if tick_state is not None and not state_stale else None
            )
            apply_swap_rollovers(
                db, session, account, previous_time, bar_close, positions=swap_positions
            )
        ticks = ticks_by_bar.get(bar_open, [])
        if ticks and tick_state is not None:
            if state_stale:
                tick_state.reload(db)
                state_stale = False
            process_ticks(db, session, ticks, tick_state)
            dirty_ticks = True
            session.cursor_time = bar_close
        else:
            # Bars with no ticks use the OHLC path. Flush tick changes first so it sees them.
            if dirty_ticks:
                db.flush()
                dirty_ticks = False
            session.cursor_time = bar_close
            process_bar(db, session, bar)
            if tick_state is not None:
                # Make OHLC writes visible before the next tick bar reloads state.
                db.flush()
                state_stale = True
        session.last_bar_time = bar_open

    session.cursor_time = target
    processed = len(bars)
    if account is not None and processed:
        if dirty_ticks:
            db.flush()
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
