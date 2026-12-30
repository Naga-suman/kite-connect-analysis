"""Our own instrument master, copied from Kite's daily instrument dump.

Kite publishes the full list (~100k rows across exchanges) once a day. A sync
upserts it into ``instruments`` in batches and marks instruments that dropped
out of the dump (expired contracts, delisted shares) as inactive, so old
orders still resolve to a name.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DatabaseError, NotFoundError
from app.core.logging import get_logger
from app.db.models import Instrument
from app.services.ledger_service import DB_ERRORS, IST, to_decimal, to_int

logger = get_logger(__name__)

# 15 columns x 1500 rows stays under PostgreSQL's 32,767 bind-parameter limit.
BATCH_SIZE = 1500

_UPDATABLE = (
    "exchange_token",
    "tradingsymbol",
    "name",
    "exchange",
    "segment",
    "instrument_type",
    "expiry",
    "strike",
    "tick_size",
    "lot_size",
    "last_price",
    "is_active",
    "last_synced_at",
    "updated_at",
)


def _row(item: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    token = to_int(item.get("instrument_token"), default=0)
    if not token or not item.get("tradingsymbol") or not item.get("exchange"):
        return None
    expiry = item.get("expiry")
    if isinstance(expiry, datetime):
        expiry = expiry.date()
    elif isinstance(expiry, str):
        expiry = date.fromisoformat(expiry) if expiry else None
    return {
        "instrument_token": token,
        "exchange_token": to_int(item.get("exchange_token"), default=0) or None,
        "tradingsymbol": str(item["tradingsymbol"]),
        "name": item.get("name") or None,
        "exchange": str(item["exchange"]),
        "segment": item.get("segment") or None,
        "instrument_type": item.get("instrument_type") or None,
        "expiry": expiry,
        "strike": to_decimal(item.get("strike")),
        "tick_size": to_decimal(item.get("tick_size")),
        "lot_size": to_int(item.get("lot_size"), default=0) or None,
        "last_price": to_decimal(item.get("last_price")),
        "is_active": True,
        "last_synced_at": now,
        "updated_at": now,
    }


class InstrumentService:
    """Reads and refreshes the ``instruments`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _insert(self):
        dialect = self.session.bind.dialect.name if self.session.bind else "postgresql"
        return sqlite_insert if dialect == "sqlite" else pg_insert

    async def sync(self, instruments: list[dict[str, Any]], exchange: str | None) -> dict[str, int]:
        """Upsert Kite's dump and deactivate what is no longer listed.

        Args:
            instruments: Records from ``kite.instruments(exchange)``.
            exchange: The exchange the dump covers, or ``None`` for all.
        """
        now = datetime.now(IST)
        rows = [r for r in (_row(i, now) for i in instruments) if r is not None]
        insert = self._insert()
        try:
            for start in range(0, len(rows), BATCH_SIZE):
                batch = rows[start : start + BATCH_SIZE]
                stmt = insert(Instrument).values(batch)
                stmt = stmt.on_conflict_do_update(
                    index_elements=[Instrument.instrument_token],
                    set_={name: stmt.excluded[name] for name in _UPDATABLE},
                )
                await self.session.execute(stmt)

            stale = update(Instrument).where(
                Instrument.is_active.is_(True),
                or_(Instrument.last_synced_at.is_(None), Instrument.last_synced_at < now),
            )
            exchanges = {r["exchange"] for r in rows}
            if exchange:
                stale = stale.where(Instrument.exchange == exchange)
            elif exchanges:
                stale = stale.where(Instrument.exchange.in_(exchanges))
            else:
                stale = None
            deactivated = 0
            if stale is not None and rows:
                result = await self.session.execute(stale.values(is_active=False, updated_at=now))
                deactivated = result.rowcount or 0
            await self.session.commit()
        except DB_ERRORS as exc:
            await self.session.rollback()
            raise DatabaseError(f"Instrument sync could not be saved: {exc}") from exc

        logger.info("Instrument master: %d upserted, %d deactivated", len(rows), deactivated)
        return {"upserted": len(rows), "deactivated": deactivated}

    async def search(
        self,
        *,
        query: str | None = None,
        exchange: str | None = None,
        instrument_type: str | None = None,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Instrument]:
        stmt = select(Instrument).limit(limit).offset(offset)
        if query:
            text = query.strip().upper()
            stmt = stmt.where(
                or_(
                    Instrument.tradingsymbol.startswith(text),
                    func.upper(Instrument.name).contains(text),
                )
            )
            # Best matches first, for search-as-you-type: the exact symbol, then symbols
            # starting with the text, then company names containing it; shorter first.
            rank = case(
                (Instrument.tradingsymbol == text, 0),
                (Instrument.tradingsymbol.startswith(text), 1),
                else_=2,
            )
            stmt = stmt.order_by(rank, func.length(Instrument.tradingsymbol))
        stmt = stmt.order_by(Instrument.tradingsymbol)
        if exchange:
            stmt = stmt.where(Instrument.exchange == exchange.upper())
        if instrument_type:
            stmt = stmt.where(Instrument.instrument_type == instrument_type.upper())
        if active_only:
            stmt = stmt.where(Instrument.is_active.is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars())

    async def get(self, instrument_token: int) -> Instrument:
        row = await self.session.get(Instrument, instrument_token)
        if row is None:
            raise NotFoundError(f"Instrument {instrument_token} is not in the master table.")
        return row
