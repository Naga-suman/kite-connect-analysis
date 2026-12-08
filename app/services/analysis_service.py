"""Analysis orchestration service.

Coordinates the individual analyzers, converting raw candles into a normalised
DataFrame once and fanning the work out to each analyzer to produce a single
consolidated :class:`ScanResponse`.
"""

from __future__ import annotations

import pandas as pd

from app.analysis import (
    CandlestickPatternAnalyzer,
    ChartPatternAnalyzer,
    HarmonicPatternAnalyzer,
    TechnicalIndicatorsAnalyzer,
)
from app.analysis.base import BaseAnalyzer
from app.core.exceptions import InsufficientDataError
from app.core.logging import get_logger
from app.core.schemas import Candle, PatternSignal, ScanResponse

logger = get_logger(__name__)


class AnalysisService:
    """Run every analyzer over a candle series and consolidate the results."""

    def __init__(
        self,
        indicators: TechnicalIndicatorsAnalyzer | None = None,
        candlestick: CandlestickPatternAnalyzer | None = None,
        chart: ChartPatternAnalyzer | None = None,
        harmonic: HarmonicPatternAnalyzer | None = None,
    ) -> None:
        self.indicators = indicators or TechnicalIndicatorsAnalyzer()
        self.candlestick = candlestick or CandlestickPatternAnalyzer()
        self.chart = chart or ChartPatternAnalyzer()
        self.harmonic = harmonic or HarmonicPatternAnalyzer()

    @staticmethod
    def to_dataframe(candles: list[Candle]) -> pd.DataFrame:
        """Convert a list of candles into an OHLCV DataFrame indexed by time."""
        if not candles:
            raise InsufficientDataError("No candles supplied for analysis.")
        frame = pd.DataFrame([c.model_dump() for c in candles])
        frame = frame.set_index("timestamp").sort_index()
        return frame[["open", "high", "low", "close", "volume"]].astype(float)

    def scan(
        self,
        instrument_token: int,
        interval: str,
        candles: list[Candle],
        *,
        tradingsymbol: str | None = None,
        exchange: str | None = None,
        include_candles: bool = True,
    ) -> ScanResponse:
        """Produce a consolidated analysis payload for one instrument.

        Analyzers that cannot run due to insufficient data are skipped gracefully
        rather than failing the whole scan.

        Args:
            instrument_token: The instrument the candles belong to.
            interval: The candle interval label.
            candles: Chronological OHLCV candles.
            tradingsymbol: Optional symbol for display in the response.
            exchange: Optional exchange for display in the response.
            include_candles: Whether to echo the raw candles in the response.

        Returns:
            A fully populated :class:`ScanResponse`.
        """
        df = self.to_dataframe(candles)

        indicators = self._safe_dict(self.indicators, df)
        return ScanResponse(
            instrument_token=instrument_token,
            tradingsymbol=tradingsymbol,
            exchange=exchange,
            interval=interval,
            candle_count=len(candles),
            indicators=indicators,
            candlestick_patterns=self._safe_list(self.candlestick, df),
            chart_patterns=self._safe_list(self.chart, df),
            harmonic_patterns=self._safe_list(self.harmonic, df),
            candles=candles if include_candles else [],
        )

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _safe_dict(self, analyzer: BaseAnalyzer, df: pd.DataFrame) -> dict:
        try:
            return analyzer.analyze(df)
        except InsufficientDataError as exc:
            logger.warning("%s skipped: %s", analyzer.__class__.__name__, exc)
            return {}

    def _safe_list(self, analyzer: BaseAnalyzer, df: pd.DataFrame) -> list[PatternSignal]:
        try:
            return analyzer.analyze(df)
        except InsufficientDataError as exc:
            logger.warning("%s skipped: %s", analyzer.__class__.__name__, exc)
            return []
