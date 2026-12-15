"""Date-range arithmetic for backfills.

Kite's historical API caps how many days one request may span, per interval.
A backfill is planned against the instrument's *coverage* (the one contiguous
range already fetched) so that only missing days are downloaded, and chunks
are ordered so that coverage stays contiguous after every chunk: a crashed or
interrupted job resumes without re-downloading what it already wrote.
"""

from __future__ import annotations

from datetime import date, timedelta

#: Days one Kite historical request may span, for the intervals we store.
MAX_DAYS_PER_REQUEST: dict[str, int] = {"minute": 60, "day": 2000}

STORED_INTERVALS = tuple(MAX_DAYS_PER_REQUEST)

DateRange = tuple[date, date]

_ONE_DAY = timedelta(days=1)


def split_range(
    start: date, end: date, interval: str, *, newest_first: bool = False
) -> list[DateRange]:
    """Split ``[start, end]`` (inclusive) into ranges Kite accepts in one request."""
    if end < start:
        return []
    span = timedelta(days=MAX_DAYS_PER_REQUEST[interval] - 1)
    chunks: list[DateRange] = []
    if newest_first:
        hi = end
        while hi >= start:
            lo = max(start, hi - span)
            chunks.append((lo, hi))
            hi = lo - _ONE_DAY
    else:
        lo = start
        while lo <= end:
            hi = min(end, lo + span)
            chunks.append((lo, hi))
            lo = hi + _ONE_DAY
    return chunks


def plan_chunks(
    want: DateRange, have: DateRange | None, interval: str, *, force: bool = False
) -> list[DateRange]:
    """The chunks to download so that coverage includes ``want``.

    Without ``force``, already covered days are skipped. A gap between ``want``
    and the coverage is filled as well, so coverage stays one range. Days
    before the coverage are fetched newest first and days after it oldest
    first: every chunk then touches the coverage, which can grow chunk by chunk.
    """
    lo, hi = want
    if force or have is None:
        return split_range(lo, hi, interval)
    c_lo, c_hi = have
    chunks: list[DateRange] = []
    if lo < c_lo:
        chunks += split_range(lo, c_lo - _ONE_DAY, interval, newest_first=True)
    if hi > c_hi:
        chunks += split_range(c_hi + _ONE_DAY, hi, interval)
    return chunks


def merge_coverage(have: DateRange | None, fetched: DateRange) -> DateRange | None:
    """Coverage after ``fetched`` was downloaded, or ``None`` if unchanged.

    Ranges that neither overlap nor touch the coverage leave it unchanged
    (coverage is one contiguous range, never a set of islands).
    """
    lo, hi = fetched
    if hi < lo:
        return None
    if have is None:
        return fetched
    c_lo, c_hi = have
    if hi < c_lo - _ONE_DAY or lo > c_hi + _ONE_DAY:
        return None
    merged = (min(lo, c_lo), max(hi, c_hi))
    return None if merged == have else merged
