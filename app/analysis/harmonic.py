"""Harmonic pattern analyzer.

Extracts alternating swing pivots (X-A-B-C-D) from the price series and matches
their Fibonacci retracement / extension ratios against textbook definitions for
Gartley, Bat, and AB=CD harmonic patterns.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.signal import find_peaks

from app.analysis.base import BaseAnalyzer
from app.core.schemas import PatternSignal


class HarmonicPatternAnalyzer(BaseAnalyzer):
    """Detect Gartley, Bat, and AB=CD harmonic patterns.

    Args:
        tolerance: Absolute tolerance applied to Fibonacci ratio matching.
        distance: Minimum bars between adjacent pivots.
    """

    category = "harmonic"
    min_candles = 30

    #: Ratio templates. Each value is ``(target, tolerance_scale)``.
    _GARTLEY = {
        "AB_XA": (0.618, 1.0),
        "BC_AB": (0.5, 1.6),
        "CD_BC": (1.272, 1.4),
        "AD_XA": (0.786, 1.0),
    }
    _BAT = {
        "AB_XA": (0.5, 1.2),
        "BC_AB": (0.5, 1.6),
        "CD_BC": (1.618, 1.6),
        "AD_XA": (0.886, 1.0),
    }

    def __init__(self, *, tolerance: float = 0.05, distance: int = 3) -> None:
        super().__init__()
        self.tolerance = tolerance
        self.distance = distance

    def analyze(self, df: pd.DataFrame) -> list[PatternSignal]:
        """Return detected harmonic patterns for the most recent swings."""
        df = self.validate(df)
        pivots = self._swing_pivots(df)
        if len(pivots) < 4:
            return []

        signals: list[PatternSignal] = []
        # AB=CD needs the last 4 pivots (A-B-C-D).
        signals.extend(self._abcd(pivots[-4:]))
        # Gartley / Bat need the last 5 pivots (X-A-B-C-D).
        if len(pivots) >= 5:
            signals.extend(self._xabcd(pivots[-5:]))
        return signals

    # ------------------------------------------------------------------ #
    # Pivot extraction
    # ------------------------------------------------------------------ #

    def _swing_pivots(self, df: pd.DataFrame) -> list[tuple[int, float, str]]:
        """Return chronologically ordered alternating pivots.

        Returns:
            List of ``(index, price, kind)`` tuples where ``kind`` is ``"H"`` or
            ``"L"``. Consecutive same-kind pivots are collapsed to the more
            extreme one to guarantee strict high/low alternation.
        """
        high = df["high"].to_numpy(dtype=float)
        low = df["low"].to_numpy(dtype=float)
        prominence = max(float(np.mean(high - low)) * 0.5, 1e-9)

        peak_idx, _ = find_peaks(high, prominence=prominence, distance=self.distance)
        trough_idx, _ = find_peaks(-low, prominence=prominence, distance=self.distance)

        pivots = [(int(i), float(high[i]), "H") for i in peak_idx]
        pivots += [(int(i), float(low[i]), "L") for i in trough_idx]
        pivots.sort(key=lambda p: p[0])

        return self._collapse(pivots)

    @staticmethod
    def _collapse(pivots: list[tuple[int, float, str]]) -> list[tuple[int, float, str]]:
        """Collapse consecutive same-kind pivots into a single extreme pivot."""
        collapsed: list[tuple[int, float, str]] = []
        for piv in pivots:
            if collapsed and collapsed[-1][2] == piv[2]:
                prev = collapsed[-1]
                keep_new = (piv[2] == "H" and piv[1] > prev[1]) or (
                    piv[2] == "L" and piv[1] < prev[1]
                )
                if keep_new:
                    collapsed[-1] = piv
            else:
                collapsed.append(piv)
        return collapsed

    # ------------------------------------------------------------------ #
    # Ratio helpers
    # ------------------------------------------------------------------ #

    def _match(self, value: float, target: float, scale: float) -> bool:
        return abs(value - target) <= self.tolerance * scale

    @staticmethod
    def _leg(a: tuple[int, float, str], b: tuple[int, float, str]) -> float:
        return abs(b[1] - a[1])

    # ------------------------------------------------------------------ #
    # Pattern matchers
    # ------------------------------------------------------------------ #

    def _abcd(self, pts: list[tuple[int, float, str]]) -> list[PatternSignal]:
        if len(pts) < 4:
            return []
        a, b, c, d = pts[-4:]
        ab = self._leg(a, b)
        bc = self._leg(b, c)
        cd = self._leg(c, d)
        if ab == 0 or bc == 0:
            return []

        bc_ab = bc / ab
        cd_bc = cd / bc
        # Classic AB=CD: BC retraces 0.618-0.786 of AB; CD extends 1.27-1.618 of BC.
        if 0.55 <= bc_ab <= 0.85 and 1.2 <= cd_bc <= 1.7 and self._match(cd / ab, 1.0, 3.0):
            direction = "bullish" if d[2] == "L" else "bearish"
            return [
                PatternSignal(
                    name="AB=CD",
                    category=self.category,
                    direction=direction,
                    index=d[0],
                    confidence=0.6,
                    details={"BC/AB": round(bc_ab, 3), "CD/BC": round(cd_bc, 3)},
                )
            ]
        return []

    def _xabcd(self, pts: list[tuple[int, float, str]]) -> list[PatternSignal]:
        if len(pts) < 5:
            return []
        x, a, b, c, d = pts[-5:]
        xa = self._leg(x, a)
        ab = self._leg(a, b)
        bc = self._leg(b, c)
        cd = self._leg(c, d)
        ad = self._leg(a, d)
        if min(xa, ab, bc) == 0:
            return []

        ratios = {
            "AB_XA": ab / xa,
            "BC_AB": bc / ab,
            "CD_BC": cd / bc,
            "AD_XA": ad / xa,
        }

        out: list[PatternSignal] = []
        for name, template in (("Gartley", self._GARTLEY), ("Bat", self._BAT)):
            if all(
                self._match(ratios[key], target, scale)
                for key, (target, scale) in template.items()
            ):
                direction = "bullish" if d[2] == "L" else "bearish"
                out.append(
                    PatternSignal(
                        name=name,
                        category=self.category,
                        direction=direction,
                        index=d[0],
                        confidence=0.65,
                        details={k: round(v, 3) for k, v in ratios.items()},
                    )
                )
        return out
