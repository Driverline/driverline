from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app import models
from app.clock import advance_session
from app.execution import place_order
from app.timeframes import aggregate_rows
from app.timeutil import as_utc
from tests.conftest import make_session

START = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
EURUSD_CSV = "\n".join(
    [
        "open_time,open,high,low,close",
        "2025-01-01T00:00:00Z,1.08500,1.08550,1.08450,1.08520",
        "2025-01-01T00:01:00Z,1.08520,1.08580,1.08480,1.08560",
        "2025-01-01T00:02:00Z,1.08560,1.08620,1.08500,1.08600",
        "2025-01-01T00:03:00Z,1.08600,1.08660,1.08550,1.08640",
        "2025-01-01T00:04:00Z,1.08640,1.08700,1.08600,1.08680",
    ]
)


def _login(client):
    response = client.post("/api/auth/dev-login", json={"display_name": "Feature tester"})
    assert response.status_code == 200, response.text
    return response


def _grant_demo_admin(db):
    user = db.scalar(
        select(models.SimUser).where(
            models.SimUser.provider == "dev", models.SimUser.external_subject == "demo-user"
        )
    )
    assert user is not None
    if db.scalar(
        select(models.SimUserRole).where(
            models.SimUserRole.user_id == user.id, models.SimUserRole.role == "admin"
        )
    ) is None:
        db.add(models.SimUserRole(user_id=user.id, role="admin"))
        db.commit()


def test_demo_login_cannot_grant_admin(client):
    response = client.post(
        "/api/auth/dev-login", json={"display_name": "Feature tester", "role": "admin"}
    )
    assert response.status_code == 200, response.text
    me = client.get("/api/me").json()
    assert me["roles"] == ["trader"]
    assert client.get("/api/admin/datasets").status_code == 403
    denied = client.post(
        "/api/admin/datasets/import",
        headers={"X-Sim-Request": "1"},
        json={
            "instrument_key": "eurusd",
            "timeframe": "M1",
            "version": "demo-denied-v1",
            "source_type": "broker_export",
            "source_label": "Denied upload",
            "csv_text": EURUSD_CSV,
        },
    )
    assert denied.status_code == 403


def test_admin_dataset_upload_requires_admin(client):
    _login(client)
    response = client.post(
        "/api/admin/datasets/import",
        headers={"X-Sim-Request": "1"},
        json={
            "instrument_key": "eurusd",
            "timeframe": "M1",
            "version": "admin-denied-v1",
            "source_type": "broker_export",
            "source_label": "Denied upload",
            "csv_text": EURUSD_CSV,
        },
    )
    assert response.status_code == 403
    assert client.get("/api/admin/datasets").status_code == 403


def test_admin_can_upload_and_list_immutable_dataset(client, db):
    _login(client)
    _grant_demo_admin(db)
    response = client.post(
        "/api/admin/datasets/import",
        headers={"X-Sim-Request": "1"},
        json={
            "instrument_key": "eurusd",
            "timeframe": "M1",
            "version": "admin-upload-v1",
            "source_type": "broker_export",
            "source_label": "Admin test export",
            "csv_text": EURUSD_CSV,
        },
    )
    assert response.status_code == 200, response.text
    dataset = response.json()["dataset"]
    assert dataset["instrument_key"] == "eurusd"
    assert dataset["version"] == "admin-upload-v1"
    assert dataset["row_count"] == 5
    assert dataset["source_type"] == "broker_export"
    assert dataset["validation_state"] == "valid"

    listed = client.get("/api/admin/datasets").json()
    match = next(row for row in listed if row["version"] == "admin-upload-v1")
    assert match["is_latest"] is True
    assert match["checksum"] == dataset["checksum"]

    config = client.get("/api/auth/config").json()
    by_key = {row["instrument_key"]: row for row in config["datasets"]}
    assert by_key["eurusd"]["version"] == "admin-upload-v1"

    audit = db.scalar(
        select(models.SimAuditEvent).where(models.SimAuditEvent.action == "dataset.imported")
    )
    assert audit is not None
    assert audit.entity_id == dataset["id"]

    duplicate = client.post(
        "/api/admin/datasets/import",
        headers={"X-Sim-Request": "1"},
        json={
            "instrument_key": "eurusd",
            "timeframe": "M1",
            "version": "admin-upload-v1",
            "source_type": "broker_export",
            "source_label": "Admin test export",
            "csv_text": EURUSD_CSV,
        },
    )
    assert duplicate.status_code == 422
    assert "immutable" in duplicate.json()["detail"]

    before = db.scalar(select(func.count()).select_from(models.SimDataset))
    invalid = client.post(
        "/api/admin/datasets/import",
        headers={"X-Sim-Request": "1"},
        json={
            "instrument_key": "eurusd",
            "timeframe": "M1",
            "version": "admin-bad-v1",
            "source_type": "broker_export",
            "source_label": "Broken upload",
            "csv_text": EURUSD_CSV.replace("1.08580", "1.08000"),
        },
    )
    assert invalid.status_code == 422
    assert db.scalar(select(func.count()).select_from(models.SimDataset)) == before


def test_candles_support_higher_timeframe_without_future_data(client, db):
    _login(client)
    created = client.post(
        "/api/sessions", json={"instrument_key": "v10"}, headers={"X-Sim-Request": "1"}
    ).json()
    session_id = created["session"]["id"]
    now = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    session = db.get(models.SimSession, session_id)
    session.status = "running"
    session.rate = 1.0
    session.base_sim_time = as_utc(session.start_time)
    session.base_server_time = now
    session.cursor_time = as_utc(session.start_time)
    session.last_bar_time = None
    db.commit()

    processed = advance_session(db, session, now=now + timedelta(seconds=420))
    session.status = "paused"
    db.commit()
    assert processed == 7

    m1 = client.get(f"/api/sessions/{session_id}/candles?timeframe=M1").json()
    m5 = client.get(f"/api/sessions/{session_id}/candles?timeframe=M5").json()
    assert m1["timeframe"] == "M1"
    assert len(m1["candles"]) == 7
    assert m5["timeframe"] == "M5"
    assert m5["base_timeframe"] == "M1"
    assert len(m5["candles"]) == 1

    first_five = m1["candles"][:5]
    bucket = m5["candles"][0]
    assert bucket["time"] == first_five[0]["time"]
    assert bucket["open"] == first_five[0]["open"]
    assert bucket["close"] == first_five[-1]["close"]
    assert bucket["high"] == max(c["high"] for c in first_five)
    assert bucket["low"] == min(c["low"] for c in first_five)
    visible_until = datetime.fromisoformat(m5["visible_until"]).timestamp()
    assert bucket["time"] <= visible_until
    assert m5["candles"][-1]["time"] <= visible_until

    bad = client.get(f"/api/sessions/{session_id}/candles?timeframe=M2")
    assert bad.status_code == 422


def test_aggregate_rows_drops_incomplete_buckets():
    rows = []
    for minute in range(11):
        stamp = START + timedelta(minutes=minute)
        rows.append(
            {
                "open_time": stamp,
                "open": 1.0 + minute * 0.01,
                "high": 1.05 + minute * 0.01,
                "low": 0.95 + minute * 0.01,
                "close": 1.02 + minute * 0.01,
            }
        )
    buckets = aggregate_rows(rows, base_timeframe="M1", target_timeframe="M5")
    assert len(buckets) == 2
    assert buckets[0]["time"] == int(START.timestamp())
    assert buckets[0]["open"] == 1.0
    assert buckets[0]["close"] == 1.02 + 4 * 0.01
    assert buckets[1]["time"] == int((START + timedelta(minutes=5)).timestamp())
    assert buckets[1]["close"] == 1.02 + 9 * 0.01
    # The 11th minute is incomplete and must not appear.
    assert buckets[-1]["time"] < int((START + timedelta(minutes=10)).timestamp())


def test_daily_swap_rollover_charges_open_positions(db):
    _, session, account, instrument = make_session(db, "v10")
    instrument.spec = {**instrument.spec, "swap_long_per_lot_per_day": -10.0}
    db.commit()

    quote_mid = 6500.0
    order, created = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="market",
        volume=0.1,
        stop_loss=quote_mid * 0.75,
        take_profit=quote_mid * 1.5,
    )
    assert created is True
    assert order.status == "filled"
    db.flush()

    base = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    session.status = "running"
    session.rate = 86400.0
    session.base_sim_time = as_utc(session.start_time)
    session.base_server_time = base
    session.cursor_time = as_utc(session.start_time)
    session.last_bar_time = None
    db.commit()

    advance_session(db, session, now=base + timedelta(seconds=1))
    db.commit()

    swaps = list(
        db.scalars(
            select(models.SimDeal).where(
                models.SimDeal.session_id == session.id, models.SimDeal.deal_type == "swap"
            )
        )
    )
    assert len(swaps) == 1
    assert swaps[0].swap == -1.0
    assert swaps[0].sim_time.replace(tzinfo=timezone.utc) == datetime(
        2026, 1, 6, 0, 0, tzinfo=timezone.utc
    )
    assert account.balance == 9999.0


def test_dataset_archive_uses_object_storage_when_configured(db, monkeypatch):
    from app import object_storage
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "object_storage_bucket", "sim-bucket")
    calls: dict = {}

    class FakeClient:
        def put_object(self, **kwargs):
            calls.update(kwargs)

    monkeypatch.setattr(object_storage, "_make_client", lambda _settings: FakeClient())
    from app.dataset_import import import_rows

    rows = [
        {
            "open_time": START + timedelta(minutes=index),
            "open": 1.085 + index * 0.0002,
            "high": 1.0855 + index * 0.0002,
            "low": 1.0845 + index * 0.0002,
            "close": 1.0852 + index * 0.0002,
        }
        for index in range(5)
    ]
    dataset = import_rows(
        db,
        instrument_key="eurusd",
        timeframe="M1",
        version="archive-test-v1",
        rows=rows,
        source_type="broker_export",
        source_label="Archive test",
    )
    db.commit()
    assert dataset.storage_uri == "s3://sim-bucket/datasets/eurusd/M1/archive-test-v1.csv"
    assert calls["Bucket"] == "sim-bucket"
    assert b"2025-01-01T00:00:00+00:00" in calls["Body"]


def test_v10_execution_uses_synthetic_margin_and_pnl(db):
    _, session, account, _ = make_session(db, "v10")
    order, created = place_order(
        db,
        session,
        account,
        side="buy",
        order_type="market",
        volume=0.1,
        stop_loss=6400.0,
        take_profit=6800.0,
    )
    db.commit()
    assert created is True
    assert order.status == "filled"
    position = db.scalar(select(models.SimPosition).where(models.SimPosition.session_id == session.id))
    assert position is not None
    assert position.entry_price == 6500.01
    from app.valuation import account_metrics

    metrics = account_metrics(db, session, account)
    # mid 6500 * contract 1 * volume 0.1 * margin_rate 0.02 = 13.0
    assert abs(metrics["used_margin"] - 13.0) < 1e-9
    assert metrics["floating_pnl"] < 0  # entry at ask, exit valued at bid


def test_resumed_session_restores_same_state(client):
    _login(client)
    created = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    ).json()
    session_id = created["session"]["id"]
    paused = client.post(
        f"/api/sessions/{session_id}/clock",
        headers={"X-Sim-Request": "1"},
        json={"action": "pause", "request_id": "resume-pause"},
    )
    assert paused.status_code == 200
    quote = paused.json()["state"]["quote"]
    placed = client.post(
        f"/api/sessions/{session_id}/orders",
        headers={"X-Sim-Request": "1"},
        json={
            "side": "buy",
            "order_type": "market",
            "volume": 0.1,
            "stop_loss": round(quote["mid"] - 0.002, 5),
            "take_profit": round(quote["mid"] + 0.003, 5),
            "idempotency_key": "resume-order-1",
        },
    )
    assert placed.status_code == 200, placed.text

    first = client.get(f"/api/sessions/{session_id}").json()
    second = client.get(f"/api/sessions/{session_id}").json()
    for key in ("session", "account", "positions", "pending_orders", "orders", "deals"):
        if key == "session":
            assert first[key]["sim_time"] == second[key]["sim_time"]
            assert first[key]["status"] == second[key]["status"]
            assert first[key]["visible_bars"] == second[key]["visible_bars"]
        else:
            assert first[key] == second[key]
    assert client.get("/api/sessions").json()[0]["id"] == session_id
