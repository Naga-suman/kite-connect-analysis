"""Alert endpoints (price / expression alerts)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, status

from app.api.deps import get_kite_service
from app.core.schemas import CreateAlertRequest, ModifyAlertRequest
from app.services.kite_service import KiteService

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.post("", status_code=status.HTTP_201_CREATED, summary="Create an alert")
async def create_alert(
    payload: CreateAlertRequest,
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Create a new alert."""
    return await kite.create_alert(payload.model_dump(mode="json", exclude_none=True))


@router.get("", summary="List alerts")
async def list_alerts(
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve all alerts for the user."""
    return await kite.get_alerts()


@router.get("/{uuid}", summary="Get an alert")
async def get_alert(
    uuid: str,
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Retrieve a specific alert."""
    return await kite.get_alert(uuid)


@router.put("/{uuid}", summary="Modify an alert")
async def modify_alert(
    uuid: str,
    payload: ModifyAlertRequest,
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Modify an existing alert."""
    return await kite.modify_alert(uuid, payload.model_dump(mode="json", exclude_none=True))


@router.delete("/{uuid}", summary="Delete an alert")
async def delete_alert(
    uuid: str,
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Delete a specific alert."""
    return await kite.delete_alert(uuid)


@router.get("/{uuid}/history", summary="Get alert history")
async def alert_history(
    uuid: str,
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve the trigger history of a specific alert."""
    return await kite.get_alert_history(uuid)
