"""Portfolio endpoints: positions, holdings, product conversion, and auctions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.api.deps import get_kite_service
from app.core.schemas import ConvertPositionRequest, Holding, Position
from app.services.kite_service import KiteService

router = APIRouter(prefix="/portfolio", tags=["portfolio"])


@router.get("/positions", response_model=list[Position], summary="Get net positions")
async def get_positions(
    kite: KiteService = Depends(get_kite_service),
) -> list[Position]:
    """Return the account's day net positions."""
    return await kite.get_positions()


@router.get("/holdings", response_model=list[Holding], summary="Get holdings")
async def get_holdings(
    kite: KiteService = Depends(get_kite_service),
) -> list[Holding]:
    """Return the account's long-term equity holdings."""
    return await kite.get_holdings()


@router.put("/positions", summary="Convert position product")
async def convert_position(
    payload: ConvertPositionRequest,
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, bool]:
    """Convert the margin product (e.g. MIS -> CNC) of an open position."""
    return {"success": await kite.convert_position(payload)}


@router.get("/holdings/auctions", summary="Get auction instruments")
async def get_auctions(
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Return the list of instruments available for auction."""
    return await kite.get_auctions()
