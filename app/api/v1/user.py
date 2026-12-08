"""User endpoints: profile and funds/margins."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_kite_service
from app.services.kite_service import KiteService

router = APIRouter(prefix="/user", tags=["user"])


@router.get("/profile", summary="Get user profile")
async def get_profile(
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Return the authenticated user's profile."""
    return await kite.get_profile()


@router.get("/margins", summary="Get funds and margins")
async def get_margins(
    segment: str | None = Query(default=None, description="'equity' or 'commodity'."),
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, Any]:
    """Return funds and margin details, optionally for a single segment."""
    return await kite.get_margins(segment)
