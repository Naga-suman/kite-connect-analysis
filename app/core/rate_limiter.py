"""Asynchronous rate limiting primitives.

Zerodha's Kite Connect enforces per-endpoint request quotas (e.g. 3 historical
candle requests/second, 10 order requests/second). :class:`AsyncRateLimiter`
implements a coroutine-safe sliding-window limiter so that concurrent callers
are transparently throttled instead of receiving ``429`` responses from the API.
"""

from __future__ import annotations

import asyncio
import collections
import time

from app.core.logging import get_logger

logger = get_logger(__name__)


class AsyncRateLimiter:
    """A coroutine-safe sliding-window rate limiter.

    The limiter allows at most ``max_calls`` acquisitions within any rolling
    ``period`` seconds window. Callers awaiting :meth:`acquire` are suspended
    (never busy-waiting) until a slot becomes available, preserving fairness via
    an internal lock.

    Args:
        max_calls: Maximum number of calls permitted per ``period``.
        period: Length of the sliding window in seconds. Defaults to ``1.0``.
        name: Optional identifier used in log messages.
    """

    def __init__(self, max_calls: int, period: float = 1.0, *, name: str = "limiter") -> None:
        if max_calls < 1:
            raise ValueError("max_calls must be >= 1")
        if period <= 0:
            raise ValueError("period must be > 0")

        self._max_calls = max_calls
        self._period = period
        self._name = name
        self._timestamps: collections.deque[float] = collections.deque()
        self._lock = asyncio.Lock()
        self._urgent = 0  # normal callers waiting; background callers let them go first

    @property
    def max_calls(self) -> int:
        """Maximum permitted calls per window."""
        return self._max_calls

    async def acquire(self, *, background: bool = False) -> None:
        """Acquire a slot, waiting if the rate limit is currently saturated.

        ``background`` callers only take slots that no normal caller is waiting for.
        """
        if background:
            await self._acquire_background()
            return
        self._urgent += 1
        try:
            await self._acquire_next()
        finally:
            self._urgent -= 1

    async def _acquire_background(self) -> None:
        while True:
            if not self._urgent and not self._lock.locked():
                now = time.monotonic()
                self._evict(now)
                if len(self._timestamps) < self._max_calls:
                    self._timestamps.append(now)
                    return
            await asyncio.sleep(self._period / 20)

    async def _acquire_next(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self._evict(now)

                if len(self._timestamps) < self._max_calls:
                    self._timestamps.append(now)
                    return

                # Sleep until the oldest timestamp exits the window.
                sleep_for = self._period - (now - self._timestamps[0])
                logger.debug(
                    "Rate limiter '%s' saturated; sleeping %.3fs", self._name, sleep_for
                )
                await asyncio.sleep(max(sleep_for, 0.0))

    def _evict(self, now: float) -> None:
        """Drop timestamps that have aged out of the sliding window."""
        boundary = now - self._period
        while self._timestamps and self._timestamps[0] <= boundary:
            self._timestamps.popleft()

    async def __aenter__(self) -> "AsyncRateLimiter":
        await self.acquire()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None
