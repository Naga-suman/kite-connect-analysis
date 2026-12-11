"""FIFO P&L matching (pure maths, no database)."""

from __future__ import annotations

from decimal import Decimal as D

from app.services.pnl import Fill, compute_fifo_pnl


def fill(ref, side, qty, price, charges="0"):
    return Fill(
        ref=ref,
        side=side,
        quantity=qty,
        price=D(str(price)),
        charges=None if charges is None else D(str(charges)),
    )


def test_long_round_trip_takes_both_legs_charges_off():
    buy, sell = compute_fifo_pnl(
        [fill(1, "BUY", 10, 100, 2), fill(2, "SELL", 10, 110, 3)], allow_short=True
    )
    assert buy.opened_quantity == 10 and buy.closed_quantity == 0
    assert buy.net_pnl == D("0") and buy.position_after == 10
    assert sell.closed_quantity == 10
    assert sell.avg_entry_price == D("100") and sell.exit_price == D("110")
    assert sell.gross_pnl == D("100")
    assert sell.charges == D("5")
    assert sell.net_pnl == D("95")
    assert sell.position_after == 0


def test_partial_exits_share_entry_charges_per_unit():
    _, first, second = compute_fifo_pnl(
        [fill(1, "BUY", 10, 100, 10), fill(2, "SELL", 4, 105, 4), fill(3, "SELL", 6, 95, 6)],
        allow_short=True,
    )
    assert (first.gross_pnl, first.charges, first.net_pnl) == (D("20"), D("8"), D("12"))
    assert first.position_after == 6
    assert (second.gross_pnl, second.charges, second.net_pnl) == (D("-30"), D("12"), D("-42"))
    assert second.position_after == 0


def test_fifo_closes_oldest_lot_first():
    *_, sell = compute_fifo_pnl(
        [fill(1, "BUY", 5, 100), fill(2, "BUY", 5, 110), fill(3, "SELL", 7, 120)],
        allow_short=True,
    )
    assert sell.gross_pnl == D("120")  # 5 x 20 + 2 x 10
    assert sell.avg_entry_price == D("102.8571")
    assert sell.position_after == 3


def test_intraday_short_then_cover():
    short, cover = compute_fifo_pnl(
        [fill(1, "SELL", 10, 200), fill(2, "BUY", 10, 190)], allow_short=True
    )
    assert short.opened_quantity == 10 and short.position_after == -10
    assert cover.gross_pnl == D("100") and cover.position_after == 0


def test_position_flip_closes_then_opens():
    _, flip = compute_fifo_pnl([fill(1, "BUY", 5, 100), fill(2, "SELL", 8, 110)], allow_short=True)
    assert flip.closed_quantity == 5 and flip.opened_quantity == 3
    assert flip.gross_pnl == D("50")
    assert flip.position_after == -3


def test_delivery_sell_without_recorded_buy_is_unmatched():
    (sell,) = compute_fifo_pnl([fill(1, "SELL", 10, 500, 7)], allow_short=False)
    assert sell.unmatched_quantity == 10 and sell.opened_quantity == 0
    assert sell.gross_pnl == D("0")
    assert sell.charges == D("7") and sell.net_pnl == D("-7")
    assert sell.position_after == 0


def test_missing_charges_are_flagged():
    _, sell = compute_fifo_pnl(
        [fill(1, "BUY", 1, 100, None), fill(2, "SELL", 1, 101, 1)], allow_short=True
    )
    assert sell.charges_complete is False
    assert sell.gross_pnl == D("1")
