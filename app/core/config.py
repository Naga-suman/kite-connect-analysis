"""Application configuration management using Pydantic settings.

All runtime configuration is loaded from environment variables (and an optional
``.env`` file) into a strongly-typed, immutable :class:`Settings` object that is
cached for the lifetime of the process.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# One .env for every service, in the folder that contains them all.
SHARED_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """Strongly-typed application settings.

    Attributes are populated from environment variables. Names are matched
    case-insensitively (e.g. ``KITE_API_KEY`` -> ``kite_api_key``).
    """

    model_config = SettingsConfigDict(
        env_file=SHARED_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Application ---
    app_name: str = Field(default="kite_trading_bot")
    app_env: Literal["development", "staging", "production"] = Field(default="development")
    debug: bool = Field(default=True)
    log_level: str = Field(default="INFO")
    api_v1_prefix: str = Field(default="/api/v1")
    service_api_key: str | None = Field(
        default=None,
        description=(
            "Shared secret required in the X-API-Key header on every /api/v1 route "
            "(or ?api_key= on the WebSocket). Requests are refused while it is unset."
        ),
    )

    # --- Zerodha Kite Connect ---
    kite_api_key: str = Field(default="", description="Kite Connect API key.")
    kite_api_secret: str = Field(default="", description="Kite Connect API secret.")
    kite_access_token: str | None = Field(
        default=None,
        description="Optional pre-generated access token to bypass the login flow.",
    )

    # --- PostgreSQL (cloud-hosted) ---
    # Either give the parts (DB_HOST, DB_USER, ...) or one DATABASE_URL copied
    # from the provider's console; DATABASE_URL wins when both are set.
    database_url: str | None = Field(
        default=None,
        description=(
            "Full connection URL, e.g. postgresql://user:pass@host:5432/db?sslmode=require. "
            "postgres:// and postgresql:// are converted to the asyncpg driver."
        ),
    )
    db_host: str = Field(default="")
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = Field(default="kite_trading_bot")
    db_user: str = Field(default="")
    db_password: str = Field(default="")
    db_ssl_mode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = Field(
        default="require",
        description="Cloud providers need TLS; use verify-full with DB_SSL_ROOT_CERT if you can.",
    )
    db_ssl_root_cert: str | None = Field(
        default=None,
        description="Path to the provider's CA certificate bundle (for verify-ca / verify-full).",
    )
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=5, ge=0)
    db_pool_recycle_seconds: int = Field(
        default=1800,
        ge=0,
        description="Reconnect connections older than this; cloud proxies drop idle ones.",
    )
    db_connect_timeout_seconds: int = Field(default=10, ge=1)
    db_use_pgbouncer: bool = Field(
        default=False,
        description=(
            "Set true when connecting through a transaction pooler (PgBouncer, Supabase "
            "pooler, Neon pooled endpoint): disables asyncpg's prepared-statement cache."
        ),
    )
    db_echo: bool = Field(default=False, description="Log every SQL statement.")

    # --- Market data store (candles shared with the analysis service) ---
    market_data_enabled: bool = Field(
        default=True,
        description="Run the backfill worker and the market data supervisor in the background.",
    )
    live_feed_enabled: bool = Field(
        default=True,
        description="Stream the live watchlist during market hours and build 1-minute candles.",
    )
    minute_history_days: int = Field(
        default=180, ge=1, description="Calendar days of 1-minute candles kept per watchlist entry."
    )
    daily_history_days: int = Field(
        default=2000, ge=1, description="Calendar days of daily candles kept per watchlist entry."
    )
    backfill_workers: int = Field(
        default=3, ge=1, le=10, description="Historical downloads that run at the same time."
    )
    live_candle_grace_seconds: float = Field(
        default=2.0,
        ge=0,
        le=30,
        description="Wait this long after a minute ends for late ticks before closing its candle.",
    )

    # --- Order tracking ---
    order_tracking_enabled: bool = Field(
        default=True,
        description="Copy Kite's order and trade books into the ledger in the background.",
    )
    order_sync_seconds: float = Field(
        default=30.0, ge=5, le=3600, description="Time between those syncs around market hours."
    )

    # --- Rate limits (requests per second) ---
    # Mirrors Zerodha's documented per-endpoint quotas.
    historical_rate_limit: int = Field(default=3, ge=1)
    order_rate_limit: int = Field(default=10, ge=1)
    quote_rate_limit: int = Field(default=1, ge=1)
    general_rate_limit: int = Field(default=10, ge=1)

    @property
    def is_production(self) -> bool:
        """Return ``True`` when running in the production environment."""
        return self.app_env == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached singleton :class:`Settings` instance."""
    return Settings()
