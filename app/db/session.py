"""Database engine and session factory for a cloud-hosted PostgreSQL.

The engine is created lazily on first use from :class:`~app.core.config.Settings`
and shared for the life of the process. Connection details (host, user,
password, TLS) come only from the environment / ``.env``; nothing here logs
the password.
"""

from __future__ import annotations

import ssl
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.core.exceptions import ConfigurationError
from app.core.logging import get_logger

logger = get_logger(__name__)

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def build_database_url(settings: Settings) -> tuple[URL, str]:
    """Return the async SQLAlchemy URL and the TLS mode to connect with.

    ``DATABASE_URL`` (as copied from a provider console) wins over the
    ``DB_*`` parts. ``postgres://`` / ``postgresql://`` URLs are switched to
    the asyncpg driver, and a ``sslmode`` query parameter, which asyncpg does
    not understand, is lifted out and returned as the TLS mode.
    """
    ssl_mode: str = settings.db_ssl_mode
    if settings.database_url:
        url = make_url(settings.database_url)
        if url.get_backend_name() in ("postgres", "postgresql"):
            url = url.set(drivername="postgresql+asyncpg")
            query = dict(url.query)
            mode = query.pop("sslmode", None) or query.pop("ssl", None)
            if isinstance(mode, str):
                ssl_mode = mode
            url = url.set(query=query)
        return url, ssl_mode

    if not settings.db_host or not settings.db_user:
        raise ConfigurationError(
            "Database not configured: set DB_HOST and DB_USER (or DATABASE_URL)."
        )
    url = URL.create(
        "postgresql+asyncpg",
        username=settings.db_user,
        password=settings.db_password or None,
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
    )
    return url, ssl_mode


def _ssl_argument(ssl_mode: str, root_cert: str | None) -> Any:
    """Translate a libpq-style ``sslmode`` into asyncpg's ``ssl`` argument."""
    if ssl_mode == "disable":
        return False
    if ssl_mode in ("allow", "prefer", "require") and not root_cert:
        return ssl_mode
    context = ssl.create_default_context(cafile=root_cert)
    if ssl_mode in ("allow", "prefer", "require", "verify-ca"):
        # Certificate is checked against the CA, but not the host name.
        context.check_hostname = False
    return context


def build_engine(settings: Settings | None = None) -> AsyncEngine:
    """Create an :class:`AsyncEngine` tuned for a cloud PostgreSQL."""
    settings = settings or get_settings()
    url, ssl_mode = build_database_url(settings)

    if url.get_backend_name() != "postgresql":
        # Tests use SQLite; it takes none of the pool / TLS options below, and
        # no pooling, so no connection is shared between event loops.
        return create_async_engine(url, echo=settings.db_echo, poolclass=NullPool)

    connect_args: dict[str, Any] = {
        "timeout": settings.db_connect_timeout_seconds,
        "ssl": _ssl_argument(ssl_mode, settings.db_ssl_root_cert),
        "server_settings": {"application_name": settings.app_name},
    }
    if settings.db_use_pgbouncer:
        # Transaction poolers cannot keep prepared statements between
        # transactions: turn both asyncpg's and SQLAlchemy's caches off.
        connect_args["statement_cache_size"] = 0
        connect_args["prepared_statement_name_func"] = lambda: f"__asyncpg_{uuid.uuid4()}__"
        url = url.update_query_dict({"prepared_statement_cache_size": "0"})

    logger.info("Database: %s (ssl=%s)", url.render_as_string(hide_password=True), ssl_mode)
    return create_async_engine(
        url,
        echo=settings.db_echo,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle_seconds,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


def get_engine() -> AsyncEngine:
    """Return the shared engine, creating it on first use."""
    global _engine, _sessionmaker
    if _engine is None:
        _engine = build_engine()
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Return the shared session factory."""
    get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding one session per request."""
    async with get_sessionmaker()() as session:
        yield session


async def dispose_engine() -> None:
    """Close every pooled connection (called on shutdown)."""
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None


def reset_engine() -> None:
    """Forget the engine without closing it (tests switch databases)."""
    global _engine, _sessionmaker
    _engine = None
    _sessionmaker = None
