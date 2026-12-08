"""Market data endpoints: instruments dump and live quotes (full/OHLC/LTP)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_kite_service
from app.services.kite_service import KiteService

router = APIRouter(prefix="/market", tags=["market"])


@router.get("/instruments", summary="Get instruments dump")
async def get_instruments(
    exchange: str | None = Query(default=None, description="Optional exchange filter."),
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve the tradable instrument master (optionally for one exchange)."""
    return await kite.get_instruments(exchange)


@router.get("/quote", summary="Get full quotes")
async def get_quote(
    i: list[str] = Query(..., description="Instruments, e.g. i=NSE:INFY&i=NSE:TCS."),
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Retrieve full market quotes for one or more instruments."""
    return await kite.get_quote(i)


@router.get("/ohlc", summary="Get OHLC quotes")
async def get_ohlc(
    i: list[str] = Query(..., description="Instruments, e.g. i=NSE:INFY."),
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Retrieve OHLC + last price quotes for one or more instruments."""
    return await kite.get_ohlc(i)


@router.get("/ltp", summary="Get LTP quotes")
async def get_ltp(
    i: list[str] = Query(..., description="Instruments, e.g. i=NSE:INFY."),
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Retrieve last traded price for one or more instruments."""
    return await kite.get_ltp(i)
