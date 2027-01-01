from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select

from app import models
from app.clock import advance_session
from app.dataset_import import (
    DatasetImportError,
    import_rows,
    import_tick_rows,
    parse_tick_csv_text,
    ticks_checksum,
    validate_tick_rows,
)
from app.execution import place_order, snapshot_account
from app.risk import create_default_rules
from app.timeutil import as_utc
from app.valuation import quote
from tests.conftest import make_user

START = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)


def _bars() -> list[dict]:
    raw = [
        ("1.08500", "1.08650", "1.08350", "1.08500"),
        ("1.08500", "1.08580", "1.07950", "1.08550"),
    ]
    return [
        {
            "open_time": START + timedelta(minutes=index),
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
        }
        for index, (o, h, l, c) in enumerate(raw)
    ]


def _ticks(specs: list[tuple[int, float]]) -> list[dict]:
    return [
        {"tick_time": START + timedelta(seconds=offset), "price": price}
        for offset, price in specs
    ]


def _import_dataset(db, version: str = "eurusd-ticks-v1"):
    return import_rows(
        db,
        instrument_key="eurusd",
        timeframe="M1",
        version=version,
        source_type="broker_export",
        source_label="Test export with ticks",
        rows=_bars(),
    )


def _setup(db, tick_specs: list[tuple[int, float]]):
    dataset = _import_dataset(db)
    if tick_specs:
        import_tick_rows(
            db,
            instrument_key="eurusd",
            timeframe="M1",
            version=dataset.version,
            rows=_ticks(tick_specs),
        )
    instrument = db.scalar(
        select(models.SimInstrument).where(models.SimInstrument.source_key == "eurusd")
    )
    user = make_user(db)
    session = models.SimSession(
        user_id=user.id,
        instrument_id=instrument.id,
        dataset_id=dataset.id,
        name="Tick replay session",
        status="paused",
        rate=1.0,
        base_sim_time=as_utc(dataset.start_time),
        base_server_time=START,
        cursor_time=as_utc(dataset.start_time),
        start_time=as_utc(dataset.start_time),
        end_time=as_utc(dataset.end_time),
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
    return session, account


def _run(session) -> None:
    session.status = "running"
    session.base_sim_time = session.start_time
    session.base_server_time = START
    session.rate = 1.0
    session.cursor_time = session.start_time
    session.last_bar_time = None


def test_ticks_parse_price_and_bid_ask_columns():
    by_price = parse_tick_csv_text(
        "timestamp,price\n2025-01-01T00:00:10Z,1.08500\n2025-01-01T00:00:20Z,1.08510\n"
    )
    assert [row["price"] for row in by_price] == [1.085, 1.0851]
    assert by_price[0]["tick_time"] == START + timedelta(seconds=10)

    by_quote = parse_tick_csv_text(
        "time,bid,ask\n1735689610,1.08490,1.08510\n"
    )
    assert by_quote[0]["price"] == pytest.approx(1.085)
    with pytest.raises(DatasetImportError, match="price column"):
        parse_tick_csv_text("timestamp,value\n2025-01-01T00:00:10Z,1.085\n")
    with pytest.raises(DatasetImportError, match="greater than ask"):
        parse_tick_csv_text("time,bid,ask\n1735689610,1.08520,1.08510\n")


def test_tick_validation_rejects_bad_order_price_and_window(db):
    instrument = db.scalar(
        select(models.SimInstrument).where(models.SimInstrument.source_key == "eurusd")
    )
    spec = instrument.spec
    valid = _ticks([(10, 1.085), (20, 1.0851)])
    assert validate_tick_rows(valid, spec)[0]["price"] == 1.085

    with pytest.raises(DatasetImportError, match="duplicate"):
        validate_tick_rows(_ticks([(10, 1.085), (10, 1.0851)]), spec)
    with pytest.raises(DatasetImportError, match="chronological"):
        validate_tick_rows(_ticks([(20, 1.085), (10, 1.0851)]), spec)
    with pytest.raises(DatasetImportError, match="tick size"):
        validate_tick_rows(_ticks([(10, 1.085001)]), spec)
    with pytest.raises(DatasetImportError, match="before the dataset start"):
        validate_tick_rows(
            _ticks([(10, 1.085)]), spec, start_time=START + timedelta(seconds=15)
        )
    with pytest.raises(DatasetImportError, match="at or after the dataset end"):
        validate_tick_rows(
            _ticks([(10, 1.085)]), spec, end_time=START + timedelta(seconds=10)
        )


def test_tick_import_is_immutable_checksummed_and_needs_real_dataset(db, tmp_path):
    ticks = _ticks([(10, 1.085), (20, 1.0852)])
    checksum = ticks_checksum(ticks)
    assert len(checksum) == 64

    with pytest.raises(DatasetImportError, match="does not exist"):
        import_tick_rows(
            db, instrument_key="eurusd", timeframe="M1", version="missing", rows=ticks
        )
    sample = db.scalar(
        select(models.SimDataset).where(models.SimDataset.source_type == "sample")
    )
    sample_instrument = db.get(models.SimInstrument, sample.instrument_id)
    with pytest.raises(DatasetImportError, match="sample"):
        import_tick_rows(
            db,
            instrument_key=sample_instrument.source_key,
            timeframe=sample.timeframe,
            version=sample.version,
            rows=ticks,
        )

    dataset = _import_dataset(db, version="eurusd-checksum-v1")
    with pytest.raises(DatasetImportError, match="Checksum mismatch"):
        import_tick_rows(
            db,
            instrument_key="eurusd",
            timeframe="M1",
            version=dataset.version,
            rows=ticks,
            expected_checksum="0" * 64,
        )
    dataset = import_tick_rows(
        db,
        instrument_key="eurusd",
        timeframe="M1",
        version=dataset.version,
        rows=ticks,
        expected_checksum=checksum,
    )
    db.commit()
    assert dataset.tick_count == 2
    with pytest.raises(DatasetImportError, match="already exist"):
        import_tick_rows(
            db,
            instrument_key="eurusd",
            timeframe="M1",
            version=dataset.version,
            rows=ticks,
        )


def test_ticks_execute_stop_targets_in_tick_order_not_bar_order(db):
    session, account = _setup(
        db,
        [
            (10, 1.08500),
            (20, 1.08600),
            (30, 1.08390),
            (70, 1.08550),
        ],
    )
    order, created = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="limit",
        volume=0.01,
        limit_price=1.08500,
        stop_loss=1.08400,
        take_profit=1.08600,
        idempotency_key="tick-sequence",
    )
    assert created is True and order.status == "pending"
    db.commit()

    _run(session)
    assert advance_session(db, session, now=START + timedelta(seconds=60)) == 1
    db.commit()
    db.refresh(order)

    position = db.scalar(
        select(models.SimPosition).where(models.SimPosition.session_id == session.id)
    )
    assert order.status == "filled"
    assert order.fill_price == 1.085
    assert position.status == "closed"
    # The bar alone touches both levels and would be ambiguous. Ticks hit TP first.
    assert position.ambiguous is False
    deals = list(
        db.scalars(
            select(models.SimDeal)
            .where(models.SimDeal.position_id == position.id)
            .order_by(models.SimDeal.sim_time.asc())
        )
    )
    assert [deal.deal_type for deal in deals] == ["open", "tp"]
    assert deals[1].price == 1.086
    assert deals[1].realized_pnl == pytest.approx(1.0)
    assert account.balance == pytest.approx(10001.0)
    # Only the last tick in the released bar sets the current quote.
    assert quote(db, session)["mid"] == pytest.approx(1.08390)


def test_tick_trailing_stop_updates_and_exits_on_tick_price(db):
    session, account = _setup(
        db,
        [
            (10, 1.08600),
            (20, 1.08700),
            (30, 1.08500),
        ],
    )
    order, _ = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="market",
        volume=0.01,
        stop_loss=1.08000,
        take_profit=None,
        trailing_stop=0.00100,
        idempotency_key="tick-trailing",
    )
    assert order.status == "filled"
    db.commit()

    _run(session)
    assert advance_session(db, session, now=START + timedelta(seconds=60)) == 1
    db.commit()
    position = db.scalar(
        select(models.SimPosition).where(models.SimPosition.session_id == session.id)
    )
    assert position.status == "closed"
    assert position.ambiguous is False
    sl_deal = db.scalar(
        select(models.SimDeal).where(
            models.SimDeal.position_id == position.id, models.SimDeal.deal_type == "sl"
        )
    )
    assert sl_deal is not None
    assert sl_deal.price == pytest.approx(1.085)
    assert as_utc(sl_deal.sim_time) == START + timedelta(seconds=30)


def test_future_tick_does_not_trigger_pending_order_before_bar_close(db):
    session, account = _setup(db, [(70, 1.08000)])
    order, _ = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="limit",
        volume=0.01,
        limit_price=1.08000,
        stop_loss=1.07500,
        take_profit=1.09000,
        idempotency_key="future-tick",
    )
    assert order.status == "pending"
    db.commit()

    _run(session)
    assert advance_session(db, session, now=START + timedelta(seconds=60)) == 1
    db.commit()
    db.refresh(order)
    assert order.status == "pending"  # bar 0 uses OHLC and does not reach 1.08000

    assert advance_session(db, session, now=START + timedelta(seconds=120)) == 1
    db.commit()
    db.refresh(order)
    assert order.status == "filled"
    assert order.fill_price == 1.08000


def test_ohlc_bar_then_tick_bar_in_one_advance(db):
    # Bar 0 has no ticks and uses OHLC. Bar 1 has a tick below the limit price.
    session, account = _setup(db, [(70, 1.07900)])
    order, _ = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="limit",
        volume=0.01,
        limit_price=1.08000,
        stop_loss=1.07500,
        take_profit=1.09000,
        idempotency_key="mixed-ohlc-tick",
    )
    db.commit()

    _run(session)
    assert advance_session(db, session, now=START + timedelta(seconds=120)) == 2
    db.commit()
    db.refresh(order)
    assert order.status == "filled"
    assert order.fill_price == pytest.approx(1.07900)


def test_tick_bar_then_ohlc_bar_in_one_advance(db):
    # Bar 0 ticks fill the order and do not hit the stop. Bar 1 has no ticks and its low hits SL.
    session, account = _setup(db, [(10, 1.08500), (20, 1.08550)])
    order, _ = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="limit",
        volume=0.01,
        limit_price=1.08500,
        stop_loss=1.08400,
        take_profit=1.09500,
        idempotency_key="mixed-tick-ohlc",
    )
    db.commit()

    _run(session)
    assert advance_session(db, session, now=START + timedelta(seconds=120)) == 2
    db.commit()
    db.refresh(order)
    position = db.scalar(
        select(models.SimPosition).where(models.SimPosition.session_id == session.id)
    )
    assert order.status == "filled"
    assert order.fill_price == pytest.approx(1.08500)
    assert position.status == "closed"
    sl_deal = db.scalar(
        select(models.SimDeal).where(
            models.SimDeal.position_id == position.id, models.SimDeal.deal_type == "sl"
        )
    )
    assert sl_deal is not None
    assert sl_deal.price == pytest.approx(1.08400)
    assert as_utc(sl_deal.sim_time) == START + timedelta(seconds=120)


def _login(client):
    response = client.post("/api/auth/dev-login", json={"display_name": "Tick tester"})
    assert response.status_code == 200, response.text


def test_tick_batch_does_not_query_or_flush_per_tick(db):
    # 50 ticks in one bar with one open position and one pending order.
    ticks = [(second, 1.08500 if second % 2 else 1.08505) for second in range(1, 51)]
    session, account = _setup(db, ticks)
    place_order(
        db,
        session,
        account,
        side="buy",
        order_type="market",
        volume=0.01,
        stop_loss=1.08400,
        take_profit=1.09000,
        idempotency_key="batch-position",
    )
    place_order(
        db,
        session,
        account,
        side="buy",
        order_type="limit",
        volume=0.01,
        limit_price=1.08000,
        stop_loss=1.07500,
        take_profit=1.10000,
        idempotency_key="batch-pending",
    )
    db.commit()

    engine = db.get_bind()
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.split(None, 1)[0].upper())

    _run(session)
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert advance_session(db, session, now=START + timedelta(seconds=60)) == 1
        db.commit()
    finally:
        event.remove(engine, "before_cursor_execute", record)

    # The count must stay small and must not grow with the number of ticks.
    assert len(statements) < 20, statements


def test_tick_api_never_exposes_ticks_after_the_cursor(client, db):
    _login(client)
    dataset = _import_dataset(db, version="eurusd-tick-api")
    import_tick_rows(
        db,
        instrument_key="eurusd",
        timeframe="M1",
        version=dataset.version,
        rows=_ticks([(10, 1.08500), (20, 1.08600), (30, 1.08390), (70, 1.08550)]),
    )
    db.commit()

    created = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    )
    assert created.status_code == 200, created.text
    state = created.json()
    assert state["session"]["dataset"]["version"] == "eurusd-tick-api"
    assert state["session"]["dataset"]["tick_count"] == 4
    session_id = state["session"]["id"]
    paused = client.post(
        f"/api/sessions/{session_id}/clock",
        headers={"X-Sim-Request": "1"},
        json={"action": "pause", "request_id": "tick-pause"},
    )
    assert paused.status_code == 200, paused.text

    db.expire_all()
    session = db.get(models.SimSession, session_id)
    session.status = "running"
    session.rate = 1.0
    session.base_sim_time = as_utc(dataset.start_time)
    session.base_server_time = START
    session.cursor_time = as_utc(dataset.start_time)
    session.last_bar_time = None
    db.commit()
    assert advance_session(db, session, now=START + timedelta(seconds=30)) == 0
    db.commit()
    session.status = "paused"
    db.commit()

    empty = client.get(f"/api/sessions/{session_id}/ticks").json()
    assert empty["ticks"] == []
    assert client.get(f"/api/sessions/{session_id}").json()["session"]["visible_ticks"] == 0

    db.expire_all()
    session = db.get(models.SimSession, session_id)
    session.status = "running"
    db.commit()
    assert advance_session(db, session, now=START + timedelta(seconds=60)) == 1
    db.commit()
    session.status = "paused"
    db.commit()

    released = client.get(f"/api/sessions/{session_id}/ticks").json()
    assert [tick["price"] for tick in released["ticks"]] == [1.085, 1.086, 1.0839]
    assert released["tick_count"] == 4
    state = client.get(f"/api/sessions/{session_id}").json()
    assert state["session"]["visible_ticks"] == 3
    assert state["session"]["visible_bars"] == 1
    assert state["session"]["dataset"]["tick_count"] == 4
    visible_until = datetime.fromisoformat(released["sim_time"])
    for tick in released["ticks"]:
        assert as_utc(datetime.fromisoformat(tick["time"])) <= as_utc(visible_until)
