"""Order ledger: records every order in PostgreSQL and keeps it up to date.

Flow
----
1. **Place** (``record_attempt`` -> Kite -> ``mark_placed`` / ``mark_failed``):
   the order is saved *before* it is sent, so even a crash mid-request
   leaves a trace. Each order gets a Kite ``tag`` (``kb<id>``) when the
   client gives none; it links the row to Kite's record if the response
   was lost.
2. **Update** (``sync`` or ``apply_postback``): Kite's order book and trade
   book are merged into ``orders``, ``order_events`` and ``trades``.
   Orders placed outside this service are recorded too (source ``external``).
3. **Charges**: once an order is finished with a fill, Kite's contract-note
   API gives its exact brokerage, STT, exchange fees, GST and stamp duty.
4. **P&L**: every position touched is re-matched FIFO (see
   :mod:`app.services.pnl`) and ``order_pnl`` is rewritten for it.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from sqlalchemy import and_, delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AuthenticationError, DatabaseError, NotFoundError
from app.core.logging import get_logger
from app.core.schemas import PlaceOrderRequest
from app.db.models import Order, OrderCharges, OrderEvent, OrderPnl, Trade
from app.services.pnl import SHORTABLE_PRODUCTS, Fill, compute_fifo_pnl

logger = get_logger(__name__)

#: Kite timestamps are Indian Standard Time without a zone (IST has no DST).
IST = timezone(timedelta(hours=5, minutes=30))

#: Kite statuses after which an order no longer changes.
TERMINAL_STATUSES = frozenset({"COMPLETE", "CANCELLED", "REJECTED"})

#: Errors that mean "the database is unreachable or refused the write".
#: asyncpg can raise plain OSError / TimeoutError while connecting.
DB_ERRORS: tuple[type[BaseException], ...] = (SQLAlchemyError, OSError, asyncio.TimeoutError)

# Serialises ledger writes inside this process, so a sync and a postback
# never re-match the same position at the same time.
_write_lock = asyncio.Lock()

PositionKey = tuple[str | None, str | None, str | None]


class ChargesSource(Protocol):
    """The part of :class:`KiteService` the ledger needs."""

    async def get_orders(self) -> list[dict[str, Any]]: ...

    async def get_trades(self) -> list[dict[str, Any]]: ...

    async def get_order_charges(self, params: list[dict[str, Any]]) -> Any: ...


# --------------------------------------------------------------------------- #
# Value helpers
# --------------------------------------------------------------------------- #


def to_ist(value: Any) -> datetime | None:
    """Parse a Kite timestamp (datetime or ``YYYY-MM-DD HH:MM:SS``) as IST."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=IST)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)
    return None


def to_decimal(value: Any) -> Decimal | None:
    """Convert a number from Kite into an exact Decimal (``None`` if absent)."""
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def jsonable(value: Any) -> Any:
    """Make a Kite record safe for a JSON column (dates and decimals as text)."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def ist_day_bounds(day: date) -> tuple[datetime, datetime]:
    """Start (inclusive) and end (exclusive) of a trading day in IST."""
    start = datetime.combine(day, time.min, tzinfo=IST)
    return start, start + timedelta(days=1)


def postback_checksum(order_id: str, order_timestamp: str, api_secret: str) -> str:
    """Kite's postback checksum: SHA-256 of order_id + order_timestamp + secret."""
    return hashlib.sha256(f"{order_id}{order_timestamp}{api_secret}".encode()).hexdigest()


def verify_postback(payload: dict[str, Any], api_secret: str) -> bool:
    """Whether a postback really comes from Kite."""
    expected = postback_checksum(
        str(payload.get("order_id", "")), str(payload.get("order_timestamp", "")), api_secret
    )
    return secrets.compare_digest(expected, str(payload.get("checksum", "")))


def _key_filter(key: PositionKey, exchange_col, symbol_col, product_col):
    def eq(col, val):
        return col.is_(None) if val is None else col == val

    return and_(eq(exchange_col, key[0]), eq(symbol_col, key[1]), eq(product_col, key[2]))


@dataclass
class SyncSummary:
    orders_seen: int = 0
    orders_created: int = 0
    orders_updated: int = 0
    trades_saved: int = 0
    charges_calculated: int = 0
    positions_repriced: int = 0
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #


class LedgerService:
    """Reads and writes the order ledger for one database session."""

    def __init__(self, session: AsyncSession, kite: ChargesSource | None = None) -> None:
        self.session = session
        self.kite = kite

    async def _commit(self) -> None:
        try:
            await self.session.commit()
        except DB_ERRORS as exc:
            await self.session.rollback()
            raise DatabaseError(f"Could not save to the database: {exc}") from exc

    # ------------------------------------------------------------------ #
    # Placing orders
    # ------------------------------------------------------------------ #

    async def record_attempt(self, order: PlaceOrderRequest) -> tuple[Order, PlaceOrderRequest]:
        """Save an order before it is sent to Kite.

        Returns the saved row and the request to send, with a ``tag`` added
        when the client gave none.
        """
        row = Order(
            source="api",
            status="SUBMITTING",
            variety=order.variety.value,
            exchange=order.exchange,
            tradingsymbol=order.tradingsymbol,
            transaction_type=order.transaction_type.value,
            product=order.product.value,
            order_type=order.order_type.value,
            validity=order.validity.value if order.validity else None,
            validity_ttl=order.validity_ttl,
            quantity=order.quantity,
            disclosed_quantity=order.disclosed_quantity,
            price=to_decimal(order.price),
            trigger_price=to_decimal(order.trigger_price),
            client_tag=order.tag,
            request_payload=order.model_dump(mode="json", exclude_none=True),
        )
        try:
            self.session.add(row)
            await self.session.flush()
            if not row.client_tag:
                row.client_tag = f"kb{row.id}"
            self.session.add(
                OrderEvent(order_ref=row.id, event_source="place", status="SUBMITTING")
            )
        except DB_ERRORS as exc:
            await self.session.rollback()
            raise DatabaseError(
                f"Order NOT placed: it could not be recorded in the database ({exc})."
            ) from exc
        await self._commit()
        return row, order.model_copy(update={"tag": row.client_tag})

    async def mark_placed(self, row: Order, order_id: str) -> None:
        """Kite accepted the order."""
        try:
            await self.session.refresh(row, ["order_id", "status"])
        except DB_ERRORS as exc:
            await self.session.rollback()
            raise DatabaseError(f"Could not save to the database: {exc}") from exc
        if row.order_id is not None:
            return  # a sync or postback already stored a newer state
        row.order_id = order_id
        row.status = "PLACED"
        self.session.add(
            OrderEvent(
                order_ref=row.id, event_source="place", status="PLACED", data={"order_id": order_id}
            )
        )
        await self._commit()

    async def mark_failed(self, row: Order, message: str, *, unknown: bool = False) -> None:
        """Kite refused the order (``FAILED``), or the outcome is unclear (``UNKNOWN``)."""
        row.status = "UNKNOWN" if unknown else "FAILED"
        row.error = message
        self.session.add(
            OrderEvent(
                order_ref=row.id, event_source="place", status=row.status, status_message=message
            )
        )
        await self._commit()

    async def record_request(self, order_id: str, kind: str, data: dict[str, Any]) -> None:
        """Log a modify / cancel request against an order we know about."""
        try:
            row = await self._by_order_id(order_id)
            if row is None:
                return
            self.session.add(
                OrderEvent(
                    order_ref=row.id, event_source=kind, status=row.status, data=jsonable(data)
                )
            )
        except DB_ERRORS as exc:
            await self.session.rollback()
            raise DatabaseError(f"Could not log the {kind} request: {exc}") from exc
        await self._commit()

    # ------------------------------------------------------------------ #
    # Merging Kite's records
    # ------------------------------------------------------------------ #

    async def _by_order_id(self, order_id: str) -> Order | None:
        result = await self.session.execute(select(Order).where(Order.order_id == order_id))
        return result.scalar_one_or_none()

    async def _find_for_kite_order(self, data: dict[str, Any]) -> Order | None:
        row = await self._by_order_id(str(data["order_id"]))
        if row is not None or not data.get("tag"):
            return row
        # A placed order whose Kite response never arrived: match on our tag.
        result = await self.session.execute(
            select(Order)
            .where(Order.client_tag == str(data["tag"]), Order.order_id.is_(None))
            .order_by(Order.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def apply_kite_order(self, data: dict[str, Any], source: str) -> tuple[Order, bool, bool]:
        """Insert or update one order from Kite's order book or a postback.

        Returns ``(row, created, changed)``; an ``order_events`` row is added
        whenever the status, fill or message changed.
        """
        row = await self._find_for_kite_order(data)
        created = row is None
        if row is None:
            row = Order(source="external", status=str(data.get("status") or "UNKNOWN"))
            self.session.add(row)
            before = None
        else:
            before = (row.status, row.filled_quantity, row.average_price, row.status_message)

        row.order_id = str(data["order_id"])
        row.parent_order_id = data.get("parent_order_id") or None
        row.exchange_order_id = data.get("exchange_order_id") or None
        row.client_tag = row.client_tag or data.get("tag") or None
        for name in (
            "variety",
            "exchange",
            "tradingsymbol",
            "transaction_type",
            "product",
            "order_type",
            "validity",
        ):
            if data.get(name) is not None:
                setattr(row, name, str(data[name]))
        if data.get("instrument_token") is not None:
            row.instrument_token = to_int(data["instrument_token"])
        if data.get("validity_ttl") is not None:
            row.validity_ttl = to_int(data["validity_ttl"])
        if data.get("quantity") is not None:
            row.quantity = to_int(data["quantity"])
        if data.get("disclosed_quantity") is not None:
            row.disclosed_quantity = to_int(data["disclosed_quantity"])
        row.price = to_decimal(data.get("price"))
        row.trigger_price = to_decimal(data.get("trigger_price"))

        row.status = str(data.get("status") or row.status)
        row.status_message = data.get("status_message") or None
        row.filled_quantity = to_int(data.get("filled_quantity"))
        row.pending_quantity = to_int(data.get("pending_quantity"))
        row.cancelled_quantity = to_int(data.get("cancelled_quantity"))
        average = to_decimal(data.get("average_price"))
        row.average_price = average if average else None
        row.order_timestamp = to_ist(data.get("order_timestamp")) or row.order_timestamp
        row.exchange_timestamp = to_ist(data.get("exchange_timestamp")) or row.exchange_timestamp
        row.kite_data = jsonable({k: v for k, v in data.items() if k != "checksum"})

        await self.session.flush()
        after = (row.status, row.filled_quantity, row.average_price, row.status_message)
        changed = before != after
        if changed:
            self.session.add(
                OrderEvent(
                    order_ref=row.id,
                    event_source=source,
                    status=row.status,
                    status_message=row.status_message,
                    filled_quantity=row.filled_quantity,
                    average_price=row.average_price,
                    event_time=to_ist(data.get("exchange_update_timestamp"))
                    or row.exchange_timestamp
                    or row.order_timestamp,
                )
            )
        return row, created, changed

    async def upsert_trade(self, data: dict[str, Any]) -> bool:
        """Save one fill from Kite's trade book (``True`` if it was new)."""
        trade_id = str(data.get("trade_id") or "")
        if not trade_id:
            return False
        exchange = data.get("exchange")
        result = await self.session.execute(
            select(Trade).where(Trade.trade_id == trade_id, Trade.exchange == exchange)
        )
        if result.scalar_one_or_none() is not None:
            return False
        self.session.add(
            Trade(
                trade_id=trade_id,
                order_id=str(data["order_id"]) if data.get("order_id") else None,
                exchange_order_id=data.get("exchange_order_id"),
                exchange=exchange,
                tradingsymbol=data.get("tradingsymbol"),
                instrument_token=to_int(data.get("instrument_token")) or None,
                transaction_type=data.get("transaction_type"),
                product=data.get("product"),
                quantity=to_int(data.get("quantity") or data.get("filled")),
                price=to_decimal(data.get("average_price")) or Decimal("0"),
                fill_timestamp=to_ist(data.get("fill_timestamp")),
                exchange_timestamp=to_ist(data.get("exchange_timestamp")),
                data=jsonable(data),
            )
        )
        return True

    # ------------------------------------------------------------------ #
    # Sync and postback
    # ------------------------------------------------------------------ #

    async def sync(self, *, full: bool = True) -> SyncSummary:
        """Pull today's order book and trade book from Kite into the ledger.

        ``full=False`` re-matches P&L only for positions that changed, for the
        frequent background syncs.
        """
        if self.kite is None:
            raise AuthenticationError("Kite is not available for a sync.")
        async with _write_lock:
            # Read inside the lock, so an older order book never overwrites a newer one.
            orders = await self.kite.get_orders()
            trades = await self.kite.get_trades()
            summary = SyncSummary(orders_seen=len(orders))
            try:
                touched: list[Order] = []
                changed_ids: set[int] = set()
                for data in orders:
                    if not data.get("order_id"):
                        continue
                    row, created, changed = await self.apply_kite_order(data, "sync")
                    summary.orders_created += int(created)
                    summary.orders_updated += int(changed and not created)
                    touched.append(row)
                    if created or changed:
                        changed_ids.add(row.id)
                for data in trades:
                    summary.trades_saved += int(await self.upsert_trade(data))
                await self.session.flush()
            except DB_ERRORS as exc:
                await self.session.rollback()
                raise DatabaseError(f"Sync could not be saved: {exc}") from exc
            await self._commit()

            seen = {o.id for o in touched}
            touched += [o for o in await self._missing_charges() if o.id not in seen]
            charged = await self._calculate_charges(touched, summary.warnings)
            summary.charges_calculated = len(charged)
            summary.positions_repriced = await self.recompute_pnl(
                {
                    (o.exchange, o.tradingsymbol, o.product)
                    for o in touched
                    if o.filled_quantity and (full or o.id in changed_ids or o.id in charged)
                }
            )
        return summary

    async def apply_postback(self, data: dict[str, Any]) -> Order:
        """Record a real-time order update pushed by Kite."""
        async with _write_lock:
            try:
                row, _, _ = await self.apply_kite_order(data, "postback")
            except DB_ERRORS as exc:
                await self.session.rollback()
                raise DatabaseError(f"Postback could not be saved: {exc}") from exc
            await self._commit()
            warnings: list[str] = []
            await self._calculate_charges([row], warnings)
            if row.filled_quantity:
                await self.recompute_pnl({(row.exchange, row.tradingsymbol, row.product)})
            for warning in warnings:
                logger.warning(warning)
        return row

    # ------------------------------------------------------------------ #
    # Charges
    # ------------------------------------------------------------------ #

    async def _missing_charges(self) -> list[Order]:
        """Finished orders, of any day, whose charges could not be fetched at the time."""
        result = await self.session.execute(
            select(Order)
            .where(
                Order.status.in_(TERMINAL_STATUSES),
                Order.filled_quantity > 0,
                Order.average_price.is_not(None),
                ~Order.charges.has(),
            )
            .order_by(Order.id.desc())
            .limit(100)
        )
        return list(result.scalars())

    async def _calculate_charges(self, rows: Iterable[Order], warnings: list[str]) -> set[int]:
        """Fetch charges for finished, filled orders that don't have them yet.

        Returns the ledger ids of the orders whose charges were saved.
        """
        if self.kite is None:
            return set()
        ids = [r.id for r in rows if r.status in TERMINAL_STATUSES and r.filled_quantity > 0]
        if not ids:
            return set()
        result = await self.session.execute(
            select(Order).options(selectinload(Order.charges)).where(Order.id.in_(ids))
        )
        due = [
            o
            for o in result.scalars()
            if o.average_price and (o.charges is None or o.charges.quantity != o.filled_quantity)
        ]
        if not due:
            return set()

        params = [
            {
                "order_id": o.order_id,
                "exchange": o.exchange,
                "tradingsymbol": o.tradingsymbol,
                "transaction_type": o.transaction_type,
                "variety": o.variety,
                "product": o.product,
                "order_type": o.order_type,
                "quantity": o.filled_quantity,
                "average_price": float(o.average_price),
            }
            for o in due
        ]
        try:
            response = await self.kite.get_order_charges(params)
        except Exception as exc:  # noqa: BLE001 - charges are retried on the next sync
            warnings.append(f"Charges not calculated yet: {exc}")
            return set()
        if not isinstance(response, list) or len(response) != len(due):
            warnings.append("Kite returned an unexpected charges response; will retry.")
            return set()

        saved: set[int] = set()
        for order, item in zip(due, response, strict=True):
            charges = (item or {}).get("charges") or {}
            total = to_decimal(charges.get("total"))
            if total is None:
                warnings.append(f"No charges total for order {order.order_id}.")
                continue
            gst = charges.get("gst") or {}
            values = {
                "quantity": order.filled_quantity,
                "brokerage": to_decimal(charges.get("brokerage")) or Decimal("0"),
                "transaction_tax": to_decimal(charges.get("transaction_tax")) or Decimal("0"),
                "transaction_tax_type": charges.get("transaction_tax_type"),
                "exchange_turnover_charge": to_decimal(charges.get("exchange_turnover_charge"))
                or Decimal("0"),
                "sebi_turnover_charge": to_decimal(charges.get("sebi_turnover_charge"))
                or Decimal("0"),
                "stamp_duty": to_decimal(charges.get("stamp_duty")) or Decimal("0"),
                "gst": to_decimal(gst.get("total") if isinstance(gst, dict) else gst)
                or Decimal("0"),
                "total": total,
                "data": jsonable(item),
                "calculated_at": datetime.now(IST),
            }
            if order.charges is None:
                order.charges = OrderCharges(**values)
            else:
                for name, value in values.items():
                    setattr(order.charges, name, value)
            saved.add(order.id)
        await self._commit()
        return saved

    # ------------------------------------------------------------------ #
    # P&L
    # ------------------------------------------------------------------ #

    async def recompute_pnl(self, keys: set[PositionKey]) -> int:
        """Re-match every given position FIFO and rewrite its ``order_pnl`` rows."""
        for key in keys:
            fill_time = func.coalesce(
                Order.exchange_timestamp, Order.order_timestamp, Order.created_at
            )
            result = await self.session.execute(
                select(Order)
                .options(selectinload(Order.charges))
                .where(
                    _key_filter(key, Order.exchange, Order.tradingsymbol, Order.product),
                    Order.filled_quantity > 0,
                    Order.average_price.is_not(None),
                )
                .order_by(fill_time, Order.id)
            )
            orders = list(result.scalars())
            fills = [
                Fill(
                    ref=o.id,
                    side=o.transaction_type or "",
                    quantity=o.filled_quantity,
                    price=o.average_price,
                    charges=o.charges.total
                    if o.charges and o.charges.quantity == o.filled_quantity
                    else None,
                )
                for o in orders
                if o.transaction_type in ("BUY", "SELL") and o.average_price is not None
            ]
            results = compute_fifo_pnl(fills, allow_short=(key[2] or "") in SHORTABLE_PRODUCTS)

            await self.session.execute(
                delete(OrderPnl).where(
                    _key_filter(key, OrderPnl.exchange, OrderPnl.tradingsymbol, OrderPnl.product)
                )
            )
            for r in results:
                self.session.add(
                    OrderPnl(
                        order_ref=r.ref,
                        exchange=key[0],
                        tradingsymbol=key[1],
                        product=key[2],
                        filled_quantity=r.filled_quantity,
                        closed_quantity=r.closed_quantity,
                        opened_quantity=r.opened_quantity,
                        unmatched_quantity=r.unmatched_quantity,
                        avg_entry_price=r.avg_entry_price,
                        exit_price=r.exit_price,
                        gross_pnl=r.gross_pnl,
                        charges=r.charges,
                        net_pnl=r.net_pnl,
                        position_after=r.position_after,
                        charges_complete=r.charges_complete,
                        computed_at=datetime.now(IST),
                    )
                )
        await self._commit()
        return len(keys)

    # ------------------------------------------------------------------ #
    # Reading
    # ------------------------------------------------------------------ #

    async def list_orders(
        self,
        *,
        trade_date: date | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        tradingsymbol: str | None = None,
        status: str | None = None,
        source: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Order]:
        query = (
            select(Order)
            .options(selectinload(Order.charges), selectinload(Order.pnl))
            .order_by(Order.id.desc())
            .limit(limit)
            .offset(offset)
        )
        when = func.coalesce(Order.order_timestamp, Order.created_at)
        first, last = trade_date or from_date, trade_date or to_date
        if first is not None:
            query = query.where(when >= ist_day_bounds(first)[0])
        if last is not None:
            query = query.where(when < ist_day_bounds(last)[1])
        if tradingsymbol:
            query = query.where(Order.tradingsymbol == tradingsymbol.upper())
        if status:
            query = query.where(Order.status == status.upper())
        if source:
            query = query.where(Order.source == source)
        result = await self.session.execute(query)
        return list(result.scalars())

    async def open_quantities(self) -> dict[int, int]:
        """Quantity of each order that is still held, by ledger id.

        Positions close oldest first, so what is still open belongs to the
        newest orders that opened it.
        """
        still_open = func.sum(OrderPnl.opened_quantity - OrderPnl.closed_quantity)
        positions = await self.session.execute(
            select(OrderPnl.exchange, OrderPnl.tradingsymbol, OrderPnl.product, still_open)
            .group_by(OrderPnl.exchange, OrderPnl.tradingsymbol, OrderPnl.product)
            .having(still_open > 0)
        )
        held: dict[int, int] = {}
        when = func.coalesce(Order.exchange_timestamp, Order.order_timestamp, Order.created_at)
        for exchange, symbol, product, quantity in positions.all():
            openers = await self.session.execute(
                select(OrderPnl.order_ref, OrderPnl.opened_quantity)
                .join(Order, Order.id == OrderPnl.order_ref)
                .where(
                    _key_filter(
                        (exchange, symbol, product),
                        OrderPnl.exchange,
                        OrderPnl.tradingsymbol,
                        OrderPnl.product,
                    ),
                    OrderPnl.opened_quantity > 0,
                )
                .order_by(when.desc(), Order.id.desc())
            )
            remaining = int(quantity)
            for ref, opened in openers.all():
                if remaining <= 0:
                    break
                held[ref] = min(remaining, opened)
                remaining -= held[ref]
        return held

    async def get_order(self, ref: int) -> tuple[Order, list[Trade]]:
        result = await self.session.execute(
            select(Order)
            .options(
                selectinload(Order.events),
                selectinload(Order.charges),
                selectinload(Order.pnl),
            )
            .where(Order.id == ref)
        )
        order = result.scalar_one_or_none()
        if order is None:
            raise NotFoundError(f"No order with id {ref} in the ledger.")
        trades: list[Trade] = []
        if order.order_id:
            trade_rows = await self.session.execute(
                select(Trade).where(Trade.order_id == order.order_id).order_by(Trade.id)
            )
            trades = list(trade_rows.scalars())
        return order, trades

    async def pnl_report(
        self,
        *,
        from_date: date,
        to_date: date,
        tradingsymbol: str | None = None,
    ) -> tuple[list[tuple[Order, OrderPnl]], Decimal]:
        """Closing orders in the date range, and all charges paid in it."""
        start, _ = ist_day_bounds(from_date)
        _, end = ist_day_bounds(to_date)
        when = func.coalesce(Order.exchange_timestamp, Order.order_timestamp, Order.created_at)
        in_range = [when >= start, when < end]
        if tradingsymbol:
            in_range.append(Order.tradingsymbol == tradingsymbol.upper())

        result = await self.session.execute(
            select(Order, OrderPnl)
            .join(OrderPnl, OrderPnl.order_ref == Order.id)
            .where(*in_range, (OrderPnl.closed_quantity > 0) | (OrderPnl.unmatched_quantity > 0))
            .order_by(when, Order.id)
        )
        rows = [(o, p) for o, p in result.all()]

        charges_paid = await self.session.scalar(
            select(func.coalesce(func.sum(OrderCharges.total), 0))
            .join(Order, Order.id == OrderCharges.order_ref)
            .where(*in_range)
        )
        return rows, to_decimal(charges_paid) or Decimal("0")
