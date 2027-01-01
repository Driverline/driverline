from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

os.environ["SIM_DATABASE_URL"] = "sqlite:///./data/test_sim.db"
os.environ["SIM_AUTO_SEED"] = "1"
os.environ["SIM_DEV_AUTH"] = "1"
os.environ["SIM_SSO_ENABLED"] = "0"
os.environ["SIM_COOKIE_SECURE"] = "0"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from app.db import Base, SessionLocal, engine
from app.execution import snapshot_account
from app.main import app
from app.market_data import seed_if_empty
from app.risk import create_default_rules


@pytest.fixture(autouse=True)
def clean_database():
    data_dir = Path("data")
    data_dir.mkdir(exist_ok=True)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_if_empty(db)
    yield


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def make_user(db, subject: str = "test-user") -> models.SimUser:
    user = models.SimUser(provider="dev", external_subject=subject, display_name="Test trader", status="active")
    db.add(user)
    db.flush()
    db.add(models.SimUserRole(user_id=user.id, role="trader"))
    db.commit()
    return user


def make_session(db, key: str = "eurusd", user: models.SimUser | None = None, balance: float = 10000.0):
    user = user or make_user(db)
    instrument = db.scalar(select(models.SimInstrument).where(models.SimInstrument.source_key == key))
    dataset = db.scalar(
        select(models.SimDataset).where(models.SimDataset.instrument_id == instrument.id)
    )
    now = datetime(2026, 1, 5, 0, 0, 0, tzinfo=timezone.utc)
    session = models.SimSession(
        user_id=user.id,
        instrument_id=instrument.id,
        dataset_id=dataset.id,
        name="Test session",
        status="paused",
        rate=365.0,
        base_sim_time=dataset.start_time,
        base_server_time=now,
        cursor_time=dataset.start_time,
        start_time=dataset.start_time,
        end_time=dataset.end_time,
    )
    db.add(session)
    db.flush()
    account = models.SimAccount(
        user_id=user.id,
        session_id=session.id,
        currency="USD",
        initial_balance=balance,
        balance=balance,
        high_water_mark=balance,
    )
    db.add(account)
    db.flush()
    create_default_rules(db, session.id)
    snapshot_account(db, session, account)
    db.commit()
    return user, session, account, instrument
