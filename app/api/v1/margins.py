"""Margin & charge calculator endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from app.api.deps import get_kite_service
from app.core.schemas import MarginOrderParam
from app.services.kite_service import KiteService

router = APIRouter(prefix="/margins", tags=["margins"])


@router.post("/orders", summary="Calculate order margins")
async def order_margins(
    orders: list[MarginOrderParam] = Body(...),
    kite: KiteService = Depends(get_kite_service),
) -> Any:
    """Calculate the margins required for a list of orders."""
    params = [o.model_dump(mode="json") for o in orders]
    return await kite.get_order_margins(params)


@router.post("/basket", summary="Calculate basket margins")
async def basket_margins(
    orders: list[MarginOrderParam] = Body(...),
    consider_positions: bool = Query(default=True),
    kite: KiteService = Depends(get_kite_service),
) -> Any:
    """Calculate combined margins for a basket of (spread) orders."""
    params = [o.model_dump(mode="json") for o in orders]
    return await kite.get_basket_margins(params, consider_positions=consider_positions)


@router.post("/charges", summary="Calculate order charges")
async def order_charges(
    orders: list[MarginOrderParam] = Body(...),
    kite: KiteService = Depends(get_kite_service),
) -> Any:
    """Calculate order-wise charges (brokerage, taxes) for an order book."""
    params = [o.model_dump(mode="json") for o in orders]
    return await kite.get_order_charges(params)
