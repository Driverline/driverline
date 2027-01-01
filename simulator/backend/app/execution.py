from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .market_data import TIMEFRAME_SECONDS
from .models import (
    SimAccount,
    SimAccountSnapshot,
    SimCandle,
    SimDataset,
    SimDeal,
    SimInstrument,
    SimOrder,
    SimPosition,
    SimRiskEvent,
    SimRiskRule,
    SimSession,
    SimTick,
)
from .risk import RiskBlocked, evaluate_order_risk
from .timeutil import as_utc, utcnow
from .valuation import (
    account_metrics,
    latest_closed_candle,
    open_positions,
    position_exit_price,
    position_floating,
    quote,
)


class OrderError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _round_volume(volume: float, step: float) -> float:
    return round(volume / step) * step


def _validate_volume(spec: dict, volume: float) -> None:
    step = float(spec["volume_step"])
    vmin = float(spec["volume_min"])
    vmax = float(spec["volume_max"])
    if volume <= 0:
        raise OrderError("Volume must be greater than zero.")
    if volume < vmin - 1e-9 or volume > vmax + 1e-9:
        raise OrderError(f"Volume must be between {vmin:g} and {vmax:g} lots for this instrument.")
    if abs(volume / step - round(volume / step)) > 1e-6:
        raise OrderError(f"Volume must be a multiple of {step:g} lots.")


def _validate_prices(spec: dict, side: str, ref: float, stop_loss: float | None, take_profit: float | None) -> None:
    if ref <= 0:
        raise OrderError("Order price must be positive.")
    if stop_loss is not None:
        if stop_loss <= 0:
            raise OrderError("Stop loss must be positive.")
        if side == "buy" and stop_loss >= ref:
            raise OrderError("Buy stop loss must be below the entry price.")
        if side == "sell" and stop_loss <= ref:
            raise OrderError("Sell stop loss must be above the entry price.")
    if take_profit is not None:
        if take_profit <= 0:
            raise OrderError("Take profit must be positive.")
        if side == "buy" and take_profit <= ref:
            raise OrderError("Buy take profit must be above the entry price.")
        if side == "sell" and take_profit >= ref:
            raise OrderError("Sell take profit must be below the entry price.")


def _required_margin(spec: dict, price: float, volume: float) -> float:
    return price * float(spec["contract_size"]) * volume * float(spec["margin_rate"])


def _commission(spec: dict, volume: float, side_fraction: float = 0.5) -> float:
    return float(spec.get("commission_per_lot_round_turn", 0.0)) * volume * side_fraction


def _record_margin_reject(db: Session, session: SimSession, account: SimAccount, order: SimOrder, reason: str) -> None:
    order.status = "rejected"
    order.reject_reason = reason
    order.updated_at = utcnow()
    db.add(
        SimRiskEvent(
            session_id=session.id,
            account_id=account.id,
            rule_type="margin_check",
            enforcement="block",
            threshold=None,
            observed_value=None,
            action="blocked",
            detail=reason,
            order_id=order.id,
            created_at=utcnow(),
            sim_time=as_utc(session.cursor_time),
        )
    )


def _open_position(
    db: Session,
    session: SimSession,
    account: SimAccount,
    order: SimOrder,
    fill_price: float,
    instrument: SimInstrument | None = None,
) -> SimPosition:
    instrument = instrument or db.get(SimInstrument, session.instrument_id)
    commission = _commission(instrument.spec, order.volume)
    position = SimPosition(
        session_id=session.id,
        account_id=account.id,
        instrument_id=session.instrument_id,
        order_id=order.id,
        side=order.side,
        volume=order.volume,
        entry_price=fill_price,
        stop_loss=order.stop_loss,
        take_profit=order.take_profit,
        trailing_stop=order.trailing_stop,
        status="open",
        opened_at=as_utc(session.cursor_time),
    )
    db.add(position)
    db.flush()
    order.status = "filled"
    order.fill_price = fill_price
    order.filled_at = as_utc(session.cursor_time)
    order.updated_at = utcnow()
    account.balance = float(account.balance) - commission
    db.add(
        SimDeal(
            session_id=session.id,
            account_id=account.id,
            order_id=order.id,
            position_id=position.id,
            deal_type="open",
            side=order.side,
            volume=order.volume,
            price=fill_price,
            commission=commission,
            realized_pnl=0.0,
            created_at=utcnow(),
            sim_time=as_utc(session.cursor_time),
        )
    )
    return position


def _close_at_price(
    db: Session,
    session: SimSession,
    account: SimAccount,
    position: SimPosition,
    volume: float,
    price: float,
    deal_type: str,
    instrument: SimInstrument | None = None,
) -> float:
    instrument = instrument or db.get(SimInstrument, session.instrument_id)
    direction = 1.0 if position.side == "buy" else -1.0
    pnl = (price - float(position.entry_price)) * direction * float(instrument.spec["contract_size"]) * volume
    commission = _commission(instrument.spec, volume)
    net = pnl - commission
    account.balance = float(account.balance) + net
    position.realized_pnl = float(position.realized_pnl) + net
    if volume >= float(position.volume) - 1e-9:
        position.volume = 0.0
        position.status = "closed"
        position.closed_at = as_utc(session.cursor_time)
    else:
        position.volume = round(float(position.volume) - volume, 8)
    db.add(
        SimDeal(
            session_id=session.id,
            account_id=account.id,
            order_id=position.order_id,
            position_id=position.id,
            deal_type=deal_type,
            side="sell" if position.side == "buy" else "buy",
            volume=volume,
            price=price,
            commission=commission,
            realized_pnl=pnl,
            created_at=utcnow(),
            sim_time=as_utc(session.cursor_time),
        )
    )
    return net


def place_order(
    db: Session,
    session: SimSession,
    account: SimAccount,
    *,
    side: str,
    order_type: str,
    volume: float,
    limit_price: float | None = None,
    stop_price: float | None = None,
    stop_loss: float | None = None,
    take_profit: float | None = None,
    trailing_stop: float | None = None,
    idempotency_key: str | None = None,
) -> tuple[SimOrder, bool]:
    """Place and validate an order. Returns (order, created). Caller commits."""
    if idempotency_key:
        existing = db.scalar(
            select(SimOrder).where(
                SimOrder.account_id == account.id, SimOrder.idempotency_key == idempotency_key
            )
        )
        if existing is not None:
            return existing, False

    if session.status == "finished":
        raise OrderError("This session is finished. Start a new session to trade.")

    instrument = db.get(SimInstrument, session.instrument_id)
    if instrument is None or not instrument.tradable or not instrument.active:
        raise OrderError("This instrument is not tradable in the simulator.")
    spec = instrument.spec
    side = side.lower()
    order_type = order_type.lower()
    if side not in {"buy", "sell"}:
        raise OrderError("Side must be buy or sell.")
    if order_type not in {"market", "limit", "stop"}:
        raise OrderError("Order type must be market, limit or stop.")
    volume = round(float(volume), 8)
    _validate_volume(spec, volume)
    if trailing_stop is not None and trailing_stop <= 0:
        raise OrderError("Trailing stop distance must be positive.")

    q = quote(db, session, instrument)
    if order_type == "market":
        ref = q["ask"] if side == "buy" else q["bid"]
        if limit_price is not None or stop_price is not None:
            raise OrderError("Market orders do not take a limit or stop price.")
    elif order_type == "limit":
        if limit_price is None or limit_price <= 0:
            raise OrderError("Limit orders need a positive limit price.")
        ref = float(limit_price)
    else:
        if stop_price is None or stop_price <= 0:
            raise OrderError("Stop orders need a positive stop price.")
        ref = float(stop_price)

    _validate_prices(spec, side, ref, stop_loss, take_profit)

    # Risk evaluation before order acceptance. RiskBlocked carries events.
    try:
        evaluate_order_risk(db, session, account, instrument, side, volume, ref, stop_loss, take_profit)
    except RiskBlocked as exc:
        # Ensure events and any terminate transition are flushed for the caller to commit.
        db.flush()
        raise

    order = SimOrder(
        session_id=session.id,
        account_id=account.id,
        instrument_id=session.instrument_id,
        side=side,
        order_type=order_type,
        volume=volume,
        limit_price=limit_price if order_type == "limit" else None,
        stop_price=stop_price if order_type == "stop" else None,
        stop_loss=stop_loss,
        take_profit=take_profit,
        trailing_stop=trailing_stop,
        status="pending",
        idempotency_key=idempotency_key,
    )
    db.add(order)
    db.flush()

    if order_type == "market":
        fill_price = q["ask"] if side == "buy" else q["bid"]
        metrics = account_metrics(db, session, account)
        required = _required_margin(spec, fill_price, volume)
        if required > float(metrics["free_margin"]) + 1e-9:
            _record_margin_reject(
                db,
                session,
                account,
                order,
                f"Insufficient free margin: need {required:.2f}, have {metrics['free_margin']:.2f}.",
            )
            db.flush()
            raise OrderError(f"Insufficient free margin: need {required:.2f}, have {metrics['free_margin']:.2f}.")
        _open_position(db, session, account, order, fill_price)
    db.flush()
    return order, True


def cancel_order(db: Session, session: SimSession, order: SimOrder) -> SimOrder:
    if order.session_id != session.id:
        raise OrderError("Order does not belong to this session.")
    if order.status != "pending":
        raise OrderError("Only pending orders can be cancelled.")
    order.status = "cancelled"
    order.cancelled_at = as_utc(session.cursor_time)
    order.updated_at = utcnow()
    db.flush()
    return order


def modify_position(
    db: Session,
    session: SimSession,
    position: SimPosition,
    *,
    stop_loss: float | None,
    take_profit: float | None,
    trailing_stop: float | None,
    stop_loss_provided: bool = True,
) -> SimPosition:
    if position.session_id != session.id:
        raise OrderError("Position does not belong to this session.")
    if position.status != "open":
        raise OrderError("Only open positions can be modified.")
    instrument = db.get(SimInstrument, session.instrument_id)
    q = quote(db, session, instrument)
    mid = q["mid"]
    if stop_loss_provided and stop_loss is None:
        rule = db.scalar(
            select(SimRiskRule).where(
                SimRiskRule.session_id == session.id,
                SimRiskRule.rule_type == "mandatory_stop_loss",
                SimRiskRule.active.is_(True),
            )
        )
        if rule is not None:
            event = SimRiskEvent(
                session_id=session.id,
                account_id=position.account_id,
                rule_type="mandatory_stop_loss",
                enforcement=rule.enforcement,
                threshold=None,
                observed_value=None,
                action="blocked",
                detail="A stop loss is required by the active risk rules.",
                position_id=position.id,
                created_at=utcnow(),
                sim_time=as_utc(session.cursor_time),
            )
            db.add(event)
            db.flush()
            raise RiskBlocked("A stop loss is required by the active risk rules.", [event])
    _validate_prices(instrument.spec, position.side, mid, stop_loss, take_profit)
    if trailing_stop is not None and trailing_stop <= 0:
        raise OrderError("Trailing stop distance must be positive.")
    if stop_loss_provided:
        position.stop_loss = stop_loss
    position.take_profit = take_profit
    position.trailing_stop = trailing_stop
    db.flush()
    return position


def close_position(
    db: Session,
    session: SimSession,
    account: SimAccount,
    position: SimPosition,
    volume: float | None = None,
) -> SimPosition:
    if position.session_id != session.id or position.account_id != account.id:
        raise OrderError("Position does not belong to this session.")
    if position.status != "open":
        raise OrderError("Position is already closed.")
    instrument = db.get(SimInstrument, session.instrument_id)
    if volume is None:
        volume = float(position.volume)
    volume = round(float(volume), 8)
    if volume <= 0 or volume > float(position.volume) + 1e-9:
        raise OrderError("Close volume must be positive and no more than the open volume.")
    _validate_volume(instrument.spec, volume) if volume < float(position.volume) - 1e-9 else None
    q = quote(db, session, instrument)
    price = position_exit_price(position, q["bid"], q["ask"])
    _close_at_price(db, session, account, position, volume, price, "close")
    db.flush()
    return position


def apply_swap_rollovers(
    db: Session,
    session: SimSession,
    account: SimAccount,
    from_time: datetime,
    to_time: datetime,
    positions: list[SimPosition] | None = None,
) -> float:
    """Charge or credit daily swap for open positions at each UTC midnight."""
    from_time = as_utc(from_time)
    to_time = as_utc(to_time)
    if to_time <= from_time:
        return 0.0
    day_cursor = from_time.replace(hour=0, minute=0, second=0, microsecond=0)
    boundaries: list[datetime] = []
    while True:
        day_cursor = day_cursor + timedelta(days=1)
        if day_cursor > to_time:
            break
        boundaries.append(day_cursor)
    if not boundaries:
        return 0.0

    if positions is None:
        positions = open_positions(db, session.id)
    if not positions:
        return 0.0
    instrument = db.get(SimInstrument, session.instrument_id)
    q = quote(db, session, instrument)
    total = 0.0
    for boundary in boundaries:
        for position in positions:
            if position.status != "open":
                continue
            spec = instrument.spec
            key = "swap_long_per_lot_per_day" if position.side == "buy" else "swap_short_per_lot_per_day"
            rate = float(spec.get(key, 0.0) or 0.0)
            amount = rate * float(position.volume)
            if amount == 0.0:
                continue
            account.balance = float(account.balance) + amount
            total += amount
            db.add(
                SimDeal(
                    session_id=session.id,
                    account_id=account.id,
                    order_id=position.order_id,
                    position_id=position.id,
                    deal_type="swap",
                    side=position.side,
                    volume=float(position.volume),
                    price=q["mid"],
                    commission=0.0,
                    swap=amount,
                    realized_pnl=0.0,
                    created_at=utcnow(),
                    sim_time=boundary,
                )
            )
    return total


def _hit_sl(position: SimPosition, bar: SimCandle) -> bool:
    if position.stop_loss is None:
        return False
    return bar.low <= position.stop_loss if position.side == "buy" else bar.high >= position.stop_loss


def _hit_tp(position: SimPosition, bar: SimCandle) -> bool:
    if position.take_profit is None:
        return False
    return bar.high >= position.take_profit if position.side == "buy" else bar.low <= position.take_profit


def _apply_bar_stop_targets(
    db: Session, session: SimSession, account: SimAccount, position: SimPosition, bar: SimCandle, allow_trailing: bool = True
) -> None:
    if position.status != "open":
        return
    if allow_trailing and position.trailing_stop:
        distance = float(position.trailing_stop)
        if position.side == "buy":
            candidate = float(bar.high) - distance
            if position.stop_loss is None or candidate > float(position.stop_loss):
                position.stop_loss = candidate
        else:
            candidate = float(bar.low) + distance
            if position.stop_loss is None or candidate < float(position.stop_loss):
                position.stop_loss = candidate

    sl_hit = _hit_sl(position, bar)
    tp_hit = _hit_tp(position, bar)
    if not sl_hit and not tp_hit:
        return
    if sl_hit and tp_hit:
        # Conservative OHLC rule: stop loss executes first.
        position.ambiguous = True

    if sl_hit:
        sl = float(position.stop_loss)
        if position.side == "buy":
            price = min(float(bar.open), sl) if float(bar.open) <= sl else sl
        else:
            price = max(float(bar.open), sl) if float(bar.open) >= sl else sl
        _close_at_price(db, session, account, position, float(position.volume), price, "sl")
    else:
        tp = float(position.take_profit)
        if position.side == "buy":
            price = max(float(bar.open), tp) if float(bar.open) >= tp else tp
        else:
            price = min(float(bar.open), tp) if float(bar.open) <= tp else tp
        _close_at_price(db, session, account, position, float(position.volume), price, "tp")


def _pending_trigger(order: SimOrder, bar: SimCandle) -> float | None:
    limit = float(order.limit_price) if order.limit_price is not None else None
    stop = float(order.stop_price) if order.stop_price is not None else None
    if order.order_type == "limit":
        if order.side == "buy" and limit is not None and float(bar.low) <= limit:
            return min(float(bar.open), limit) if float(bar.open) <= limit else limit
        if order.side == "sell" and limit is not None and float(bar.high) >= limit:
            return max(float(bar.open), limit) if float(bar.open) >= limit else limit
    elif order.order_type == "stop":
        if order.side == "buy" and stop is not None and float(bar.high) >= stop:
            return max(float(bar.open), stop) if float(bar.open) >= stop else stop
        if order.side == "sell" and stop is not None and float(bar.low) <= stop:
            return min(float(bar.open), stop) if float(bar.open) <= stop else stop
    return None


def _pending_orders(db: Session, session_id: str) -> list[SimOrder]:
    return list(
        db.scalars(
            select(SimOrder)
            .where(SimOrder.session_id == session_id, SimOrder.status == "pending")
            .order_by(SimOrder.created_at.asc())
        )
    )


def process_bar(db: Session, session: SimSession, bar: SimCandle) -> None:
    """Process one completed bar: trailing, pending orders, then SL/TP."""
    account = db.scalar(select(SimAccount).where(SimAccount.session_id == session.id))
    if account is None:
        return
    instrument = db.get(SimInstrument, session.instrument_id)

    # Existing positions first: trailing and protective exits on this bar.
    for position in open_positions(db, session.id):
        _apply_bar_stop_targets(db, session, account, position, bar)

    # Pending orders. Each fill is then exposed to the same bar's protective exits.
    pending = _pending_orders(db, session.id)
    for order in pending:
        fill_price = _pending_trigger(order, bar)
        if fill_price is None:
            continue
        required = _required_margin(instrument.spec, fill_price, float(order.volume))
        metrics = account_metrics(db, session, account)
        if required > float(metrics["free_margin"]) + 1e-9:
            _record_margin_reject(
                db,
                session,
                account,
                order,
                f"Insufficient free margin at trigger: need {required:.2f}, have {metrics['free_margin']:.2f}.",
            )
            continue
        position = _open_position(db, session, account, order, fill_price)
        _apply_bar_stop_targets(db, session, account, position, bar, allow_trailing=False)


def _tick_stop_targets(
    db: Session,
    session: SimSession,
    account: SimAccount,
    position: SimPosition,
    price: float,
    allow_trailing: bool = True,
    instrument: SimInstrument | None = None,
) -> None:
    """Apply a single tick price to one open position in chronological order."""
    if position.status != "open":
        return
    if allow_trailing and position.trailing_stop:
        distance = float(position.trailing_stop)
        if position.side == "buy":
            candidate = price - distance
            if position.stop_loss is None or candidate > float(position.stop_loss):
                position.stop_loss = candidate
        else:
            candidate = price + distance
            if position.stop_loss is None or candidate < float(position.stop_loss):
                position.stop_loss = candidate

    stop = float(position.stop_loss) if position.stop_loss is not None else None
    target = float(position.take_profit) if position.take_profit is not None else None
    if position.side == "buy":
        sl_hit = stop is not None and price <= stop
        tp_hit = target is not None and price >= target
    else:
        sl_hit = stop is not None and price >= stop
        tp_hit = target is not None and price <= target
    if not sl_hit and not tp_hit:
        return
    if sl_hit and tp_hit:
        # Cannot happen with valid stop/target sides, but stay conservative.
        position.ambiguous = True
    if sl_hit:
        fill = min(price, stop) if position.side == "buy" else max(price, stop)
        _close_at_price(
            db, session, account, position, float(position.volume), fill, "sl", instrument=instrument
        )
    else:
        fill = max(price, target) if position.side == "buy" else min(price, target)
        _close_at_price(
            db, session, account, position, float(position.volume), fill, "tp", instrument=instrument
        )


def _tick_pending_trigger(order: SimOrder, price: float) -> float | None:
    limit = float(order.limit_price) if order.limit_price is not None else None
    stop = float(order.stop_price) if order.stop_price is not None else None
    if order.order_type == "limit":
        if order.side == "buy" and limit is not None and price <= limit:
            return min(price, limit)
        if order.side == "sell" and limit is not None and price >= limit:
            return max(price, limit)
    elif order.order_type == "stop":
        if order.side == "buy" and stop is not None and price >= stop:
            return max(price, stop)
        if order.side == "sell" and stop is not None and price <= stop:
            return min(price, stop)
    return None


def _free_margin_estimate(
    account: SimAccount,
    instrument: SimInstrument,
    positions: list[SimPosition],
    mid: float,
) -> float:
    """In-memory free margin for the tick path, using the current tick price as mid."""
    spec = instrument.spec
    spread = float(spec.get("spread_price", 0.0))
    half = spread / 2.0
    bid, ask = mid - half, mid + half
    contract_size = float(spec["contract_size"])
    margin_rate = float(spec["margin_rate"])
    floating = 0.0
    margin = 0.0
    for position in positions:
        if position.status != "open":
            continue
        volume = float(position.volume)
        floating += position_floating(position, bid, ask, spec)
        margin += mid * contract_size * volume * margin_rate
    return float(account.balance) + floating - margin


class TickReplayState:
    """In-memory session state for a tick replay batch.

    The tick loop must not query or flush on every tick. Positions, pending orders,
    the account, and the instrument are loaded once and kept in memory. Events that
    write rows (fills, exits, rejects) flush at trade events and at the end of the
    batch, not on every tick.
    """

    def __init__(
        self,
        db: Session,
        session: SimSession,
        account: SimAccount | None,
        instrument: SimInstrument,
    ):
        self.session = session
        self.account = account
        self.instrument = instrument
        self.positions: list[SimPosition] = open_positions(db, session.id)
        self.pending: list[SimOrder] = _pending_orders(db, session.id)

    def reload(self, db: Session) -> None:
        self.positions = open_positions(db, self.session.id)
        self.pending = _pending_orders(db, self.session.id)


def process_ticks(db: Session, session: SimSession, ticks: list[SimTick], state: TickReplayState) -> None:
    """Process ticks in time order with no database queries or flushes per tick."""
    account = state.account
    if account is None:
        return
    instrument = state.instrument
    positions = state.positions
    pending = state.pending
    for tick in ticks:
        session.cursor_time = as_utc(tick.tick_time)
        price = float(tick.price)
        for position in positions:
            if position.status == "open":
                _tick_stop_targets(
                    db, session, account, position, price, instrument=instrument
                )
        for order in pending:
            if order.status != "pending":
                continue
            fill_price = _tick_pending_trigger(order, price)
            if fill_price is None:
                continue
            required = _required_margin(instrument.spec, fill_price, float(order.volume))
            free_margin = _free_margin_estimate(account, instrument, positions, price)
            if required > free_margin + 1e-9:
                _record_margin_reject(
                    db,
                    session,
                    account,
                    order,
                    f"Insufficient free margin at trigger: need {required:.2f}, have {free_margin:.2f}.",
                )
                continue
            position = _open_position(
                db, session, account, order, fill_price, instrument=instrument
            )
            positions.append(position)
            _tick_stop_targets(
                db, session, account, position, price, allow_trailing=False, instrument=instrument
            )
    state.positions = [p for p in positions if p.status == "open"]
    state.pending = [o for o in pending if o.status == "pending"]


def snapshot_account(db: Session, session: SimSession, account: SimAccount) -> SimAccountSnapshot:
    metrics = account_metrics(db, session, account)
    account.high_water_mark = max(float(account.high_water_mark), float(metrics["equity"]))
    snapshot = SimAccountSnapshot(
        session_id=session.id,
        account_id=account.id,
        sim_time=as_utc(session.cursor_time),
        balance=metrics["balance"],
        equity=metrics["equity"],
        used_margin=metrics["used_margin"],
        free_margin=metrics["free_margin"],
        margin_level=metrics["margin_level"],
        floating_pnl=metrics["floating_pnl"],
        drawdown=metrics["drawdown"],
        daily_pnl=metrics["daily_pnl"],
    )
    db.add(snapshot)
    db.flush()
    return snapshot
