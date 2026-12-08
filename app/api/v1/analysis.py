"""Analysis endpoint: consolidated technical scan for an instrument."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_analysis_service, get_kite_service
from app.core.schemas import Interval, ScanResponse
from app.services.analysis_service import AnalysisService
from app.services.kite_service import KiteService

router = APIRouter(prefix="/analysis", tags=["analysis"])


@router.get(
    "/scan/{instrument_token}",
    response_model=ScanResponse,
    summary="Run a consolidated technical scan",
)
async def scan_instrument(
    instrument_token: int,
    interval: Interval = Query(default=Interval.DAY, description="Candle interval."),
    lookback_days: int = Query(default=180, ge=1, le=2000, description="History window."),
    kite: KiteService = Depends(get_kite_service),
    analysis: AnalysisService = Depends(get_analysis_service),
) -> ScanResponse:
    """Fetch candles for ``instrument_token`` and return a full analysis payload.

    The response bundles the latest indicator snapshot, detected candlestick,
    chart, and harmonic patterns, and the underlying candles in one JSON object.
    """
    to_date = datetime.now()
    from_date = to_date - timedelta(days=lookback_days)
    candles = await kite.get_historical_data(
        instrument_token, from_date, to_date, interval.value
    )
    return analysis.scan(instrument_token, interval.value, candles)


@router.get(
    "/scan-by-symbol",
    response_model=ScanResponse,
    summary="Scan by stock symbol over a date range",
)
async def scan_by_symbol(
    symbol: str = Query(..., description="Stock symbol, e.g. 'INFY' or 'NSE:INFY'."),
    interval: Interval = Query(default=Interval.DAY, description="Candle interval."),
    from_date: date = Query(..., description="Start date (YYYY-MM-DD)."),
    to_date: date = Query(..., description="End date (YYYY-MM-DD)."),
    exchange: str = Query(default="NSE", description="Exchange (ignored if in symbol)."),
    include_candles: bool = Query(default=False, description="Echo raw candles in response."),
    kite: KiteService = Depends(get_kite_service),
    analysis: AnalysisService = Depends(get_analysis_service),
) -> ScanResponse:
    """Resolve a stock symbol, fetch its historical candles from Kite for the
    given interval and date range, then compute indicators + all pattern
    analyzers and return the consolidated result.

    Examples:
        ``/analysis/scan-by-symbol?symbol=INFY&interval=day&from_date=2024-01-01&to_date=2024-06-30``
        ``/analysis/scan-by-symbol?symbol=NSE:RELIANCE&interval=15minute&from_date=2024-06-01&to_date=2024-06-05``
    """
    if ":" in symbol:
        exchange, tradingsymbol = symbol.split(":", 1)
    else:
        tradingsymbol = symbol

    token = await kite.resolve_instrument_token(tradingsymbol, exchange)
    start = datetime.combine(from_date, time.min)
    end = datetime.combine(to_date, time.max)
    candles = await kite.get_historical_data(token, start, end, interval.value)
    return analysis.scan(
        token,
        interval.value,
        candles,
        tradingsymbol=tradingsymbol.upper(),
        exchange=exchange.upper(),
        include_candles=include_candles,
    )
