from __future__ import annotations

from sqlalchemy import func, select

from app import models
from app.execution import OrderError, close_position, place_order, process_bar
from app.risk import RiskBlocked
from tests.conftest import make_session


def _market_buy(db, session, account, **overrides):
    kwargs = dict(side="buy", order_type="market", volume=0.1, stop_loss=1.0800, take_profit=1.0900)
    kwargs.update(overrides)
    return place_order(db, session, account, **kwargs)


def test_market_order_creates_position_deal_and_margin(db):
    _, session, account, instrument = make_session(db, "eurusd")
    order, created = _market_buy(db, session, account)
    db.commit()
    assert created is True
    assert order.status == "filled"
    assert order.fill_price > 1.0850  # buy fills at ask
    positions = list(db.scalars(select(models.SimPosition).where(models.SimPosition.session_id == session.id)))
    assert len(positions) == 1
    assert positions[0].status == "open"
    assert positions[0].stop_loss == 1.0800
    deals = list(db.scalars(select(models.SimDeal).where(models.SimDeal.session_id == session.id)))
    assert len(deals) == 1
    assert deals[0].deal_type == "open"
    assert account.balance == 10000.0


def test_order_idempotency_prevents_double_fill(db):
    _, session, account, _ = make_session(db, "eurusd")
    first, created_first = _market_buy(db, session, account, idempotency_key="same-key")
    second, created_second = _market_buy(db, session, account, idempotency_key="same-key")
    db.commit()
    assert created_first is True
    assert created_second is False
    assert first.id == second.id
    count = db.scalar(select(func.count()).select_from(models.SimOrder).where(models.SimOrder.session_id == session.id))
    assert count == 1
    positions = db.scalar(select(func.count()).select_from(models.SimPosition).where(models.SimPosition.session_id == session.id))
    assert positions == 1


def test_mandatory_stop_loss_blocks_order(db):
    _, session, account, _ = make_session(db, "eurusd")
    try:
        _market_buy(db, session, account, stop_loss=None)
        raise AssertionError("expected RiskBlocked")
    except RiskBlocked as exc:
        assert "stop loss" in exc.message.lower()
    db.rollback()
    assert db.scalar(select(func.count()).select_from(models.SimOrder)) == 0
    events = list(db.scalars(select(models.SimRiskEvent).where(models.SimRiskEvent.rule_type == "mandatory_stop_loss")))
    # Event was flushed before the rollback in this direct call; API commits it.
    assert events == []


def test_risk_per_trade_limit_blocks_large_order(db):
    _, session, account, _ = make_session(db, "eurusd")
    try:
        _market_buy(db, session, account, volume=1.0, stop_loss=1.0550, take_profit=1.1200)
        raise AssertionError("expected RiskBlocked")
    except RiskBlocked as exc:
        assert "risk" in exc.message.lower()
    db.commit()
    events = list(db.scalars(select(models.SimRiskEvent).where(models.SimRiskEvent.rule_type == "max_risk_per_trade_pct")))
    assert len(events) == 1
    assert events[0].action == "blocked"


def test_volume_step_validation(db):
    _, session, account, _ = make_session(db, "eurusd")
    try:
        _market_buy(db, session, account, volume=0.015)
        raise AssertionError("expected OrderError")
    except OrderError as exc:
        assert "multiple" in exc.message.lower()


def test_ohlc_both_sl_and_tp_touched_executes_sl_first_and_marks_ambiguous(db):
    _, session, account, _ = make_session(db, "eurusd")
    order, _ = _market_buy(db, session, account)
    db.flush()
    position = db.scalar(select(models.SimPosition).where(models.SimPosition.session_id == session.id))
    entry = position.entry_price
    bar = models.SimCandle(
        dataset_id=session.dataset_id,
        timeframe="M1",
        open_time=session.cursor_time,
        open=entry,
        high=entry + 0.004,
        low=entry - 0.003,
        close=entry,
    )
    # Entry was at ask, so shift levels relative to the fabricated bar.
    position.stop_loss = entry - 0.001
    position.take_profit = entry + 0.001
    process_bar(db, session, bar)
    db.commit()
    assert position.status == "closed"
    assert position.ambiguous is True
    sl_deal = db.scalar(
        select(models.SimDeal).where(models.SimDeal.position_id == position.id, models.SimDeal.deal_type == "sl")
    )
    assert sl_deal is not None
    assert sl_deal.realized_pnl < 0
    assert account.balance < 10000.0


def test_pending_buy_limit_fills_on_touch(db):
    _, session, account, _ = make_session(db, "eurusd")
    order, _ = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="limit",
        volume=0.1,
        limit_price=1.0840,
        stop_loss=1.0820,
        take_profit=1.0880,
    )
    db.commit()
    assert order.status == "pending"
    bar = models.SimCandle(
        dataset_id=session.dataset_id,
        timeframe="M1",
        open_time=session.cursor_time,
        open=1.0842,
        high=1.0845,
        low=1.0838,
        close=1.0841,
    )
    process_bar(db, session, bar)
    db.commit()
    assert order.status == "filled"
    assert order.fill_price == 1.0840
    position = db.scalar(select(models.SimPosition).where(models.SimPosition.session_id == session.id))
    assert position is not None
    assert position.status == "open"


def test_partial_close_and_full_close(db):
    _, session, account, _ = make_session(db, "eurusd")
    _market_buy(db, session, account)
    db.flush()
    position = db.scalar(select(models.SimPosition).where(models.SimPosition.session_id == session.id))
    close_position(db, session, account, position, 0.05)
    db.flush()
    assert position.status == "open"
    assert abs(position.volume - 0.05) < 1e-9
    close_position(db, session, account, position)
    db.commit()
    assert position.status == "closed"
    deals = list(db.scalars(select(models.SimDeal).where(models.SimDeal.position_id == position.id)))
    assert len(deals) == 3
    assert sum(1 for d in deals if d.deal_type == "close") == 2


def test_finished_session_rejects_new_orders_but_allows_close(db):
    _, session, account, _ = make_session(db, "eurusd")
    _market_buy(db, session, account)
    db.flush()
    position = db.scalar(select(models.SimPosition).where(models.SimPosition.session_id == session.id))
    session.status = "finished"
    try:
        _market_buy(db, session, account)
        raise AssertionError("expected OrderError")
    except OrderError as exc:
        assert "finished" in exc.message.lower()
    close_position(db, session, account, position)
    db.commit()
    assert position.status == "closed"
