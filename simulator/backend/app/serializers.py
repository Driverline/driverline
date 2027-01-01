from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import models
from .clock import advance_session
from .market_data import TIMEFRAME_SECONDS
from .timeutil import as_utc, iso
from .valuation import account_metrics, open_positions, position_floating, quote, released_tick_cutoff


def instrument_view(instrument: models.SimInstrument) -> dict:
    spec = instrument.spec
    return {
        "id": instrument.id,
        "key": instrument.source_key,
        "deriv_symbol": instrument.deriv_symbol,
        "display_name": instrument.display_name,
        "market_class": instrument.market_class,
        "quote_currency": instrument.quote_currency,
        "spec_version": instrument.spec_version,
        "spec_source": instrument.spec_source,
        "identity_verified": instrument.identity_verified,
        "tradable": instrument.tradable,
        "spec": {
            "contract_size": spec.get("contract_size"),
            "tick_size": spec.get("tick_size"),
            "price_precision": spec.get("price_precision"),
            "volume_min": spec.get("volume_min"),
            "volume_step": spec.get("volume_step"),
            "volume_max": spec.get("volume_max"),
            "margin_rate": spec.get("margin_rate"),
            "spread_price": spec.get("spread_price"),
            "execution_model": spec.get("execution_model"),
        },
        "disclaimer": (
            "Catalogue identity is pinned to TradeLens. Trading values are simulator policy, "
            "not confirmed broker contract specifications."
        ),
    }


def order_view(order: models.SimOrder) -> dict:
    return {
        "id": order.id,
        "side": order.side,
        "order_type": order.order_type,
        "volume": order.volume,
        "limit_price": order.limit_price,
        "stop_price": order.stop_price,
        "stop_loss": order.stop_loss,
        "take_profit": order.take_profit,
        "trailing_stop": order.trailing_stop,
        "status": order.status,
        "reject_reason": order.reject_reason,
        "fill_price": order.fill_price,
        "created_at": iso(order.created_at),
        "filled_at": iso(order.filled_at),
        "cancelled_at": iso(order.cancelled_at),
    }


def position_view(position: models.SimPosition, spec: dict, bid: float, ask: float) -> dict:
    return {
        "id": position.id,
        "side": position.side,
        "volume": position.volume,
        "entry_price": position.entry_price,
        "stop_loss": position.stop_loss,
        "take_profit": position.take_profit,
        "trailing_stop": position.trailing_stop,
        "status": position.status,
        "opened_at": iso(position.opened_at),
        "closed_at": iso(position.closed_at),
        "realized_pnl": position.realized_pnl,
        "floating_pnl": position_floating(position, bid, ask, spec) if position.status == "open" else 0.0,
        "ambiguous": position.ambiguous,
    }


def deal_view(deal: models.SimDeal) -> dict:
    return {
        "id": deal.id,
        "deal_type": deal.deal_type,
        "side": deal.side,
        "volume": deal.volume,
        "price": deal.price,
        "commission": deal.commission,
        "swap": deal.swap,
        "realized_pnl": deal.realized_pnl,
        "sim_time": iso(deal.sim_time),
    }


def risk_event_view(event: models.SimRiskEvent) -> dict:
    return {
        "id": event.id,
        "rule_type": event.rule_type,
        "enforcement": event.enforcement,
        "threshold": event.threshold,
        "observed_value": event.observed_value,
        "action": event.action,
        "detail": event.detail,
        "sim_time": iso(event.sim_time),
        "created_at": iso(event.created_at),
    }


def clock_event_view(event: models.SimClockEvent) -> dict:
    return {
        "id": event.id,
        "event_type": event.event_type,
        "sim_time_before": iso(event.sim_time_before),
        "sim_time_after": iso(event.sim_time_after),
        "rate_before": event.rate_before,
        "rate_after": event.rate_after,
        "reason": event.reason,
        "server_time": iso(event.server_time),
    }


def session_state(db: Session, session: models.SimSession, user: models.SimUser) -> dict:
    advance_session(db, session)
    db.flush()
    account = db.scalar(select(models.SimAccount).where(models.SimAccount.session_id == session.id))
    instrument = db.get(models.SimInstrument, session.instrument_id)
    dataset = db.get(models.SimDataset, session.dataset_id)
    q = quote(db, session, instrument)
    metrics = account_metrics(db, session, account)
    positions = [
        position_view(p, instrument.spec, q["bid"], q["ask"]) for p in open_positions(db, session.id)
    ]
    pending = list(
        db.scalars(
            select(models.SimOrder)
            .where(models.SimOrder.session_id == session.id, models.SimOrder.status == "pending")
            .order_by(models.SimOrder.created_at.desc())
        )
    )
    recent_orders = list(
        db.scalars(
            select(models.SimOrder)
            .where(models.SimOrder.session_id == session.id)
            .order_by(models.SimOrder.created_at.desc())
            .limit(25)
        )
    )
    deals = list(
        db.scalars(
            select(models.SimDeal)
            .where(models.SimDeal.session_id == session.id)
            .order_by(models.SimDeal.sim_time.desc(), models.SimDeal.created_at.desc())
            .limit(60)
        )
    )
    risk_events = list(
        db.scalars(
            select(models.SimRiskEvent)
            .where(models.SimRiskEvent.session_id == session.id)
            .order_by(models.SimRiskEvent.created_at.desc())
            .limit(30)
        )
    )
    clock_events = list(
        db.scalars(
            select(models.SimClockEvent)
            .where(models.SimClockEvent.session_id == session.id)
            .order_by(models.SimClockEvent.server_time.desc())
            .limit(12)
        )
    )
    tf = TIMEFRAME_SECONDS[dataset.timeframe]
    cutoff = as_utc(session.cursor_time) - timedelta(seconds=tf)
    visible_bars = int(
        db.scalar(
            select(func.count()).select_from(models.SimCandle).where(
                models.SimCandle.dataset_id == session.dataset_id,
                models.SimCandle.open_time >= session.start_time,
                models.SimCandle.open_time <= cutoff,
            )
        )
        or 0
    )
    visible_ticks = 0
    tick_cutoff = released_tick_cutoff(session, dataset)
    if tick_cutoff is not None:
        visible_ticks = int(
            db.scalar(
                select(func.count()).select_from(models.SimTick).where(
                    models.SimTick.dataset_id == session.dataset_id,
                    models.SimTick.tick_time >= session.start_time,
                    models.SimTick.tick_time < tick_cutoff,
                )
            )
            or 0
        )
    return {
        "session": {
            "id": session.id,
            "name": session.name,
            "status": session.status,
            "control_mode": session.control_mode,
            "rate": session.rate,
            "sim_time": iso(session.cursor_time),
            "start_time": iso(session.start_time),
            "end_time": iso(session.end_time),
            "server_time": iso(models.utcnow()),
            "instrument": {
                "id": instrument.id,
                "key": instrument.source_key,
                "deriv_symbol": instrument.deriv_symbol,
                "display_name": instrument.display_name,
                "market_class": instrument.market_class,
                "price_precision": instrument.spec.get("price_precision", 2),
                "volume_min": instrument.spec.get("volume_min"),
                "volume_step": instrument.spec.get("volume_step"),
                "volume_max": instrument.spec.get("volume_max"),
                "contract_size": instrument.spec.get("contract_size"),
                "margin_rate": instrument.spec.get("margin_rate"),
                "spec_version": instrument.spec_version,
                "spec_source": instrument.spec_source,
            },
            "dataset": {
                "id": dataset.id,
                "timeframe": dataset.timeframe,
                "version": dataset.version,
                "source_type": dataset.source_type,
                "source_label": dataset.source_label,
                "checksum": dataset.checksum,
                "row_count": dataset.row_count,
                "tick_count": int(dataset.tick_count or 0),
                "provider_category": dataset.provider_category,
                "retention_classification": dataset.retention_classification,
                "start_time": iso(dataset.start_time),
                "end_time": iso(dataset.end_time),
            },
            "visible_bars": visible_bars,
            "visible_ticks": visible_ticks,
            "position_count": len(positions),
            "pending_order_count": len(pending),
        },
        "account": {
            "currency": account.currency,
            "initial_balance": account.initial_balance,
            "balance": metrics["balance"],
            "equity": metrics["equity"],
            "floating_pnl": metrics["floating_pnl"],
            "used_margin": metrics["used_margin"],
            "free_margin": metrics["free_margin"],
            "margin_level": metrics["margin_level"],
            "drawdown": metrics["drawdown"],
            "drawdown_pct": metrics["drawdown_pct"],
            "daily_pnl": metrics["daily_pnl"],
            "high_water_mark": metrics["high_water_mark"],
        },
        "quote": q,
        "positions": positions,
        "pending_orders": [order_view(o) for o in pending],
        "orders": [order_view(o) for o in recent_orders],
        "deals": [deal_view(d) for d in deals],
        "risk_events": [risk_event_view(e) for e in risk_events],
        "clock_events": [clock_event_view(e) for e in clock_events],
        "roles": [r.role for r in db.scalars(select(models.SimUserRole).where(models.SimUserRole.user_id == user.id))],
    }


def session_summary(db: Session, session: models.SimSession) -> dict:
    instrument = db.get(models.SimInstrument, session.instrument_id)
    account = db.scalar(select(models.SimAccount).where(models.SimAccount.session_id == session.id))
    equity = account_metrics(db, session, account)["equity"] if account else None
    return {
        "id": session.id,
        "name": session.name,
        "status": session.status,
        "rate": session.rate,
        "sim_time": iso(session.cursor_time),
        "instrument": instrument.display_name,
        "instrument_key": instrument.source_key,
        "equity": equity,
        "created_at": iso(session.created_at),
    }
