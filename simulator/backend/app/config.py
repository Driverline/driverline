from functools import lru_cache
from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
SIMULATOR_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SIM_", env_file=".env", extra="ignore")

    app_name: str = "TradeLens Trading Simulator"
    environment: str = "development"

    database_url: str = f"sqlite:///{BACKEND_DIR / 'data' / 'simulator.db'}"

    session_cookie: str = "sim_session"
    session_ttl_seconds: int = 8 * 3600
    cookie_secure: bool = False

    # Local development sign-in. Must stay off in production.
    dev_auth: bool = False

    # TradeLens SSO bridge. Off unless both the flag and the public key are set.
    sso_enabled: bool = False
    sso_public_key: str = ""
    sso_issuer: str = "tradelens"
    sso_audience: str = "tradelens-simulator"
    sso_authorize_url: str = "http://localhost:8000/simulator/sso/start"
    sso_callback_url: str = "http://localhost:8000/api/auth/sso/callback"

    # Local convenience only. In production run Alembic and set both flags to 0.
    auto_create_tables: bool = True
    auto_seed: bool = True
    default_rate: float = 365.0
    default_balance: float = 10000.0

    frontend_dist: str = str(SIMULATOR_DIR / "frontend" / "dist")

    # Optional S3-compatible archive for imported dataset CSV files. Unset means DB-only storage.
    object_storage_endpoint: str = ""
    object_storage_bucket: str = ""
    object_storage_access_key: str = ""
    object_storage_secret_key: str = ""
    object_storage_region: str = "us-east-1"

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in {"production", "prod"}

    @property
    def demo_login_enabled(self) -> bool:
        """Demo login is never available in production, even if a flag is set."""
        return bool(self.dev_auth and not self.is_production)

    @property
    def sso_configured(self) -> bool:
        return bool(self.sso_enabled and self.sso_public_key.strip())

    @field_validator("database_url", mode="after")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        """Accept host-provided PostgreSQL URLs and use the psycopg 3 driver."""
        if value.startswith("postgres://"):
            return "postgresql+psycopg://" + value.removeprefix("postgres://")
        if value.startswith("postgresql://"):
            return "postgresql+psycopg://" + value.removeprefix("postgresql://")
        return value

    @model_validator(mode="after")
    def validate_production_safety(self) -> "Settings":
        if self.is_production and self.dev_auth:
            raise ValueError("SIM_DEV_AUTH must be 0 in production. Demo login is disabled.")
        if self.sso_enabled:
            if not self.sso_public_key.strip():
                raise ValueError("SIM_SSO_ENABLED=1 requires SIM_SSO_PUBLIC_KEY.")
            if self.is_production:
                for name, value in (
                    ("SIM_SSO_AUTHORIZE_URL", self.sso_authorize_url),
                    ("SIM_SSO_CALLBACK_URL", self.sso_callback_url),
                ):
                    if not value.strip().lower().startswith("https://"):
                        raise ValueError(f"{name} must use https:// in production.")
                if not self.cookie_secure:
                    raise ValueError(
                        "SIM_COOKIE_SECURE must be 1 in production when SIM_SSO_ENABLED=1."
                    )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
