"""Technical indicators analyzer.

Implements a suite of common indicators (EMA, SMA, MACD, RSI, Stochastic,
ATR, Bollinger Bands, VWAP, OBV) using pandas / numpy vectorised operations.
The analyzer returns both the full indicator series (for charting) and the most
recent scalar values (for quick signal evaluation).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.analysis.base import BaseAnalyzer


class TechnicalIndicatorsAnalyzer(BaseAnalyzer):
    """Compute a battery of technical indicators over an OHLCV frame.

    Args:
        ema_periods: Periods for exponential moving averages.
        sma_periods: Periods for simple moving averages.
        rsi_period: Lookback for RSI.
        macd_fast/macd_slow/macd_signal: MACD configuration.
        stoch_k/stoch_d: Stochastic oscillator configuration.
        atr_period: Lookback for Average True Range.
        bb_period/bb_std: Bollinger Bands configuration.
    """

    category = "indicators"
    min_candles = 2

    def __init__(
        self,
        *,
        ema_periods: tuple[int, ...] = (9, 21, 50),
        sma_periods: tuple[int, ...] = (20, 50, 200),
        rsi_period: int = 14,
        macd_fast: int = 12,
        macd_slow: int = 26,
        macd_signal: int = 9,
        stoch_k: int = 14,
        stoch_d: int = 3,
        atr_period: int = 14,
        bb_period: int = 20,
        bb_std: float = 2.0,
    ) -> None:
        super().__init__()
        self.ema_periods = ema_periods
        self.sma_periods = sma_periods
        self.rsi_period = rsi_period
        self.macd_fast = macd_fast
        self.macd_slow = macd_slow
        self.macd_signal = macd_signal
        self.stoch_k = stoch_k
        self.stoch_d = stoch_d
        self.atr_period = atr_period
        self.bb_period = bb_period
        self.bb_std = bb_std

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def analyze(self, df: pd.DataFrame) -> dict[str, Any]:
        """Compute all indicators and return the latest snapshot.

        Args:
            df: Validated OHLCV DataFrame.

        Returns:
            A dictionary keyed by indicator name. Moving averages expose their
            latest value; oscillators expose their component values.
        """
        df = self.validate(df)
        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]

        result: dict[str, Any] = {}

        for period in self.sma_periods:
            result[f"sma_{period}"] = _last(self.sma(close, period))
        for period in self.ema_periods:
            result[f"ema_{period}"] = _last(self.ema(close, period))

        result["rsi"] = _last(self.rsi(close, self.rsi_period))

        macd_line, signal_line, hist = self.macd(
            close, self.macd_fast, self.macd_slow, self.macd_signal
        )
        result["macd"] = {
            "macd": _last(macd_line),
            "signal": _last(signal_line),
            "histogram": _last(hist),
        }

        k, d = self.stochastic(high, low, close, self.stoch_k, self.stoch_d)
        result["stochastic"] = {"k": _last(k), "d": _last(d)}

        result["atr"] = _last(self.atr(high, low, close, self.atr_period))

        upper, mid, lower = self.bollinger_bands(close, self.bb_period, self.bb_std)
        result["bollinger_bands"] = {
            "upper": _last(upper),
            "middle": _last(mid),
            "lower": _last(lower),
        }

        result["vwap"] = _last(self.vwap(high, low, close, volume))
        result["obv"] = _last(self.obv(close, volume))

        return result

    # ------------------------------------------------------------------ #
    # Indicator implementations (static, individually testable)
    # ------------------------------------------------------------------ #

    @staticmethod
    def sma(series: pd.Series, period: int) -> pd.Series:
        """Simple Moving Average."""
        return series.rolling(window=period, min_periods=period).mean()

    @staticmethod
    def ema(series: pd.Series, period: int) -> pd.Series:
        """Exponential Moving Average."""
        return series.ewm(span=period, adjust=False, min_periods=period).mean()

    @classmethod
    def rsi(cls, series: pd.Series, period: int = 14) -> pd.Series:
        """Relative Strength Index using Wilder's smoothing."""
        delta = series.diff()
        gain = delta.clip(lower=0.0)
        loss = -delta.clip(upper=0.0)
        avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
        avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
        rs = avg_gain / avg_loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        # When average loss is zero, RSI is 100 by definition.
        rsi = rsi.where(avg_loss != 0.0, 100.0)
        return rsi

    @classmethod
    def macd(
        cls,
        series: pd.Series,
        fast: int = 12,
        slow: int = 26,
        signal: int = 9,
    ) -> tuple[pd.Series, pd.Series, pd.Series]:
        """Moving Average Convergence Divergence.

        Returns:
            Tuple of ``(macd_line, signal_line, histogram)``.
        """
        fast_ema = series.ewm(span=fast, adjust=False).mean()
        slow_ema = series.ewm(span=slow, adjust=False).mean()
        macd_line = fast_ema - slow_ema
        signal_line = macd_line.ewm(span=signal, adjust=False).mean()
        histogram = macd_line - signal_line
        return macd_line, signal_line, histogram

    @classmethod
    def stochastic(
        cls,
        high: pd.Series,
        low: pd.Series,
        close: pd.Series,
        k_period: int = 14,
        d_period: int = 3,
    ) -> tuple[pd.Series, pd.Series]:
        """Stochastic oscillator.

        Returns:
            Tuple of ``(%K, %D)`` series.
        """
        lowest = low.rolling(window=k_period, min_periods=k_period).min()
        highest = high.rolling(window=k_period, min_periods=k_period).max()
        denom = (highest - lowest).replace(0.0, np.nan)
        percent_k = 100.0 * (close - lowest) / denom
        percent_d = percent_k.rolling(window=d_period, min_periods=d_period).mean()
        return percent_k, percent_d

    @classmethod
    def atr(
        cls,
        high: pd.Series,
        low: pd.Series,
        close: pd.Series,
        period: int = 14,
    ) -> pd.Series:
        """Average True Range (Wilder's smoothing)."""
        prev_close = close.shift(1)
        true_range = pd.concat(
            [
                high - low,
                (high - prev_close).abs(),
                (low - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        return true_range.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()

    @classmethod
    def bollinger_bands(
        cls,
        series: pd.Series,
        period: int = 20,
        num_std: float = 2.0,
    ) -> tuple[pd.Series, pd.Series, pd.Series]:
        """Bollinger Bands.

        Returns:
            Tuple of ``(upper, middle, lower)`` bands.
        """
        middle = series.rolling(window=period, min_periods=period).mean()
        std = series.rolling(window=period, min_periods=period).std(ddof=0)
        upper = middle + num_std * std
        lower = middle - num_std * std
        return upper, middle, lower

    @staticmethod
    def vwap(
        high: pd.Series,
        low: pd.Series,
        close: pd.Series,
        volume: pd.Series,
    ) -> pd.Series:
        """Volume Weighted Average Price, reset at the start of each session.

        VWAP is an intraday benchmark, so the running sums restart every
        trading day. When the index is not a ``DatetimeIndex`` the whole
        series is treated as one session.
        """
        typical_price = (high + low + close) / 3.0
        pv = typical_price * volume
        if isinstance(close.index, pd.DatetimeIndex):
            session = close.index.normalize()
            cum_pv = pv.groupby(session).cumsum()
            cum_vol = volume.groupby(session).cumsum()
        else:
            cum_pv = pv.cumsum()
            cum_vol = volume.cumsum()
        return cum_pv / cum_vol.replace(0.0, np.nan)

    @staticmethod
    def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
        """On-Balance Volume."""
        direction = np.sign(close.diff().fillna(0.0))
        return (direction * volume).cumsum()


def _last(series: pd.Series) -> float | None:
    """Return the last non-null value of a series as a float, or ``None``."""
    if series is None or series.empty:
        return None
    value = series.iloc[-1]
    if pd.isna(value):
        return None
    return float(value)
