"""Aggregate router mounting all v1 sub-routers under a single prefix."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import require_api_key
from app.api.v1 import (
    alerts,
    analysis,
    auth,
    gtt,
    instruments,
    ledger,
    margins,
    market,
    market_data,
    mf,
    orders,
    portfolio,
    postback,
    user,
    ws,
)

api_router = APIRouter()

# Every HTTP route requires the X-API-Key header. The WebSocket router is
# mounted without it because browsers cannot set headers on a WebSocket; it
# validates ``?api_key=`` itself.
_protected = APIRouter(dependencies=[Depends(require_api_key)])
_protected.include_router(auth.router)
_protected.include_router(user.router)
_protected.include_router(analysis.router)
_protected.include_router(market.router)
_protected.include_router(orders.router)
_protected.include_router(gtt.router)
_protected.include_router(alerts.router)
_protected.include_router(portfolio.router)
_protected.include_router(mf.router)
_protected.include_router(margins.router)
_protected.include_router(ledger.router)
_protected.include_router(instruments.router)
_protected.include_router(market_data.router)
api_router.include_router(_protected)
api_router.include_router(ws.router)
# Kite cannot send X-API-Key; the postback route verifies Kite's checksum instead.
api_router.include_router(postback.router)

__all__ = ["api_router"]
