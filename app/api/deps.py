"""FastAPI dependency providers.

Centralises construction of the shared services so route handlers stay thin and
services remain easy to override in tests via FastAPI dependency overrides.
"""

from __future__ import annotations

import secrets
from functools import lru_cache

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db_session
from app.services.analysis_service import AnalysisService
from app.services.instrument_service import InstrumentService
from app.services.kite_service import KiteService
from app.services.ledger_service import LedgerService


def check_api_key(provided: str | None) -> None:
    """Validate a client-supplied API key against ``SERVICE_API_KEY``.

    Fails closed: if no token is configured every request is refused, so the
    order endpoints can never be exposed unauthenticated by accident.

    Raises:
        HTTPException: 503 when auth is not configured, 401 on a bad/missing key.
    """
    expected = get_settings().service_api_key
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="SERVICE_API_KEY is not configured on the server.",
        )
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key.",
        )


async def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Dependency enforcing the ``X-API-Key`` header on HTTP routes."""
    check_api_key(x_api_key)


async def get_kite_service() -> KiteService:
    """Provide the singleton :class:`KiteService`."""
    return await KiteService.get_instance()


async def get_ledger_service(
    session: AsyncSession = Depends(get_db_session),
    kite: KiteService = Depends(get_kite_service),
) -> LedgerService:
    """Provide a :class:`LedgerService` bound to this request's DB session."""
    return LedgerService(session, kite)


async def get_instrument_service(
    session: AsyncSession = Depends(get_db_session),
) -> InstrumentService:
    """Provide an :class:`InstrumentService` bound to this request's DB session."""
    return InstrumentService(session)


@lru_cache(maxsize=1)
def get_analysis_service() -> AnalysisService:
    """Provide a cached :class:`AnalysisService` (analyzers are stateless)."""
    return AnalysisService()
