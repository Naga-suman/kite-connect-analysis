"""Keeps the Kite login across restarts.

The access token is stored in ``kite_sessions``, encrypted with a key derived from
``KITE_API_SECRET``. The secret lives only in the environment, so a copy of the
database (or anyone who can query it) cannot use the token.

Kite access tokens stop working at 06:00 IST the day after the login, so a token
saved before the most recent 06:00 IST is never restored.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.db.models import KiteSession

logger = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
SESSION_ROW_ID = 1
#: Kite invalidates access tokens every morning at this time.
TOKEN_EXPIRY_TIME = time(6, 0)


@dataclass(frozen=True, slots=True)
class StoredSession:
    access_token: str
    user_id: str | None
    login_time: datetime


def last_expiry(now: datetime) -> datetime:
    """The most recent 06:00 IST at or before ``now``: tokens from before it no longer work."""
    local = now.astimezone(IST)
    cutoff = datetime.combine(local.date(), TOKEN_EXPIRY_TIME, tzinfo=IST)
    if local < cutoff:
        cutoff -= timedelta(days=1)
    return cutoff


def _fernet(secret: str) -> Fernet:
    digest = hashlib.sha256(b"kite-session-token:" + secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


class SessionStore:
    """Reads and writes the single ``kite_sessions`` row."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], secret: str) -> None:
        if not secret:
            raise ValueError("an encryption secret is required")
        self._sessionmaker = sessionmaker
        self._fernet = _fernet(secret)

    async def save(
        self, access_token: str, user_id: str | None, login_time: datetime | None = None
    ) -> None:
        row = KiteSession(
            id=SESSION_ROW_ID,
            user_id=user_id,
            access_token_encrypted=self._fernet.encrypt(access_token.encode("utf-8")).decode(
                "ascii"
            ),
            login_time=login_time or datetime.now(timezone.utc),
        )
        async with self._sessionmaker() as session, session.begin():
            await session.merge(row)

    async def load(self, now: datetime | None = None) -> StoredSession | None:
        """The saved session; ``None`` if there is none, it expired, or it can't be decrypted."""
        async with self._sessionmaker() as session:
            row = await session.get(KiteSession, SESSION_ROW_ID)
        if row is None:
            return None
        login_time = row.login_time
        if login_time.tzinfo is None:  # SQLite drops the zone; values are written in UTC
            login_time = login_time.replace(tzinfo=timezone.utc)
        if login_time < last_expiry(now or datetime.now(timezone.utc)):
            logger.info("Saved Kite session from %s expired; log in again.", login_time.isoformat())
            return None
        try:
            token = self._fernet.decrypt(row.access_token_encrypted.encode("ascii")).decode("utf-8")
        except InvalidToken:
            logger.warning(
                "Saved Kite session cannot be decrypted (KITE_API_SECRET changed?); log in again."
            )
            return None
        return StoredSession(access_token=token, user_id=row.user_id, login_time=login_time)

    async def clear(self) -> None:
        async with self._sessionmaker() as session, session.begin():
            await session.execute(delete(KiteSession).where(KiteSession.id == SESSION_ROW_ID))
