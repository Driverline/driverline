from __future__ import annotations

import os

import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.fixture
def clean_sim_environment(monkeypatch):
    for key in list(os.environ):
        if key.startswith("SIM_"):
            monkeypatch.delenv(key, raising=False)


def _clean_settings(**kwargs) -> Settings:
    return Settings(_env_file=None, **kwargs)


def test_demo_login_and_sso_are_off_by_default(clean_sim_environment):
    settings = _clean_settings()
    assert settings.environment == "development"
    assert settings.dev_auth is False
    assert settings.demo_login_enabled is False
    assert settings.sso_enabled is False
    assert settings.sso_configured is False


def test_production_keeps_demo_login_and_sso_off_when_unset(clean_sim_environment):
    settings = _clean_settings(environment="production")
    assert settings.is_production is True
    assert settings.dev_auth is False
    assert settings.demo_login_enabled is False
    assert settings.sso_enabled is False
    assert settings.sso_configured is False


def test_production_rejects_demo_login_flag(clean_sim_environment):
    with pytest.raises(ValidationError, match="SIM_DEV_AUTH"):
        _clean_settings(environment="production", dev_auth=True)
    with pytest.raises(ValidationError, match="SIM_DEV_AUTH"):
        _clean_settings(environment="PROD", dev_auth=True)


def test_plain_postgres_urls_use_psycopg_driver(clean_sim_environment):
    assert (
        _clean_settings(database_url="postgres://u:p@db.example:5432/sim").database_url
        == "postgresql+psycopg://u:p@db.example:5432/sim"
    )
    assert (
        _clean_settings(database_url="postgresql://u:p@db.example:5432/sim").database_url
        == "postgresql+psycopg://u:p@db.example:5432/sim"
    )
    assert (
        _clean_settings(database_url="postgresql+psycopg://u:p@db.example:5432/sim").database_url
        == "postgresql+psycopg://u:p@db.example:5432/sim"
    )
    assert _clean_settings(database_url="sqlite:///tmp/sim.db").database_url == "sqlite:///tmp/sim.db"


def test_sso_enabled_requires_a_public_key(clean_sim_environment):
    with pytest.raises(ValidationError, match="SIM_SSO_PUBLIC_KEY"):
        _clean_settings(sso_enabled=True)
    with pytest.raises(ValidationError, match="SIM_SSO_PUBLIC_KEY"):
        _clean_settings(environment="production", sso_enabled=True)


def test_production_sso_requires_https_urls_and_secure_cookie(clean_sim_environment):
    https = {
        "sso_authorize_url": "https://tradelens.example/simulator/sso/start",
        "sso_callback_url": "https://simulator.example/api/auth/sso/callback",
        "cookie_secure": True,
        "sso_public_key": "test-public-key",
        "sso_enabled": True,
        "environment": "production",
    }
    with pytest.raises(ValidationError, match="SIM_SSO_AUTHORIZE_URL"):
        _clean_settings(**{**https, "sso_authorize_url": "http://tradelens.example/simulator/sso/start"})
    with pytest.raises(ValidationError, match="SIM_SSO_CALLBACK_URL"):
        _clean_settings(**{**https, "sso_callback_url": "http://simulator.example/api/auth/sso/callback"})
    with pytest.raises(ValidationError, match="SIM_COOKIE_SECURE"):
        _clean_settings(**{**https, "cookie_secure": False})

    settings = _clean_settings(**https)
    assert settings.sso_configured is True
    assert settings.demo_login_enabled is False
