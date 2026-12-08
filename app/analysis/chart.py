"""Chart pattern analyzer.

Uses :func:`scipy.signal.find_peaks` to extract swing highs (peaks) and swing
lows (troughs), then applies geometric heuristics to detect Double Top / Bottom,
Ascending / Descending / Symmetrical Triangles, and Bull Flags.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.signal import find_peaks

from app.analysis.base import BaseAnalyzer
from app.core.schemas import PatternSignal


class ChartPatternAnalyzer(BaseAnalyzer):
    """Detect price-action chart patterns from swing pivots.

    Args:
        prominence_atr_mult: Peak prominence expressed as a multiple of a rough
            ATR estimate, making detection scale-invariant across instruments.
        distance: Minimum number of bars between adjacent pivots.
        tolerance: Relative tolerance for "equal" price comparisons.
    """

    category = "chart"
    min_candles = 20

    def __init__(
        self,
        *,
        prominence_atr_mult: float = 0.5,
        distance: int = 3,
        tolerance: float = 0.02,
    ) -> None:
        super().__init__()
        self.prominence_atr_mult = prominence_atr_mult
        self.distance = distance
        self.tolerance = tolerance

    def analyze(self, df: pd.DataFrame) -> list[PatternSignal]:
        """Return all detected chart patterns for the supplied frame."""
        df = self.validate(df)
        high = df["high"].to_numpy(dtype=float)
        low = df["low"].to_numpy(dtype=float)
        close = df["close"].to_numpy(dtype=float)

        prominence = self._prominence(high, low)
        peak_idx, _ = find_peaks(high, prominence=prominence, distance=self.distance)
        trough_idx, _ = find_peaks(-low, prominence=prominence, distance=self.distance)

        signals: list[PatternSignal] = []
        signals.extend(self._double_top(high, peak_idx))
        signals.extend(self._double_bottom(low, trough_idx))
        signals.extend(self._triangle(high, low, peak_idx, trough_idx))
        signals.extend(self._bull_flag(close, peak_idx, trough_idx))
        return signals

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _prominence(self, high: np.ndarray, low: np.ndarray) -> float:
        """Estimate a sensible peak prominence from average bar range."""
        avg_range = float(np.mean(high - low)) if len(high) else 0.0
        return max(avg_range * self.prominence_atr_mult, 1e-9)

    def _close(self, a: float, b: float) -> bool:
        """Whether two prices are within ``tolerance`` of each other."""
        denom = max(abs(a), abs(b), 1e-9)
        return abs(a - b) / denom <= self.tolerance

    @staticmethod
    def _slope(idx: np.ndarray, values: np.ndarray) -> float:
        """Least-squares slope of ``values`` against ``idx``."""
        if len(idx) < 2:
            return 0.0
        return float(np.polyfit(idx.astype(float), values.astype(float), 1)[0])

    # ------------------------------------------------------------------ #
    # Patterns
    # ------------------------------------------------------------------ #

    def _double_top(self, high: np.ndarray, peaks: np.ndarray) -> list[PatternSignal]:
        out: list[PatternSignal] = []
        for a, b in zip(peaks[-4:], peaks[-3:], strict=False):
            if a == b:
                continue
            if self._close(high[a], high[b]):
                out.append(
                    PatternSignal(
                        name="Double Top",
                        category=self.category,
                        direction="bearish",
                        index=int(b),
                        confidence=0.6,
                        details={"peaks": [int(a), int(b)], "level": round(float(high[b]), 4)},
                    )
                )
        return out

    def _double_bottom(self, low: np.ndarray, troughs: np.ndarray) -> list[PatternSignal]:
        out: list[PatternSignal] = []
        for a, b in zip(troughs[-4:], troughs[-3:], strict=False):
            if a == b:
                continue
            if self._close(low[a], low[b]):
                out.append(
                    PatternSignal(
                        name="Double Bottom",
                        category=self.category,
                        direction="bullish",
                        index=int(b),
                        confidence=0.6,
                        details={"troughs": [int(a), int(b)], "level": round(float(low[b]), 4)},
                    )
                )
        return out

    def _triangle(
        self,
        high: np.ndarray,
        low: np.ndarray,
        peaks: np.ndarray,
        troughs: np.ndarray,
    ) -> list[PatternSignal]:
        if len(peaks) < 2 or len(troughs) < 2:
            return []

        top_slope = self._slope(peaks[-3:], high[peaks[-3:]])
        bottom_slope = self._slope(troughs[-3:], low[troughs[-3:]])
        rng = float(np.mean(high - low)) or 1.0
        flat = rng * 0.02  # slope magnitude considered "flat"

        name: str | None = None
        direction = "neutral"
        if bottom_slope > flat and abs(top_slope) <= flat:
            name, direction = "Ascending Triangle", "bullish"
        elif top_slope < -flat and abs(bottom_slope) <= flat:
            name, direction = "Descending Triangle", "bearish"
        elif top_slope < -flat and bottom_slope > flat:
            name, direction = "Symmetrical Triangle", "neutral"

        if name is None:
            return []
        return [
            PatternSignal(
                name=name,
                category=self.category,
                direction=direction,
                index=int(max(peaks[-1], troughs[-1])),
                confidence=0.55,
                details={
                    "top_slope": round(top_slope, 6),
                    "bottom_slope": round(bottom_slope, 6),
                },
            )
        ]

    def _bull_flag(
        self,
        close: np.ndarray,
        peaks: np.ndarray,
        troughs: np.ndarray,
    ) -> list[PatternSignal]:
        """Detect a bull flag: a strong pole followed by a mild down-drift."""
        if len(close) < 12 or len(peaks) == 0:
            return []

        pole_end = int(peaks[-1])
        pole_start = max(0, pole_end - 8)
        if pole_end <= pole_start:
            return []

        pole_gain = (close[pole_end] - close[pole_start]) / max(abs(close[pole_start]), 1e-9)
        consol = close[pole_end:]
        if len(consol) < 3 or pole_gain < 0.03:
            return []

        consol_slope = self._slope(np.arange(len(consol)), consol)
        consol_range = float(np.max(consol) - np.min(consol))
        pole_range = float(close[pole_end] - close[pole_start])

        # Flag: gentle downward/sideways drift that retraces only part of pole.
        if consol_slope <= 0 and consol_range <= 0.5 * max(pole_range, 1e-9):
            return [
                PatternSignal(
                    name="Bull Flag",
                    category=self.category,
                    direction="bullish",
                    index=len(close) - 1,
                    confidence=0.55,
                    details={
                        "pole_gain": round(float(pole_gain), 4),
                        "consolidation_slope": round(consol_slope, 6),
                    },
                )
            ]
        return []
