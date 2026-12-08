# tradingBot — Kite Connect API and Technical Analysis

`tradingBot` is a Python web service that talks to **Zerodha Kite Connect**, the
broker API used to trade on Indian exchanges (NSE, BSE, NFO). It does two jobs:

1. **Broker gateway.** It wraps the whole Kite Connect v3 API (login, orders,
   positions, holdings, GTT, alerts, mutual funds, margins, live prices) as a
   clean REST API that the rest of the platform calls.
2. **Technical analysis engine.** Given price candles it calculates indicators
   (EMA, RSI, MACD, VWAP, …) and detects candlestick, chart and harmonic
   patterns.

It does **not** decide what to trade. Strategy, scoring and risk rules come in
later phases and will call this service.

---

## Contents

1. [Key terms](#1-key-terms)
2. [How it works](#2-how-it-works)
3. [Libraries and versions](#3-libraries-and-versions)
4. [Run it locally](#4-run-it-locally)
5. [Configuration (.env)](#5-configuration-env)
6. [Logging in to Kite](#6-logging-in-to-kite)
7. [Using the API](#7-using-the-api)
8. [File-by-file guide](#8-file-by-file-guide)
9. [Tests and linting](#9-tests-and-linting)
10. [Troubleshooting](#10-troubleshooting)
11. [Known limitations](#11-known-limitations)

---

## 1. Key terms

| Term | Meaning |
|---|---|
| **Kite Connect** | Zerodha's paid HTTP API for trading. You get an **API key** and **API secret** from the [Kite developer console](https://developers.kite.trade). |
| **request_token** | One-time code Kite gives you after you log in through the browser. Valid for a few minutes. |
| **access_token** | Token used on every Kite API call. Created from the request_token. **Expires every day around 6 AM IST**, so you log in once per trading day. |
| **instrument_token** | Kite's numeric ID for a tradable instrument, e.g. `408065` = INFY on NSE. |
| **tradingsymbol** | Human-readable symbol, e.g. `INFY`, `NIFTY24DECFUT`. |
| **MIS / CNC / NRML** | Product types. MIS = intraday (auto square-off at end of day), CNC = delivery (equity), NRML = overnight F&O. |
| **GTT** | Good-Till-Triggered order: Kite places the order when a price condition is hit. |
| **OHLCV candle** | One bar of price data: Open, High, Low, Close, Volume over an interval (1 minute, 5 minutes, 1 day, …). |
| **VWAP** | Volume Weighted Average Price. Intraday benchmark; resets every trading day. |
| **API_AUTH_TOKEN** | *This service's own* password. Every request to `/api/v1/...` must send it in the `X-API-Key` header. Not related to Kite. |

---

## 2. How it works

```text
 Your client (curl / Postman / frontend / other services)
        │  HTTP + header X-API-Key: <API_AUTH_TOKEN>
        ▼
 ┌──────────────────────────────────────────────────────────────┐
 │ FastAPI app  (app/main.py)                                     │
 │                                                                │
 │  app/api/v1/router.py  ── checks X-API-Key on every route      │
 │     ├─ auth, user, orders, gtt, alerts, portfolio, mf, margins │
 │     ├─ market   (quotes, instruments)                          │
 │     ├─ analysis (indicators + patterns)                        │
 │     └─ ws       (live ticks over WebSocket)                    │
 │            │                         │                         │
 │            ▼                         ▼                         │
 │  services/kite_service.py   services/analysis_service.py       │
 │   - one shared KiteConnect   - turns candles into a DataFrame  │
 │     client (singleton)       - runs every analyzer in          │
 │   - rate limits per endpoint   app/analysis/*                  │
 │   - runs blocking SDK calls                                    │
 │     in a thread pool                                           │
 │            │                                                   │
 │  services/ticker_service.py  (KiteTicker WebSocket → asyncio)  │
 └────────────┼───────────────────────────────────────────────────┘
              ▼
     Zerodha Kite Connect (api.kite.trade, ws.kite.trade)
```

A typical request, e.g. **"place an order"**:

1. `POST /api/v1/orders/place` arrives. `require_api_key` (in `app/api/deps.py`)
   checks the `X-API-Key` header.
2. FastAPI validates the JSON body against `PlaceOrderRequest`
   (`app/core/schemas.py`). Bad input returns `422` before anything is sent to Kite.
3. The route in `app/api/v1/orders.py` calls `KiteService.place_order`.
4. `KiteService` waits on the **order rate limiter** (10/second), then calls the
   Kite SDK in a background thread so the server stays responsive.
5. Kite returns an order ID, which goes back as `{"order_id": "..."}`.
6. If Kite fails, a `KiteServiceError` is raised and `app/main.py` turns it into
   a JSON error with the right HTTP status.

---

## 3. Libraries and versions

Python **3.11+** is required (developed on **3.13**). Version ranges come from
`requirements.txt`; "tested with" is what the test suite last ran against.

| Library | Allowed range | Tested with | Used for |
|---|---|---|---|
| [fastapi](https://fastapi.tiangolo.com) | `>=0.111,<0.115` | 0.114.2 | Web framework: routes, validation, OpenAPI docs |
| [uvicorn](https://www.uvicorn.org) `[standard]` | `>=0.30,<0.31` | 0.30.6 | ASGI server that runs the app |
| [pydantic](https://docs.pydantic.dev) | `>=2.7,<3.0` | 2.14.4 | Request/response models (`app/core/schemas.py`) |
| [pydantic-settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/) | `>=2.3,<3.0` | 2.16.3 | Loads `.env` into `Settings` (`app/core/config.py`) |
| [kiteconnect](https://github.com/zerodha/pykiteconnect) | `>=5.0,<6.0` | 5.2.2 | Official Zerodha SDK: `KiteConnect` (REST) and `KiteTicker` (WebSocket) |
| [pandas](https://pandas.pydata.org) | `>=2.2,<3.0` | 2.3.3 | Candle data frames and indicator maths |
| [numpy](https://numpy.org) | `>=2.1,<3.0` | 2.5.5 | Numeric helpers for indicators |
| [scipy](https://scipy.org) | `>=1.13,<2.0` | 1.18.1 | `find_peaks` for swing highs/lows in chart and harmonic patterns |
| [python-dateutil](https://dateutil.readthedocs.io) | `>=2.9,<3.0` | 2.9.0 | Date handling (also needed by kiteconnect) |
| [httpx](https://www.python-httpx.org) | `>=0.27,<0.29` | 0.28.1 | HTTP client used by FastAPI's `TestClient` |
| [pytest-asyncio](https://pytest-asyncio.readthedocs.io) | `>=0.23,<0.25` | 0.24.0 | Async test support |

Development tools (`pip install -e ".[dev]"`): **pytest** `>=8.0` (tested 8.4.2),
**ruff** `>=0.5` (linter, tested 0.17.6).

> numpy must be `>=2.1`: older versions fail to build from source on recent macOS compilers.

---

## 4. Run it locally

### Prerequisites

- Python 3.11 or newer (`python3 --version`)
- A Kite Connect app (API key + secret) for real trading calls. Without one you
  can still run the tests and the analysis code.

### Steps

Go to the service folder:

```bash
cd tradingBot
```

Create and activate a virtual environment (an isolated folder for this project's libraries):

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

On Windows use `.venv\Scripts\activate` instead.

Install the libraries:

```bash
pip install -r requirements.txt
```

Create your config file and fill it in (see [section 5](#5-configuration-env)):

```bash
cp .env.example .env
```

Generate a value for `API_AUTH_TOKEN` and paste it into `.env`:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Start the server (`--reload` restarts it when you edit code):

```bash
uvicorn app.main:app --reload
```

Check it is up:

```bash
curl http://localhost:8000/health
```

Expected: `{"status":"ok","app":"kite_trading_bot"}`.

Open the interactive API docs at **http://localhost:8000/docs**. Every
endpoint there has an `x-api-key` field: paste your `API_AUTH_TOKEN` into it,
then click **Execute**. You can also use the Postman collection in `postman/`.

---

## 5. Configuration (.env)

All settings are read by `app/core/config.py`. Names are case-insensitive.

| Variable | Required | Default | What it does |
|---|---|---|---|
| `API_AUTH_TOKEN` | **Yes** | — | Password for this API. Sent as `X-API-Key`. While unset, every `/api/v1` call returns **503**. |
| `KITE_API_KEY` | Yes (to start) | — | From the Kite developer console. The app refuses to create the Kite client without it. |
| `KITE_API_SECRET` | For login | — | Needed to turn a request_token into an access_token. |
| `KITE_ACCESS_TOKEN` | No | — | Today's access token, if you already have one. Skips the login flow. |
| `APP_NAME` | No | `kite_trading_bot` | Shown in logs and `/health`. |
| `APP_ENV` | No | `development` | `development`, `staging` or `production`. |
| `DEBUG` | No | `true` | FastAPI debug mode. Set `false` in production. |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `API_V1_PREFIX` | No | `/api/v1` | URL prefix for all routes. |
| `HISTORICAL_RATE_LIMIT` | No | `3` | Max historical-candle calls per second (Kite's limit). |
| `ORDER_RATE_LIMIT` | No | `10` | Max order place/modify/cancel calls per second. |
| `QUOTE_RATE_LIMIT` | No | `1` | Max quote/OHLC/LTP calls per second. |
| `GENERAL_RATE_LIMIT` | No | `10` | Max calls per second for everything else. |

Never commit `.env`. It is git-ignored.

---

## 6. Logging in to Kite

Kite access tokens expire daily, so this is a **once-per-day** step.

1. **One-time setup:** in the Kite developer console set your app's
   *Redirect URL* (e.g. `http://localhost:3000/auth/callback`).
2. Get the login URL:

   ```bash
   curl -H "X-API-Key: $API_AUTH_TOKEN" http://localhost:8000/api/v1/auth/login-url
   ```

3. Open the returned `login_url` in a browser and log in to Zerodha.
4. Kite redirects to your Redirect URL with `?request_token=XXXX&status=success`.
   Copy the `request_token`.
5. Exchange it for a session (within a few minutes):

   ```bash
   curl -X POST -H "X-API-Key: $API_AUTH_TOKEN" -H "Content-Type: application/json" -d '{"request_token": "XXXX"}' http://localhost:8000/api/v1/auth/session
   ```

The service keeps the access token **in memory**. If you restart the server,
log in again or put the token in `KITE_ACCESS_TOKEN`.

---

## 7. Using the API

Every route below is under `/api/v1` and needs the header
`X-API-Key: <API_AUTH_TOKEN>`. Full request/response shapes are in `/docs`.

### Auth and user — `app/api/v1/auth.py`, `user.py`

| Method | Path | Description |
|---|---|---|
| GET | `/auth/login-url` | Kite login URL |
| POST | `/auth/session` | Exchange `request_token` for an access token |
| DELETE | `/auth/session` | Log out (invalidate the access token) |
| GET | `/user/profile` | Your Zerodha profile |
| GET | `/user/margins?segment=equity` | Funds and margins (`segment` optional) |

### Market data — `market.py`

| Method | Path | Description |
|---|---|---|
| GET | `/market/instruments?exchange=NSE` | Instrument master list (large) |
| GET | `/market/quote?instruments=NSE:INFY` | Full quote: price, depth, volume, OI |
| GET | `/market/ohlc?instruments=NSE:INFY` | Day OHLC + last price |
| GET | `/market/ltp?instruments=NSE:INFY` | Last traded price only |

### Orders — `orders.py`

| Method | Path | Description |
|---|---|---|
| POST | `/orders/place` | Place an order. Defaults: `product=MIS`, `order_type=MARKET`, `variety=regular`, `exchange=NSE` |
| PUT | `/orders/{variety}/{order_id}` | Modify an open order |
| DELETE | `/orders/{variety}/{order_id}` | Cancel an open order |
| GET | `/orders` | Today's order book |
| GET | `/orders/{order_id}/history` | Status changes of one order |
| GET | `/orders/{order_id}/trades` | Fills of one order |
| GET | `/orders/trades` | All of today's fills |

Example: buy 1 INFY intraday at market price.

```bash
curl -X POST -H "X-API-Key: $API_AUTH_TOKEN" -H "Content-Type: application/json" -d '{"tradingsymbol": "INFY", "transaction_type": "BUY", "quantity": 1}' http://localhost:8000/api/v1/orders/place
```

> ⚠️ This places a **real order** on your Zerodha account.

### Portfolio — `portfolio.py`

| Method | Path | Description |
|---|---|---|
| GET | `/portfolio/positions` | Today's net positions |
| GET | `/portfolio/holdings` | Long-term holdings |
| PUT | `/portfolio/positions` | Convert a position's product (e.g. MIS → CNC) |
| GET | `/portfolio/holdings/auctions` | Instruments in auction |

### GTT, alerts, mutual funds, margins

| File | Paths |
|---|---|
| `gtt.py` | `POST/GET /gtt/triggers`, `GET/PUT/DELETE /gtt/triggers/{trigger_id}` |
| `alerts.py` | `POST/GET /alerts`, `GET/PUT/DELETE /alerts/{uuid}`, `GET /alerts/{uuid}/history` |
| `mf.py` | `/mf/orders`, `/mf/orders/{order_id}`, `/mf/sips`, `/mf/sips/{sip_id}`, `/mf/holdings`, `/mf/instruments` |
| `margins.py` | `POST /margins/orders`, `POST /margins/basket`, `POST /margins/charges` |

### Analysis — `analysis.py`

| Method | Path | Description |
|---|---|---|
| GET | `/analysis/scan/{instrument_token}?interval=day&lookback_days=180` | Indicators + patterns for an instrument |
| GET | `/analysis/scan-by-symbol?symbol=INFY&interval=15minute&from_date=2024-06-01&to_date=2024-06-05` | Same, by symbol and date range. `include_candles=true` returns the candles too |

Intervals: `minute`, `3minute`, `5minute`, `10minute`, `15minute`, `30minute`, `60minute`, `day`.

The response contains:

- `indicators`: SMA 20/50/200, EMA 9/21/50, RSI 14, MACD 12/26/9,
  Stochastic 14/3, ATR 14, Bollinger 20/2, VWAP, OBV (latest values)
- `candlestick_patterns`: Doji, Hammer, Shooting Star, Bullish/Bearish Engulfing, Morning Star
- `chart_patterns`: Double Top/Bottom, Ascending/Descending/Symmetrical Triangle, Bull Flag
- `harmonic_patterns`: Gartley, Bat, AB=CD

### Live ticks — `ws.py`

```text
ws://localhost:8000/api/v1/ws/ticks?tokens=408065,738561&mode=full&api_key=<API_AUTH_TOKEN>
```

`mode` is `ltp`, `quote` or `full`. The key goes in the URL because browsers
can't set headers on WebSockets. You need an active Kite session (section 6).

### Postman

Import `postman/kite_trading_bot.postman_collection.json` and
`postman/kite_trading_bot.postman_environment.json`. Add an `X-API-Key` header
to the collection with your `API_AUTH_TOKEN`.

---

## 8. File-by-file guide

```text
tradingBot/
├── app/
│   ├── main.py
│   ├── api/
│   │   ├── deps.py
│   │   └── v1/  router.py  auth.py  user.py  market.py  orders.py  portfolio.py
│   │            gtt.py  alerts.py  mf.py  margins.py  analysis.py  ws.py
│   ├── core/    config.py  exceptions.py  logging.py  rate_limiter.py  schemas.py
│   ├── services/ kite_service.py  analysis_service.py  ticker_service.py
│   └── analysis/ base.py  indicators.py  candlestick.py  chart.py  harmonic.py
├── tests/       test_api.py  test_analysis.py
├── postman/     Postman collection + environment
├── requirements.txt / pyproject.toml   dependencies
├── .env.example  template for .env
└── AGENTS.md     short notes for AI coding agents
```

### Entry point

| File | What it contains |
|---|---|
| `app/main.py` | `create_app()` builds the FastAPI app: sets up logging, mounts all `/api/v1` routes, registers the error handler that turns `TradingBotError` into JSON, and adds `GET /health`. `app = create_app()` is what `uvicorn app.main:app` runs. |

### `app/core/` — shared building blocks

| File | What it contains |
|---|---|
| `config.py` | `Settings` class: every setting from section 5, loaded from environment / `.env`. `get_settings()` returns one cached instance. |
| `exceptions.py` | Error classes, all subclasses of `TradingBotError` with an HTTP status: `ConfigurationError` (500), `AuthenticationError` (401), `KiteServiceError` (502), `RateLimitExceededError` (429), `AnalysisError` / `InsufficientDataError` (422). Raise these instead of generic exceptions. |
| `logging.py` | `configure_logging()` sets one log format for the app; `get_logger(name)` gives a module its logger. |
| `rate_limiter.py` | `AsyncRateLimiter`: a sliding-window limiter. `await limiter.acquire()` waits until another call is allowed, so we never exceed Kite's per-second quotas. |
| `schemas.py` | All Pydantic models: `Candle`, `Interval`, login/session models, order enums (`TransactionType`, `ProductType`, `OrderKind`, `OrderVariety`, `Validity`), `PlaceOrderRequest` / `ModifyOrderRequest`, `Position`, `Holding`, `PatternSignal`, `ScanResponse`, GTT, alert, mutual fund and margin models. |

### `app/api/` — HTTP layer (thin: validate input, call a service, return result)

| File | What it contains |
|---|---|
| `deps.py` | `check_api_key` / `require_api_key`: the `X-API-Key` check (503 if `API_AUTH_TOKEN` unset, 401 if wrong). `get_kite_service()` and `get_analysis_service()` hand services to routes; tests replace them with fakes. |
| `v1/router.py` | Mounts every route file. All HTTP routers go under a router that requires the API key; the WebSocket router checks the key itself. |
| `v1/auth.py` | Kite login URL, create session, logout. |
| `v1/user.py` | Profile and margins. |
| `v1/market.py` | Instruments, quote, OHLC, LTP. |
| `v1/orders.py` | Place / modify / cancel orders; order book, order history, trades. |
| `v1/portfolio.py` | Positions, holdings, product conversion, auctions. |
| `v1/gtt.py` | GTT trigger CRUD. |
| `v1/alerts.py` | Price/expression alert CRUD and history. |
| `v1/mf.py` | Mutual fund orders, SIPs, holdings, instruments. |
| `v1/margins.py` | Order, basket and charges calculators. |
| `v1/analysis.py` | `scan` (by instrument token) and `scan-by-symbol`: fetch candles from Kite, run `AnalysisService`. |
| `v1/ws.py` | `WS /ws/ticks`: checks `api_key`, opens a `TickerSession` with the current access token and forwards ticks as JSON. |

### `app/services/` — business logic

| File | What it contains |
|---|---|
| `kite_service.py` | `KiteService`, the only class that talks to Kite. One shared instance (`get_instance()`). Holds the access token, enforces four rate limiters (historical, orders, quotes, general), runs SDK calls with `asyncio.to_thread`, converts Kite errors into `KiteServiceError`. Methods cover login/logout, profile, margins, historical candles, instruments (with a per-day symbol → token cache), quotes, orders, trades, positions, holdings, GTT, alerts (registered manually because the SDK lacks them), mutual funds and margin calculators. |
| `analysis_service.py` | `AnalysisService.scan()`: turns candles into a pandas DataFrame and runs all four analyzers. An analyzer that lacks data is skipped instead of failing the whole scan. |
| `ticker_service.py` | `TickerSession`: wraps `KiteTicker` (which runs on its own thread) and pushes ticks into an asyncio queue so the WebSocket route can `await` them. |

### `app/analysis/` — technical analysis (pure maths, no network)

| File | What it contains |
|---|---|
| `base.py` | `BaseAnalyzer`: abstract class with `analyze(df)` and `validate(df)` (checks OHLCV columns and minimum length). |
| `indicators.py` | `TechnicalIndicatorsAnalyzer`: SMA, EMA, RSI (Wilder), MACD, Stochastic, ATR, Bollinger Bands, VWAP (resets each day), OBV. Each is a static method you can call on its own. |
| `candlestick.py` | `CandlestickPatternAnalyzer`: Doji, Hammer, Shooting Star, Bullish/Bearish Engulfing, Morning Star. |
| `chart.py` | `ChartPatternAnalyzer`: finds swing highs/lows with `scipy.signal.find_peaks`, then Double Top/Bottom, triangles, Bull Flag. |
| `harmonic.py` | `HarmonicPatternAnalyzer`: X-A-B-C-D Fibonacci ratio checks for Gartley, Bat and AB=CD. |

### `tests/`

| File | What it contains |
|---|---|
| `test_api.py` | Calls every endpoint through FastAPI's `TestClient` with a `FakeKiteService`, so no Kite account is needed. Also tests the API-key rules. |
| `test_analysis.py` | Indicator correctness (SMA, RSI bounds, VWAP daily reset) and pattern detection on synthetic candles. |

---

## 9. Tests and linting

```bash
KITE_API_KEY=testkey python -m pytest -q
```

`KITE_API_KEY` must be set (any value) because `KiteService` refuses to start
without it. Tests never call Zerodha.

```bash
ruff check app tests
```

---

## 10. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `503 API_AUTH_TOKEN is not configured` | Set `API_AUTH_TOKEN` in `.env` and restart. |
| `401 Invalid or missing API key` | Send `X-API-Key` with exactly the `.env` value. |
| `401 No active Kite session` | Do the login flow (section 6) or set `KITE_ACCESS_TOKEN`. Tokens expire daily. |
| `ConfigurationError: KITE_API_KEY is not configured` | Add `KITE_API_KEY` to `.env`. |
| `502 ... failed: Incorrect api_key or access_token` | Token expired or belongs to another API key. Log in again. |
| WebSocket closes immediately | Missing/wrong `api_key` query parameter, or no Kite session. |
| `ModuleNotFoundError: app` | Run commands from inside `tradingBot/` with the virtualenv active. |

---

## 11. Known limitations

- The Kite access token lives only in memory; a restart needs a new login.
- No database yet: orders, trades and candles are not stored (Phase 1 work).
- Analysis runs on demand per request; nothing is calculated on a schedule yet.
- The frontend in `../frontend` is not connected to this service yet.
