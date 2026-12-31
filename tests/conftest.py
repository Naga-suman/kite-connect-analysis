"""Shared fixtures: every test gets its own throw-away SQLite database.

Production runs on PostgreSQL with tables created by Flyway; the tests build
the same tables from the SQLAlchemy models so they need no database server.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from app.core.config import Settings, get_settings
from app.db import Base
from app.db.session import reset_engine
from app.services.kite_service import KiteService


@pytest.fixture(autouse=True)
def test_database(tmp_path, monkeypatch):
    """Point the app at a fresh SQLite file with every table created.

    Also turns the env file off, so the developer's real shared
    ``.env`` (API token, Kite keys, cloud database) is never read by tests.
    """
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.chdir(tmp_path)
    for name in ("SERVICE_API_KEY", "KITE_API_SECRET", "KITE_ACCESS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "ledger.db"
    sync_engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    # No background backfills or live feed while tests run.
    monkeypatch.setenv("MARKET_DATA_ENABLED", "false")
    monkeypatch.setenv("ORDER_TRACKING_ENABLED", "false")
    get_settings.cache_clear()
    reset_engine()
    KiteService.reset()
    yield path
    KiteService.reset()
    reset_engine()
    get_settings.cache_clear()
