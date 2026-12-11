"""Shared fixtures: every test gets its own throw-away SQLite database.

Production runs on PostgreSQL with tables created by Flyway; the tests build
the same tables from the SQLAlchemy models so they need no database server.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.db import Base
from app.db.session import reset_engine


@pytest.fixture(autouse=True)
def test_database(tmp_path, monkeypatch):
    """Point the app at a fresh SQLite file with every table created."""
    path = tmp_path / "ledger.db"
    sync_engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    get_settings.cache_clear()
    reset_engine()
    yield path
    reset_engine()
    get_settings.cache_clear()
