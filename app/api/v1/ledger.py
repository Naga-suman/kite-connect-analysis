"""Ledger endpoints: stored orders, their history, charges and P&L."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_ledger_service
from app.core.exceptions import AnalysisError
from app.core.schemas import (
    LedgerOrderDetail,
    LedgerOrderOut,
    PnlLine,
    PnlReport,
    SyncSummaryOut,
    TradeOut,
)
from app.services.ledger_service import LedgerService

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
