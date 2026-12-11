"""FIFO profit-and-loss matching for filled orders.

Pure functions, no database or network: give it the filled orders of ONE
position (same exchange, tradingsymbol and product) in time order, and it
returns the realised P&L of each order.

How matching works
------------------
* An order on the same side as the open position (or on a flat position)
  opens a lot.
* An order on the other side closes the oldest open lots first (FIFO). The
  closed part realises ``(exit - entry) x qty`` for a long lot, or
  ``(entry - exit) x qty`` for a short lot.
* Charges are spread per unit. A closing order's ``charges`` is its own
  charges for the closed quantity plus the per-unit charges of the lots it
  closed, so ``net_pnl = gross_pnl - charges`` is the true round-trip result.
* ``CNC`` (delivery) cannot be sold short. A CNC sell larger than the
  recorded buys means the shares were bought before this ledger existed:
  that part is reported as ``unmatched_quantity`` with no P&L (its own
  charges are still counted).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal("0")
CENT = Decimal("0.0001")

BUY = "BUY"
SELL = "SELL"

#: Products that may hold a short position.
SHORTABLE_PRODUCTS = frozenset({"MIS", "NRML", "MTF", "CO", "BO"})


@dataclass(frozen=True)
class Fill:
    """The filled part of one order."""

    ref: int
    side: str
    quantity: int
    price: Decimal
    #: Total charges of the order, or ``None`` if not calculated yet.
    charges: Decimal | None


@dataclass(frozen=True)
class PnlResult:
    """Realised P&L of one fill."""

    ref: int
    filled_quantity: int
    closed_quantity: int
    opened_quantity: int
    unmatched_quantity: int
    avg_entry_price: Decimal | None
    exit_price: Decimal | None
    gross_pnl: Decimal
    charges: Decimal
    net_pnl: Decimal
    position_after: int
    charges_complete: bool


@dataclass
class _Lot:
    side: str
    quantity: int
    price: Decimal
    charge_per_unit: Decimal
    charges_known: bool


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT)


def compute_fifo_pnl(fills: list[Fill], *, allow_short: bool) -> list[PnlResult]:
    """Match ``fills`` FIFO and return one :class:`PnlResult` per fill.

    Args:
        fills: Filled orders of one position, oldest first.
        allow_short: Whether a sell with nothing to close opens a short lot
            (intraday / F&O) or is reported as unmatched (delivery).
    """
    lots: deque[_Lot] = deque()
    results: list[PnlResult] = []

    for fill in fills:
        if fill.quantity <= 0:
            continue
        side = fill.side.upper()
        charges_known = fill.charges is not None
        per_unit = (fill.charges or ZERO) / fill.quantity

        remaining = fill.quantity
        closed = 0
        gross = ZERO
        entry_value = ZERO
        allocated = ZERO
        complete = charges_known

        while remaining and lots and lots[0].side != side:
            lot = lots[0]
            qty = min(remaining, lot.quantity)
            if lot.side == BUY:
                gross += (fill.price - lot.price) * qty
            else:
                gross += (lot.price - fill.price) * qty
            entry_value += lot.price * qty
            allocated += (lot.charge_per_unit + per_unit) * qty
            complete = complete and lot.charges_known
            lot.quantity -= qty
            remaining -= qty
            closed += qty
            if lot.quantity == 0:
                lots.popleft()

        opened = 0
        unmatched = 0
        if remaining:
            if side == SELL and not allow_short and not lots:
                unmatched = remaining
                allocated += per_unit * remaining
            else:
                lots.append(_Lot(side, remaining, fill.price, per_unit, charges_known))
                opened = remaining

        position = sum(lot.quantity if lot.side == BUY else -lot.quantity for lot in lots)
        results.append(
            PnlResult(
                ref=fill.ref,
                filled_quantity=fill.quantity,
                closed_quantity=closed,
                opened_quantity=opened,
                unmatched_quantity=unmatched,
                avg_entry_price=_money(entry_value / closed) if closed else None,
                exit_price=_money(fill.price) if closed else None,
                gross_pnl=_money(gross),
                charges=_money(allocated),
                net_pnl=_money(gross - allocated),
                position_after=position,
                charges_complete=complete,
            )
        )
    return results
