"""WebSocket endpoint for live market data streaming via KiteTicker."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect, status

from app.api.deps import check_api_key
from app.core.exceptions import TradingBotError
from app.core.logging import get_logger
from app.services.kite_service import KiteService
from app.services.ticker_service import TickerSession

logger = get_logger(__name__)

router = APIRouter(tags=["streaming"])


@router.websocket("/ws/ticks")
async def stream_ticks(
    websocket: WebSocket,
    tokens: str = Query(..., description="Comma-separated instrument tokens."),
    mode: str = Query(default="quote", description="ltp | quote | full."),
    api_key: str | None = Query(default=None, description="Same value as SERVICE_API_KEY."),
) -> None:
    """Stream live ticks for the requested instrument tokens.

    Clients connect with ``?tokens=738561,408065&mode=full``. Ticks and status
    events are forwarded as JSON until the client disconnects.
    """
    try:
        check_api_key(api_key or websocket.headers.get("x-api-key"))
    except HTTPException as exc:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=str(exc.detail))
        return

    await websocket.accept()
    try:
        token_list = [int(t) for t in tokens.split(",") if t.strip()]
    except ValueError:
        await websocket.send_json({"type": "error", "data": "Invalid tokens."})
        await websocket.close()
        return

    session: TickerSession | None = None
    try:
        kite = await KiteService.get_instance()
        session = TickerSession(token_list, mode=mode, access_token=kite.access_token)
        session.start()
        async for event in session.stream():
            await websocket.send_json(event)
    except WebSocketDisconnect:
        logger.info("Client disconnected from tick stream.")
    except TradingBotError as exc:
        await websocket.send_json({"type": "error", "data": exc.message})
    finally:
        if session is not None:
            session.stop()
