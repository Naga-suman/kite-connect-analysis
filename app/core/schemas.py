"""Shared Pydantic v2 schemas used across services and the API layer.

These models form the typed contract between the Kite service, the analysis
engine, and the FastAPI endpoints.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- #
# Market data
# --------------------------------------------------------------------------- #


class Candle(BaseModel):
    """A single OHLCV candle."""

    model_config = ConfigDict(populate_by_name=True)

    timestamp: datetime = Field(..., description="Candle open time.")
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class Interval(str, Enum):
    """Supported Kite historical candle intervals."""

    MINUTE = "minute"
    MINUTE_3 = "3minute"
    MINUTE_5 = "5minute"
    MINUTE_10 = "10minute"
    MINUTE_15 = "15minute"
    MINUTE_30 = "30minute"
    MINUTE_60 = "60minute"
    DAY = "day"


# --------------------------------------------------------------------------- #
# Authentication
# --------------------------------------------------------------------------- #


class LoginUrlResponse(BaseModel):
    """Response containing the Kite Connect login URL."""

    login_url: str = Field(..., description="URL to redirect the user to for login.")


class SessionRequest(BaseModel):
    """Request body to exchange a request token for an access token."""

    request_token: str = Field(..., description="Request token returned by Kite after login.")


class SessionResponse(BaseModel):
    """Response after a successful session exchange."""

    user_id: str
    user_name: str | None = None
    access_token: str
    login_time: datetime | None = None


# --------------------------------------------------------------------------- #
# Orders & portfolio
# --------------------------------------------------------------------------- #


class TransactionType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderVariety(str, Enum):
    REGULAR = "regular"
    AMO = "amo"
    CO = "co"
    ICEBERG = "iceberg"


class ProductType(str, Enum):
    MIS = "MIS"  # Intraday
    CNC = "CNC"  # Delivery
    NRML = "NRML"  # Normal / carry-forward


class OrderKind(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    SL = "SL"
    SL_M = "SL-M"


class Validity(str, Enum):
    DAY = "DAY"
    IOC = "IOC"
    TTL = "TTL"


class PlaceOrderRequest(BaseModel):
    """Validated payload for placing an order.

    Defaults target intraday (MIS) market orders, matching the primary use case,
    while remaining flexible for limit and stop-loss orders.
    """

    exchange: str = Field(default="NSE", description="Exchange, e.g. NSE/BSE/NFO.")
    tradingsymbol: str = Field(..., description="Trading symbol, e.g. 'INFY'.")
    transaction_type: TransactionType
    quantity: int = Field(..., gt=0)
    product: ProductType = Field(default=ProductType.MIS)
    order_type: OrderKind = Field(default=OrderKind.MARKET)
    variety: OrderVariety = Field(default=OrderVariety.REGULAR)
    price: float | None = Field(default=None, ge=0, description="Required for LIMIT orders.")
    trigger_price: float | None = Field(
        default=None, ge=0, description="Required for SL / SL-M orders."
    )
    validity: Validity | None = Field(default=None)
    validity_ttl: int | None = Field(default=None, ge=1, description="Minutes for TTL validity.")
    disclosed_quantity: int | None = Field(default=None, ge=0)
    iceberg_legs: int | None = Field(default=None, ge=2, le=10)
    iceberg_quantity: int | None = Field(default=None, ge=1)
    market_protection: float | None = Field(default=None)
    tag: str | None = Field(default=None, max_length=20)


class ModifyOrderRequest(BaseModel):
    """Payload for modifying an open / pending order."""

    quantity: int | None = Field(default=None, gt=0)
    price: float | None = Field(default=None, ge=0)
    order_type: OrderKind | None = Field(default=None)
    trigger_price: float | None = Field(default=None, ge=0)
    validity: Validity | None = Field(default=None)
    disclosed_quantity: int | None = Field(default=None, ge=0)


class PlaceOrderResponse(BaseModel):
    """Response returned after submitting / modifying / cancelling an order."""

    order_id: str


class ConvertPositionRequest(BaseModel):
    """Payload for converting a position's margin product."""

    exchange: str
    tradingsymbol: str
    transaction_type: TransactionType
    position_type: str = Field(default="day", description="'day' or 'overnight'.")
    quantity: int = Field(..., gt=0)
    old_product: ProductType
    new_product: ProductType


class Position(BaseModel):
    """A single trading position (net or day)."""

    model_config = ConfigDict(extra="allow")

    tradingsymbol: str
    exchange: str
    product: str
    quantity: int
    average_price: float
    last_price: float
    pnl: float


class Holding(BaseModel):
    """A single equity holding."""

    model_config = ConfigDict(extra="allow")

    tradingsymbol: str
    exchange: str
    quantity: int
    average_price: float
    last_price: float
    pnl: float


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #


class PatternSignal(BaseModel):
    """A detected pattern with metadata and confidence."""

    name: str = Field(..., description="Pattern name, e.g. 'Bullish Engulfing'.")
    category: str = Field(..., description="Analyzer category, e.g. 'candlestick'.")
    direction: str = Field(default="neutral", description="bullish | bearish | neutral.")
    index: int | None = Field(default=None, description="Candle index where detected.")
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    details: dict[str, Any] = Field(default_factory=dict)


class ScanResponse(BaseModel):
    """Consolidated analysis payload for a single instrument."""

    instrument_token: int
    tradingsymbol: str | None = None
    exchange: str | None = None
    interval: str
    candle_count: int
    indicators: dict[str, Any]
    candlestick_patterns: list[PatternSignal]
    chart_patterns: list[PatternSignal]
    harmonic_patterns: list[PatternSignal]
    candles: list[Candle]


# --------------------------------------------------------------------------- #
# GTT (Good-Till-Triggered)
# --------------------------------------------------------------------------- #


class GTTType(str, Enum):
    SINGLE = "single"
    OCO = "two-leg"


class GTTLeg(BaseModel):
    """A single order leg attached to a GTT trigger."""

    transaction_type: TransactionType
    quantity: int = Field(..., gt=0)
    price: float = Field(..., ge=0)
    order_type: OrderKind = Field(default=OrderKind.LIMIT)
    product: ProductType = Field(default=ProductType.CNC)


class PlaceGTTRequest(BaseModel):
    """Payload for creating a GTT trigger."""

    trigger_type: GTTType = Field(default=GTTType.SINGLE)
    tradingsymbol: str
    exchange: str = Field(default="NSE")
    trigger_values: list[float] = Field(..., min_length=1, max_length=2)
    last_price: float = Field(..., gt=0)
    orders: list[GTTLeg] = Field(..., min_length=1, max_length=2)


class ModifyGTTRequest(PlaceGTTRequest):
    """Payload for modifying an existing GTT trigger (same shape as create)."""


class GTTResponse(BaseModel):
    """Response after creating / modifying / deleting a GTT."""

    trigger_id: int


# --------------------------------------------------------------------------- #
# Alerts
# --------------------------------------------------------------------------- #


class AlertType(str, Enum):
    SIMPLE = "simple"
    ATO = "ato"  # Alert-triggered order


class AlertOperator(str, Enum):
    LE = "<="
    GE = ">="
    LT = "<"
    GT = ">"
    EQ = "=="


class CreateAlertRequest(BaseModel):
    """Payload for creating a price / expression alert."""

    name: str = Field(..., max_length=250)
    type: AlertType = Field(default=AlertType.SIMPLE)
    lhs_exchange: str
    lhs_tradingsymbol: str
    lhs_attribute: str = Field(default="LastTradedPrice")
    operator: AlertOperator
    rhs_type: str = Field(default="constant", description="'constant' or 'instrument'.")
    rhs_constant: float | None = Field(default=None)
    rhs_exchange: str | None = Field(default=None)
    rhs_tradingsymbol: str | None = Field(default=None)
    rhs_attribute: str | None = Field(default=None)


class ModifyAlertRequest(CreateAlertRequest):
    """Payload for modifying an existing alert (same shape as create)."""


# --------------------------------------------------------------------------- #
# Mutual funds
# --------------------------------------------------------------------------- #


class PlaceMFOrderRequest(BaseModel):
    """Payload for a mutual fund buy/sell order."""

    tradingsymbol: str
    transaction_type: TransactionType
    quantity: float | None = Field(default=None, description="Units (for redemption).")
    amount: float | None = Field(default=None, description="Amount (for purchase).")
    tag: str | None = Field(default=None, max_length=20)


class PlaceMFSIPRequest(BaseModel):
    """Payload for creating a mutual fund SIP."""

    tradingsymbol: str
    amount: float = Field(..., gt=0)
    instalments: int = Field(..., description="-1 for ongoing until cancelled.")
    frequency: str = Field(default="monthly", description="weekly / monthly / quarterly.")
    initial_amount: float | None = Field(default=None)
    instalment_day: int | None = Field(default=None, ge=1, le=28)
    tag: str | None = Field(default=None, max_length=20)


class ModifyMFSIPRequest(BaseModel):
    """Payload for modifying an existing SIP."""

    amount: float | None = Field(default=None, gt=0)
    status: str | None = Field(default=None, description="'active' or 'paused'.")
    instalments: int | None = Field(default=None)
    frequency: str | None = Field(default=None)
    instalment_day: int | None = Field(default=None, ge=1, le=28)


class MFOrderResponse(BaseModel):
    order_id: str


class MFSIPResponse(BaseModel):
    sip_id: str


# --------------------------------------------------------------------------- #
# Margin & charge calculators
# --------------------------------------------------------------------------- #


class MarginOrderParam(BaseModel):
    """A single order used for margin / charge calculation."""

    model_config = ConfigDict(extra="allow")

    exchange: str
    tradingsymbol: str
    transaction_type: TransactionType
    variety: OrderVariety = Field(default=OrderVariety.REGULAR)
    product: ProductType
    order_type: OrderKind
    quantity: int = Field(..., gt=0)
    price: float = Field(default=0.0, ge=0)
    trigger_price: float = Field(default=0.0, ge=0)


# --------------------------------------------------------------------------- #
# Ledger (orders stored in PostgreSQL)
# --------------------------------------------------------------------------- #


class OrderChargesOut(BaseModel):
    """Charges for the filled part of an order (rupees)."""

    model_config = ConfigDict(from_attributes=True)

    quantity: int
    brokerage: float
    transaction_tax: float = Field(description="STT (equity) or CTT (commodity).")
    transaction_tax_type: str | None = None
    exchange_turnover_charge: float
    sebi_turnover_charge: float
    stamp_duty: float
    gst: float
    total: float
    calculated_at: datetime


class OrderPnlOut(BaseModel):
    """Realised P&L of one order, FIFO-matched within its position."""

    model_config = ConfigDict(from_attributes=True)

    filled_quantity: int
    closed_quantity: int = Field(description="Quantity that closed earlier lots.")
    opened_quantity: int = Field(description="Quantity that opened or added to the position.")
    unmatched_quantity: int = Field(description="CNC sells with no recorded buy.")
    avg_entry_price: float | None = None
    exit_price: float | None = None
    gross_pnl: float
    charges: float = Field(description="This order's and the matched entries' charges.")
    net_pnl: float
    position_after: int = Field(description="Signed position after this order.")
    charges_complete: bool
    computed_at: datetime


class OrderEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_source: str
    status: str
    status_message: str | None = None
    filled_quantity: int | None = None
    average_price: float | None = None
    event_time: datetime | None = None
    data: dict[str, Any] | None = None
    created_at: datetime


class TradeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    trade_id: str
    order_id: str | None = None
    exchange: str | None = None
    tradingsymbol: str | None = None
    transaction_type: str | None = None
    product: str | None = None
    quantity: int
    price: float
    fill_timestamp: datetime | None = None
    exchange_timestamp: datetime | None = None


class LedgerOrderOut(BaseModel):
    """An order as stored in the ledger, with its charges and P&L."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ledger id (exists even when Kite gave no order_id).")
    order_id: str | None = None
    parent_order_id: str | None = None
    exchange_order_id: str | None = None
    client_tag: str | None = None
    source: str = Field(description="'api' = placed via this service, 'external' = found in Kite.")
    variety: str | None = None
    exchange: str | None = None
    tradingsymbol: str | None = None
    instrument_token: int | None = None
    transaction_type: str | None = None
    product: str | None = None
    order_type: str | None = None
    validity: str | None = None
    quantity: int | None = None
    price: float | None = None
    trigger_price: float | None = None
    status: str
    status_message: str | None = None
    filled_quantity: int
    pending_quantity: int
    cancelled_quantity: int
    average_price: float | None = None
    order_timestamp: datetime | None = None
    exchange_timestamp: datetime | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime
    charges: OrderChargesOut | None = None
    pnl: OrderPnlOut | None = None


class BookOrderOut(LedgerOrderOut):
    """A ledger order plus what its still-open part is worth now."""

    open_quantity: int = Field(default=0, description="Part of this order that is still held.")
    last_price: float | None = None
    unrealised_pnl: float | None = Field(
        default=None, description="Live P&L of the open part, before charges."
    )
    exit_missing: bool = Field(
        default=False,
        description="Intraday order of an earlier day with no recorded exit (tracking was down).",
    )


class BookSummary(BaseModel):
    """Totals over every order in the response."""

    orders: int
    completed: int
    failed: int = Field(description="Rejected by Kite or the exchange, or never accepted.")
    winners: int
    losers: int
    gross_pnl: float
    charges_on_closed: float
    net_pnl: float = Field(description="Realised, after the charges of both legs.")
    unrealised_pnl: float | None = Field(description="None when a live price is missing.")
    charges_paid: float = Field(description="Own charges of every order listed.")


class TrackingStatus(BaseModel):
    enabled: bool
    last_sync_at: datetime | None = None
    error: str | None = None


class OrderBookOut(BaseModel):
    from_date: date
    to_date: date
    truncated: bool = Field(description="More orders matched than were returned.")
    price_error: str | None = None
    tracking: TrackingStatus
    summary: BookSummary
    orders: list[BookOrderOut]


class LedgerOrderDetail(LedgerOrderOut):
    """Everything known about one order."""

    request_payload: dict[str, Any] | None = None
    kite_data: dict[str, Any] | None = None
    events: list[OrderEventOut] = Field(default_factory=list)
    trades: list[TradeOut] = Field(default_factory=list)


class SyncSummaryOut(BaseModel):
    orders_seen: int
    orders_created: int
    orders_updated: int
    trades_saved: int
    charges_calculated: int
    positions_repriced: int
    warnings: list[str]


class PnlLine(BaseModel):
    """One closing order in a P&L report."""

    id: int
    order_id: str | None
    tradingsymbol: str | None
    exchange: str | None
    product: str | None
    transaction_type: str | None
    closed_at: datetime | None
    closed_quantity: int
    unmatched_quantity: int
    avg_entry_price: float | None
    exit_price: float | None
    gross_pnl: float
    charges: float
    net_pnl: float
    charges_complete: bool


class PnlReport(BaseModel):
    """Realised P&L over a date range (IST trading days)."""

    from_date: date
    to_date: date
    trades_closed: int
    winners: int
    losers: int
    gross_pnl: float
    charges_on_closed: float = Field(description="Charges of the closed round trips.")
    net_pnl: float
    all_charges_paid: float = Field(
        description="Every order's charges in the range, including still-open entries."
    )
    lines: list[PnlLine]


class InstrumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    instrument_token: int
    exchange_token: int | None = None
    tradingsymbol: str
    name: str | None = None
    exchange: str
    segment: str | None = None
    instrument_type: str | None = None
    expiry: date | None = None
    strike: float | None = None
    tick_size: float | None = None
    lot_size: int | None = None
    last_price: float | None = None
    is_active: bool
    last_synced_at: datetime | None = None
