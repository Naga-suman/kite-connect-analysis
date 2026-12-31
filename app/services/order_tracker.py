"""Keeps the order ledger up to date without anyone calling ``/ledger/sync``.

Kite only keeps the current day's order book, so an order that is not copied
the same day is lost for good. While Kite is logged in this syncs every
``ORDER_SYNC_SECONDS`` around market hours and every ten minutes otherwise,
and a few seconds after this service places, changes or cancels an order.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, time

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import AuthenticationError
from app.core.logging import get_logger
from app.marketdata.calendar import now_ist
from app.services.kite_service import KiteService
from app.services.ledger_service import LedgerService

logger = get_logger(__name__)

#: From the pre-open session until broker square-offs and late updates are in.
BUSY_FROM = time(8, 55)
BUSY_UNTIL = time(16, 0)
IDLE_SECONDS = 600.0
#: A market order usually fills within this time of being sent.
SETTLE_SECONDS = 2.0


class OrderTracker:
    """Owns the background sync for the app's lifetime."""

    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        get_kite: Callable[[], Awaitable[KiteService]] = KiteService.get_instance,
    ) -> None:
        self._busy_seconds = settings.order_sync_seconds
        self._sessionmaker = sessionmaker
        self._get_kite = get_kite
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._synced_once = False
        self.last_sync_at: datetime | None = None
        self.last_error: str | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="order-tracker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    def order_changed(self) -> None:
        """An order was just sent, modified or cancelled: sync soon."""
        self._wake.set()

    def wait_seconds(self, now: datetime) -> float:
        busy = now.weekday() < 5 and BUSY_FROM <= now.time() < BUSY_UNTIL
        # Keep checking for a new login, or a recovered Kite, at the busy pace.
        return self._busy_seconds if busy or self.last_error else IDLE_SECONDS

    async def _loop(self) -> None:
        while True:
            await self.tick()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.wait_seconds(now_ist()))
                await asyncio.sleep(SETTLE_SECONDS)
            except TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        """Sync once. Errors are kept for the status and retried on the next tick."""
        try:
            kite = await self._get_kite()
            if not kite.is_authenticated:
                raise AuthenticationError("Kite is not connected, so orders are not being tracked.")
            async with self._sessionmaker() as session:
                # The first sync after a start re-matches every position, in case
                # the last run stopped between saving an order and its P&L.
                summary = await LedgerService(session, kite).sync(full=not self._synced_once)
        except Exception as exc:  # noqa: BLE001 - keep tracking
            message = str(getattr(exc, "message", None) or exc or type(exc).__name__)
            if message != self.last_error:  # once per problem, not on every tick
                logger.warning("Order tracking: %s", message)
            self.last_error = message
            return
        self._synced_once = True
        self.last_sync_at = now_ist()
        self.last_error = None
        if summary.orders_created or summary.orders_updated or summary.trades_saved:
            logger.info(
                "Order tracking: %d new, %d updated, %d fills, %d charges.",
                summary.orders_created,
                summary.orders_updated,
                summary.trades_saved,
                summary.charges_calculated,
            )
        for warning in summary.warnings:
            logger.warning("Order tracking: %s", warning)
