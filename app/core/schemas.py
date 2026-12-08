"""Shared Pydantic v2 schemas used across services and the API layer.

These models form the typed contract between the Kite service, the analysis
engine, and the FastAPI endpoints.
"""

from __future__ import annotations

from datetime import datetime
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
