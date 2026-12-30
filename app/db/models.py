"""ORM models: instrument master, order ledger, fills, charges and P&L.

Table overview
--------------
``instruments``    Our own copy of Kite's instrument master, refreshed on demand.
``orders``         One row per order: every order this service places (even ones
                   Kite rejects) plus any order found in the Kite order book.
``order_events``   Every status change of an order, oldest first: the audit trail.
``trades``         Exchange fills. One order can fill in several trades.
``order_charges``  Brokerage, STT, exchange fees, GST, stamp duty for a filled
                   order, as calculated by Kite's contract-note API.
``order_pnl``      Realised profit or loss per filled order (FIFO matching),
                   with the charges of both legs taken off.
``kite_sessions``  The Kite login (encrypted access token), kept across restarts.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, BigIntPK, JSONType, Money

Timestamp = DateTime(timezone=True)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now(), onupdate=func.now()
    )


# --------------------------------------------------------------------------- #
# Instrument master
# --------------------------------------------------------------------------- #


class Instrument(TimestampMixin, Base):
    """One tradable instrument, keyed by Kite's ``instrument_token``."""

    __tablename__ = "instruments"
    __table_args__ = (
        Index("ix_instruments_exchange_tradingsymbol", "exchange", "tradingsymbol"),
        Index("ix_instruments_name", "name"),
    )

    instrument_token: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    exchange_token: Mapped[int | None] = mapped_column(BigInteger)
    tradingsymbol: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255))
    exchange: Mapped[str] = mapped_column(String(16), nullable=False)
    segment: Mapped[str | None] = mapped_column(String(32))
    instrument_type: Mapped[str | None] = mapped_column(String(16))
    expiry: Mapped[date | None] = mapped_column(Date)
    strike: Mapped[Decimal | None] = mapped_column(Money)
    tick_size: Mapped[Decimal | None] = mapped_column(Money)
    lot_size: Mapped[int | None] = mapped_column(Integer)
    last_price: Mapped[Decimal | None] = mapped_column(Money)
    #: False once the instrument drops out of Kite's daily dump (e.g. expired).
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
    last_synced_at: Mapped[datetime | None] = mapped_column(Timestamp)


# --------------------------------------------------------------------------- #
# Orders
# --------------------------------------------------------------------------- #


class Order(TimestampMixin, Base):
    """An order and its latest known state.

    ``status`` holds Kite's status (``OPEN``, ``COMPLETE``, ``CANCELLED``,
    ``REJECTED``, ``TRIGGER PENDING``, ...) once Kite has it, or one of this
    service's own states before that:

    * ``SUBMITTING``: saved, request being sent to Kite.
    * ``PLACED``: Kite accepted it and returned an order id.
    * ``FAILED``: Kite refused the request; no order exists at the broker.
    * ``UNKNOWN``: the request failed in a way that leaves it unclear whether
      Kite received it (e.g. a timeout). The next sync links it by ``client_tag``.
    """

    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_position_key", "exchange", "tradingsymbol", "product"),
        Index("ix_orders_status", "status"),
        Index("ix_orders_order_timestamp", "order_timestamp"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    order_id: Mapped[str | None] = mapped_column(String(32), unique=True)
    parent_order_id: Mapped[str | None] = mapped_column(String(32))
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    #: The Kite ``tag`` sent with the order; links an UNKNOWN row on sync.
    client_tag: Mapped[str | None] = mapped_column(String(20), index=True)
    #: ``api`` = placed through this service, ``external`` = found in Kite
    #: (placed from the Kite app/web or another tool).
    source: Mapped[str] = mapped_column(String(16), nullable=False)

    variety: Mapped[str | None] = mapped_column(String(16))
    exchange: Mapped[str | None] = mapped_column(String(16))
    tradingsymbol: Mapped[str | None] = mapped_column(String(64))
    instrument_token: Mapped[int | None] = mapped_column(BigInteger)
    transaction_type: Mapped[str | None] = mapped_column(String(4))
    product: Mapped[str | None] = mapped_column(String(8))
    order_type: Mapped[str | None] = mapped_column(String(8))
    validity: Mapped[str | None] = mapped_column(String(8))
    validity_ttl: Mapped[int | None] = mapped_column(Integer)
    quantity: Mapped[int | None] = mapped_column(Integer)
    disclosed_quantity: Mapped[int | None] = mapped_column(Integer)
    price: Mapped[Decimal | None] = mapped_column(Money)
    trigger_price: Mapped[Decimal | None] = mapped_column(Money)

    status: Mapped[str] = mapped_column(String(32), nullable=False)
    status_message: Mapped[str | None] = mapped_column(Text)
    filled_quantity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    pending_quantity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cancelled_quantity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    average_price: Mapped[Decimal | None] = mapped_column(Money)

    order_timestamp: Mapped[datetime | None] = mapped_column(Timestamp)
    exchange_timestamp: Mapped[datetime | None] = mapped_column(Timestamp)

    #: What the client asked this service for (None for external orders).
    request_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    #: Kite's latest full order record, as received.
    kite_data: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    #: Why the request failed (FAILED / UNKNOWN only).
    error: Mapped[str | None] = mapped_column(Text)

    events: Mapped[list[OrderEvent]] = relationship(
        back_populates="order", order_by="OrderEvent.id", cascade="all, delete-orphan"
    )
    charges: Mapped[OrderCharges | None] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    pnl: Mapped[OrderPnl | None] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )


class OrderEvent(Base):
    """One recorded change in an order's life (append-only)."""

    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    order_ref: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: place | modify | cancel | sync | postback
    event_source: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    status_message: Mapped[str | None] = mapped_column(Text)
    filled_quantity: Mapped[int | None] = mapped_column(Integer)
    average_price: Mapped[Decimal | None] = mapped_column(Money)
    #: When it happened at the broker / exchange, if known.
    event_time: Mapped[datetime | None] = mapped_column(Timestamp)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="events")


class Trade(Base):
    """A single exchange fill."""

    __tablename__ = "trades"
    __table_args__ = (UniqueConstraint("exchange", "trade_id", name="uq_trades_exchange_trade_id"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    trade_id: Mapped[str] = mapped_column(String(32), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(32), index=True)
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    exchange: Mapped[str | None] = mapped_column(String(16))
    tradingsymbol: Mapped[str | None] = mapped_column(String(64))
    instrument_token: Mapped[int | None] = mapped_column(BigInteger)
    transaction_type: Mapped[str | None] = mapped_column(String(4))
    product: Mapped[str | None] = mapped_column(String(8))
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    fill_timestamp: Mapped[datetime | None] = mapped_column(Timestamp)
    exchange_timestamp: Mapped[datetime | None] = mapped_column(Timestamp)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now()
    )


class OrderCharges(Base):
    """Statutory charges and brokerage for the filled part of an order."""

    __tablename__ = "order_charges"

    order_ref: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    #: Filled quantity these charges were calculated for.
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    brokerage: Mapped[Decimal] = mapped_column(Money, nullable=False, server_default="0")
    #: STT for equity, CTT for commodities (see transaction_tax_type).
    transaction_tax: Mapped[Decimal] = mapped_column(Money, nullable=False, server_default="0")
    transaction_tax_type: Mapped[str | None] = mapped_column(String(8))
    exchange_turnover_charge: Mapped[Decimal] = mapped_column(
        Money, nullable=False, server_default="0"
    )
    sebi_turnover_charge: Mapped[Decimal] = mapped_column(Money, nullable=False, server_default="0")
    stamp_duty: Mapped[Decimal] = mapped_column(Money, nullable=False, server_default="0")
    gst: Mapped[Decimal] = mapped_column(Money, nullable=False, server_default="0")
    total: Mapped[Decimal] = mapped_column(Money, nullable=False)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    calculated_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="charges")


class OrderPnl(Base):
    """Realised P&L of one filled order, matched FIFO within its position.

    A position is ``(exchange, tradingsymbol, product)``. An order that adds to
    a position opens lots; an order on the other side closes the oldest lots
    first. ``charges`` is this order's own charges for the closed part plus
    the matching share of the opening orders' charges, so ``net_pnl`` is
    what the round trip really made or lost.
    """

    __tablename__ = "order_pnl"
    __table_args__ = (Index("ix_order_pnl_position_key", "exchange", "tradingsymbol", "product"),)

    order_ref: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    exchange: Mapped[str | None] = mapped_column(String(16))
    tradingsymbol: Mapped[str | None] = mapped_column(String(64))
    product: Mapped[str | None] = mapped_column(String(8))
    filled_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Quantity that closed earlier lots (this is where P&L is realised).
    closed_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Quantity that opened or added to the position.
    opened_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    #: CNC sells with no recorded buy (shares bought before the ledger existed).
    unmatched_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    avg_entry_price: Mapped[Decimal | None] = mapped_column(Money)
    exit_price: Mapped[Decimal | None] = mapped_column(Money)
    gross_pnl: Mapped[Decimal] = mapped_column(Money, nullable=False)
    charges: Mapped[Decimal] = mapped_column(Money, nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(Money, nullable=False)
    #: Signed net position after this order (+ long, - short).
    position_after: Mapped[int] = mapped_column(Integer, nullable=False)
    #: False while any order in the match is still waiting for its charges.
    charges_complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="pnl")


# --------------------------------------------------------------------------- #
# Market data (V2): candles shared with the analysis service
# --------------------------------------------------------------------------- #


class Candle1m(Base):
    """A 1-minute candle; ``ts`` is its open time."""

    __tablename__ = "candles_1m"

    instrument_token: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    ts: Mapped[datetime] = mapped_column(Timestamp, primary_key=True)
    open: Mapped[float] = mapped_column(Double, nullable=False)
    high: Mapped[float] = mapped_column(Double, nullable=False)
    low: Mapped[float] = mapped_column(Double, nullable=False)
    close: Mapped[float] = mapped_column(Double, nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    oi: Mapped[int | None] = mapped_column(BigInteger)
    #: ``kite`` (historical API, authoritative) or ``live`` (built from ticks).
    source: Mapped[str] = mapped_column(String(8), nullable=False)


class Candle1d(Base):
    """An official daily candle from Kite."""

    __tablename__ = "candles_1d"

    instrument_token: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    open: Mapped[float] = mapped_column(Double, nullable=False)
    high: Mapped[float] = mapped_column(Double, nullable=False)
    low: Mapped[float] = mapped_column(Double, nullable=False)
    close: Mapped[float] = mapped_column(Double, nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    oi: Mapped[int | None] = mapped_column(BigInteger)


class CandleCoverage(Base):
    """The contiguous date range fully fetched from Kite for one instrument."""

    __tablename__ = "candle_coverage"

    instrument_token: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    #: ``minute`` or ``day``.
    interval: Mapped[str] = mapped_column(String(8), primary_key=True)
    from_date: Mapped[date] = mapped_column(Date, nullable=False)
    to_date: Mapped[date] = mapped_column(Date, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class WatchlistItem(TimestampMixin, Base):
    """An instrument kept backfilled and, if ``live``, streamed during the session."""

    __tablename__ = "watchlist"

    instrument_token: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False)
    tradingsymbol: Mapped[str] = mapped_column(String(64), nullable=False)
    live: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())


class BackfillJob(TimestampMixin, Base):
    """A historical download, run in chunks that fit Kite's per-request limits."""

    __tablename__ = "backfill_jobs"
    __table_args__ = (Index("ix_backfill_jobs_status_priority", "status", "priority"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    instrument_token: Mapped[int] = mapped_column(BigInteger, nullable=False)
    interval: Mapped[str] = mapped_column(String(8), nullable=False)
    from_date: Mapped[date] = mapped_column(Date, nullable=False)
    to_date: Mapped[date] = mapped_column(Date, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    #: ``PENDING``, ``RUNNING``, ``DONE`` or ``FAILED``.
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Re-download even what coverage says is already fetched.
    force: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    chunks_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    chunks_done: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    rows_written: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(Timestamp)
    finished_at: Mapped[datetime | None] = mapped_column(Timestamp)


# --------------------------------------------------------------------------- #
# Kite login
# --------------------------------------------------------------------------- #


class KiteSession(TimestampMixin, Base):
    """The access token from the last Kite login, so a restart keeps the session.

    At most one row (``id`` = 1). The token is encrypted with a key derived from
    ``KITE_API_SECRET`` (see :mod:`app.services.session_store`).
    """

    __tablename__ = "kite_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    user_id: Mapped[str | None] = mapped_column(String(32))
    access_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    login_time: Mapped[datetime] = mapped_column(Timestamp, nullable=False)
