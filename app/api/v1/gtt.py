"""GTT (Good-Till-Triggered) trigger endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, status

from app.api.deps import get_kite_service
from app.core.schemas import GTTResponse, ModifyGTTRequest, PlaceGTTRequest
from app.services.kite_service import KiteService

router = APIRouter(prefix="/gtt", tags=["gtt"])


@router.post(
    "/triggers",
    response_model=GTTResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a GTT",
)
async def place_gtt(
    payload: PlaceGTTRequest,
    kite: KiteService = Depends(get_kite_service),
) -> GTTResponse:
    """Create a new GTT trigger."""
    return GTTResponse(trigger_id=await kite.place_gtt(payload))


@router.get("/triggers", summary="List GTTs")
async def list_gtts(
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve all GTT triggers in the order book."""
    return await kite.get_gtts()


@router.get("/triggers/{trigger_id}", summary="Get a GTT")
async def get_gtt(
    trigger_id: int,
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Retrieve a single GTT trigger."""
    return await kite.get_gtt(trigger_id)


@router.put("/triggers/{trigger_id}", response_model=GTTResponse, summary="Modify a GTT")
async def modify_gtt(
    trigger_id: int,
    payload: ModifyGTTRequest,
    kite: KiteService = Depends(get_kite_service),
) -> GTTResponse:
    """Modify an active GTT trigger."""
    return GTTResponse(trigger_id=await kite.modify_gtt(trigger_id, payload))


@router.delete("/triggers/{trigger_id}", response_model=GTTResponse, summary="Delete a GTT")
async def delete_gtt(
    trigger_id: int,
    kite: KiteService = Depends(get_kite_service),
) -> GTTResponse:
    """Delete an active GTT trigger."""
    return GTTResponse(trigger_id=await kite.delete_gtt(trigger_id))
