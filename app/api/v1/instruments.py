"""Instrument master endpoints (our own copy in PostgreSQL)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_instrument_service, get_kite_service
from app.core.schemas import InstrumentOut
from app.services.instrument_service import InstrumentService
from app.services.kite_service import KiteService

router = APIRouter(prefix="/instruments", tags=["instruments"])


@router.post("/sync", summary="Refresh the instrument master from Kite")
async def sync_instruments(
    exchange: str | None = Query(
        default=None, description="e.g. NSE. Leave empty for every exchange (~100k rows)."
    ),
    kite: KiteService = Depends(get_kite_service),
    instruments: InstrumentService = Depends(get_instrument_service),
) -> dict[str, int]:
    """Download Kite's instrument dump and upsert it. Run once a day after
    about 8:30 AM IST, when Kite publishes the new list."""
    exchange = exchange.upper() if exchange else None
    dump = await kite.get_instruments(exchange)
    return await instruments.sync(dump, exchange)


@router.get("", response_model=list[InstrumentOut], summary="Search instruments")
async def search_instruments(
    q: str | None = Query(default=None, description="Symbol prefix or part of the name."),
    exchange: str | None = Query(default=None),
    instrument_type: str | None = Query(default=None, description="EQ, FUT, CE, PE, ..."),
    active_only: bool = Query(default=True),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    instruments: InstrumentService = Depends(get_instrument_service),
) -> list[InstrumentOut]:
    rows = await instruments.search(
        query=q,
        exchange=exchange,
        instrument_type=instrument_type,
        active_only=active_only,
        limit=limit,
        offset=offset,
    )
    return [InstrumentOut.model_validate(r) for r in rows]


@router.get("/{instrument_token}", response_model=InstrumentOut, summary="Get one instrument")
async def get_instrument(
    instrument_token: int,
    instruments: InstrumentService = Depends(get_instrument_service),
) -> InstrumentOut:
    return InstrumentOut.model_validate(await instruments.get(instrument_token))
