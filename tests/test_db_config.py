"""Cloud PostgreSQL connection settings."""

from __future__ import annotations

import ssl

import pytest

from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.db.session import _ssl_argument, build_database_url, build_engine


def settings(**values) -> Settings:
    base = {"database_url": None, "db_host": "", "db_user": ""}
    return Settings(_env_file=None, **{**base, **values})


def test_parts_build_an_asyncpg_url_with_the_password_escaped():
    url, mode = build_database_url(
        settings(db_host="db.example.cloud", db_user="bot", db_password="p@ss:w/rd", db_port=6543)
    )
    assert url.drivername == "postgresql+asyncpg"
    assert (url.host, url.port, url.username, url.password) == (
        "db.example.cloud",
        6543,
        "bot",
        "p@ss:w/rd",
    )
    assert url.database == "kite_trading_bot"
    assert mode == "require"  # TLS on by default for a cloud database


def test_provider_url_is_switched_to_asyncpg_and_sslmode_lifted_out():
    url, mode = build_database_url(
        settings(database_url="postgres://u:secret@host.neon.tech/app?sslmode=verify-full")
    )
    assert url.drivername == "postgresql+asyncpg"
    assert "sslmode" not in url.query
    assert mode == "verify-full"


def test_missing_host_is_a_clear_error():
    with pytest.raises(ConfigurationError, match="DB_HOST"):
        build_database_url(settings())


def test_ssl_modes():
    assert _ssl_argument("disable", None) is False
    assert _ssl_argument("require", None) == "require"
    full = _ssl_argument("verify-full", None)
    assert isinstance(full, ssl.SSLContext) and full.check_hostname
    ca_only = _ssl_argument("verify-ca", None)
    assert isinstance(ca_only, ssl.SSLContext) and not ca_only.check_hostname


def test_engine_for_a_pooler_turns_prepared_statements_off():
    engine = build_engine(
        settings(db_host="pooler.supabase.com", db_user="bot", db_use_pgbouncer=True)
    )
    assert engine.url.query["prepared_statement_cache_size"] == "0"
    assert engine.pool.size() == 5
