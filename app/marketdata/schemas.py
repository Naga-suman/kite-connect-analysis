"""Request and response models for ``/api/v1/market-data``."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

StoredInterval = Literal["minute", "day"]


class WatchlistAdd(BaseModel):
    """Instruments to add, by ``EXCHANGE:SYMBOL`` and/or instrument token."""

    symbols: list[str] = Field(default_factory=list, examples=[["NSE:INFY", "NSE:RELIANCE"]])
    instrument_tokens: list[int] = Field(default_factory=list)
    live: bool = Field(default=True, description="Stream ticks and build live 1-minute candles.")

    @model_validator(mode="after")
    def _not_empty(self) -> WatchlistAdd:
        if not self.symbols and not self.instrument_tokens:
            raise ValueError("give symbols or instrument_tokens")
        return self


class WatchlistItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    instrument_token: int
    exchange: str
    tradingsymbol: str
    live: bool
    created_at: datetime | None = None


class BackfillRequest(BaseModel):
    """Download history into the store. Give ``instrument_token`` or ``symbol``."""

    instrument_token: int | None = None
    symbol: str | None = Field(default=None, examples=["NSE:INFY"])
    interval: StoredInterval = "minute"
    from_date: date
    to_date: date
    priority: int = Field(default=10, ge=0, le=100, description="Higher runs first.")
    force: bool = Field(default=False, description="Re-download days that are already covered.")

    @model_validator(mode="after")
    def _check(self) -> BackfillRequest:
        if self.instrument_token is None and not self.symbol:
            raise ValueError("give instrument_token or symbol")
        if self.to_date < self.from_date:
            raise ValueError("to_date is before from_date")
        return self


class BackfillJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    instrument_token: int
    interval: str
    from_date: date
    to_date: date
    priority: int
    status: str
    requested_by: str
    force: bool
    chunks_total: int
    chunks_done: int
    rows_written: int
    error: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class CoverageOut(BaseModel):
    instrument_token: int
    interval: StoredInterval
    from_date: date | None = None
    to_date: date | None = None


class StoredCandle(BaseModel):
    ts: datetime | date
    open: float
    high: float
    low: float
    close: float
    volume: int
    oi: int | None = None
    source: str | None = None


class FeedStatus(BaseModel):
    enabled: bool
    running: bool
    connected: bool
    instruments: int
    started_at: datetime | None = None
    last_tick_at: datetime | None = None
    candles_written: int
    pending_writes: int
    last_error: str | None = None
    backfill_job_running: int | None = None
    backfill_waiting_for_login: bool = False
