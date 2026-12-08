"""Application configuration management using Pydantic settings.

All runtime configuration is loaded from environment variables (and an optional
``.env`` file) into a strongly-typed, immutable :class:`Settings` object that is
cached for the lifetime of the process.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Strongly-typed application settings.

    Attributes are populated from environment variables. Names are matched
    case-insensitively (e.g. ``KITE_API_KEY`` -> ``kite_api_key``).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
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
    api_auth_token: str | None = Field(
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
