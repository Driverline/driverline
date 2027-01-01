from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .market_data import TIMEFRAME_SECONDS
from .models import SimAccount, SimCandle, SimDataset, SimDeal, SimInstrument, SimPosition, SimSession, SimTick
from .timeutil import as_utc


def tf_seconds(dataset: SimDataset) -> int:
    return TIMEFRAME_SECONDS[dataset.timeframe]


def latest_closed_candle(db: Session, session: SimSession) -> SimCandle | None:
    dataset = db.get(SimDataset, session.dataset_id)
    cutoff = as_utc(session.cursor_time) - timedelta(seconds=tf_seconds(dataset))
    return db.scalar(
        select(SimCandle)
        .where(
            SimCandle.dataset_id == session.dataset_id,
            SimCandle.open_time >= session.start_time,
            SimCandle.open_time <= cutoff,
        )
        .order_by(SimCandle.open_time.desc())
        .limit(1)
    )


def initial_price(db: Session, session: SimSession) -> float:
    first = db.scalar(
        select(SimCandle)
        .where(SimCandle.dataset_id == session.dataset_id, SimCandle.open_time >= session.start_time)
        .order_by(SimCandle.open_time.asc())
        .limit(1)
    )
    return float(first.open) if first else 0.0


def released_tick_cutoff(session: SimSession, dataset: SimDataset) -> datetime | None:
    """Ticks become visible only after the bar that contains them is released."""
    if int(dataset.tick_count or 0) <= 0 or session.last_bar_time is None:
        return None
    return as_utc(session.last_bar_time) + timedelta(seconds=tf_seconds(dataset))


def mid_price(db: Session, session: SimSession) -> float:
    dataset = db.get(SimDataset, session.dataset_id)
    cutoff = released_tick_cutoff(session, dataset) if dataset is not None else None
    if cutoff is not None:
        tick_price = db.scalar(
            select(SimTick.price)
            .where(
                SimTick.dataset_id == session.dataset_id,
                SimTick.tick_time >= session.start_time,
                SimTick.tick_time < cutoff,
            )
            .order_by(SimTick.tick_time.desc())
            .limit(1)
        )
        if tick_price is not None:
            return float(tick_price)
    candle = latest_closed_candle(db, session)
    return float(candle.close) if candle else initial_price(db, session)


def quote(db: Session, session: SimSession, instrument: SimInstrument | None = None) -> dict:
    instrument = instrument or db.get(SimInstrument, session.instrument_id)
    mid = mid_price(db, session)
    spread = float(instrument.spec.get("spread_price", 0.0))
    half = spread / 2.0
    return {"mid": mid, "bid": mid - half, "ask": mid + half, "spread": spread}


def position_exit_price(position: SimPosition, bid: float, ask: float) -> float:
    return bid if position.side == "buy" else ask


def position_floating(position: SimPosition, bid: float, ask: float, spec: dict) -> float:
    entry = float(position.entry_price)
    exit_price = bid if position.side == "buy" else ask
    direction = 1.0 if position.side == "buy" else -1.0
    return (exit_price - entry) * direction * float(spec["contract_size"]) * float(position.volume)


def open_positions(db: Session, session_id: str) -> list[SimPosition]:
    return list(
        db.scalars(
            select(SimPosition)
            .where(SimPosition.session_id == session_id, SimPosition.status == "open")
            .order_by(SimPosition.opened_at.asc())
        )
    )


def used_margin(db: Session, session: SimSession, account: SimAccount, mid: float) -> float:
    from .models import SimInstrument

    total = 0.0
    for position in open_positions(db, session.id):
        instrument = db.get(SimInstrument, position.instrument_id)
        total += (
            mid
            * float(instrument.spec["contract_size"])
            * float(position.volume)
            * float(instrument.spec["margin_rate"])
        )
    return total


def account_metrics(db: Session, session: SimSession, account: SimAccount) -> dict:
    q = quote(db, session)
    floating = 0.0
    from .models import SimInstrument

    for position in open_positions(db, session.id):
        instrument = db.get(SimInstrument, position.instrument_id)
        floating += position_floating(position, q["bid"], q["ask"], instrument.spec)
    balance = float(account.balance)
    equity = balance + floating
    margin = used_margin(db, session, account, q["mid"])
    free = equity - margin
    margin_level = (equity / margin * 100.0) if margin > 0 else None
    high_water = max(float(account.high_water_mark or account.initial_balance), equity)
    drawdown = max(0.0, high_water - equity)
    drawdown_pct = (drawdown / high_water * 100.0) if high_water > 0 else 0.0

    day_start = as_utc(session.cursor_time).replace(hour=0, minute=0, second=0, microsecond=0)
    realized_today = db.scalar(
        select(func.coalesce(func.sum(SimDeal.realized_pnl), 0.0)).where(
            SimDeal.account_id == account.id,
            SimDeal.sim_time >= day_start,
            SimDeal.sim_time <= as_utc(session.cursor_time),
        )
    )
    daily_pnl = float(realized_today or 0.0) + floating
    return {
        "balance": balance,
        "equity": equity,
        "floating_pnl": floating,
        "used_margin": margin,
        "free_margin": free,
        "margin_level": margin_level,
        "drawdown": drawdown,
        "drawdown_pct": drawdown_pct,
        "daily_pnl": daily_pnl,
        "high_water_mark": high_water,
    }
