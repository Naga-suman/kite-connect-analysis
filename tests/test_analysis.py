"""Smoke tests for the analysis engine and indicator correctness."""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app.analysis import (
    CandlestickPatternAnalyzer,
    ChartPatternAnalyzer,
    HarmonicPatternAnalyzer,
    TechnicalIndicatorsAnalyzer,
)
from app.core.schemas import Candle
from app.services.analysis_service import AnalysisService


def _synthetic_candles(n: int = 200, seed: int = 7) -> list[Candle]:
    rng = np.random.default_rng(seed)
    price = 100.0 + np.cumsum(rng.normal(0, 1, n))
    start = datetime(2024, 1, 1)
    candles: list[Candle] = []
    for i in range(n):
        base = float(price[i])
        high = base + abs(rng.normal(0, 1))
        low = base - abs(rng.normal(0, 1))
        open_ = float(rng.uniform(low, high))
        close = float(rng.uniform(low, high))
        candles.append(
            Candle(
                timestamp=start + timedelta(days=i),
                open=open_,
                high=max(high, open_, close),
                low=min(low, open_, close),
                close=close,
                volume=float(rng.integers(1_000, 10_000)),
            )
        )
    return candles


@pytest.fixture
def df() -> pd.DataFrame:
    return AnalysisService.to_dataframe(_synthetic_candles())


def test_sma_matches_manual():
    series = pd.Series([1, 2, 3, 4, 5], dtype=float)
    result = TechnicalIndicatorsAnalyzer.sma(series, 3)
    assert result.iloc[-1] == pytest.approx(4.0)


def test_rsi_bounds(df: pd.DataFrame):
    rsi = TechnicalIndicatorsAnalyzer.rsi(df["close"], 14).dropna()
    assert ((rsi >= 0) & (rsi <= 100)).all()


def test_indicators_snapshot(df: pd.DataFrame):
    result = TechnicalIndicatorsAnalyzer().analyze(df)
    for key in ("rsi", "macd", "stochastic", "atr", "bollinger_bands", "vwap", "obv"):
        assert key in result
    assert set(result["macd"]) == {"macd", "signal", "histogram"}


def test_pattern_analyzers_return_lists(df: pd.DataFrame):
    assert isinstance(CandlestickPatternAnalyzer().analyze(df), list)
    assert isinstance(ChartPatternAnalyzer().analyze(df), list)
    assert isinstance(HarmonicPatternAnalyzer().analyze(df), list)


def test_scan_consolidation():
    candles = _synthetic_candles()
    response = AnalysisService().scan(12345, "day", candles)
    assert response.instrument_token == 12345
    assert response.candle_count == len(candles)
    assert response.indicators
    assert response.candles


def test_bullish_engulfing_detected():
    start = datetime(2024, 1, 1)
    d1 = start + timedelta(days=1)
    d2 = start + timedelta(days=2)
    candles = [
        Candle(timestamp=start, open=105, high=106, low=99, close=100, volume=1),
        Candle(timestamp=d1, open=99, high=112, low=98, close=110, volume=1),
        Candle(timestamp=d2, open=110, high=111, low=108, close=109, volume=1),
    ]
    signals = CandlestickPatternAnalyzer().analyze(AnalysisService.to_dataframe(candles))
    assert any(s.name == "Bullish Engulfing" for s in signals)


def test_vwap_resets_each_session():
    idx = pd.DatetimeIndex(
        ["2024-01-01 09:15", "2024-01-01 09:16", "2024-01-02 09:15", "2024-01-02 09:16"]
    )
    high = pd.Series([11.0, 21.0, 101.0, 201.0], index=idx)
    low = pd.Series([9.0, 19.0, 99.0, 199.0], index=idx)
    close = pd.Series([10.0, 20.0, 100.0, 200.0], index=idx)
    volume = pd.Series([1.0, 1.0, 1.0, 3.0], index=idx)

    vwap = TechnicalIndicatorsAnalyzer.vwap(high, low, close, volume)

    assert vwap.iloc[1] == pytest.approx(15.0)
    # First candle of day two must ignore day one entirely.
    assert vwap.iloc[2] == pytest.approx(100.0)
    assert vwap.iloc[3] == pytest.approx((100.0 * 1 + 200.0 * 3) / 4)
