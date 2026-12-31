"""Zerodha Kite Connect service.

Wraps the synchronous ``kiteconnect.KiteConnect`` SDK as an async-friendly,
process-wide singleton. Blocking SDK calls are dispatched to a thread pool via
:func:`asyncio.to_thread`, and per-endpoint rate limiting is enforced with
:class:`~app.core.rate_limiter.AsyncRateLimiter` so the caller never trips
Zerodha's server-side quotas.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Any

from kiteconnect import KiteConnect
from kiteconnect.exceptions import KiteException, TokenException

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AnalysisError,
    AuthenticationError,
    ConfigurationError,
    KiteServiceError,
)
from app.core.logging import get_logger
from app.core.rate_limiter import AsyncRateLimiter
from app.core.schemas import (
    Candle,
    ConvertPositionRequest,
    Holding,
    ModifyGTTRequest,
    ModifyMFSIPRequest,
    PlaceGTTRequest,
    PlaceMFOrderRequest,
    PlaceMFSIPRequest,
    PlaceOrderRequest,
    Position,
    SessionResponse,
)
from app.services.session_store import SessionStore

logger = get_logger(__name__)


def _extract(result: Any, key: str, default: Any = None) -> Any:
    """Best-effort extraction of an id from a heterogeneous SDK response.

    Different SDK methods return either the raw id (str/int) or a dict wrapping
    it (e.g. ``{"trigger_id": 123}``). This normalises both shapes.

    Args:
        result: The raw SDK return value.
        key: The dict key to look up when ``result`` is a mapping.
        default: Fallback when the key is absent.

    Returns:
        The extracted value.
    """
    if isinstance(result, dict):
        return result.get(key, default if default is not None else result)
    return result if result is not None else default


class KiteService:
    """Singleton wrapper around the Kite Connect SDK.

    Use :meth:`get_instance` to obtain the shared instance. Direct construction
    is supported for testing with injected settings / clients.

    Args:
        settings: Application settings. Defaults to the cached global settings.
        client: Optional pre-built :class:`KiteConnect` client (used in tests).
    """

    _instance: "KiteService | None" = None
    _lock = asyncio.Lock()

    def __init__(
        self,
        settings: Settings | None = None,
        client: KiteConnect | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        if not self._settings.kite_api_key:
            raise ConfigurationError("KITE_API_KEY is not configured.")

        self._kite = client or KiteConnect(api_key=self._settings.kite_api_key)
        self._access_token: str | None = self._settings.kite_access_token
        if self._access_token:
            self._kite.set_access_token(self._access_token)

        self._historical_limiter = AsyncRateLimiter(
            self._settings.historical_rate_limit, period=1.0, name="historical"
        )
        self._order_limiter = AsyncRateLimiter(
            self._settings.order_rate_limit, period=1.0, name="orders"
        )
        self._quote_limiter = AsyncRateLimiter(
            self._settings.quote_rate_limit, period=1.0, name="quote"
        )
        self._general_limiter = AsyncRateLimiter(
            self._settings.general_rate_limit, period=1.0, name="general"
        )

        # Per-exchange {tradingsymbol -> token} maps, cached for the trading day.
        self._instrument_cache: dict[str, tuple[date, dict[str, int]]] = {}

        # Alerts are not exposed by the SDK; register their routes so we can use
        # the client's internal HTTP layer (which handles auth headers/signing).
        self._register_alert_routes()

    def _register_alert_routes(self) -> None:
        """Add alert endpoint routes to the client's route table."""
        alert_routes = {
            "alerts": "/alerts",
            "alert.place": "/alerts",
            "alert.info": "/alerts/{uuid}",
            "alert.modify": "/alerts/{uuid}",
            "alert.delete": "/alerts",
            "alert.history": "/alerts/{uuid}/history",
        }
        # Copy to the instance to avoid mutating the shared class-level table.
        self._kite._routes = {**self._kite._routes, **alert_routes}

    # ------------------------------------------------------------------ #
    # Singleton access
    # ------------------------------------------------------------------ #

    @classmethod
    async def get_instance(cls) -> "KiteService":
        """Return the shared, lazily-constructed :class:`KiteService`."""
        if cls._instance is None:
            async with cls._lock:
                if cls._instance is None:
                    instance = cls()
                    await instance.restore_session()
                    cls._instance = instance
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Clear the cached singleton (primarily for tests)."""
        cls._instance = None

    # ------------------------------------------------------------------ #
    # Properties
    # ------------------------------------------------------------------ #

    @property
    def access_token(self) -> str | None:
        """The access token currently in use (from the login flow, a saved login, or env)."""
        return self._access_token

    @property
    def is_authenticated(self) -> bool:
        """Whether an access token has been set on the client."""
        return bool(self._access_token)

    def _require_auth(self) -> None:
        if not self.is_authenticated:
            raise AuthenticationError("No active Kite session. Complete the login flow first.")

    async def _execute(self, limiter: AsyncRateLimiter | None, func, *args, **kwargs):
        """Run a blocking SDK call in a thread with auth + rate limiting.

        Args:
            limiter: Rate limiter to acquire before the call, or ``None``.
            func: The bound SDK method to invoke.
            *args, **kwargs: Arguments forwarded to ``func``.

        Returns:
            Whatever the SDK method returns.

        Raises:
            KiteServiceError: If the underlying SDK call raises.
        """
        self._require_auth()
        if limiter is not None:
            await limiter.acquire()
        try:
            return await asyncio.to_thread(func, *args, **kwargs)
        except TokenException as exc:
            # Expired (06:00 IST) or revoked: forget it, so callers see "not logged in"
            # (and the UI asks to connect Kite) instead of failing on every call.
            if self._access_token is not None:
                logger.warning("Kite rejected the access token (%s); log in again.", exc)
                self._access_token = None
                await self._forget_saved_session()
            raise AuthenticationError(
                f"Kite session is no longer valid: {exc}. Log in again."
            ) from exc
        except KiteException as exc:
            name = getattr(func, "__name__", "kite call")
            raise KiteServiceError(f"{name} failed: {exc}") from exc

    # ------------------------------------------------------------------ #
    # Authentication
    # ------------------------------------------------------------------ #

    def _session_store(self) -> SessionStore | None:
        if not self._settings.kite_api_secret:
            return None  # no key to encrypt with: the session lasts until the next restart
        from app.db.session import get_sessionmaker

        return SessionStore(get_sessionmaker(), self._settings.kite_api_secret)

    async def restore_session(self) -> bool:
        """Use the token saved by the last login, if it is still valid. Returns True if restored.

        A saved login wins over ``KITE_ACCESS_TOKEN``, which is usually older.
        """
        store = self._session_store()
        if store is None:
            return False
        try:
            saved = await store.load()
        except Exception:  # the service still starts; the user can log in again
            logger.exception("Could not read the saved Kite session.")
            return False
        if saved is None:
            return False
        self._access_token = saved.access_token
        self._kite.set_access_token(saved.access_token)
        logger.info(
            "Kite session restored for user_id=%s (logged in %s).",
            saved.user_id,
            saved.login_time.isoformat(),
        )
        return True

    async def _forget_saved_session(self) -> None:
        store = self._session_store()
        if store is None:
            return
        try:
            await store.clear()
        except Exception:
            logger.exception("Could not delete the saved Kite session.")

    def get_login_url(self) -> str:
        """Return the Kite Connect login URL for the configured API key."""
        return self._kite.login_url()

    async def generate_session(self, request_token: str) -> SessionResponse:
        """Exchange a request token for an access token and persist it.

        Args:
            request_token: The one-time token returned by Kite after user login.

        Returns:
            A :class:`SessionResponse` with user metadata and the access token.

        Raises:
            AuthenticationError: If the token exchange fails.
        """
        if not self._settings.kite_api_secret:
            raise ConfigurationError("KITE_API_SECRET is not configured.")
        try:
            data = await asyncio.to_thread(
                self._kite.generate_session,
                request_token,
                api_secret=self._settings.kite_api_secret,
            )
        except KiteException as exc:
            raise AuthenticationError(f"Failed to generate session: {exc}") from exc

        self._access_token = data["access_token"]
        self._kite.set_access_token(self._access_token)
        logger.info("Kite session established for user_id=%s", data.get("user_id"))
        if store := self._session_store():
            try:
                await store.save(self._access_token, data.get("user_id"))
            except Exception:  # logged in either way; only a restart would lose it
                logger.exception("Could not save the Kite session; it will not survive a restart.")

        return SessionResponse(
            user_id=data["user_id"],
            user_name=data.get("user_name"),
            access_token=data["access_token"],
            login_time=data.get("login_time"),
        )

    async def logout(self) -> bool:
        """Invalidate the current access token (logout).

        Returns:
            ``True`` if the session was invalidated.
        """
        result = await self._execute(self._general_limiter, self._kite.invalidate_access_token)
        self._access_token = None
        await self._forget_saved_session()
        logger.info("Kite session invalidated (logout).")
        return bool(result)

    # ------------------------------------------------------------------ #
    # User
    # ------------------------------------------------------------------ #

    async def get_profile(self) -> dict[str, Any]:
        """Retrieve the authenticated user's profile."""
        return await self._execute(self._general_limiter, self._kite.profile)

    async def get_margins(self, segment: str | None = None) -> dict[str, Any]:
        """Retrieve funds and margin details.

        Args:
            segment: Optional segment (``"equity"`` or ``"commodity"``). When
                omitted, margins for all segments are returned.
        """
        return await self._execute(self._general_limiter, self._kite.margins, segment)

    # ------------------------------------------------------------------ #
    # Market data
    # ------------------------------------------------------------------ #

    async def get_historical_rows(
        self,
        instrument_token: int,
        from_date: datetime,
        to_date: datetime,
        interval: str,
        *,
        continuous: bool = False,
        oi: bool = False,
        background: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch raw historical candles (Kite's dicts), honouring the rate limit.

        ``background`` requests wait while any other historical request is waiting.

        Each row has ``date`` (timezone-aware, IST), ``open``, ``high``,
        ``low``, ``close``, ``volume`` and, with ``oi=True``, ``oi``.
        """
        self._require_auth()
        await self._historical_limiter.acquire(background=background)
        try:
            return await asyncio.to_thread(
                self._kite.historical_data,
                instrument_token,
                from_date,
                to_date,
                interval,
                continuous=continuous,
                oi=oi,
            )
        except KiteException as exc:
            raise KiteServiceError(f"Historical data request failed: {exc}") from exc

    async def get_historical_data(
        self,
        instrument_token: int,
        from_date: datetime,
        to_date: datetime,
        interval: str,
        *,
        continuous: bool = False,
        oi: bool = False,
    ) -> list[Candle]:
        """Fetch historical OHLCV candles as :class:`Candle` objects, oldest first.

        Only screens and the 500-stock market scan use this, so it yields to the
        downloads that live trading decisions wait for.

        Args:
            instrument_token: Numeric instrument token.
            from_date: Start of the range (inclusive).
            to_date: End of the range (inclusive).
            interval: Candle interval, e.g. ``"5minute"`` or ``"day"``.
            continuous: Whether to stitch continuous futures data.
            oi: Whether to include open interest.
        """
        raw = await self.get_historical_rows(
            instrument_token,
            from_date,
            to_date,
            interval,
            continuous=continuous,
            oi=oi,
            background=True,
        )
        return [
            Candle(
                timestamp=row["date"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row.get("volume", 0) or 0,
            )
            for row in raw
        ]

    async def get_instruments(self, exchange: str | None = None) -> list[dict[str, Any]]:
        """Retrieve the instrument master dump (optionally for one exchange).

        Args:
            exchange: Optional exchange filter, e.g. ``"NSE"``.

        Returns:
            A list of instrument records (tradingsymbol, instrument_token, ...).
        """
        return await self._execute(self._general_limiter, self._kite.instruments, exchange)

    async def resolve_instrument_token(self, tradingsymbol: str, exchange: str = "NSE") -> int:
        """Resolve a tradingsymbol to its numeric instrument token.

        The instrument dump for the exchange is cached for the trading day, so
        repeated lookups avoid re-fetching the (large) master list.

        Args:
            tradingsymbol: Symbol such as ``"INFY"`` (case-insensitive).
            exchange: Exchange the symbol belongs to (default ``"NSE"``).

        Returns:
            The instrument token.

        Raises:
            AnalysisError: If the symbol cannot be found on the exchange.
        """
        mapping = await self._symbol_map(exchange)
        token = mapping.get(tradingsymbol.upper())
        if token is None:
            raise AnalysisError(f"Symbol '{exchange}:{tradingsymbol}' not found.")
        return token

    async def _symbol_map(self, exchange: str) -> dict[str, int]:
        """Return a cached ``{tradingsymbol -> instrument_token}`` map."""
        today = date.today()
        cached = self._instrument_cache.get(exchange)
        if cached and cached[0] == today:
            return cached[1]
        instruments = await self.get_instruments(exchange)
        mapping = {
            row["tradingsymbol"].upper(): int(row["instrument_token"]) for row in instruments
        }
        self._instrument_cache[exchange] = (today, mapping)
        logger.info("Cached %d instruments for exchange=%s", len(mapping), exchange)
        return mapping

    async def get_quote(self, instruments: list[str]) -> dict[str, Any]:
        """Retrieve full market quotes for one or more instruments.

        Args:
            instruments: Identifiers like ``"NSE:INFY"`` or instrument tokens.
        """
        return await self._execute(self._quote_limiter, self._kite.quote, instruments)

    async def get_ohlc(self, instruments: list[str]) -> dict[str, Any]:
        """Retrieve OHLC + last price quotes for one or more instruments."""
        return await self._execute(self._quote_limiter, self._kite.ohlc, instruments)

    async def get_ltp(self, instruments: list[str]) -> dict[str, Any]:
        """Retrieve last traded price for one or more instruments."""
        return await self._execute(self._quote_limiter, self._kite.ltp, instruments)

    # ------------------------------------------------------------------ #
    # Orders
    # ------------------------------------------------------------------ #

    async def place_order(self, order: PlaceOrderRequest) -> str:
        """Place an order, honouring the order rate limit.

        Args:
            order: Validated order request.

        Returns:
            The broker-assigned order id.

        Raises:
            KiteServiceError: If order placement fails.
        """
        self._require_auth()
        await self._order_limiter.acquire()

        params: dict[str, Any] = {
            "variety": order.variety.value,
            "exchange": order.exchange,
            "tradingsymbol": order.tradingsymbol,
            "transaction_type": order.transaction_type.value,
            "quantity": order.quantity,
            "product": order.product.value,
            "order_type": order.order_type.value,
        }
        optional = {
            "price": order.price,
            "trigger_price": order.trigger_price,
            "validity": order.validity.value if order.validity else None,
            "validity_ttl": order.validity_ttl,
            "disclosed_quantity": order.disclosed_quantity,
            "iceberg_legs": order.iceberg_legs,
            "iceberg_quantity": order.iceberg_quantity,
            "market_protection": order.market_protection,
            "tag": order.tag,
        }
        params.update({k: v for k, v in optional.items() if v is not None})

        try:
            order_id = await asyncio.to_thread(self._kite.place_order, **params)
        except KiteException as exc:
            raise KiteServiceError(f"Order placement failed: {exc}") from exc

        logger.info("Order placed: id=%s symbol=%s", order_id, order.tradingsymbol)
        return str(order_id)

    async def modify_order(self, variety: str, order_id: str, changes: dict[str, Any]) -> str:
        """Modify an open / pending order.

        Args:
            variety: Order variety (e.g. ``"regular"``).
            order_id: The order id to modify.
            changes: Non-null fields to update (quantity, price, ...).

        Returns:
            The order id.
        """
        result = await self._execute(
            self._order_limiter,
            self._kite.modify_order,
            variety=variety,
            order_id=order_id,
            **changes,
        )
        logger.info("Order modified: id=%s", order_id)
        return str(result)

    async def cancel_order(
        self, variety: str, order_id: str, parent_order_id: str | None = None
    ) -> str:
        """Cancel an open / pending order and return its id."""
        result = await self._execute(
            self._order_limiter,
            self._kite.cancel_order,
            variety=variety,
            order_id=order_id,
            parent_order_id=parent_order_id,
        )
        logger.info("Order cancelled: id=%s", order_id)
        return str(result)

    async def get_orders(self) -> list[dict[str, Any]]:
        """Retrieve the full order book (open and executed)."""
        return await self._execute(self._general_limiter, self._kite.orders)

    async def get_order_history(self, order_id: str) -> list[dict[str, Any]]:
        """Retrieve the state-transition history of a single order."""
        return await self._execute(self._general_limiter, self._kite.order_history, order_id)

    async def get_trades(self) -> list[dict[str, Any]]:
        """Retrieve all executed trades for the day."""
        return await self._execute(self._general_limiter, self._kite.trades)

    async def get_order_trades(self, order_id: str) -> list[dict[str, Any]]:
        """Retrieve the trades generated by a specific order."""
        return await self._execute(self._general_limiter, self._kite.order_trades, order_id)

    # ------------------------------------------------------------------ #
    # Portfolio
    # ------------------------------------------------------------------ #

    async def get_positions(self) -> list[Position]:
        """Return the day's net positions."""
        self._require_auth()
        try:
            data = await asyncio.to_thread(self._kite.positions)
        except KiteException as exc:
            raise KiteServiceError(f"Positions request failed: {exc}") from exc
        return [Position(**pos) for pos in data.get("net", [])]

    async def get_holdings(self) -> list[Holding]:
        """Return long-term equity holdings."""
        self._require_auth()
        try:
            data = await asyncio.to_thread(self._kite.holdings)
        except KiteException as exc:
            raise KiteServiceError(f"Holdings request failed: {exc}") from exc
        return [Holding(**h) for h in data]

    async def convert_position(self, req: ConvertPositionRequest) -> bool:
        """Convert the margin product of an open position."""
        result = await self._execute(
            self._general_limiter,
            self._kite.convert_position,
            exchange=req.exchange,
            tradingsymbol=req.tradingsymbol,
            transaction_type=req.transaction_type.value,
            position_type=req.position_type,
            quantity=req.quantity,
            old_product=req.old_product.value,
            new_product=req.new_product.value,
        )
        return bool(result)

    async def get_auctions(self) -> list[dict[str, Any]]:
        """Retrieve the list of instruments available for auction."""
        return await self._execute(self._general_limiter, self._kite.get_auction_instruments)

    # ------------------------------------------------------------------ #
    # GTT (Good-Till-Triggered)
    # ------------------------------------------------------------------ #

    async def place_gtt(self, req: PlaceGTTRequest) -> int:
        """Create a GTT trigger and return its id."""
        result = await self._execute(
            self._general_limiter,
            self._kite.place_gtt,
            trigger_type=req.trigger_type.value,
            tradingsymbol=req.tradingsymbol,
            exchange=req.exchange,
            trigger_values=req.trigger_values,
            last_price=req.last_price,
            orders=[leg.model_dump(mode="json") for leg in req.orders],
        )
        return int(_extract(result, "trigger_id"))

    async def get_gtts(self) -> list[dict[str, Any]]:
        """Retrieve all GTT triggers in the order book."""
        return await self._execute(self._general_limiter, self._kite.get_gtts)

    async def get_gtt(self, trigger_id: int) -> dict[str, Any]:
        """Retrieve a single GTT trigger by id."""
        return await self._execute(self._general_limiter, self._kite.get_gtt, trigger_id)

    async def modify_gtt(self, trigger_id: int, req: ModifyGTTRequest) -> int:
        """Modify an existing GTT trigger and return its id."""
        result = await self._execute(
            self._general_limiter,
            self._kite.modify_gtt,
            trigger_id=trigger_id,
            trigger_type=req.trigger_type.value,
            tradingsymbol=req.tradingsymbol,
            exchange=req.exchange,
            trigger_values=req.trigger_values,
            last_price=req.last_price,
            orders=[leg.model_dump(mode="json") for leg in req.orders],
        )
        return int(_extract(result, "trigger_id"))

    async def delete_gtt(self, trigger_id: int) -> int:
        """Delete a GTT trigger and return its id."""
        result = await self._execute(self._general_limiter, self._kite.delete_gtt, trigger_id)
        return int(_extract(result, "trigger_id"))

    # ------------------------------------------------------------------ #
    # Alerts (implemented via the SDK's internal HTTP layer)
    # ------------------------------------------------------------------ #

    async def create_alert(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a new alert."""
        return await self._execute(
            self._general_limiter, self._kite._post, "alert.place", None, payload
        )

    async def get_alerts(self) -> list[dict[str, Any]]:
        """Retrieve all alerts for the user."""
        return await self._execute(self._general_limiter, self._kite._get, "alerts")

    async def get_alert(self, uuid: str) -> dict[str, Any]:
        """Retrieve a single alert by uuid."""
        return await self._execute(
            self._general_limiter, self._kite._get, "alert.info", {"uuid": uuid}
        )

    async def modify_alert(self, uuid: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Modify an existing alert."""
        return await self._execute(
            self._general_limiter, self._kite._put, "alert.modify", {"uuid": uuid}, payload
        )

    async def delete_alert(self, uuid: str) -> dict[str, Any]:
        """Delete an alert by uuid."""
        return await self._execute(
            self._general_limiter, self._kite._delete, "alert.delete", None, {"uuid": uuid}
        )

    async def get_alert_history(self, uuid: str) -> list[dict[str, Any]]:
        """Retrieve the trigger history of a specific alert."""
        return await self._execute(
            self._general_limiter, self._kite._get, "alert.history", {"uuid": uuid}
        )

    # ------------------------------------------------------------------ #
    # Mutual funds
    # ------------------------------------------------------------------ #

    async def get_mf_orders(self, order_id: str | None = None) -> Any:
        """Retrieve MF orders (all, or a single order by id)."""
        return await self._execute(self._general_limiter, self._kite.mf_orders, order_id)

    async def place_mf_order(self, req: PlaceMFOrderRequest) -> str:
        """Place a mutual fund buy / sell order and return the order id."""
        result = await self._execute(
            self._general_limiter,
            self._kite.place_mf_order,
            tradingsymbol=req.tradingsymbol,
            transaction_type=req.transaction_type.value,
            quantity=req.quantity,
            amount=req.amount,
            tag=req.tag,
        )
        return str(_extract(result, "order_id"))

    async def cancel_mf_order(self, order_id: str) -> str:
        """Cancel a mutual fund order."""
        result = await self._execute(self._general_limiter, self._kite.cancel_mf_order, order_id)
        return str(_extract(result, "order_id", default=order_id))

    async def get_mf_sips(self, sip_id: str | None = None) -> Any:
        """Retrieve MF SIPs (all, or a single SIP by id)."""
        return await self._execute(self._general_limiter, self._kite.mf_sips, sip_id)

    async def place_mf_sip(self, req: PlaceMFSIPRequest) -> str:
        """Create a mutual fund SIP and return the SIP id."""
        result = await self._execute(
            self._general_limiter,
            self._kite.place_mf_sip,
            tradingsymbol=req.tradingsymbol,
            amount=req.amount,
            instalments=req.instalments,
            frequency=req.frequency,
            initial_amount=req.initial_amount,
            instalment_day=req.instalment_day,
            tag=req.tag,
        )
        return str(_extract(result, "sip_id"))

    async def modify_mf_sip(self, sip_id: str, req: ModifyMFSIPRequest) -> str:
        """Modify an existing SIP and return its id."""
        result = await self._execute(
            self._general_limiter,
            self._kite.modify_mf_sip,
            sip_id=sip_id,
            amount=req.amount,
            status=req.status,
            instalments=req.instalments,
            frequency=req.frequency,
            instalment_day=req.instalment_day,
        )
        return str(_extract(result, "sip_id", default=sip_id))

    async def cancel_mf_sip(self, sip_id: str) -> str:
        """Cancel a SIP."""
        result = await self._execute(self._general_limiter, self._kite.cancel_mf_sip, sip_id)
        return str(_extract(result, "sip_id", default=sip_id))

    async def get_mf_holdings(self) -> list[dict[str, Any]]:
        """Retrieve mutual fund holdings in the DEMAT."""
        return await self._execute(self._general_limiter, self._kite.mf_holdings)

    async def get_mf_instruments(self) -> list[dict[str, Any]]:
        """Retrieve the master list of tradable mutual funds."""
        return await self._execute(self._general_limiter, self._kite.mf_instruments)

    # ------------------------------------------------------------------ #
    # Margin & charge calculators
    # ------------------------------------------------------------------ #

    async def get_order_margins(self, params: list[dict[str, Any]]) -> Any:
        """Calculate margins required for a list of orders."""
        return await self._execute(self._general_limiter, self._kite.order_margins, params)

    async def get_basket_margins(
        self, params: list[dict[str, Any]], *, consider_positions: bool = True
    ) -> Any:
        """Calculate combined margins for a basket of (spread) orders."""
        return await self._execute(
            self._general_limiter,
            self._kite.basket_order_margins,
            params,
            consider_positions=consider_positions,
        )

    async def get_order_charges(self, params: list[dict[str, Any]]) -> Any:
        """Calculate order-wise charges (brokerage, taxes) for an order book."""
        return await self._execute(
            self._general_limiter, self._kite.get_virtual_contract_note, params
        )
