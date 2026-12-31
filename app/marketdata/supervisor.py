"""Keeps the market data store running without anyone calling the API.

Every ``interval`` seconds it:

* starts the live feed during the session (09:10-15:35 IST on weekdays) once
  Kite is logged in and the watchlist has live instruments, follows watchlist
  changes, reconnects after a new login or a dropped connection, and stops the
  feed after the session;
* once a day (and after every watchlist change) queues backfills so each
  watchlist instrument has ``MINUTE_HISTORY_DAYS`` of 1-minute candles and
  ``DAILY_HISTORY_DAYS`` of daily candles. Only missing days are downloaded;
* after 15:45 IST re-downloads today's 1-minute candles from Kite for the live
  instruments, replacing the candles built from ticks with Kite's own.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import WatchlistItem
from app.marketdata.backfill import (
    PRIORITY_BULK,
    PRIORITY_RECONCILE,
    BackfillQueue,
    BackfillWorker,
    default_history,
)
from app.marketdata.calendar import now_ist
from app.marketdata.feed import LiveFeed
from app.marketdata.store import CandleStore

logger = get_logger(__name__)

FEED_START = time(9, 10)
FEED_STOP = time(15, 35)
RECONCILE_AFTER = time(15, 45)
MAX_BACKOFF = timedelta(minutes=10)


async def queue_history(
    session: AsyncSession,
    tokens: list[int],
    settings: Settings,
    *,
    on_enqueue=None,
) -> int:
    """Queue backfills for whatever part of the default history is missing."""
    queue = BackfillQueue(session, on_enqueue)
    store = CandleStore(session)
    queued = 0
    for token in tokens:
        for interval, days in (
            ("day", settings.daily_history_days),
            ("minute", settings.minute_history_days),
        ):
            want = default_history(days)
            have = await store.coverage(token, interval)
            if have and have[0] <= want[0] and have[1] >= want[1]:
                continue
            await queue.enqueue(
                token, interval, *want, priority=PRIORITY_BULK, requested_by="watchlist"
            )
            queued += 1
    return queued


class MarketDataSupervisor:
    """Owns the backfill worker and the live feed for the app's lifetime."""

    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        interval: float = 20.0,
    ) -> None:
        self.settings = settings
        self._sessionmaker = sessionmaker
        self._interval = interval
        self.worker = BackfillWorker(sessionmaker, workers=settings.backfill_workers)
        self.feed = LiveFeed(
            sessionmaker,
            settings.kite_api_key,
            grace_seconds=settings.live_candle_grace_seconds,
        )
        self._task: asyncio.Task | None = None
        self._history_date: date | None = None
        self._reconcile_date: date | None = None
        self._retry_at: datetime | None = None
        self._backoff = timedelta(seconds=30)
        self._recheck = asyncio.Event()

    def start(self) -> None:
        self.worker.start()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="market-data-supervisor")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        await self.feed.stop()
        await self.worker.stop()

    def watchlist_changed(self) -> None:
        """Re-check feed subscriptions and queue history for new instruments now."""
        self._history_date = None
        self._recheck.set()

    def session_changed(self) -> None:
        """A new Kite login: (re)connect the live feed now instead of on the next poll."""
        self._recheck.set()

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep supervising
                logger.exception("Market data supervisor error")
            self._recheck.clear()
            try:
                await asyncio.wait_for(self._recheck.wait(), timeout=self._interval)
            except TimeoutError:
                pass

    async def tick(self, now: datetime | None = None) -> None:
        now = now or now_ist()
        async with self._sessionmaker() as session:
            items = list((await session.scalars(select(WatchlistItem))).all())
            all_tokens = [i.instrument_token for i in items]
            live_tokens = {i.instrument_token for i in items if i.live}

            if self._history_date != now.date() and all_tokens:
                queued = await queue_history(
                    session, all_tokens, self.settings, on_enqueue=self.worker.wake
                )
                self._history_date = now.date()
                if queued:
                    logger.info("Queued %d watchlist backfill(s).", queued)

            if (
                now.weekday() < 5
                and now.time() >= RECONCILE_AFTER
                and self._reconcile_date != now.date()
                and live_tokens
            ):
                queue = BackfillQueue(session, self.worker.wake)
                for token in sorted(live_tokens):
                    await queue.enqueue(
                        token,
                        "minute",
                        now.date(),
                        now.date(),
                        priority=PRIORITY_RECONCILE,
                        requested_by="reconcile",
                        force=True,
                    )
                self._reconcile_date = now.date()
                self._history_date = None  # pick up today's daily candle as well
                logger.info(
                    "Queued today's 1-minute re-download for %d instrument(s).", len(live_tokens)
                )

        await self._control_feed(now, live_tokens)

    async def _control_feed(self, now: datetime, tokens: set[int]) -> None:
        feed = self.feed
        in_hours = now.weekday() < 5 and FEED_START <= now.time() < FEED_STOP
        access_token = await self._access_token()
        wanted = self.settings.live_feed_enabled and in_hours and bool(tokens) and access_token

        if not wanted:
            if feed.running:
                await feed.stop()
            self._retry_at = None
            return

        needs_start = not feed.running or feed.gave_up or feed.access_token != access_token
        if needs_start:
            if self._retry_at and now < self._retry_at:
                return
            try:
                await feed.start(access_token, tokens)
                self._backoff = timedelta(seconds=30)
                self._retry_at = now + self._backoff  # a quick failure waits before retrying
            except Exception as exc:  # noqa: BLE001
                feed.last_error = f"start failed: {exc}"
                logger.warning("Live feed %s", feed.last_error)
                self._retry_at = now + self._backoff
                self._backoff = min(self._backoff * 2, MAX_BACKOFF)
            return
        if tokens != feed.tokens:
            feed.update_tokens(tokens)

    async def _access_token(self) -> str | None:
        from app.services.kite_service import KiteService

        try:
            kite = await KiteService.get_instance()
        except Exception:  # noqa: BLE001 - not configured yet
            return None
        return kite.access_token if kite.is_authenticated else None
