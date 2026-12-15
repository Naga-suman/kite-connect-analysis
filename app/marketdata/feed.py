"""The live feed: one KiteTicker connection building 1-minute candles.

Kite allows 3 WebSocket connections per API key and 3,000 instruments per
connection, so the gateway keeps *one* connection for the whole watchlist
(``/ws/ticks`` clients use their own). Ticks arrive on KiteTicker's thread and
are handed to the event loop; a 1-second loop closes finished minutes, writes
them to ``candles_1m`` and sends ``NOTIFY candles_1m`` in the same transaction.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.marketdata.bars import Bar, MinuteBarBuilder
from app.marketdata.calendar import as_ist, in_session, now_ist
from app.marketdata.store import SOURCE_LIVE, CandleStore

logger = get_logger(__name__)

#: Unwritten bars kept for retry while the database is unreachable.
MAX_PENDING_BARS = 200_000

TickerFactory = Callable[[str, str], Any]


def _kite_ticker(api_key: str, access_token: str) -> Any:
    from kiteconnect import KiteTicker

    return KiteTicker(api_key, access_token)


class LiveFeed:
    """Streams the live watchlist and persists closed 1-minute candles."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        api_key: str,
        *,
        grace_seconds: float = 2.0,
        ticker_factory: TickerFactory = _kite_ticker,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._api_key = api_key
        self._ticker_factory = ticker_factory
        self.builder = MinuteBarBuilder(grace_seconds)
        self._ticker: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._flush_task: asyncio.Task | None = None
        self._pending: list[Bar] = []
        self.tokens: set[int] = set()
        self.access_token: str | None = None
        self.connected = False
        #: KiteTicker stopped retrying; the supervisor reconnects from scratch.
        self.gave_up = False
        self.last_tick_at: datetime | None = None
        self.last_error: str | None = None
        self.candles_written = 0
        self.started_at: datetime | None = None

    @property
    def running(self) -> bool:
        return self._ticker is not None

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "connected": self.connected,
            "instruments": len(self.tokens),
            "started_at": self.started_at,
            "last_tick_at": self.last_tick_at,
            "candles_written": self.candles_written,
            "pending_writes": len(self._pending),
            "last_error": self.last_error,
        }

    # -- lifecycle -------------------------------------------------------

    async def start(self, access_token: str, tokens: set[int]) -> None:
        """Connect and subscribe ``tokens`` in full mode."""
        if self.running:
            await self.stop()
        self._loop = asyncio.get_running_loop()
        self.tokens = set(tokens)
        self.access_token = access_token
        self.builder.reset()
        self.last_error = None
        self.gave_up = False
        self.started_at = now_ist()
        ticker = self._ticker_factory(self._api_key, access_token)
        ticker.on_ticks = self._on_ticks
        ticker.on_connect = self._on_connect
        ticker.on_close = self._on_close
        ticker.on_error = self._on_error
        ticker.on_noreconnect = self._on_noreconnect
        self._ticker = ticker
        # Never call ticker.stop(): it stops Twisted's reactor, which cannot be
        # restarted in the same process. close() is enough.
        ticker.connect(threaded=True)
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush_loop(), name="live-feed-flush")
        logger.info("Live feed started for %d instrument(s).", len(self.tokens))

    async def stop(self) -> None:
        ticker, self._ticker = self._ticker, None
        if ticker is not None:
            try:
                ticker.stop_retry()
                ticker.close()
            except Exception as exc:  # noqa: BLE001 - defensive teardown
                logger.debug("Ticker teardown error: %s", exc)
        self.connected = False
        await self.flush(close_all=True)
        if self._flush_task is not None:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except (asyncio.CancelledError, Exception):
                pass
            self._flush_task = None
        logger.info("Live feed stopped.")

    def update_tokens(self, tokens: set[int]) -> None:
        """Change the subscription without reconnecting."""
        tokens = set(tokens)
        added, removed = tokens - self.tokens, self.tokens - tokens
        self.tokens = tokens
        ticker = self._ticker
        if ticker is None or not self.connected:
            return  # applied by _on_connect
        if removed:
            ticker.unsubscribe(list(removed))
        if added:
            ticker.subscribe(list(added))
            ticker.set_mode(ticker.MODE_FULL, list(added))
        logger.info("Live feed: +%d / -%d instrument(s).", len(added), len(removed))

    # -- KiteTicker callbacks (ticker thread) ------------------------------

    def _call(self, fn: Callable, *args: Any) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(fn, *args)

    def _on_ticks(self, _ws: Any, ticks: list[dict[str, Any]]) -> None:
        self._call(self.handle_ticks, ticks)

    def _on_connect(self, ws: Any, _response: Any) -> None:
        tokens = list(self.tokens)
        if tokens:
            ws.subscribe(tokens)
            ws.set_mode(ws.MODE_FULL, tokens)
        self._call(self._set_connected, True, None)

    def _on_close(self, _ws: Any, code: Any, reason: Any) -> None:
        self._call(self._set_connected, False, f"closed: {code} {reason}")

    def _on_error(self, _ws: Any, code: Any, reason: Any) -> None:
        self._call(self._set_connected, False, f"error: {code} {reason}")

    def _on_noreconnect(self, _ws: Any) -> None:
        self._call(self._give_up)

    def _give_up(self) -> None:
        self.gave_up = True
        self._set_connected(False, "gave up reconnecting")

    def _set_connected(self, connected: bool, error: str | None) -> None:
        self.connected = connected
        if error:
            self.last_error = error
            logger.warning("Live feed %s", error)
        else:
            logger.info("Live feed connected; %d instrument(s) subscribed.", len(self.tokens))

    # -- tick handling (event loop) ----------------------------------------

    def handle_ticks(self, ticks: list[dict[str, Any]]) -> None:
        for tick in ticks:
            token = tick.get("instrument_token")
            if token not in self.tokens:
                continue
            stamp = tick.get("last_trade_time") or tick.get("exchange_timestamp")
            ts = as_ist(stamp) if isinstance(stamp, datetime) else now_ist()
            if not in_session(ts):
                continue  # pre-open / post-close ticks: Kite's candles exclude them
            self.builder.on_tick(
                token,
                ts,
                float(tick.get("last_price") or 0),
                tick.get("volume_traded"),
                tick.get("oi") or None,
            )
            self.last_tick_at = ts

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep the loop alive
                logger.exception("Live feed flush error")

    async def flush(self, *, close_all: bool = False, now: datetime | None = None) -> int:
        """Write closed bars (all open ones too with ``close_all``)."""
        now = now or now_ist()
        if close_all:
            now = now + timedelta(days=1)
        self._pending.extend(self.builder.flush(now))
        if not self._pending:
            return 0
        bars, self._pending = self._pending, []
        by_minute: dict[datetime, list[Bar]] = defaultdict(list)
        for bar in bars:
            by_minute[bar.minute].append(bar)
        try:
            async with self._sessionmaker() as session:
                store = CandleStore(session)
                await store.upsert_minute([b.as_row(SOURCE_LIVE) for b in bars])
                for minute in sorted(by_minute):
                    await store.notify_minute(
                        minute, sorted({b.instrument_token for b in by_minute[minute]})
                    )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - keep bars, retry next second
            self._pending = (bars + self._pending)[-MAX_PENDING_BARS:]
            self.last_error = f"write failed: {exc.__class__.__name__}: {exc}"
            logger.warning("Live feed %s", self.last_error)
            return 0
        self.candles_written += len(bars)
        return len(bars)
