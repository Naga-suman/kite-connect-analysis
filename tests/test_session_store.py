"""The Kite login survives restarts.

Saved encrypted, restored until 06:00 IST, dropped when Kite rejects it.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest
from kiteconnect.exceptions import TokenException

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError
from app.db.models import KiteSession
from app.db.session import get_sessionmaker
from app.services.kite_service import KiteService
from app.services.session_store import IST, SessionStore, last_expiry

SECRET = "test-api-secret"
TOKEN = "kite-access-token-123"


class FakeKite:
    """Just enough of KiteConnect for the session flow."""

    _routes: dict = {}

    def __init__(self) -> None:
        self.token: str | None = None
        self.token_valid = True

    def set_access_token(self, token: str) -> None:
        self.token = token

    def generate_session(self, request_token: str, api_secret: str) -> dict:
        assert api_secret == SECRET
        return {"user_id": "AB1234", "user_name": "Test", "access_token": TOKEN, "login_time": None}

    def profile(self) -> dict:
        if not self.token_valid:
            raise TokenException("Incorrect `api_key` or `access_token`.")
        return {"user_id": "AB1234"}

    def invalidate_access_token(self) -> bool:
        return True


@pytest.fixture()
def kite_env(monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "testkey")
    monkeypatch.setenv("KITE_API_SECRET", SECRET)
    get_settings.cache_clear()


def service(fake: FakeKite | None = None) -> KiteService:
    return KiteService(client=fake or FakeKite())


def stored_row() -> KiteSession | None:
    async def read():
        async with get_sessionmaker()() as session:
            return await session.get(KiteSession, 1)

    return asyncio.run(read())


def test_tokens_expire_at_six_in_the_morning_ist():
    assert last_expiry(datetime(2026, 12, 30, 5, 59, tzinfo=IST)) == datetime(
        2026, 12, 29, 6, 0, tzinfo=IST
    )
    assert last_expiry(datetime(2026, 12, 30, 6, 0, tzinfo=IST)) == datetime(
        2026, 12, 30, 6, 0, tzinfo=IST
    )
    assert last_expiry(datetime(2026, 12, 30, 15, 0, tzinfo=IST)) == datetime(
        2026, 12, 30, 6, 0, tzinfo=IST
    )


def test_store_encrypts_and_restores_only_unexpired_sessions():
    async def run():
        store = SessionStore(get_sessionmaker(), SECRET)
        assert await store.load() is None

        login = datetime(2026, 12, 30, 9, 15, tzinfo=IST)
        await store.save(TOKEN, "AB1234", login)
        async with get_sessionmaker()() as session:
            row = await session.get(KiteSession, 1)
        assert TOKEN not in row.access_token_encrypted  # never stored in plain text

        same_day = await store.load(now=datetime(2026, 12, 30, 15, 0, tzinfo=IST))
        assert (same_day.access_token, same_day.user_id) == (TOKEN, "AB1234")
        assert await store.load(now=datetime(2026, 12, 31, 5, 0, tzinfo=IST)) is not None
        assert (
            await store.load(now=datetime(2026, 12, 31, 6, 1, tzinfo=IST)) is None
        )  # Kite expired it

        # Another secret cannot read it.
        assert (
            await SessionStore(get_sessionmaker(), "other-secret").load(
                now=login + timedelta(hours=1)
            )
            is None
        )

        await store.save("newer-token", "AB1234", login + timedelta(hours=1))  # one row, replaced
        assert (await store.load(now=login + timedelta(hours=2))).access_token == "newer-token"
        await store.clear()
        assert await store.load(now=login + timedelta(hours=2)) is None

    asyncio.run(run())


def test_login_survives_a_restart_and_logout_forgets_it(kite_env):
    first = service()
    asyncio.run(first.generate_session("request-token"))
    assert stored_row() is not None

    restarted = service()
    assert not restarted.is_authenticated
    assert asyncio.run(restarted.restore_session()) is True
    assert restarted.access_token == TOKEN and restarted._kite.token == TOKEN

    asyncio.run(restarted.logout())
    assert stored_row() is None
    assert asyncio.run(service().restore_session()) is False


def test_saved_login_wins_over_the_env_token(kite_env, monkeypatch):
    asyncio.run(service().generate_session("request-token"))
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "old-env-token")
    get_settings.cache_clear()
    restarted = service()
    assert restarted.access_token == "old-env-token"
    asyncio.run(restarted.restore_session())
    assert restarted.access_token == TOKEN


def test_a_rejected_token_is_forgotten(kite_env):
    fake = FakeKite()
    kite = service(fake)
    asyncio.run(kite.generate_session("request-token"))
    fake.token_valid = False

    with pytest.raises(AuthenticationError):
        asyncio.run(kite.get_profile())
    assert not kite.is_authenticated
    assert stored_row() is None
    with pytest.raises(AuthenticationError):  # now "not logged in", without calling Kite
        asyncio.run(kite.get_profile())


def test_without_a_secret_nothing_is_saved(monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "testkey")
    get_settings.cache_clear()
    kite = service()
    assert asyncio.run(kite.restore_session()) is False
    assert kite._session_store() is None
