"""Build 1-minute candles from live ticks.

Kite streams *cumulative* day volume (``volume_traded``), so a candle's volume
is the increase in that number between its first and last tick. A candle is
closed as soon as a tick for a later minute arrives, or by :meth:`flush` a
short grace period after its minute ends (quiet instruments may not tick
again for a while). Ticks for a minute that is already closed are ignored.

Candles built here are marked ``live``. After the session the gateway
re-downloads the day from Kite's historical API, which replaces them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.marketdata.calendar import minute_floor

_MINUTE = timedelta(minutes=1)


@dataclass
class Bar:
    """A 1-minute candle being built or just closed."""

    instrument_token: int
    minute: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    oi: int | None = None

    def as_row(self, source: str) -> dict:
        return {
            "instrument_token": self.instrument_token,
            "ts": self.minute,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "oi": self.oi,
            "source": source,
        }


class MinuteBarBuilder:
    """Aggregates ticks per instrument into 1-minute bars. Not thread-safe."""

    def __init__(self, grace_seconds: float = 2.0) -> None:
        self._grace = timedelta(seconds=grace_seconds)
        self._open: dict[int, Bar] = {}
        self._closed: list[Bar] = []
        self._last_closed: dict[int, datetime] = {}
        self._cum_volume: dict[int, int] = {}

    def on_tick(
        self,
        token: int,
        ts: datetime,
        price: float,
        cum_volume: int | None = None,
        oi: int | None = None,
    ) -> None:
        """Add one tick. ``ts`` must be timezone-aware (IST)."""
        if not price or price <= 0:
            return
        minute = minute_floor(ts)

        delta = 0
        if cum_volume is not None:
            previous = self._cum_volume.get(token)
            if previous is not None:
                # A drop means a new day's counter; count from zero.
                delta = cum_volume - previous if cum_volume >= previous else cum_volume
            self._cum_volume[token] = cum_volume

        last_closed = self._last_closed.get(token)
        if last_closed is not None and minute <= last_closed:
            return  # late tick for a candle already written

        bar = self._open.get(token)
        if bar is not None and minute < bar.minute:
            return  # out-of-order tick from an earlier minute
        if bar is not None and minute > bar.minute:
            self._close(bar)
            bar = None

        if bar is None:
            self._open[token] = Bar(token, minute, price, price, price, price, delta, oi)
            return
        bar.high = max(bar.high, price)
        bar.low = min(bar.low, price)
        bar.close = price
        bar.volume += delta
        if oi is not None:
            bar.oi = oi

    def flush(self, now: datetime) -> list[Bar]:
        """Return every bar closed so far, closing ones whose minute has ended.

        A bar for minute ``M`` is closed once ``now >= M + 1 minute + grace``.
        """
        for bar in list(self._open.values()):
            if now >= bar.minute + _MINUTE + self._grace:
                self._close(bar)
        closed, self._closed = self._closed, []
        return closed

    def reset(self) -> None:
        """Forget everything (e.g. at the start of a new session)."""
        self._open.clear()
        self._closed.clear()
        self._last_closed.clear()
        self._cum_volume.clear()

    def _close(self, bar: Bar) -> None:
        self._open.pop(bar.instrument_token, None)
        self._last_closed[bar.instrument_token] = bar.minute
        self._closed.append(bar)
