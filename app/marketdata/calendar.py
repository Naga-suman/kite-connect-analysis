"""NSE/BSE session times in IST and small date helpers."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from app.services.ledger_service import IST

MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)
#: Kite's 1-minute history for a day is complete a few minutes after the close.
SESSION_SETTLED = time(15, 35)

__all__ = [
    "IST",
    "MARKET_CLOSE",
    "MARKET_OPEN",
    "SESSION_SETTLED",
    "as_ist",
    "in_session",
    "last_complete_session",
    "minute_floor",
    "now_ist",
]


def now_ist() -> datetime:
    """The current time in IST."""
    return datetime.now(IST)


def as_ist(value: datetime) -> datetime:
    """Convert to IST. A naive value is the machine's local time.

    Kite's historical API returns IST-aware datetimes; the ticker returns naive
    datetimes built with ``datetime.fromtimestamp`` (the local clock), which is
    why naive values are read as local, not as IST.
    """
    return value.astimezone(IST)


def minute_floor(value: datetime) -> datetime:
    """The start of the minute ``value`` falls in."""
    return value.replace(second=0, microsecond=0)


def in_session(ts: datetime) -> bool:
    """Whether an IST timestamp is inside the continuous session (09:15-15:30)."""
    return ts.weekday() < 5 and MARKET_OPEN <= ts.time() < MARKET_CLOSE


def last_complete_session(now: datetime | None = None) -> date:
    """The latest date whose 1-minute history Kite has in full.

    Today counts only once the session has settled; before that, yesterday.
    Weekends and holidays need no special case: a fetched day with no trading
    is still a fetched day.
    """
    now = now or now_ist()
    if now.time() >= SESSION_SETTLED:
        return now.date()
    return now.date() - timedelta(days=1)
