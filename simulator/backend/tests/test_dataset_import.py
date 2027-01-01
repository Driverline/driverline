from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app import models
from app.clock import advance_session
from app.dataset_import import (
    DatasetImportError,
    import_csv_file,
    import_rows,
)
from app.execution import place_order, snapshot_account
from app.market_data import candles_checksum
from app.risk import create_default_rules
from app.timeutil import as_utc
from tests.conftest import make_user

START = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)


def _eurusd_rows() -> list[dict]:
    raw = [
        ("1.08500", "1.08550", "1.08450", "1.08520"),
        ("1.08520", "1.08580", "1.08480", "1.08560"),
        ("1.08560", "1.08620", "1.07950", "1.08400"),
        ("1.08400", "1.08720", "1.08380", "1.08680"),
        ("1.08680", "1.08740", "1.08610", "1.08700"),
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


def _weekend_eurusd_rows() -> list[dict]:
    friday = datetime(2025, 1, 3, 20, 59, tzinfo=timezone.utc)
    monday = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    rows = [
        {
            "open_time": friday,
            "open": 1.08500,
            "high": 1.08550,
            "low": 1.08450,
            "close": 1.08520,
        },
        {
            "open_time": monday,
            "open": 1.08520,
            "high": 1.08580,
            "low": 1.08480,
            "close": 1.08560,
        },
    ]
    return rows


def _holiday_eurusd_rows() -> list[dict]:
    return [
        {
            "open_time": datetime(2025, 12, 24, 23, 59, tzinfo=timezone.utc),
            "open": 1.08500,
            "high": 1.08550,
            "low": 1.08450,
            "close": 1.08520,
        },
        {
            "open_time": datetime(2025, 12, 26, 0, 0, tzinfo=timezone.utc),
            "open": 1.08520,
            "high": 1.08580,
            "low": 1.08480,
            "close": 1.08560,
        },
    ]


def _v10_rows() -> list[dict]:
    raw = [
        ("6500.000", "6500.500", "6499.500", "6500.250"),
        ("6500.250", "6500.750", "6500.000", "6500.500"),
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


def _dataset_count(db, instrument_key: str) -> int:
    instrument = db.scalar(
        select(models.SimInstrument).where(models.SimInstrument.source_key == instrument_key)
    )
    return int(
        db.scalar(
            select(func.count())
            .select_from(models.SimDataset)
            .where(models.SimDataset.instrument_id == instrument.id)
        )
        or 0
    )


def _import_eurusd(db, version: str = "eurusd-test-v1", **kwargs):
    return import_rows(
        db,
        instrument_key="eurusd",
        timeframe="M1",
        version=version,
        source_type="deriv_history",
        licence_reference="test-licence",
        retention_classification="permanent_licensed",
        source_label="Test historical export",
        rows=_eurusd_rows(),
        **kwargs,
    )


def _write_csv(path, rows: list[dict]) -> None:
    lines = ["open_time,open,high,low,close"]
    for row in rows:
        lines.append(
            f"{row['open_time'].isoformat().replace('+00:00', 'Z')},"
            f"{row['open']:.5f},{row['high']:.5f},{row['low']:.5f},{row['close']:.5f}"
        )
    path.write_text("\n".join(lines) + "\n")


def test_csv_import_for_both_pilot_instruments_stores_version_and_checksum(db, tmp_path):
    csv_path = tmp_path / "eurusd.csv"
    _write_csv(csv_path, _eurusd_rows())
    dataset = import_csv_file(
        db,
        csv_path,
        instrument_key="eurusd",
        timeframe="M1",
        version="deriv-eurusd-2025-01",
        source_type="deriv_history",
        licence_reference="test-licence",
        retention_classification="permanent_licensed",
        source_label="Deriv EURUSD M1 export",
    )
    db.commit()

    instrument = db.scalar(
        select(models.SimInstrument).where(models.SimInstrument.source_key == "eurusd")
    )
    assert dataset.instrument_id == instrument.id
    assert dataset.timeframe == "M1"
    assert dataset.version == "deriv-eurusd-2025-01"
    assert dataset.source_type == "deriv_history"
    assert dataset.source_label == "Deriv EURUSD M1 export"
    assert dataset.validation_state == "valid"
    assert dataset.row_count == 5
    assert as_utc(dataset.start_time) == START
    assert as_utc(dataset.end_time) == START + timedelta(minutes=5)
    assert dataset.checksum == candles_checksum(_eurusd_rows())
    assert len(dataset.checksum) == 64

    stored = list(
        db.scalars(
            select(models.SimCandle)
            .where(models.SimCandle.dataset_id == dataset.id)
            .order_by(models.SimCandle.open_time.asc())
        )
    )
    assert len(stored) == 5
    assert stored[0].open == 1.085
    assert stored[2].low == 1.0795

    v10_csv = tmp_path / "v10.csv"
    lines = ["timestamp,open,high,low,close"]
    for row in _v10_rows():
        lines.append(
            f"{row['open_time'].isoformat().replace('+00:00', 'Z')},"
            f"{row['open']:.3f},{row['high']:.3f},{row['low']:.3f},{row['close']:.3f}"
        )
    v10_csv.write_text("\n".join(lines) + "\n")
    v10 = import_csv_file(
        db,
        v10_csv,
        instrument_key="v10",
        timeframe="M1",
        version="deriv-v10-2025-01",
        source_type="broker_export",
    )
    db.commit()
    assert v10.source_label == "Imported from v10.csv"
    assert v10.row_count == 2
    assert v10.checksum == candles_checksum(_v10_rows())


def test_forex_import_allows_weekend_market_closure_gap(db, tmp_path):
    csv_path = tmp_path / "eurusd_weekend.csv"
    _write_csv(csv_path, _weekend_eurusd_rows())
    dataset = import_csv_file(
        db,
        csv_path,
        instrument_key="eurusd",
        timeframe="M1",
        version="deriv-eurusd-weekend",
        source_type="deriv_history",
        licence_reference="test-licence",
        retention_classification="permanent_licensed",
        source_label="Deriv EURUSD M1 weekend export",
    )
    db.commit()

    assert dataset.row_count == 2
    assert as_utc(dataset.start_time) == datetime(2025, 1, 3, 20, 59, tzinfo=timezone.utc)
    assert as_utc(dataset.end_time) == datetime(2025, 1, 6, 0, 1, tzinfo=timezone.utc)
    stored = list(
        db.scalars(
            select(models.SimCandle)
            .where(models.SimCandle.dataset_id == dataset.id)
            .order_by(models.SimCandle.open_time.asc())
        )
    )
    assert [as_utc(row.open_time) for row in stored] == [
        datetime(2025, 1, 3, 20, 59, tzinfo=timezone.utc),
        datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc),
    ]


def test_forex_import_allows_holiday_closure_gap_from_calendar(db):
    dataset = import_rows(
        db,
        instrument_key="eurusd",
        timeframe="M1",
        version="eurusd-christmas-gap",
        source_type="deriv_history",
        licence_reference="test-licence",
        retention_classification="permanent_licensed",
        source_label="Calendar holiday gap test",
        rows=_holiday_eurusd_rows(),
    )
    db.commit()

    assert dataset.row_count == 2
    stored = list(
        db.scalars(
            select(models.SimCandle)
            .where(models.SimCandle.dataset_id == dataset.id)
            .order_by(models.SimCandle.open_time.asc())
        )
    )
    assert [as_utc(row.open_time) for row in stored] == [
        datetime(2025, 12, 24, 23, 59, tzinfo=timezone.utc),
        datetime(2025, 12, 26, 0, 0, tzinfo=timezone.utc),
    ]


def test_holiday_closure_does_not_apply_to_synthetic_instrument(db):
    before = _dataset_count(db, "v10")
    rows = _holiday_eurusd_rows()
    for row in rows:
        row["open"] = 6500.0
        row["high"] = 6500.5
        row["low"] = 6499.5
        row["close"] = 6500.25
    with pytest.raises(DatasetImportError, match="outside a known market closure"):
        import_rows(
            db,
            instrument_key="v10",
            timeframe="M1",
            version="v10-christmas-gap",
            source_type="imported",
            source_label="Invalid synthetic holiday gap",
            rows=rows,
        )
    db.rollback()
    assert _dataset_count(db, "v10") == before


def test_gap_extending_past_holiday_closure_is_rejected(db):
    before = _dataset_count(db, "eurusd")
    rows = _holiday_eurusd_rows()
    rows[1]["open_time"] = datetime(2025, 12, 26, 0, 1, tzinfo=timezone.utc)
    with pytest.raises(DatasetImportError, match="outside a known market closure"):
        import_rows(
            db,
            instrument_key="eurusd",
            timeframe="M1",
            version="eurusd-christmas-overrun",
            source_type="deriv_history",
            licence_reference="test-licence",
            retention_classification="permanent_licensed",
            source_label="Invalid holiday overrun gap",
            rows=rows,
        )
    db.rollback()
    assert _dataset_count(db, "eurusd") == before


def test_synthetic_import_still_rejects_weekend_gap(db):
    before = _dataset_count(db, "v10")
    rows = _weekend_eurusd_rows()
    for row in rows:
        row["open"] = 6500.0
        row["high"] = 6500.5
        row["low"] = 6499.5
        row["close"] = 6500.25
    with pytest.raises(DatasetImportError, match="outside a known market closure"):
        import_rows(
            db,
            instrument_key="v10",
            timeframe="M1",
            version="v10-weekend-gap",
            source_type="imported",
            source_label="Invalid synthetic weekend gap",
            rows=rows,
        )
    db.rollback()
    assert _dataset_count(db, "v10") == before


def test_dataset_versions_are_immutable_and_distinct_versions_coexist(db):
    first = _import_eurusd(db, version="feed-2025-01")
    db.commit()
    first_checksum = first.checksum
    before = _dataset_count(db, "eurusd")

    with pytest.raises(DatasetImportError, match="immutable"):
        _import_eurusd(db, version="feed-2025-01")
    db.rollback()
    assert _dataset_count(db, "eurusd") == before

    second = _import_eurusd(db, version="feed-2025-02")
    db.commit()
    assert second.id != first.id
    assert second.version == "feed-2025-02"
    assert second.checksum == first_checksum
    assert _dataset_count(db, "eurusd") == before + 1


def test_invalid_imports_are_rejected_without_partial_writes(db):
    before = _dataset_count(db, "eurusd")
    cases: list[tuple[str, list[dict], dict]] = []

    gap_rows = _eurusd_rows()
    del gap_rows[2]
    cases.append(("gap", gap_rows, {"version": "bad-gap"}))

    outside_weekend_rows = _weekend_eurusd_rows()
    outside_weekend_rows[0]["open_time"] = datetime(2025, 1, 3, 20, 0, tzinfo=timezone.utc)
    cases.append(("outside a known market closure", outside_weekend_rows, {"version": "bad-friday-gap"}))

    open_hour_rows = _holiday_eurusd_rows()
    open_hour_rows[0]["open_time"] = datetime(2025, 12, 23, 23, 59, tzinfo=timezone.utc)
    cases.append(("outside a known market closure", open_hour_rows, {"version": "bad-pre-holiday-gap"}))

    duplicate_rows = _eurusd_rows()
    duplicate_rows[1]["open_time"] = duplicate_rows[0]["open_time"]
    cases.append(("duplicate", duplicate_rows, {"version": "bad-duplicate"}))

    out_of_order_rows = _eurusd_rows()
    out_of_order_rows[0], out_of_order_rows[1] = out_of_order_rows[1], out_of_order_rows[0]
    cases.append(("chronological order", out_of_order_rows, {"version": "bad-order"}))

    bad_ohlc = _eurusd_rows()
    bad_ohlc[1]["high"] = 1.0850
    cases.append(("OHLC", bad_ohlc, {"version": "bad-high"}))

    bad_tick = _eurusd_rows()
    bad_tick[1]["close"] = 1.085601
    cases.append(("tick", bad_tick, {"version": "bad-tick"}))

    negative = _eurusd_rows()
    negative[0]["low"] = -1.0
    cases.append(("positive", negative, {"version": "bad-negative"}))

    cases.append(("timeframe", _eurusd_rows(), {"version": "bad-tf", "timeframe": "M2"}))
    cases.append(("instrument", _eurusd_rows(), {"version": "bad-key", "instrument_key": "gbpusd"}))
    cases.append(("Version", _eurusd_rows(), {"version": "bad version!"}))
    cases.append(("source type", _eurusd_rows(), {"version": "bad-source", "source_type": "unknown"}))

    for expected, rows, overrides in cases:
        kwargs = {
            "instrument_key": "eurusd",
            "timeframe": "M1",
            "version": "bad",
            "source_type": "deriv_history",
            "source_label": "Invalid test feed",
        }
        kwargs.update(overrides)
        with pytest.raises(DatasetImportError, match=expected):
            import_rows(db, rows=rows, **kwargs)
        db.rollback()
        assert _dataset_count(db, "eurusd") == before

    with pytest.raises(DatasetImportError, match="Checksum mismatch"):
        _import_eurusd(
            db,
            version="bad-checksum",
            expected_checksum="0" * 64,
        )
    db.rollback()
    assert _dataset_count(db, "eurusd") == before


def _login(client):
    response = client.post("/api/auth/dev-login", json={"display_name": "Dataset guard"})
    assert response.status_code == 200


def test_imported_future_bars_are_never_released_by_api(client, db):
    _login(client)
    dataset = _import_eurusd(db, version="eurusd-future-guard")
    db.commit()

    created = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    )
    assert created.status_code == 200, created.text
    state = created.json()
    assert state["session"]["dataset"]["id"] == dataset.id
    assert state["session"]["dataset"]["version"] == "eurusd-future-guard"
    session_id = state["session"]["id"]
    assert state["session"]["visible_bars"] == 0
    assert client.get(f"/api/sessions/{session_id}/candles").json()["candles"] == []

    paused = client.post(
        f"/api/sessions/{session_id}/clock",
        headers={"X-Sim-Request": "1"},
        json={"action": "pause", "request_id": "guard-pause"},
    )
    assert paused.status_code == 200, paused.text

    db.expire_all()
    session = db.get(models.SimSession, session_id)
    base = START
    session.status = "running"
    session.rate = 1.0
    session.base_sim_time = as_utc(dataset.start_time)
    session.base_server_time = base
    session.cursor_time = as_utc(dataset.start_time)
    session.last_bar_time = None
    db.commit()

    # 30 seconds in: bar 0 is open, but its close time has not been reached.
    assert advance_session(db, session, now=base + timedelta(seconds=30)) == 0
    db.commit()
    session.status = "paused"
    db.commit()

    candles = client.get(f"/api/sessions/{session_id}/candles").json()
    assert candles["candles"] == []
    state = client.get(f"/api/sessions/{session_id}").json()
    assert state["session"]["visible_bars"] == 0

    # 60 seconds in: only bar 0 is closed. Bars 1-4 stay hidden.
    db.expire_all()
    session = db.get(models.SimSession, session_id)
    session.status = "running"
    db.commit()
    assert advance_session(db, session, now=base + timedelta(seconds=60)) == 1
    db.commit()
    session.status = "paused"
    db.commit()

    candles = client.get(f"/api/sessions/{session_id}/candles").json()
    assert len(candles["candles"]) == 1
    assert candles["candles"][0]["time"] == int(START.timestamp())
    assert candles["candles"][0]["close"] == 1.0852
    visible_until = datetime.fromisoformat(candles["visible_until"]).timestamp()
    assert all(candle["time"] <= int(visible_until) for candle in candles["candles"])
    state = client.get(f"/api/sessions/{session_id}").json()
    assert state["session"]["visible_bars"] == 1

    total = db.scalar(
        select(func.count())
        .select_from(models.SimCandle)
        .where(models.SimCandle.dataset_id == dataset.id)
    )
    assert total == 5


def test_future_bar_cannot_trigger_a_pending_order_before_its_close(db):
    dataset = _import_eurusd(db, version="eurusd-order-guard")
    db.commit()
    instrument = db.scalar(
        select(models.SimInstrument).where(models.SimInstrument.source_key == "eurusd")
    )
    user = make_user(db)
    base = START
    session = models.SimSession(
        user_id=user.id,
        instrument_id=instrument.id,
        dataset_id=dataset.id,
        name="Future guard session",
        status="running",
        rate=1.0,
        base_sim_time=as_utc(dataset.start_time),
        base_server_time=base,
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

    # Future bar 2 has a low of 1.07950. A buy limit at 1.08000 must not fill
    # until bar 2 has closed, even if the bar is already present in storage.
    order, created = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="limit",
        volume=0.01,
        limit_price=1.08000,
        stop_loss=1.07500,
        take_profit=1.09000,
        idempotency_key="future-guard-order",
    )
    assert created is True
    assert order.status == "pending"
    db.commit()

    assert advance_session(db, session, now=base + timedelta(seconds=120)) == 2
    db.commit()
    db.refresh(order)
    assert order.status == "pending"
    assert db.scalar(
        select(func.count()).select_from(models.SimPosition).where(models.SimPosition.session_id == session.id)
    ) == 0

    assert advance_session(db, session, now=base + timedelta(seconds=180)) == 1
    db.commit()
    db.refresh(order)
    assert order.status == "filled"
    assert order.fill_price == 1.08
