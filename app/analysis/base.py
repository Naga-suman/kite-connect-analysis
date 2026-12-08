"""Abstract base class for all analysis engines.

Every analyzer consumes a normalised OHLCV :class:`pandas.DataFrame` and returns
structured results. Concrete analyzers implement :meth:`analyze` and may override
:attr:`min_candles` to declare their minimum data requirement.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import pandas as pd

from app.core.exceptions import InsufficientDataError
from app.core.logging import get_logger

REQUIRED_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close", "volume")


class BaseAnalyzer(ABC):
    """Abstract base for technical / pattern analyzers.

    Subclasses must define :attr:`category` and implement :meth:`analyze`.

    Attributes:
        category: Short identifier for the analyzer family (e.g. ``"indicators"``).
        min_candles: Minimum number of candles required to run the analysis.
    """

    category: str = "base"
    min_candles: int = 1

    def __init__(self) -> None:
        self.logger = get_logger(self.__class__.__module__)

    @abstractmethod
    def analyze(self, df: pd.DataFrame) -> Any:
        """Run the analysis over the supplied OHLCV frame.

        Args:
            df: A validated OHLCV DataFrame indexed by timestamp.

        Returns:
            Analyzer-specific results (indicator dict or list of pattern signals).
        """
        raise NotImplementedError

    def validate(self, df: pd.DataFrame) -> pd.DataFrame:
        """Validate and return the input frame, raising on bad or short data.

        Args:
            df: Candidate OHLCV DataFrame.

        Returns:
            The validated DataFrame.

        Raises:
            InsufficientDataError: If required columns are missing or there are
                fewer rows than :attr:`min_candles`.
        """
        missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
        if missing:
            raise InsufficientDataError(
                f"{self.__class__.__name__} missing columns: {', '.join(missing)}"
            )
        if len(df) < self.min_candles:
            raise InsufficientDataError(
                f"{self.__class__.__name__} requires >= {self.min_candles} candles, "
                f"got {len(df)}."
            )
        return df
