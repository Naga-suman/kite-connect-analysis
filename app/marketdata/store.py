"""Reading and writing candles and coverage.

Writes are idempotent upserts keyed on ``(instrument_token, ts)`` or
``(instrument_token, trade_date)``, so a backfill can be re-run safely.
Candles from Kite's historical API (``source='kite'``) always win; candles
built from live ticks (``source='live'``) never overwrite them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Candle1d, Candle1m, CandleCoverage
from app.marketdata.calendar import IST, as_ist
from app.marketdata.ranges import DateRange

#: PostgreSQL NOTIFY channel announcing newly closed live 1-minute candles.
NOTIFY_CHANNEL = "candles_1m"
# NOTIFY payloads must stay under 8000 bytes; tokens are at most ~10 digits.
_NOTIFY_TOKENS_PER_MESSAGE = 500
# Rows sent per statement execution. Each batch is an executemany: the statement is
# compiled once, so saving a big download doesn't stall the event loop, and a day that
# Kite lists twice is an ordinary second update (the last one wins), not an error.
BATCH_SIZE = 1000

SOURCE_KITE = "kite"
SOURCE_LIVE = "live"

_PRICE_COLUMNS = ("open", "high", "low", "close", "volume", "oi")


def _oi(row: dict[str, Any]) -> int | None:
    value = row.get("oi")
    return int(value) if value else None


def minute_rows(
    token: int, kite_rows: Iterable[dict[str, Any]], source: str
) -> list[dict[str, Any]]:
    """Convert Kite historical rows (``date``, ``open``...) into ``candles_1m`` rows."""
    return [
        {
            "instrument_token": token,
            "ts": as_ist(r["date"]),
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": int(r.get("volume") or 0),
            "oi": _oi(r),
            "source": source,
        }
        for r in kite_rows
    ]


def daily_rows(token: int, kite_rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Kite daily rows into ``candles_1d`` rows."""
    out = []
    for r in kite_rows:
        stamp = r["date"]
        day = as_ist(stamp).date() if isinstance(stamp, datetime) else stamp
        out.append(
            {
                "instrument_token": token,
                "trade_date": day,
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": int(r.get("volume") or 0),
                "oi": _oi(r),
            }
        )
    return out


class CandleStore:
    """Candle and coverage access bound to one session. The caller commits."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @property
    def dialect(self) -> str:
        bind = self.session.bind
        return bind.dialect.name if bind is not None else "postgresql"

    def _insert(self):
        return sqlite_insert if self.dialect == "sqlite" else pg_insert

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #

    async def upsert_minute(self, rows: Sequence[dict[str, Any]]) -> int:
        """Upsert ``candles_1m`` rows. ``live`` rows never replace ``kite`` rows."""
        stmt = self._insert()(Candle1m)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Candle1m.instrument_token, Candle1m.ts],
            set_={c: stmt.excluded[c] for c in (*_PRICE_COLUMNS, "source")},
            where=(stmt.excluded.source == SOURCE_KITE) | (Candle1m.source == SOURCE_LIVE),
        )
        await self._execute_many(stmt, rows)
        return len(rows)

    async def upsert_daily(self, rows: Sequence[dict[str, Any]]) -> int:
        """Upsert ``candles_1d`` rows."""
        stmt = self._insert()(Candle1d)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Candle1d.instrument_token, Candle1d.trade_date],
            set_={c: stmt.excluded[c] for c in _PRICE_COLUMNS},
        )
        await self._execute_many(stmt, rows)
        return len(rows)

    async def _execute_many(self, stmt, rows: Sequence[dict[str, Any]]) -> None:
        connection = await self.session.connection()
        for start in range(0, len(rows), BATCH_SIZE):
            await connection.execute(stmt, list(rows[start : start + BATCH_SIZE]))

    async def notify_minute(self, minute: datetime, tokens: Sequence[int]) -> None:
        """Announce closed live candles on ``NOTIFY candles_1m`` (PostgreSQL only).

        Sent inside the caller's transaction, so listeners hear it only after
        the candles are committed and readable. Payload:
        ``{"ts": "<ISO minute>", "tokens": [...]}``.
        """
        if self.dialect != "postgresql" or not tokens:
            return
        for start in range(0, len(tokens), _NOTIFY_TOKENS_PER_MESSAGE):
            payload = json.dumps(
                {
                    "ts": minute.astimezone(IST).isoformat(),
                    "tokens": list(tokens[start : start + _NOTIFY_TOKENS_PER_MESSAGE]),
                }
            )
            await self.session.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": NOTIFY_CHANNEL, "payload": payload},
            )

    # ------------------------------------------------------------------ #
    # Coverage
    # ------------------------------------------------------------------ #

    async def coverage(self, token: int, interval: str) -> DateRange | None:
        row = await self.session.get(CandleCoverage, (token, interval))
        return (row.from_date, row.to_date) if row else None

    async def set_coverage(self, token: int, interval: str, covered: DateRange) -> None:
        row = await self.session.get(CandleCoverage, (token, interval))
        if row is None:
            self.session.add(
                CandleCoverage(
                    instrument_token=token,
                    interval=interval,
                    from_date=covered[0],
                    to_date=covered[1],
                )
            )
        else:
            row.from_date, row.to_date = covered

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #

    async def read_minute(
        self, token: int, start: datetime, end: datetime, *, limit: int | None = None
    ) -> list[Candle1m]:
        stmt = (
            select(Candle1m)
            .where(Candle1m.instrument_token == token, Candle1m.ts >= start, Candle1m.ts <= end)
            .order_by(Candle1m.ts)
            .limit(limit)
        )
        return list((await self.session.scalars(stmt)).all())

    async def read_daily(
        self, token: int, start: date, end: date, *, limit: int | None = None
    ) -> list[Candle1d]:
        stmt = (
            select(Candle1d)
            .where(
                Candle1d.instrument_token == token,
                Candle1d.trade_date >= start,
                Candle1d.trade_date <= end,
            )
            .order_by(Candle1d.trade_date)
            .limit(limit)
        )
        return list((await self.session.scalars(stmt)).all())
