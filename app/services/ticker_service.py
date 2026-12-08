"""Live market data streaming via Kite's WebSocket (``KiteTicker``).

``KiteTicker`` runs its own background (Twisted) thread and invokes callbacks
off the asyncio event loop. :class:`TickerSession` bridges those thread-based
callbacks into an :class:`asyncio.Queue` using
:meth:`asyncio.AbstractEventLoop.call_soon_threadsafe`, so a FastAPI WebSocket
handler can simply ``await`` ticks and forward them to the connected client.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiteconnect import KiteTicker

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, ConfigurationError
from app.core.logging import get_logger

logger = get_logger(__name__)

_MODES = {
    "ltp": KiteTicker.MODE_LTP,
    "quote": KiteTicker.MODE_QUOTE,
    "full": KiteTicker.MODE_FULL,
}


class TickerSession:
    """A single client's live-tick streaming session.

    One session owns one ``KiteTicker`` connection. Ticks and connection events
    are marshalled onto an internal queue for consumption by the WebSocket route.

    Args:
        tokens: Instrument tokens to subscribe on connect.
        mode: Streaming mode — ``"ltp"``, ``"quote"``, or ``"full"``.
        settings: Optional settings override.
    """

    def __init__(
        self,
        tokens: list[int],
        mode: str = "quote",
        settings: Settings | None = None,
        access_token: str | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        if mode not in _MODES:
            raise ConfigurationError(f"Invalid ticker mode '{mode}'.")
        # Prefer the token from the live session (set by the login flow) and
        # fall back to a pre-configured KITE_ACCESS_TOKEN.
        token = access_token or self._settings.kite_access_token
        if not token:
            raise AuthenticationError(
                "Live streaming requires an active Kite session: complete the login "
                "flow or set KITE_ACCESS_TOKEN."
            )

        self._tokens = tokens
        self._mode = mode
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        self._loop = asyncio.get_event_loop()
        self._ticker = KiteTicker(self._settings.kite_api_key, token)
        self._wire_callbacks()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        """Open the WebSocket connection in a background thread."""
        self._ticker.connect(threaded=True)

    def stop(self) -> None:
        """Close the underlying connection and stop reconnection attempts."""
        try:
            self._ticker.stop_retry()
            self._ticker.close()
        except Exception as exc:  # noqa: BLE001 - defensive teardown
            logger.debug("Ticker teardown error: %s", exc)

    async def stream(self):
        """Yield events (ticks / status) as they arrive.

        Yields:
            Event dicts of the form ``{"type": ..., "data": ...}``.
        """
        while True:
            event = await self._queue.get()
            yield event
            if event.get("type") == "close":
                break

    # ------------------------------------------------------------------ #
    # Internal callback wiring (runs on the ticker's thread)
    # ------------------------------------------------------------------ #

    def _wire_callbacks(self) -> None:
        self._ticker.on_ticks = self._on_ticks
        self._ticker.on_connect = self._on_connect
        self._ticker.on_close = self._on_close
        self._ticker.on_error = self._on_error

    def _publish(self, event: dict[str, Any]) -> None:
        """Thread-safe hand-off of an event onto the asyncio queue."""
        self._loop.call_soon_threadsafe(self._safe_put, event)

    def _safe_put(self, event: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning("Ticker queue full; dropping event.")

    def _on_ticks(self, _ws: Any, ticks: list[dict[str, Any]]) -> None:
        self._publish({"type": "ticks", "data": ticks})

    def _on_connect(self, ws: Any, _response: Any) -> None:
        logger.info("Ticker connected; subscribing %d tokens.", len(self._tokens))
        ws.subscribe(self._tokens)
        ws.set_mode(_MODES[self._mode], self._tokens)
        self._publish({"type": "status", "data": "connected"})

    def _on_close(self, _ws: Any, code: Any, reason: Any) -> None:
        logger.info("Ticker closed: %s %s", code, reason)
        self._publish({"type": "close", "data": {"code": code, "reason": reason}})

    def _on_error(self, _ws: Any, code: Any, reason: Any) -> None:
        logger.warning("Ticker error: %s %s", code, reason)
        self._publish({"type": "error", "data": {"code": code, "reason": reason}})
