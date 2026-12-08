"""Mutual fund endpoints: orders, SIPs, holdings, and instruments."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, status

from app.api.deps import get_kite_service
from app.core.schemas import (
    MFOrderResponse,
    MFSIPResponse,
    ModifyMFSIPRequest,
    PlaceMFOrderRequest,
    PlaceMFSIPRequest,
)
from app.services.kite_service import KiteService

router = APIRouter(prefix="/mf", tags=["mutual-funds"])


# --- Orders ---------------------------------------------------------------- #


@router.get("/orders", summary="List MF orders")
async def list_mf_orders(
    kite: KiteService = Depends(get_kite_service),
) -> Any:
    """Retrieve all mutual fund orders from the last 7 days."""
    return await kite.get_mf_orders()


@router.get("/orders/{order_id}", summary="Get an MF order")
async def get_mf_order(
    order_id: str,
    kite: KiteService = Depends(get_kite_service),
) -> Any:
    """Retrieve an individual mutual fund order."""
    return await kite.get_mf_orders(order_id)


@router.post(
    "/orders",
    response_model=MFOrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Place an MF order",
)
async def place_mf_order(
    payload: PlaceMFOrderRequest,
    kite: KiteService = Depends(get_kite_service),
) -> MFOrderResponse:
    """Place a mutual fund buy / sell order."""
    return MFOrderResponse(order_id=await kite.place_mf_order(payload))


@router.delete("/orders/{order_id}", response_model=MFOrderResponse, summary="Cancel MF order")
async def cancel_mf_order(
    order_id: str,
    kite: KiteService = Depends(get_kite_service),
) -> MFOrderResponse:
    """Cancel a mutual fund order."""
    return MFOrderResponse(order_id=await kite.cancel_mf_order(order_id))


# --- SIPs ------------------------------------------------------------------ #


@router.get("/sips", summary="List SIPs")
async def list_mf_sips(
    kite: KiteService = Depends(get_kite_service),
) -> Any:
    """Retrieve all open SIP orders."""
    return await kite.get_mf_sips()


@router.get("/sips/{sip_id}", summary="Get a SIP")
async def get_mf_sip(
    sip_id: str,
    kite: KiteService = Depends(get_kite_service),
) -> Any:
    """Retrieve a single SIP."""
    return await kite.get_mf_sips(sip_id)


@router.post(
    "/sips",
    response_model=MFSIPResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a SIP",
)
async def place_mf_sip(
    payload: PlaceMFSIPRequest,
    kite: KiteService = Depends(get_kite_service),
) -> MFSIPResponse:
    """Create a mutual fund SIP."""
    return MFSIPResponse(sip_id=await kite.place_mf_sip(payload))


@router.put("/sips/{sip_id}", response_model=MFSIPResponse, summary="Modify a SIP")
async def modify_mf_sip(
    sip_id: str,
    payload: ModifyMFSIPRequest,
    kite: KiteService = Depends(get_kite_service),
) -> MFSIPResponse:
    """Modify an existing SIP."""
    return MFSIPResponse(sip_id=await kite.modify_mf_sip(sip_id, payload))


@router.delete("/sips/{sip_id}", response_model=MFSIPResponse, summary="Cancel a SIP")
async def cancel_mf_sip(
    sip_id: str,
    kite: KiteService = Depends(get_kite_service),
) -> MFSIPResponse:
    """Cancel a SIP."""
    return MFSIPResponse(sip_id=await kite.cancel_mf_sip(sip_id))


# --- Holdings & instruments ------------------------------------------------ #


@router.get("/holdings", summary="Get MF holdings")
async def mf_holdings(
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve mutual fund holdings in the DEMAT."""
    return await kite.get_mf_holdings()


@router.get("/instruments", summary="Get MF instruments")
async def mf_instruments(
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve the master list of tradable mutual funds."""
    return await kite.get_mf_instruments()
