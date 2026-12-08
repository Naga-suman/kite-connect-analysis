"""Authentication endpoints for the Kite Connect login flow."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import get_kite_service
from app.core.schemas import LoginUrlResponse, SessionRequest, SessionResponse
from app.services.kite_service import KiteService

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/login-url", response_model=LoginUrlResponse, summary="Get Kite login URL")
async def login_url(
    kite: KiteService = Depends(get_kite_service),
) -> LoginUrlResponse:
    """Return the URL the user must visit to authorise the application."""
    return LoginUrlResponse(login_url=kite.get_login_url())


@router.post("/session", response_model=SessionResponse, summary="Exchange request token")
async def create_session(
    payload: SessionRequest,
    kite: KiteService = Depends(get_kite_service),
) -> SessionResponse:
    """Exchange a Kite ``request_token`` for an access token and start a session."""
    return await kite.generate_session(payload.request_token)


@router.delete("/session", summary="Logout / invalidate session")
async def delete_session(
    kite: KiteService = Depends(get_kite_service),
) -> dict[str, bool]:
    """Invalidate the current access token."""
    return {"success": await kite.logout()}
