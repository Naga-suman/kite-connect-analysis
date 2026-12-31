"""Application factory and FastAPI entrypoint for ``kite_trading_bot``.

Run locally with::

    uvicorn app.main:app --reload
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

import asyncpg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api import kite_callback
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.exceptions import ConfigurationError, TradingBotError
from app.core.logging import configure_logging, get_logger
from app.db.session import dispose_engine, get_sessionmaker
from app.marketdata.supervisor import MarketDataSupervisor
from app.services.order_tracker import OrderTracker

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage application startup and shutdown."""
    settings: Settings = app.state.settings
    logger.info("Starting %s (env=%s)", settings.app_name, settings.app_env)
    supervisor = None
    if settings.market_data_enabled:
        try:
            supervisor = MarketDataSupervisor(settings, get_sessionmaker())
        except ConfigurationError as exc:
            logger.warning("Market data store disabled: %s", exc.message)
        else:
            supervisor.start()
    app.state.market_data = supervisor
    tracker = None
    if settings.order_tracking_enabled:
        try:
            tracker = OrderTracker(settings, get_sessionmaker())
        except ConfigurationError as exc:
            logger.warning("Order tracking disabled: %s", exc.message)
        else:
            tracker.start()
    app.state.order_tracker = tracker
    try:
        yield
    finally:
        if tracker is not None:
            await tracker.stop()
        if supervisor is not None:
            await supervisor.stop()
        await dispose_engine()
        logger.info("Shutting down %s", settings.app_name)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI application.

    Args:
        settings: Optional settings override (useful for testing).

    Returns:
        A configured :class:`fastapi.FastAPI` instance.
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Async trading bot integrating Zerodha Kite Connect v3.",
        debug=settings.debug,
        lifespan=lifespan,
    )
    app.state.settings = settings

    app.include_router(api_router, prefix=settings.api_v1_prefix)
    # Kite's login redirect: outside /api/v1 and without X-API-Key (see module).
    app.include_router(kite_callback.router)

    @app.exception_handler(TradingBotError)
    async def _handle_domain_error(_request: Request, exc: TradingBotError) -> JSONResponse:
        """Translate domain errors into structured JSON responses."""
        logger.warning("%s: %s", exc.__class__.__name__, exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.__class__.__name__, "detail": exc.message},
        )

    async def _handle_database_error(_request: Request, exc: Exception) -> JSONResponse:
        """Any database failure not handled closer to its source: 503, no internals."""
        logger.error("Database error: %s: %s", exc.__class__.__name__, exc)
        return JSONResponse(
            status_code=503,
            content={
                "error": "DatabaseError",
                "detail": f"The database is unavailable ({exc.__class__.__name__}).",
            },
        )

    for db_error in (SQLAlchemyError, asyncpg.PostgresError, asyncpg.InterfaceError):
        app.add_exception_handler(db_error, _handle_database_error)

    @app.get("/health", tags=["health"], summary="Liveness probe")
    async def health() -> dict[str, str]:
        """Return a simple liveness payload."""
        return {"status": "ok", "app": settings.app_name}

    return app


app = create_app()
