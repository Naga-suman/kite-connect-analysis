"""API-level smoke tests using FastAPI's TestClient with dependency overrides."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_kite_service
from app.core.config import get_settings
from app.core.schemas import Candle, Holding, Position, SessionResponse
from app.main import create_app


class FakeKiteService:
    """In-memory stand-in for :class:`KiteService` used in tests."""

    def get_login_url(self) -> str:
        return "https://kite.zerodha.com/connect/login?api_key=test"

    async def generate_session(self, request_token: str) -> SessionResponse:
        return SessionResponse(user_id="AB1234", user_name="Test", access_token="tok")

    async def get_historical_data(self, token, from_date, to_date, interval, **_):
        start = datetime(2024, 1, 1)
        return [
            Candle(
                timestamp=start + timedelta(days=i),
                open=100 + i,
                high=101 + i,
                low=99 + i,
                close=100.5 + i,
                volume=1000,
            )
            for i in range(60)
        ]

    async def place_order(self, order) -> str:
        return "ORDER123"

    async def get_positions(self) -> list[Position]:
        return [
            Position(
                tradingsymbol="INFY",
                exchange="NSE",
                product="MIS",
                quantity=10,
                average_price=1500.0,
                last_price=1510.0,
                pnl=100.0,
            )
        ]

    async def get_holdings(self) -> list[Holding]:
        return [
            Holding(
                tradingsymbol="TCS",
                exchange="NSE",
                quantity=5,
                average_price=3200.0,
                last_price=3300.0,
                pnl=500.0,
            )
        ]

    # --- auth / user ---
    async def logout(self) -> bool:
        return True

    async def get_profile(self):
        return {"user_id": "AB1234", "user_name": "Test"}

    async def get_margins(self, segment=None):
        return {"equity": {"net": 10000.0}}

    # --- order management ---
    async def modify_order(self, variety, order_id, changes):
        return order_id

    async def cancel_order(self, variety, order_id, parent_order_id=None):
        return order_id

    async def get_orders(self):
        return [{"order_id": "1", "status": "COMPLETE"}]

    async def get_order_history(self, order_id):
        return [{"order_id": order_id, "status": "OPEN"}]

    async def get_trades(self):
        return [{"trade_id": "t1"}]

    async def get_order_trades(self, order_id):
        return [{"trade_id": "t1", "order_id": order_id}]

    # --- market ---
    async def get_instruments(self, exchange=None):
        return [{"tradingsymbol": "INFY", "instrument_token": 408065}]

    async def get_quote(self, instruments):
        return {instruments[0]: {"last_price": 1500.0}}

    async def get_ohlc(self, instruments):
        return {instruments[0]: {"ohlc": {"open": 1, "high": 2, "low": 0, "close": 1}}}

    async def get_ltp(self, instruments):
        return {instruments[0]: {"last_price": 1500.0}}

    # --- portfolio extras ---
    async def convert_position(self, req):
        return True

    async def get_auctions(self):
        return [{"auction_number": "A1"}]

    # --- gtt ---
    async def place_gtt(self, req):
        return 111

    async def get_gtts(self):
        return [{"id": 111}]

    async def get_gtt(self, trigger_id):
        return {"id": trigger_id}

    async def modify_gtt(self, trigger_id, req):
        return trigger_id

    async def delete_gtt(self, trigger_id):
        return trigger_id

    # --- alerts ---
    async def create_alert(self, payload):
        return {"uuid": "u1", **payload}

    async def get_alerts(self):
        return [{"uuid": "u1"}]

    async def get_alert(self, uuid):
        return {"uuid": uuid}

    async def modify_alert(self, uuid, payload):
        return {"uuid": uuid, **payload}

    async def delete_alert(self, uuid):
        return {"uuid": uuid, "deleted": True}

    async def get_alert_history(self, uuid):
        return [{"uuid": uuid, "triggered_at": "2024-01-01"}]

    # --- mutual funds ---
    async def get_mf_orders(self, order_id=None):
        return {"order_id": order_id} if order_id else [{"order_id": "m1"}]

    async def place_mf_order(self, req):
        return "m1"

    async def cancel_mf_order(self, order_id):
        return order_id

    async def get_mf_sips(self, sip_id=None):
        return {"sip_id": sip_id} if sip_id else [{"sip_id": "s1"}]

    async def place_mf_sip(self, req):
        return "s1"

    async def modify_mf_sip(self, sip_id, req):
        return sip_id

    async def cancel_mf_sip(self, sip_id):
        return sip_id

    async def get_mf_holdings(self):
        return [{"tradingsymbol": "INF"}]

    async def get_mf_instruments(self):
        return [{"tradingsymbol": "INF"}]

    # --- margins ---
    async def get_order_margins(self, params):
        return [{"total": 1000.0}]

    async def get_basket_margins(self, params, consider_positions=True):
        return {"initial": {"total": 1000.0}}

    async def get_order_charges(self, params):
        return [{"charges": {"total": 12.5}}]


API_TOKEN = "test-api-token"


@pytest.fixture
def make_client(monkeypatch):
    """Build a TestClient with the given SERVICE_API_KEY (None = unset)."""

    def _make(token: str | None = API_TOKEN, send_key: str | None = API_TOKEN) -> TestClient:
        if token is None:
            monkeypatch.delenv("SERVICE_API_KEY", raising=False)
        else:
            monkeypatch.setenv("SERVICE_API_KEY", token)
        get_settings.cache_clear()
        app = create_app()
        app.dependency_overrides[get_kite_service] = lambda: FakeKiteService()
        headers = {"X-API-Key": send_key} if send_key else {}
        return TestClient(app, headers=headers)

    yield _make
    get_settings.cache_clear()


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


def test_missing_api_key_is_rejected(make_client):
    resp = make_client(send_key=None).get("/api/v1/portfolio/positions")
    assert resp.status_code == 401


def test_wrong_api_key_is_rejected(make_client):
    resp = make_client(send_key="nope").post(
        "/api/v1/orders/place",
        json={"exchange": "NSE", "tradingsymbol": "INFY", "transaction_type": "BUY", "quantity": 1},
    )
    assert resp.status_code == 401


def test_api_refuses_when_token_not_configured(make_client):
    resp = make_client(token=None).get("/api/v1/portfolio/positions")
    assert resp.status_code == 503


def test_health_needs_no_api_key(make_client):
    assert make_client(send_key=None).get("/health").status_code == 200


def test_health(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_login_url(client: TestClient):
    resp = client.get("/api/v1/auth/login-url")
    assert resp.status_code == 200
    assert "login" in resp.json()["login_url"]


def test_session(client: TestClient):
    resp = client.post("/api/v1/auth/session", json={"request_token": "rt"})
    assert resp.status_code == 200
    assert resp.json()["access_token"] == "tok"


def test_scan(client: TestClient):
    resp = client.get("/api/v1/analysis/scan/408065?interval=day&lookback_days=90")
    assert resp.status_code == 200
    body = resp.json()
    assert body["instrument_token"] == 408065
    assert body["candle_count"] == 60
    assert "rsi" in body["indicators"]


def test_place_order(client: TestClient):
    payload = {
        "tradingsymbol": "INFY",
        "transaction_type": "BUY",
        "quantity": 1,
    }
    resp = client.post("/api/v1/orders/place", json=payload)
    assert resp.status_code == 201
    assert resp.json()["order_id"] == "ORDER123"


def test_positions_and_holdings(client: TestClient):
    positions = client.get("/api/v1/portfolio/positions")
    holdings = client.get("/api/v1/portfolio/holdings")
    assert positions.status_code == 200
    assert holdings.status_code == 200
    assert positions.json()[0]["tradingsymbol"] == "INFY"
    assert holdings.json()[0]["tradingsymbol"] == "TCS"


def test_logout(client: TestClient):
    resp = client.delete("/api/v1/auth/session")
    assert resp.status_code == 200
    assert resp.json()["success"] is True


def test_user_profile_and_margins(client: TestClient):
    assert client.get("/api/v1/user/profile").json()["user_id"] == "AB1234"
    assert "equity" in client.get("/api/v1/user/margins").json()


def test_order_management(client: TestClient):
    assert client.get("/api/v1/orders").json()[0]["order_id"] == "1"
    assert client.get("/api/v1/orders/trades").json()[0]["trade_id"] == "t1"
    assert client.get("/api/v1/orders/ABC/history").json()[0]["order_id"] == "ABC"
    assert client.get("/api/v1/orders/ABC/trades").json()[0]["order_id"] == "ABC"

    modify = client.put("/api/v1/orders/regular/ABC", json={"quantity": 5})
    assert modify.status_code == 200
    assert modify.json()["order_id"] == "ABC"

    cancel = client.delete("/api/v1/orders/regular/ABC")
    assert cancel.status_code == 200
    assert cancel.json()["order_id"] == "ABC"


def test_market_endpoints(client: TestClient):
    assert client.get("/api/v1/market/instruments").json()[0]["instrument_token"] == 408065
    assert client.get("/api/v1/market/quote?i=NSE:INFY").json()["NSE:INFY"]["last_price"] == 1500.0
    assert "NSE:INFY" in client.get("/api/v1/market/ltp?i=NSE:INFY").json()
    assert "NSE:INFY" in client.get("/api/v1/market/ohlc?i=NSE:INFY").json()


def test_portfolio_convert_and_auctions(client: TestClient):
    convert = client.put(
        "/api/v1/portfolio/positions",
        json={
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "transaction_type": "BUY",
            "quantity": 1,
            "old_product": "MIS",
            "new_product": "CNC",
        },
    )
    assert convert.status_code == 200
    assert convert.json()["success"] is True
    assert client.get("/api/v1/portfolio/holdings/auctions").json()[0]["auction_number"] == "A1"


def test_gtt_crud(client: TestClient):
    payload = {
        "tradingsymbol": "INFY",
        "exchange": "NSE",
        "trigger_values": [1400.0],
        "last_price": 1500.0,
        "orders": [{"transaction_type": "BUY", "quantity": 1, "price": 1400.0}],
    }
    created = client.post("/api/v1/gtt/triggers", json=payload)
    assert created.status_code == 201
    assert created.json()["trigger_id"] == 111
    assert client.get("/api/v1/gtt/triggers").json()[0]["id"] == 111
    assert client.get("/api/v1/gtt/triggers/111").json()["id"] == 111
    assert client.put("/api/v1/gtt/triggers/111", json=payload).json()["trigger_id"] == 111
    assert client.delete("/api/v1/gtt/triggers/111").json()["trigger_id"] == 111


def test_alerts_crud(client: TestClient):
    payload = {
        "name": "INFY above 1600",
        "lhs_exchange": "NSE",
        "lhs_tradingsymbol": "INFY",
        "operator": ">=",
        "rhs_constant": 1600.0,
    }
    created = client.post("/api/v1/alerts", json=payload)
    assert created.status_code == 201
    assert created.json()["uuid"] == "u1"
    assert client.get("/api/v1/alerts").json()[0]["uuid"] == "u1"
    assert client.get("/api/v1/alerts/u1").json()["uuid"] == "u1"
    assert client.put("/api/v1/alerts/u1", json=payload).json()["uuid"] == "u1"
    assert client.delete("/api/v1/alerts/u1").json()["deleted"] is True
    assert client.get("/api/v1/alerts/u1/history").json()[0]["uuid"] == "u1"


def test_mutual_funds(client: TestClient):
    assert client.get("/api/v1/mf/orders").json()[0]["order_id"] == "m1"
    assert client.get("/api/v1/mf/holdings").json()[0]["tradingsymbol"] == "INF"
    assert client.get("/api/v1/mf/instruments").json()[0]["tradingsymbol"] == "INF"

    order = client.post(
        "/api/v1/mf/orders",
        json={"tradingsymbol": "INF", "transaction_type": "BUY", "amount": 5000},
    )
    assert order.status_code == 201
    assert order.json()["order_id"] == "m1"
    assert client.delete("/api/v1/mf/orders/m1").json()["order_id"] == "m1"

    sip = client.post(
        "/api/v1/mf/sips",
        json={"tradingsymbol": "INF", "amount": 1000, "instalments": -1},
    )
    assert sip.status_code == 201
    assert sip.json()["sip_id"] == "s1"
    assert client.put("/api/v1/mf/sips/s1", json={"amount": 2000}).json()["sip_id"] == "s1"
    assert client.delete("/api/v1/mf/sips/s1").json()["sip_id"] == "s1"


def test_margin_calculators(client: TestClient):
    order = [
        {
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "transaction_type": "BUY",
            "product": "MIS",
            "order_type": "MARKET",
            "quantity": 1,
        }
    ]
    assert client.post("/api/v1/margins/orders", json=order).json()[0]["total"] == 1000.0
    assert "initial" in client.post("/api/v1/margins/basket", json=order).json()
    assert client.post("/api/v1/margins/charges", json=order).json()[0]["charges"]["total"] == 12.5


CALLBACK = "/kite/callback?action=login&type=login&status=success&request_token=rt"


def test_kite_callback_exchanges_token_without_api_key(make_client):
    seen = []

    class Recording(FakeKiteService):
        async def generate_session(self, request_token):
            seen.append(request_token)
            return SessionResponse(user_id="AB1234", access_token="SECRET-ACCESS")

    client = make_client(send_key=None)
    client.app.dependency_overrides[get_kite_service] = lambda: Recording()
    resp = client.get(CALLBACK)
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert seen == ["rt"]
    assert "AB1234" in resp.text
    assert "SECRET-ACCESS" not in resp.text


def test_kite_callback_rejects_failed_login(make_client):
    client = make_client(send_key=None)
    assert client.get("/kite/callback?action=login&status=cancelled").status_code == 400
    assert client.get("/kite/callback?status=success").status_code == 400


def test_kite_callback_shows_exchange_errors(make_client):
    from app.core.exceptions import AuthenticationError

    class Failing(FakeKiteService):
        async def generate_session(self, request_token):
            raise AuthenticationError("Token is invalid or has expired.")

    client = make_client(send_key=None)
    client.app.dependency_overrides[get_kite_service] = lambda: Failing()
    resp = client.get(CALLBACK)
    assert resp.status_code == 401
    assert "expired" in resp.text
