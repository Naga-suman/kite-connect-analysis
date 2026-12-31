"""Ledger endpoints: stored orders, their history, charges and P&L."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import get_ledger_service
from app.core.exceptions import AnalysisError
from app.core.logging import get_logger
from app.core.schemas import (
    BookOrderOut,
    BookSummary,
    LedgerOrderDetail,
    LedgerOrderOut,
    OrderBookOut,
    PnlLine,
    PnlReport,
    SyncSummaryOut,
    TrackingStatus,
    TradeOut,
)
from app.marketdata.calendar import as_ist, now_ist
from app.services.ledger_service import LedgerService

logger = get_logger(__name__)

#: Most orders one ``/ledger/book`` response holds.
BOOK_LIMIT = 2000

router = APIRouter(prefix="/ledger", tags=["ledger"])


@router.post("/sync", response_model=SyncSummaryOut, summary="Sync orders from Kite")
async def sync_ledger(ledger: LedgerService = Depends(get_ledger_service)) -> SyncSummaryOut:
    """Pull today's order book and trade book from Kite into the database.

    Updates statuses, saves fills, fetches charges for finished orders and
    recalculates P&L for every position touched. Safe to run as often as you
    like (e.g. every minute while the market is open, and once after close).
    """
    summary = await ledger.sync()
    return SyncSummaryOut(**summary.__dict__)


@router.get("/orders", response_model=list[LedgerOrderOut], summary="List stored orders")
async def list_ledger_orders(
    trade_date: date | None = Query(default=None, description="IST trading day (YYYY-MM-DD)."),
    symbol: str | None = Query(default=None, description="Trading symbol, e.g. INFY."),
    status: str | None = Query(default=None, description="e.g. COMPLETE, REJECTED, FAILED."),
    source: str | None = Query(default=None, description="'api' or 'external'."),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    ledger: LedgerService = Depends(get_ledger_service),
) -> list[LedgerOrderOut]:
    """Orders in the ledger, newest first, each with its charges and P&L."""
    rows = await ledger.list_orders(
        trade_date=trade_date,
        tradingsymbol=symbol,
        status=status,
        source=source,
        limit=limit,
        offset=offset,
    )
    return [LedgerOrderOut.model_validate(r) for r in rows]


@router.get("/book", response_model=OrderBookOut, summary="Orders with realised and live P&L")
async def order_book(
    request: Request,
    from_date: date | None = Query(default=None, description="First IST day; default today."),
    to_date: date | None = Query(default=None, description="Last IST day; default today."),
    symbol: str | None = Query(default=None, description="Only this trading symbol."),
    status: str | None = Query(default=None, description="e.g. COMPLETE, REJECTED, FAILED."),
    ledger: LedgerService = Depends(get_ledger_service),
) -> OrderBookOut:
    """Every order in the range, newest first, with its P&L: realised on orders
    that closed a position, live on orders whose shares are still held."""
    today = now_ist().date()
    first, last = from_date or to_date or today, to_date or today
    if first > last:
        raise AnalysisError("from_date must be on or before to_date.")
    rows = await ledger.list_orders(
        from_date=first, to_date=last, tradingsymbol=symbol, status=status, limit=BOOK_LIMIT + 1
    )
    truncated = len(rows) > BOOK_LIMIT
    held = await ledger.open_quantities()
    orders = []
    for row in rows[:BOOK_LIMIT]:
        order = BookOrderOut.model_validate(row)
        order.open_quantity = held.get(row.id, 0)
        placed = as_ist(order.order_timestamp or order.created_at).date()
        order.exit_missing = bool(order.open_quantity and order.product == "MIS" and placed < today)
        orders.append(order)

    price_error = await _add_live_pnl([o for o in orders if o.open_quantity], ledger)
    closed = [o.pnl for o in orders if o.pnl and o.pnl.closed_quantity]
    live = [o.unrealised_pnl for o in orders if o.open_quantity and not o.exit_missing]
    tracker = getattr(request.app.state, "order_tracker", None)
    return OrderBookOut(
        from_date=first,
        to_date=last,
        truncated=truncated,
        price_error=price_error,
        tracking=TrackingStatus(
            enabled=tracker is not None,
            last_sync_at=tracker.last_sync_at if tracker else None,
            error=tracker.last_error if tracker else None,
        ),
        summary=BookSummary(
            orders=len(orders),
            completed=sum(o.status == "COMPLETE" for o in orders),
            failed=sum(o.status in ("REJECTED", "FAILED") for o in orders),
            winners=sum(p.net_pnl > 0 for p in closed),
            losers=sum(p.net_pnl < 0 for p in closed),
            gross_pnl=round(sum(p.gross_pnl for p in closed), 4),
            charges_on_closed=round(sum(p.charges for p in closed), 4),
            net_pnl=round(sum(p.net_pnl for p in closed), 4),
            unrealised_pnl=None if None in live else round(sum(live), 4),
            charges_paid=round(sum(o.charges.total for o in orders if o.charges), 4),
        ),
        orders=orders,
    )


async def _add_live_pnl(orders: list[BookOrderOut], ledger: LedgerService) -> str | None:
    """Price the open orders. Returns why prices are missing, if they are."""
    orders = [o for o in orders if not o.exit_missing and o.average_price is not None]
    if not orders:
        return None
    try:
        quotes = await ledger.kite.get_ltp(
            sorted({f"{o.exchange}:{o.tradingsymbol}" for o in orders})
        )
    except Exception as exc:  # noqa: BLE001 - the stored orders are still worth showing
        logger.warning("No live prices for the order book: %s", exc)
        return str(getattr(exc, "message", None) or exc or type(exc).__name__)
    for o in orders:
        price = (quotes.get(f"{o.exchange}:{o.tradingsymbol}") or {}).get("last_price")
        if price is None:
            continue
        move = price - o.average_price
        o.last_price = price
        o.unrealised_pnl = round(
            (move if o.transaction_type == "BUY" else -move) * o.open_quantity, 4
        )
    return None


@router.get("/orders/{ledger_id}", response_model=LedgerOrderDetail, summary="Order detail")
async def get_ledger_order(
    ledger_id: int,
    ledger: LedgerService = Depends(get_ledger_service),
) -> LedgerOrderDetail:
    """Everything stored for one order: request, Kite record, status history,
    fills, charges and P&L. ``ledger_id`` is the ``id`` from the list."""
    order, trades = await ledger.get_order(ledger_id)
    detail = LedgerOrderDetail.model_validate(order)
    detail.trades = [TradeOut.model_validate(t) for t in trades]
    return detail


@router.get("/pnl", response_model=PnlReport, summary="Realised P&L report")
async def pnl_report(
    from_date: date = Query(..., description="First IST trading day (YYYY-MM-DD)."),
    to_date: date = Query(..., description="Last IST trading day (YYYY-MM-DD)."),
    symbol: str | None = Query(default=None, description="Only this trading symbol."),
    ledger: LedgerService = Depends(get_ledger_service),
) -> PnlReport:
    """Every order that closed a position in the range, with gross P&L,
    charges and net P&L, plus totals."""
    if from_date > to_date:
        raise AnalysisError("from_date must be on or before to_date.")
    rows, charges_paid = await ledger.pnl_report(
        from_date=from_date, to_date=to_date, tradingsymbol=symbol
    )
    lines = [
        PnlLine(
            id=o.id,
            order_id=o.order_id,
            tradingsymbol=o.tradingsymbol,
            exchange=o.exchange,
            product=o.product,
            transaction_type=o.transaction_type,
            closed_at=o.exchange_timestamp or o.order_timestamp,
            closed_quantity=p.closed_quantity,
            unmatched_quantity=p.unmatched_quantity,
            avg_entry_price=p.avg_entry_price,
            exit_price=p.exit_price,
            gross_pnl=p.gross_pnl,
            charges=p.charges,
            net_pnl=p.net_pnl,
            charges_complete=p.charges_complete,
        )
        for o, p in rows
    ]
    closed = [line for line in lines if line.closed_quantity]
    return PnlReport(
        from_date=from_date,
        to_date=to_date,
        trades_closed=len(closed),
        winners=sum(1 for line in closed if line.net_pnl > 0),
        losers=sum(1 for line in closed if line.net_pnl < 0),
        gross_pnl=round(sum(line.gross_pnl for line in lines), 4),
        charges_on_closed=round(sum(line.charges for line in lines), 4),
        net_pnl=round(sum(line.net_pnl for line in lines), 4),
        all_charges_paid=float(charges_paid),
        lines=lines,
    )
