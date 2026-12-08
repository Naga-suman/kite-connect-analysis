"""Candlestick pattern analyzer.

Detects single-, two-, and three-candle reversal / indecision patterns. Each
pattern is emitted as a :class:`PatternSignal` tagged with the index of the
candle at which it completes, so callers can align signals to the price series.
"""

from __future__ import annotations

import pandas as pd

from app.analysis.base import BaseAnalyzer
from app.core.schemas import PatternSignal


class CandlestickPatternAnalyzer(BaseAnalyzer):
    """Detect classical candlestick patterns.

    Args:
        doji_body_ratio: Max body/range ratio for a candle to be a Doji.
        shadow_ratio: Min shadow/body multiple for hammer / shooting star.
        lookback: Only scan the most recent ``lookback`` candles for efficiency.
    """

    category = "candlestick"
    min_candles = 3

    def __init__(
        self,
        *,
        doji_body_ratio: float = 0.1,
        shadow_ratio: float = 2.0,
        lookback: int = 100,
    ) -> None:
        super().__init__()
        self.doji_body_ratio = doji_body_ratio
        self.shadow_ratio = shadow_ratio
        self.lookback = lookback

    def analyze(self, df: pd.DataFrame) -> list[PatternSignal]:
        """Scan the frame and return all detected candlestick signals."""
        df = self.validate(df)
        window = df.iloc[-self.lookback :] if len(df) > self.lookback else df
        offset = len(df) - len(window)

        signals: list[PatternSignal] = []
        rows = window.reset_index(drop=True)

        for i in range(len(rows)):
            idx = offset + i
            signals.extend(self._single(rows, i, idx))
            if i >= 1:
                signals.extend(self._two(rows, i, idx))
            if i >= 2:
                signals.extend(self._three(rows, i, idx))
        return signals

    # ------------------------------------------------------------------ #
    # Candle geometry helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _body(row: pd.Series) -> float:
        return abs(row["close"] - row["open"])

    @staticmethod
    def _range(row: pd.Series) -> float:
        return max(row["high"] - row["low"], 1e-9)

    @staticmethod
    def _upper_shadow(row: pd.Series) -> float:
        return row["high"] - max(row["close"], row["open"])

    @staticmethod
    def _lower_shadow(row: pd.Series) -> float:
        return min(row["close"], row["open"]) - row["low"]

    @staticmethod
    def _is_bullish(row: pd.Series) -> bool:
        return row["close"] >= row["open"]

    # ------------------------------------------------------------------ #
    # Single-candle patterns
    # ------------------------------------------------------------------ #

    def _single(self, rows: pd.DataFrame, i: int, idx: int) -> list[PatternSignal]:
        row = rows.iloc[i]
        body = self._body(row)
        rng = self._range(row)
        upper = self._upper_shadow(row)
        lower = self._lower_shadow(row)
        out: list[PatternSignal] = []

        if body / rng <= self.doji_body_ratio:
            out.append(
                PatternSignal(
                    name="Doji",
                    category=self.category,
                    direction="neutral",
                    index=idx,
                    confidence=0.5,
                    details={"body_ratio": round(body / rng, 4)},
                )
            )

        if body > 0 and lower >= self.shadow_ratio * body and upper <= body:
            out.append(
                PatternSignal(
                    name="Hammer",
                    category=self.category,
                    direction="bullish",
                    index=idx,
                    confidence=0.6,
                    details={"lower_shadow": round(lower, 4)},
                )
            )

        if body > 0 and upper >= self.shadow_ratio * body and lower <= body:
            out.append(
                PatternSignal(
                    name="Shooting Star",
                    category=self.category,
                    direction="bearish",
                    index=idx,
                    confidence=0.6,
                    details={"upper_shadow": round(upper, 4)},
                )
            )
        return out

    # ------------------------------------------------------------------ #
    # Two-candle patterns
    # ------------------------------------------------------------------ #

    def _two(self, rows: pd.DataFrame, i: int, idx: int) -> list[PatternSignal]:
        prev = rows.iloc[i - 1]
        cur = rows.iloc[i]
        out: list[PatternSignal] = []

        cur_bull = self._is_bullish(cur)
        prev_bull = self._is_bullish(prev)

        # Bullish engulfing: prior red candle fully engulfed by current green.
        if (
            cur_bull
            and not prev_bull
            and cur["close"] >= prev["open"]
            and cur["open"] <= prev["close"]
            and self._body(cur) > self._body(prev)
        ):
            out.append(
                PatternSignal(
                    name="Bullish Engulfing",
                    category=self.category,
                    direction="bullish",
                    index=idx,
                    confidence=0.65,
                )
            )

        # Bearish engulfing: prior green candle fully engulfed by current red.
        if (
            not cur_bull
            and prev_bull
            and cur["open"] >= prev["close"]
            and cur["close"] <= prev["open"]
            and self._body(cur) > self._body(prev)
        ):
            out.append(
                PatternSignal(
                    name="Bearish Engulfing",
                    category=self.category,
                    direction="bearish",
                    index=idx,
                    confidence=0.65,
                )
            )
        return out

    # ------------------------------------------------------------------ #
    # Three-candle patterns
    # ------------------------------------------------------------------ #

    def _three(self, rows: pd.DataFrame, i: int, idx: int) -> list[PatternSignal]:
        first = rows.iloc[i - 2]
        middle = rows.iloc[i - 1]
        last = rows.iloc[i]
        out: list[PatternSignal] = []

        first_body = self._body(first)
        middle_body = self._body(middle)
        first_mid = (first["open"] + first["close"]) / 2.0

        # Morning Star: long bearish, small-bodied star, long bullish closing
        # above the midpoint of the first candle.
        if (
            not self._is_bullish(first)
            and first_body > 0
            and middle_body <= 0.5 * first_body
            and self._is_bullish(last)
            and last["close"] > first_mid
        ):
            out.append(
                PatternSignal(
                    name="Morning Star",
                    category=self.category,
                    direction="bullish",
                    index=idx,
                    confidence=0.7,
                    details={"star_body": round(middle_body, 4)},
                )
            )
        return out
