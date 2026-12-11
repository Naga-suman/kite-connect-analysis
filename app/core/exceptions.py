"""Domain-specific exception hierarchy for the trading bot.

Using a dedicated hierarchy keeps the API layer decoupled from third-party SDK
exceptions and allows a single, consistent exception handler in the FastAPI app.
"""

from __future__ import annotations


class TradingBotError(Exception):
    """Base class for all application errors.

    Attributes:
        message: Human-readable error description.
        status_code: Suggested HTTP status code for API responses.
    """

    status_code: int = 500

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code


class ConfigurationError(TradingBotError):
    """Raised when required configuration is missing or invalid."""

    status_code = 500


class AuthenticationError(TradingBotError):
    """Raised when Kite authentication fails or a session is missing."""

    status_code = 401


class KiteServiceError(TradingBotError):
    """Raised when a call to the Kite Connect API fails."""

    status_code = 502


class RateLimitExceededError(TradingBotError):
    """Raised when a request cannot proceed within the configured rate limit."""

    status_code = 429


class DatabaseError(TradingBotError):
    """Raised when the database cannot be reached or a write fails."""

    status_code = 503


class NotFoundError(TradingBotError):
    """Raised when a requested record does not exist."""

    status_code = 404


class AnalysisError(TradingBotError):
    """Raised when analysis cannot be performed (e.g. insufficient data)."""

    status_code = 422


class InsufficientDataError(AnalysisError):
    """Raised when there is not enough candle data to compute an indicator."""

    status_code = 422
