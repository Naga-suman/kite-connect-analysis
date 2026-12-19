"""Kite Connect login redirect: ``GET /kite/callback``.

Set the app's redirect URL in the Kite developer console to
``<host>/kite/callback``. After the user logs in, Kite sends the browser to it
with ``?action=login&status=success&request_token=...``; this route exchanges the
token exactly like ``POST /api/v1/auth/session`` and shows a short result page.

It is mounted outside ``/api/v1`` and needs no ``X-API-Key``: a browser
redirect cannot carry the header. The token alone is useless without
``KITE_API_SECRET``, which only this server holds, and the page never shows
the access token.
"""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse

from app.api.deps import get_kite_service
from app.core.exceptions import TradingBotError
from app.core.logging import get_logger
from app.services.kite_service import KiteService

logger = get_logger(__name__)

CALLBACK_PATH = "/kite/callback"

router = APIRouter(tags=["auth"])


def _page(title: str, message: str, status_code: int) -> HTMLResponse:
    body = (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{escape(title)}</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;"
        "padding:0 1rem;line-height:1.5}</style></head><body>"
        f"<h1>{escape(title)}</h1><p>{escape(message)}</p></body></html>"
    )
    return HTMLResponse(body, status_code=status_code)


@router.get(
    CALLBACK_PATH,
    response_class=HTMLResponse,
    summary="Kite login redirect (exchanges the request token)",
)
async def kite_callback(
    request: Request,
    request_token: str | None = Query(default=None),
    status: str | None = Query(default=None),
    action: str | None = Query(default=None),
    kite: KiteService = Depends(get_kite_service),
) -> HTMLResponse:
    """Exchange the ``request_token`` from Kite's redirect for a session."""
    if status != "success" or not request_token:
        logger.warning("Kite callback without a successful login (status=%s)", status)
        return _page(
            "Kite login failed",
            "Kite did not return a request token. Start the login again.",
            400,
        )
    if action not in (None, "login"):
        return _page("Unexpected Kite redirect", f"Unsupported action: {action}", 400)

    try:
        session = await kite.generate_session(request_token)
    except TradingBotError as exc:
        logger.warning("Kite callback: %s", exc.message)
        return _page("Kite login failed", exc.message, exc.status_code)

    supervisor = getattr(request.app.state, "market_data", None)
    if supervisor is not None:
        supervisor.session_changed()

    who = session.user_name or session.user_id
    return _page(
        "Kite login complete",
        f"Logged in as {who} ({session.user_id}). You can close this tab.",
        200,
    )
