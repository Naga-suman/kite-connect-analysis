"""Kite order postback (webhook) receiver.

Set the app's *Postback URL* in the Kite developer console to
``https://<your-host>/api/v1/postback``. Kite then POSTs every order update
(placed, filled, cancelled, rejected...) as JSON. Kite cannot send our
``X-API-Key`` header, so this route is not behind it; instead each payload is
verified with Kite's checksum, ``SHA-256(order_id + order_timestamp + api_secret)``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, status

from app.api.deps import get_ledger_service
from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.ledger_service import LedgerService, verify_postback

logger = get_logger(__name__)

router = APIRouter(tags=["postback"])


@router.post("/postback", summary="Kite order update webhook")
async def kite_postback(
    payload: dict[str, Any] = Body(...),
    ledger: LedgerService = Depends(get_ledger_service),
) -> dict[str, Any]:
    secret = get_settings().kite_api_secret
    if not secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "KITE_API_SECRET is not set.")
    if not payload.get("order_id") or not verify_postback(payload, secret):
        logger.warning("Rejected a postback with a bad checksum.")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid checksum.")
    row = await ledger.apply_postback(payload)
    return {"ok": True, "ledger_id": row.id, "status": row.status}
