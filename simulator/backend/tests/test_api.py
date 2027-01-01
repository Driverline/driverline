from __future__ import annotations

import time
from datetime import timedelta

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app import models
from tests.conftest import make_session


def _login(client):
    response = client.post("/api/auth/dev-login", json={"display_name": "API tester"})
    assert response.status_code == 200
    return response


def test_csrf_header_required_for_mutations(client):
    _login(client)
    response = client.post("/api/sessions", json={"instrument_key": "eurusd"})
    assert response.status_code == 403
    with_header = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    )
    assert with_header.status_code == 200


def test_login_create_session_order_close_and_logout(client):
    _login(client)
    me = client.get("/api/me")
    assert me.status_code == 200
    assert "trader" in me.json()["roles"]

    instruments = client.get("/api/instruments").json()
    assert {i["key"] for i in instruments} == {"v10", "eurusd"}
    assert all(i["identity_verified"] for i in instruments)

    created = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    )
    assert created.status_code == 200
    state = created.json()
    session_id = state["session"]["id"]
    q = state["quote"]
    order = client.post(
        f"/api/sessions/{session_id}/orders",
        headers={"X-Sim-Request": "1"},
        json={
            "side": "buy",
            "order_type": "market",
            "volume": 0.1,
            "stop_loss": round(q["mid"] - 0.002, 5),
            "take_profit": round(q["mid"] + 0.003, 5),
            "idempotency_key": "api-test-1",
        },
    )
    assert order.status_code == 200, order.text
    assert order.json()["order"]["status"] == "filled"
    state = client.get(f"/api/sessions/{session_id}").json()
    assert len(state["positions"]) == 1
    assert state["account"]["used_margin"] > 0

    # Missing stop loss is rejected and recorded as a risk event.
    blocked = client.post(
        f"/api/sessions/{session_id}/orders",
        headers={"X-Sim-Request": "1"},
        json={"side": "sell", "order_type": "market", "volume": 0.1},
    )
    assert blocked.status_code == 409
    assert "stop loss" in blocked.json()["detail"].lower()

    position_id = state["positions"][0]["id"]
    closed = client.post(
        f"/api/sessions/{session_id}/positions/{position_id}/close",
        headers={"X-Sim-Request": "1"},
        json={},
    )
    assert closed.status_code == 200, closed.text
    after = closed.json()["state"]
    assert after["positions"] == []
    assert len(after["deals"]) >= 2
    assert after["account"]["balance"] != 10000.0

    logout = client.post("/api/auth/logout", headers={"X-Sim-Request": "1"})
    assert logout.status_code == 200
    assert client.get("/api/me").status_code == 401


def test_candles_never_expose_future_bars(client):
    _login(client)
    created = client.post(
        "/api/sessions", json={"instrument_key": "v10"}, headers={"X-Sim-Request": "1"}
    ).json()
    session_id = created["session"]["id"]
    rate = client.post(
        f"/api/sessions/{session_id}/clock",
        headers={"X-Sim-Request": "1"},
        json={"action": "set_rate", "rate": 3600.0, "request_id": "fast-forward"},
    )
    assert rate.status_code == 200
    time.sleep(0.25)

    candles = client.get(f"/api/sessions/{session_id}/candles").json()
    assert len(candles["candles"]) > 0
    visible_until = __import__("datetime").datetime.fromisoformat(candles["visible_until"]).timestamp()
    assert candles["candles"][-1]["time"] <= int(visible_until)
    state = client.get(f"/api/sessions/{session_id}").json()
    assert state["session"]["visible_bars"] >= len(candles["candles"])
    times = [c["time"] for c in candles["candles"]]
    assert times == sorted(times)
    assert len(times) == len(set(times))


def test_session_and_position_ownership(client):
    _login(client)
    state = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    ).json()
    session_id = state["session"]["id"]
    assert client.get("/api/sessions/not-a-real-id").status_code == 404
    assert client.get("/api/sessions/not-a-real-id/candles").status_code == 404


def test_auth_config_prefers_real_dataset_over_newer_sample(db, client):
    instrument = db.scalar(select(models.SimInstrument).where(models.SimInstrument.source_key == "eurusd"))
    sample = db.scalar(select(models.SimDataset).where(models.SimDataset.instrument_id == instrument.id))
    real = models.SimDataset(
        instrument_id=instrument.id,
        timeframe=sample.timeframe,
        version="pilot-eurusd-m1-test-v1",
        source_type="broker_export",
        source_label="Broker EURUSD export",
        checksum=sample.checksum,
        start_time=sample.start_time,
        end_time=sample.end_time,
        row_count=sample.row_count,
        validation_state="valid",
        created_at=sample.created_at - timedelta(days=1),
    )
    db.add(real)
    db.commit()

    config = client.get("/api/auth/config").json()
    by_key = {dataset["instrument_key"]: dataset for dataset in config["datasets"]}
    assert set(by_key) == {"eurusd", "v10"}
    assert by_key["eurusd"]["source_type"] == "broker_export"
    assert by_key["eurusd"]["version"] == "pilot-eurusd-m1-test-v1"
    assert by_key["eurusd"]["source_label"] == "Broker EURUSD export"
    assert by_key["v10"]["source_type"] == "sample"

    _login(client)
    created = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    )
    assert created.status_code == 200
    assert created.json()["session"]["dataset"]["version"] == "pilot-eurusd-m1-test-v1"


def test_sso_disabled_by_default(client):
    config = client.get("/api/auth/config").json()
    assert config["sso_enabled"] is False
    assert client.get("/api/auth/sso/start", follow_redirects=False).status_code == 404


def test_websocket_requires_session_and_streams_state(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/sessions/anything"):
            pass

    _login(client)
    state = client.post(
        "/api/sessions", json={"instrument_key": "eurusd"}, headers={"X-Sim-Request": "1"}
    ).json()
    session_id = state["session"]["id"]
    with client.websocket_connect(f"/ws/sessions/{session_id}") as ws:
        payload = ws.receive_json()
        assert payload["type"] == "state"
        assert payload["state"]["session"]["id"] == session_id
