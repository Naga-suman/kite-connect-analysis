"""Order ledger, charges, P&L, postback and instrument master, end to end."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_kite_service
from app.core.config import get_settings
from app.core.exceptions import KiteServiceError
from app.db.session import get_sessionmaker
from app.main import create_app
from app.marketdata.calendar import now_ist
from app.services.ledger_service import postback_checksum
from app.services.order_tracker import OrderTracker

API_TOKEN = "test-api-token"
SECRET = "kite-secret"


def kite_order(order_id, side, avg, *, tag=None, status="COMPLETE", minute=0, qty=10):
    return {
        "order_id": order_id,
        "exchange_order_id": f"X{order_id}",
        "status": status,
        "status_message": None,
        "variety": "regular",
        "exchange": "NSE",
        "tradingsymbol": "INFY",
        "instrument_token": 408065,
        "transaction_type": side,
        "product": "MIS",
        "order_type": "MARKET",
        "validity": "DAY",
        "quantity": qty,
        "price": 0,
        "trigger_price": 0,
        "average_price": avg if status == "COMPLETE" else 0,
        "filled_quantity": qty if status == "COMPLETE" else 0,
        "pending_quantity": 0 if status == "COMPLETE" else qty,
        "cancelled_quantity": 0,
        "order_timestamp": datetime(2026, 12, 10, 9, 20 + minute),
        "exchange_timestamp": datetime(2026, 12, 10, 9, 20 + minute, 5),
        "tag": tag,
    }


class FakeKite:
    """Just enough of KiteService for the ledger."""

    def __init__(self) -> None:
        self.next_id = 123
        self.place_error: Exception | None = None
        self.sent_tags: list[str | None] = []
        self.orders: list[dict] = []
        self.trades: list[dict] = []
        self.charge_calls = 0

    async def place_order(self, order) -> str:
        self.sent_tags.append(order.tag)
        if self.place_error:
            raise self.place_error
        self.next_id += 1
        return f"ORDER{self.next_id - 1}"

    async def modify_order(self, variety, order_id, changes):
        return order_id

    async def cancel_order(self, variety, order_id, parent_order_id=None):
        return order_id

    async def get_orders(self):
        return self.orders

    async def get_trades(self):
        return self.trades

    async def get_order_charges(self, params):
        self.charge_calls += 1
        totals = {"BUY": 20, "SELL": 25}
        return [
            {
                "charges": {
                    "brokerage": 10,
                    "transaction_tax": 3,
                    "transaction_tax_type": "stt",
                    "exchange_turnover_charge": 4,
                    "sebi_turnover_charge": 0.01,
                    "stamp_duty": 1,
                    "gst": {"igst": 0, "cgst": 0, "sgst": 0, "total": 2},
                    "total": totals[p["transaction_type"]],
                }
            }
            for p in params
        ]

    is_authenticated = True
    ltp: dict[str, float] = {}

    async def get_ltp(self, instruments):
        return {i: {"last_price": self.ltp[i]} for i in instruments if i in self.ltp}

    async def get_instruments(self, exchange=None):
        return self.instrument_dump

    instrument_dump = [
        {
            "instrument_token": 408065,
            "exchange_token": 1594,
            "tradingsymbol": "INFY",
            "name": "INFOSYS",
            "exchange": "NSE",
            "segment": "NSE",
            "instrument_type": "EQ",
            "expiry": "",
            "strike": 0,
            "tick_size": 0.05,
            "lot_size": 1,
            "last_price": 0,
        },
        {
            "instrument_token": 2953217,
            "exchange_token": 11536,
            "tradingsymbol": "TCS",
            "name": "TATA CONSULTANCY SERV LT",
            "exchange": "NSE",
            "segment": "NSE",
            "instrument_type": "EQ",
            "expiry": "",
            "strike": 0,
            "tick_size": 0.05,
            "lot_size": 1,
            "last_price": 0,
        },
    ]


@pytest.fixture
def kite() -> FakeKite:
    return FakeKite()


@pytest.fixture
def client(kite, monkeypatch) -> TestClient:
    monkeypatch.setenv("SERVICE_API_KEY", API_TOKEN)
    monkeypatch.setenv("KITE_API_SECRET", SECRET)
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[get_kite_service] = lambda: kite
    return TestClient(app, headers={"X-API-Key": API_TOKEN})


ORDER = {"tradingsymbol": "INFY", "transaction_type": "BUY", "quantity": 10}


def test_placed_order_is_recorded_with_a_tag(client, kite):
    resp = client.post("/api/v1/orders/place", json=ORDER)
    assert resp.status_code == 201
    assert kite.sent_tags == ["kb1"]

    (row,) = client.get("/api/v1/ledger/orders").json()
    assert row["order_id"] == "ORDER123"
    assert row["status"] == "PLACED"
    assert row["source"] == "api"
    assert row["client_tag"] == "kb1"

    detail = client.get(f"/api/v1/ledger/orders/{row['id']}").json()
    assert [e["status"] for e in detail["events"]] == ["SUBMITTING", "PLACED"]
    assert detail["request_payload"]["quantity"] == 10


def test_client_tag_is_kept(client, kite):
    client.post("/api/v1/orders/place", json={**ORDER, "tag": "mystrategy"})
    assert kite.sent_tags == ["mystrategy"]


def test_rejected_order_is_recorded_as_failed(client, kite):
    kite.place_error = KiteServiceError("Order placement failed: insufficient funds")
    resp = client.post("/api/v1/orders/place", json=ORDER)
    assert resp.status_code == 502

    (row,) = client.get("/api/v1/ledger/orders").json()
    assert row["status"] == "FAILED"
    assert row["order_id"] is None
    assert "insufficient funds" in row["error"]


def test_lost_response_is_unknown_then_linked_by_tag(client, kite):
    kite.place_error = TimeoutError("read timed out")
    with pytest.raises(TimeoutError):
        client.post("/api/v1/orders/place", json=ORDER)
    (row,) = client.get("/api/v1/ledger/orders").json()
    assert row["status"] == "UNKNOWN"

    # Kite did get it: the sync finds it by the tag and fills in the row.
    kite.orders = [kite_order("ORDER999", "BUY", 1500, tag=row["client_tag"])]
    summary = client.post("/api/v1/ledger/sync").json()
    assert summary["orders_created"] == 0

    (linked,) = client.get("/api/v1/ledger/orders").json()
    assert linked["id"] == row["id"]
    assert linked["order_id"] == "ORDER999"
    assert linked["status"] == "COMPLETE"


def test_sync_records_fills_charges_and_pnl(client, kite):
    client.post("/api/v1/orders/place", json=ORDER)  # -> ORDER123, tag kb1
    kite.orders = [
        kite_order("ORDER123", "BUY", 1500, tag="kb1", minute=0),
        kite_order("EXT1", "SELL", 1510, minute=5),  # placed from the Kite app
    ]
    kite.trades = [
        {
            "trade_id": "T1",
            "order_id": "ORDER123",
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "transaction_type": "BUY",
            "product": "MIS",
            "quantity": 10,
            "average_price": 1500,
            "fill_timestamp": datetime(2026, 12, 10, 9, 20, 5),
        },
        {
            "trade_id": "T2",
            "order_id": "EXT1",
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "transaction_type": "SELL",
            "product": "MIS",
            "quantity": 10,
            "average_price": 1510,
            "fill_timestamp": datetime(2026, 12, 10, 9, 25, 5),
        },
    ]

    summary = client.post("/api/v1/ledger/sync").json()
    assert summary["orders_seen"] == 2
    assert summary["orders_created"] == 1
    assert summary["orders_updated"] == 1
    assert summary["trades_saved"] == 2
    assert summary["charges_calculated"] == 2
    assert summary["positions_repriced"] == 1
    assert summary["warnings"] == []

    rows = {r["order_id"]: r for r in client.get("/api/v1/ledger/orders").json()}
    assert rows["EXT1"]["source"] == "external"
    assert rows["ORDER123"]["charges"]["total"] == 20
    sell = rows["EXT1"]
    assert sell["charges"]["total"] == 25
    assert sell["pnl"]["gross_pnl"] == 100  # 10 x (1510 - 1500)
    assert sell["pnl"]["charges"] == 45  # 20 entry + 25 exit
    assert sell["pnl"]["net_pnl"] == 55
    assert sell["pnl"]["position_after"] == 0

    detail = client.get(f"/api/v1/ledger/orders/{rows['ORDER123']['id']}").json()
    assert [t["trade_id"] for t in detail["trades"]] == ["T1"]
    assert detail["events"][-1]["status"] == "COMPLETE"
    assert detail["events"][-1]["event_source"] == "sync"

    report = client.get("/api/v1/ledger/pnl?from_date=2026-12-10&to_date=2026-12-10").json()
    assert report["trades_closed"] == 1 and report["winners"] == 1
    assert report["gross_pnl"] == 100
    assert report["net_pnl"] == 55
    assert report["all_charges_paid"] == 45

    # A second sync changes nothing and asks Kite for no more charges.
    calls = kite.charge_calls
    again = client.post("/api/v1/ledger/sync").json()
    assert (again["orders_created"], again["orders_updated"], again["trades_saved"]) == (0, 0, 0)
    assert kite.charge_calls == calls
    assert len(client.get(f"/api/v1/ledger/orders/{rows['ORDER123']['id']}").json()["events"]) == 3


def test_status_changes_are_recorded_as_events(client, kite):
    kite.orders = [kite_order("O1", "BUY", 0, status="OPEN")]
    client.post("/api/v1/ledger/sync")
    kite.orders = [kite_order("O1", "BUY", 1500, status="COMPLETE")]
    client.post("/api/v1/ledger/sync")

    (row,) = client.get("/api/v1/ledger/orders").json()
    events = client.get(f"/api/v1/ledger/orders/{row['id']}").json()["events"]
    assert [e["status"] for e in events] == ["OPEN", "COMPLETE"]


def test_modify_and_cancel_are_logged(client):
    client.post("/api/v1/orders/place", json=ORDER)
    client.put("/api/v1/orders/regular/ORDER123", json={"quantity": 5})
    client.delete("/api/v1/orders/regular/ORDER123")
    (row,) = client.get("/api/v1/ledger/orders").json()
    events = client.get(f"/api/v1/ledger/orders/{row['id']}").json()["events"]
    assert [e["event_source"] for e in events] == ["place", "place", "modify", "cancel"]
    assert events[2]["data"] == {"quantity": 5}


def postback(order: dict, secret: str = SECRET) -> dict:
    body = {
        k: (v.strftime("%Y-%m-%d %H:%M:%S") if isinstance(v, datetime) else v)
        for k, v in order.items()
    }
    body["checksum"] = postback_checksum(body["order_id"], body["order_timestamp"], secret)
    return body


def test_postback_updates_the_order_without_api_key(client, kite):
    client.post("/api/v1/orders/place", json=ORDER)
    body = postback(kite_order("ORDER123", "BUY", 1500, tag="kb1"))

    resp = client.post("/api/v1/postback", json=body, headers={"X-API-Key": ""})
    assert resp.status_code == 200
    assert resp.json()["status"] == "COMPLETE"

    (row,) = client.get("/api/v1/ledger/orders").json()
    assert row["status"] == "COMPLETE"
    assert row["charges"]["total"] == 20
    assert row["pnl"]["opened_quantity"] == 10


def test_postback_with_bad_checksum_is_refused(client):
    body = postback(kite_order("ORDER123", "BUY", 1500), secret="wrong")
    assert client.post("/api/v1/postback", json=body).status_code == 403
    assert client.get("/api/v1/ledger/orders").json() == []


def test_unreachable_database_is_a_clean_503(client, tmp_path, monkeypatch):
    from app.db.session import reset_engine

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/missing-dir/x.db")
    get_settings.cache_clear()
    reset_engine()

    resp = client.get("/api/v1/ledger/orders")
    assert resp.status_code == 503
    assert resp.json()["error"] == "DatabaseError"
    assert "Traceback" not in resp.text


def test_order_not_in_ledger_is_404(client):
    assert client.get("/api/v1/ledger/orders/999").status_code == 404


def test_pnl_report_rejects_reversed_dates(client):
    resp = client.get("/api/v1/ledger/pnl?from_date=2026-12-10&to_date=2026-12-01")
    assert resp.status_code == 422


def test_instrument_master_sync_and_search(client):
    assert client.post("/api/v1/instruments/sync?exchange=NSE").json() == {
        "upserted": 2,
        "deactivated": 0,
    }
    found = client.get("/api/v1/instruments?q=INF").json()
    assert [i["tradingsymbol"] for i in found] == ["INFY"]
    assert client.get("/api/v1/instruments?q=consultancy").json()[0]["tradingsymbol"] == "TCS"
    assert client.get("/api/v1/instruments/408065").json()["name"] == "INFOSYS"
    assert client.get("/api/v1/instruments/1").status_code == 404

    # Re-sync is an upsert, not a duplicate.
    assert client.post("/api/v1/instruments/sync?exchange=NSE").json()["upserted"] == 2
    assert len(client.get("/api/v1/instruments").json()) == 2


def test_instruments_missing_from_the_dump_are_deactivated(client, kite):
    client.post("/api/v1/instruments/sync?exchange=NSE")
    kite.instrument_dump = [i for i in FakeKite.instrument_dump if i["tradingsymbol"] == "INFY"]

    assert client.post("/api/v1/instruments/sync?exchange=NSE").json() == {
        "upserted": 1,
        "deactivated": 1,
    }
    assert [i["tradingsymbol"] for i in client.get("/api/v1/instruments").json()] == ["INFY"]
    everything = client.get("/api/v1/instruments?active_only=false").json()
    assert {i["tradingsymbol"]: i["is_active"] for i in everything} == {"INFY": True, "TCS": False}


def test_instrument_search_puts_the_best_matches_first(client):
    from app.db.models import Instrument
    from app.db.session import get_sessionmaker

    async def seed():
        async with get_sessionmaker()() as session:
            for token, symbol, name in [
                (1, "INFIBEAM", "INFIBEAM AVENUES"),
                (2, "INFY", "INFOSYS"),
                (3, "ABCINFRA", "ABC INFY HOLDINGS"),
                (4, "INFYBEES", "INFOSYS ETF"),
            ]:
                row = Instrument(instrument_token=token, tradingsymbol=symbol, name=name)
                row.exchange = "NSE"
                session.add(row)
            await session.commit()

    import asyncio

    asyncio.run(seed())
    found = client.get("/api/v1/instruments?q=infy").json()
    # exact symbol, then symbols starting with it (shorter first), then name matches
    assert [i["tradingsymbol"] for i in found] == ["INFY", "INFYBEES", "ABCINFRA"]
    found = client.get("/api/v1/instruments?q=INF").json()
    assert [i["tradingsymbol"] for i in found] == ["INFY", "INFIBEAM", "INFYBEES", "ABCINFRA"]


# --------------------------------------------------------------------------- #
# Order book screen and background tracking
# --------------------------------------------------------------------------- #

BOOK = "/api/v1/ledger/book?from_date=2026-12-10&to_date=2026-12-10"


def test_book_shows_realised_and_live_pnl(client, kite):
    bought = kite_order("B1", "BUY", 100, minute=0)
    more = kite_order("B2", "BUY", 110, minute=1)
    sold = kite_order("S1", "SELL", 120, minute=2, qty=15)
    kite.orders = [{**o, "product": "CNC"} for o in (bought, more, sold)]
    kite.ltp = {"NSE:INFY": 130.0}
    client.post("/api/v1/ledger/sync")

    book = client.get(BOOK).json()
    rows = {r["order_id"]: r for r in book["orders"]}
    # FIFO: the sell took all of B1 and half of B2.
    assert rows["B1"]["open_quantity"] == 0 and rows["B1"]["unrealised_pnl"] is None
    assert rows["B2"]["open_quantity"] == 5 and rows["B2"]["unrealised_pnl"] == 100
    assert rows["S1"]["pnl"]["gross_pnl"] == 250
    summary = book["summary"]
    assert (summary["orders"], summary["completed"], summary["winners"]) == (3, 3, 1)
    assert summary["net_pnl"] == rows["S1"]["pnl"]["net_pnl"]
    assert summary["unrealised_pnl"] == 100
    assert summary["charges_paid"] == 65
    assert book["tracking"]["enabled"] is False


def test_book_without_live_price_says_unknown_not_zero(client, kite):
    kite.orders = [{**kite_order("B1", "BUY", 100), "product": "CNC"}]
    client.post("/api/v1/ledger/sync")

    async def down(_):
        raise KiteServiceError("ltp failed")

    kite.get_ltp = down
    book = client.get(BOOK).json()
    assert book["price_error"] == "ltp failed"
    assert book["orders"][0]["open_quantity"] == 10
    assert book["summary"]["unrealised_pnl"] is None


def test_old_intraday_order_without_exit_is_flagged(client, kite):
    kite.orders = [kite_order("B1", "BUY", 100)]  # MIS, 10 December
    kite.ltp = {"NSE:INFY": 130.0}
    client.post("/api/v1/ledger/sync")
    (row,) = client.get(BOOK).json()["orders"]
    # Only a past date makes it "missing"; the fixed test date may still lie ahead.
    past = now_ist().date() > datetime(2026, 12, 10).date()
    assert row["exit_missing"] is past
    assert (row["unrealised_pnl"] is None) is past


def test_book_rejects_a_reversed_range(client):
    resp = client.get("/api/v1/ledger/book?from_date=2026-12-11&to_date=2026-12-10")
    assert resp.status_code >= 400


def test_charges_missed_on_an_earlier_day_are_retried(client, kite):
    real = kite.get_order_charges

    async def down(_):
        raise KiteServiceError("charges down")

    kite.orders = [kite_order("B1", "BUY", 100), kite_order("S1", "SELL", 110, minute=5)]
    kite.get_order_charges = down
    assert client.post("/api/v1/ledger/sync").json()["warnings"]
    kite.orders = []  # the next day Kite no longer lists them
    kite.get_order_charges = real
    assert client.post("/api/v1/ledger/sync").json()["charges_calculated"] == 2
    rows = {r["order_id"]: r for r in client.get("/api/v1/ledger/orders").json()}
    assert rows["S1"]["pnl"]["net_pnl"] == 55 and rows["S1"]["pnl"]["charges_complete"]


def tracker_for(kite) -> OrderTracker:
    async def get_kite():
        return kite

    return OrderTracker(get_settings(), get_sessionmaker(), get_kite)


def test_tracker_records_orders_by_itself(client, kite):
    kite.orders = [kite_order("B1", "BUY", 100), kite_order("S1", "SELL", 110, minute=5)]

    async def run():
        tracker = tracker_for(kite)
        await tracker.tick()
        await tracker.tick()  # nothing changed: harmless
        return tracker

    tracker = asyncio.run(run())
    assert tracker.last_error is None and tracker.last_sync_at is not None
    rows = {r["order_id"]: r for r in client.get("/api/v1/ledger/orders").json()}
    assert rows["S1"]["pnl"]["net_pnl"] == 55
    assert kite.charge_calls == 1


def test_tracker_reports_a_missing_login_then_recovers(client, kite):
    kite.is_authenticated = False
    kite.orders = [kite_order("B1", "BUY", 100)]

    async def run():
        tracker = tracker_for(kite)
        await tracker.tick()
        assert "not connected" in tracker.last_error
        kite.is_authenticated = True
        await tracker.tick()
        assert tracker.last_error is None

    asyncio.run(run())
    assert len(client.get("/api/v1/ledger/orders").json()) == 1


def test_sending_an_order_wakes_the_tracker(client, kite):
    woken = []
    client.app.state.order_tracker = SimpleNamespace(order_changed=lambda: woken.append(1))
    client.post("/api/v1/orders/place", json=ORDER)
    client.delete("/api/v1/orders/regular/ORDER123")
    assert len(woken) == 2


def test_a_sync_that_wins_the_race_is_not_overwritten(client, kite):
    """The order fills and is synced before our own 'placed' write lands."""
    place = kite.place_order

    async def place_then_sync(order):
        order_id = await place(order)
        kite.orders = [kite_order(order_id, "BUY", 1500, tag=order.tag)]
        await tracker_for(kite).tick()
        return order_id

    kite.place_order = place_then_sync
    assert client.post("/api/v1/orders/place", json=ORDER).status_code == 201
    (row,) = client.get("/api/v1/ledger/orders").json()
    assert row["status"] == "COMPLETE"


def test_live_order_is_reported_placed_even_if_saving_it_fails(client, kite, monkeypatch):
    async def broken(self, *_args, **_kwargs):
        raise SQLAlchemyError("connection lost")

    monkeypatch.setattr(AsyncSession, "refresh", broken)
    resp = client.post("/api/v1/orders/place", json=ORDER)
    assert resp.status_code == 201 and resp.json()["order_id"] == "ORDER123"
