"""Order endpoints: placement, modification, cancellation, and order/trade books."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, status

from app.api.deps import get_kite_service, get_ledger_service
from app.core.exceptions import DatabaseError, TradingBotError
from app.core.logging import get_logger
from app.core.schemas import (
    ModifyOrderRequest,
    OrderVariety,
    PlaceOrderRequest,
    PlaceOrderResponse,
)
from app.services.kite_service import KiteService
from app.services.ledger_service import LedgerService

logger = get_logger(__name__)

router = APIRouter(prefix="/orders", tags=["orders"])


def _track_soon(request: Request) -> None:
    """Ask the background tracker to fetch this order's new state from Kite."""
    tracker = getattr(request.app.state, "order_tracker", None)
    if tracker is not None:
        tracker.order_changed()


@router.post(
    "/place",
    response_model=PlaceOrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Place an order",
)
async def place_order(
    order: PlaceOrderRequest,
    request: Request,
    kite: KiteService = Depends(get_kite_service),
    ledger: LedgerService = Depends(get_ledger_service),
) -> PlaceOrderResponse:
    """Submit an order (defaults to an intraday MIS market order).

    The order is written to the ledger *before* it is sent; if that write
    fails, nothing is sent to Kite (503). Its status is then kept up to
    date by the order tracker, ``POST /ledger/sync`` or Kite's postback.
    """
    row, to_send = await ledger.record_attempt(order)
    ledger_id = row.id  # readable even after a failed write expires the row
    try:
        order_id = await kite.place_order(to_send)
    except TradingBotError as exc:
        await ledger.mark_failed(row, exc.message)
        raise
    except Exception as exc:
        # Timeout / connection loss: Kite may or may not have the order.
        await ledger.mark_failed(row, f"{type(exc).__name__}: {exc}", unknown=True)
        _track_soon(request)
        raise

    try:
        await ledger.mark_placed(row, order_id)
    except DatabaseError:
        # The order IS live at the broker: never fail the request now, or a
        # retry would place it twice. The next sync links it by its tag.
        logger.critical(
            "Order %s placed but not saved (ledger id %s); run /ledger/sync.", order_id, ledger_id
        )
    _track_soon(request)
    return PlaceOrderResponse(order_id=order_id)


@router.put("/{variety}/{order_id}", response_model=PlaceOrderResponse, summary="Modify order")
async def modify_order(
    variety: OrderVariety,
    order_id: str,
    changes: ModifyOrderRequest,
    request: Request,
    kite: KiteService = Depends(get_kite_service),
    ledger: LedgerService = Depends(get_ledger_service),
) -> PlaceOrderResponse:
    """Modify an open / pending order."""
    payload = changes.model_dump(mode="json", exclude_none=True)
    new_id = await kite.modify_order(variety.value, order_id, payload)
    await _log_request(ledger, order_id, "modify", payload)
    _track_soon(request)
    return PlaceOrderResponse(order_id=new_id)


@router.delete("/{variety}/{order_id}", response_model=PlaceOrderResponse, summary="Cancel order")
async def cancel_order(
    variety: OrderVariety,
    order_id: str,
    request: Request,
    parent_order_id: str | None = None,
    kite: KiteService = Depends(get_kite_service),
    ledger: LedgerService = Depends(get_ledger_service),
) -> PlaceOrderResponse:
    """Cancel an open / pending order."""
    cancelled = await kite.cancel_order(variety.value, order_id, parent_order_id)
    await _log_request(ledger, order_id, "cancel", {"parent_order_id": parent_order_id})
    _track_soon(request)
    return PlaceOrderResponse(order_id=cancelled)


async def _log_request(
    ledger: LedgerService, order_id: str, kind: str, data: dict[str, Any]
) -> None:
    """Add a modify/cancel event; the broker call already succeeded, so never raise."""
    try:
        await ledger.record_request(order_id, kind, data)
    except DatabaseError as exc:
        logger.error("Could not log %s of order %s: %s", kind, order_id, exc.message)


@router.get("", summary="Get order book")
async def list_orders(
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve all orders (open and executed) for the day."""
    return await kite.get_orders()


@router.get("/{order_id}/history", summary="Get order history")
async def order_history(
    order_id: str,
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve the state-transition history of a single order."""
    return await kite.get_order_history(order_id)


@router.get("/{order_id}/trades", summary="Get trades for an order")
async def order_trades(
    order_id: str,
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve the trades generated by a specific order."""
    return await kite.get_order_trades(order_id)


@router.get("/trades", summary="Get all trades")
async def list_trades(
    kite: KiteService = Depends(get_kite_service),
) -> list[dict[str, Any]]:
    """Retrieve all executed trades for the day."""
    return await kite.get_trades()
