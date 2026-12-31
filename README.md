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
12. [Database: orders, charges and P&L](#12-database-orders-charges-and-pl)
13. [Market data store](#13-market-data-store-candles-for-the-analysis-service)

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
| **SERVICE_API_KEY** | *This service's own* password. Every request to `/api/v1/...` must send it in the `X-API-Key` header. Not related to Kite. |

---

## 2. How it works

```text
 Your client (curl / Postman / frontend / other services)
        │  HTTP + header X-API-Key: <SERVICE_API_KEY>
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
| [SQLAlchemy](https://www.sqlalchemy.org) `[asyncio]` | `>=2.0.30,<2.1` | 2.0.59 | ORM and connection pool for PostgreSQL (`app/db/`) |
| [asyncpg](https://magicstack.github.io/asyncpg) | `>=0.29,<1.0` | 0.32.0 | Async PostgreSQL driver |
| [Flyway](https://documentation.red-gate.com/flyway) (not a Python library) | 10+ | — | Creates and changes the database tables (`db/migration/`) |

Development tools (`pip install -r requirements-dev.txt`): **pytest** `>=8.0`,
**pytest-asyncio** `>=0.23,<0.25`, **aiosqlite** `>=0.20` (tests run on a
throw-away SQLite file instead of PostgreSQL) and **ruff** `>=0.5`.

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
# settings live in the shared ../.env (names: .env.example)
```

Fill in the `DB_*` values for your cloud PostgreSQL and create the tables with
Flyway (see [section 12](#12-database-orders-charges-and-pl)):

```powershell
.\scripts\flyway.ps1 migrate
```

Generate a value for `SERVICE_API_KEY` and paste it into `.env`:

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
endpoint there has an `x-api-key` field: paste your `SERVICE_API_KEY` into it,
then click **Execute**. You can also use the Postman collection in `postman/`.

---

## 5. Configuration (.env)

All settings are read by `app/core/config.py` from one file shared by every
service: `.env` in the parent folder. Names are case-insensitive.

| Variable | Required | Default | What it does |
|---|---|---|---|
| `SERVICE_API_KEY` | **Yes** | — | Password for this API. Sent as `X-API-Key`. While unset, every `/api/v1` call returns **503**. |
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
| `DB_HOST` | **Yes** | — | PostgreSQL host from your cloud provider. |
| `DB_PORT` | No | `5432` | PostgreSQL port (often `6543` for a Supabase pooler). |
| `DB_NAME` | No | `kite_trading_bot` | Database name. |
| `DB_USER` | **Yes** | — | Database user. |
| `DB_PASSWORD` | **Yes** | — | Database password. Lives only in `.env`. |
| `DB_SSL_MODE` | No | `require` | `disable`, `prefer`, `require`, `verify-ca` or `verify-full`. Keep TLS on for a cloud database. |
| `DB_SSL_ROOT_CERT` | No | — | Path to the provider's CA certificate, for `verify-ca` / `verify-full`. |
| `DATABASE_URL` | No | — | The provider's full connection string instead of the parts above (app only; Flyway reads the `DB_*` parts). `postgres://` and `?sslmode=` are handled. |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | No | `5` / `5` | Connection pool. Keep the sum under your plan's connection limit. |
| `DB_POOL_RECYCLE_SECONDS` | No | `1800` | Reconnect older connections; cloud proxies drop idle ones. |
| `DB_CONNECT_TIMEOUT_SECONDS` | No | `10` | Give up connecting after this long. |
| `DB_USE_PGBOUNCER` | No | `false` | `true` behind a transaction pooler (PgBouncer, Supabase pooler, Neon `-pooler` host). |
| `DB_ECHO` | No | `false` | Log every SQL statement. |

Never commit `.env`. It is git-ignored.

---

## 6. Logging in to Kite

Kite access tokens expire daily, so this is a **once-per-day** step.

1. **One-time setup:** in the Kite developer console set your app's
   *Redirect URL* to this service's callback:
   `http://<host>:<port>/kite/callback` (locally `http://localhost:8000/kite/callback`).
2. Get the login URL:

   ```bash
   curl -H "X-API-Key: $SERVICE_API_KEY" http://localhost:8000/api/v1/auth/login-url
   ```

3. Open the returned `login_url` in a browser and log in to Zerodha.
4. Kite redirects the browser to `/kite/callback?...&status=success&request_token=XXXX`.
   The service exchanges the token itself and shows "Kite login complete".
   This route needs no `X-API-Key` (a browser redirect cannot send one);
   the access token is never shown on the page.

**Manual alternative:** if the redirect points elsewhere, copy the
`request_token` and exchange it within a few minutes:

```bash
curl -X POST -H "X-API-Key: $SERVICE_API_KEY" -H "Content-Type: application/json" -d '{"request_token": "XXXX"}' http://localhost:8000/api/v1/auth/session
```

The service keeps the access token **in memory**. If you restart the server,
log in again or put the token in `KITE_ACCESS_TOKEN`.

---

## 7. Using the API

Every route below is under `/api/v1` and needs the header
`X-API-Key: <SERVICE_API_KEY>`. Full request/response shapes are in `/docs`.

### Auth and user — `app/api/v1/auth.py`, `user.py`

| Method | Path | Description |
|---|---|---|
| GET | `/auth/login-url` | Kite login URL |
| POST | `/auth/session` | Exchange `request_token` for an access token |
| GET | `/kite/callback` (no `/api/v1`, no key) | Kite login redirect; exchanges the token |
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
curl -X POST -H "X-API-Key: $SERVICE_API_KEY" -H "Content-Type: application/json" -d '{"tradingsymbol": "INFY", "transaction_type": "BUY", "quantity": 1}' http://localhost:8000/api/v1/orders/place
```

> ⚠️ This places a **real order** on your Zerodha account.

Every order is saved to the database **before** it is sent. If the database
cannot be reached, the order is not sent (503). See
[section 12](#12-database-orders-charges-and-pl) for how status, charges and
P&L are kept up to date.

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
ws://localhost:8000/api/v1/ws/ticks?tokens=408065,738561&mode=full&api_key=<SERVICE_API_KEY>
```

`mode` is `ltp`, `quote` or `full`. The key goes in the URL because browsers
can't set headers on WebSockets. You need an active Kite session (section 6).

### Postman

Import `postman/kite_trading_bot.postman_collection.json` and
`postman/kite_trading_bot.postman_environment.json`. Add an `X-API-Key` header
to the collection with your `SERVICE_API_KEY`.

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
│   │            ledger.py  instruments.py  postback.py
│   ├── core/    config.py  exceptions.py  logging.py  rate_limiter.py  schemas.py
│   ├── services/ kite_service.py  analysis_service.py  ticker_service.py
│   │             ledger_service.py  instrument_service.py  pnl.py
│   ├── db/       base.py  models.py  session.py
│   └── analysis/ base.py  indicators.py  candlestick.py  chart.py  harmonic.py
├── db/migration/ Flyway SQL migrations (V1__create_ledger_tables.sql, ...)
├── flyway.toml   Flyway settings (connection from DB_* variables)
├── scripts/flyway.ps1  runs Flyway with the values in .env
├── tests/       test_api.py  test_analysis.py  test_ledger.py  test_pnl.py
│                test_migrations.py  conftest.py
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
| `exceptions.py` | Error classes, all subclasses of `TradingBotError` with an HTTP status: `ConfigurationError` (500), `AuthenticationError` (401), `KiteServiceError` (502), `RateLimitExceededError` (429), `DatabaseError` (503), `NotFoundError` (404), `AnalysisError` / `InsufficientDataError` (422). Raise these instead of generic exceptions. |
| `logging.py` | `configure_logging()` sets one log format for the app; `get_logger(name)` gives a module its logger. |
| `rate_limiter.py` | `AsyncRateLimiter`: a sliding-window limiter. `await limiter.acquire()` waits until another call is allowed, so we never exceed Kite's per-second quotas. |
| `schemas.py` | All Pydantic models: `Candle`, `Interval`, login/session models, order enums (`TransactionType`, `ProductType`, `OrderKind`, `OrderVariety`, `Validity`), `PlaceOrderRequest` / `ModifyOrderRequest`, `Position`, `Holding`, `PatternSignal`, `ScanResponse`, GTT, alert, mutual fund and margin models. |

### `app/api/` — HTTP layer (thin: validate input, call a service, return result)

| File | What it contains |
|---|---|
| `deps.py` | `check_api_key` / `require_api_key`: the `X-API-Key` check (503 if `SERVICE_API_KEY` unset, 401 if wrong). `get_kite_service()` and `get_analysis_service()` hand services to routes; tests replace them with fakes. |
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
| `v1/ledger.py` | Stored orders, order detail, `POST /ledger/sync` and the P&L report. |
| `v1/instruments.py` | Refresh and search our own instrument master. |
| `v1/postback.py` | `POST /postback`: Kite's order-update webhook, checked by checksum instead of the API key. |

### `app/services/` — business logic

| File | What it contains |
|---|---|
| `kite_service.py` | `KiteService`, the only class that talks to Kite. One shared instance (`get_instance()`). Holds the access token, enforces four rate limiters (historical, orders, quotes, general), runs SDK calls with `asyncio.to_thread`, converts Kite errors into `KiteServiceError`. Methods cover login/logout, profile, margins, historical candles, instruments (with a per-day symbol → token cache), quotes, orders, trades, positions, holdings, GTT, alerts (registered manually because the SDK lacks them), mutual funds and margin calculators. |
| `analysis_service.py` | `AnalysisService.scan()`: turns candles into a pandas DataFrame and runs all four analyzers. An analyzer that lacks data is skipped instead of failing the whole scan. |
| `ticker_service.py` | `TickerSession`: wraps `KiteTicker` (which runs on its own thread) and pushes ticks into an asyncio queue so the WebSocket route can `await` them. |
| `ledger_service.py` | `LedgerService`: saves orders before they are sent, merges Kite's order and trade books (sync / postback), fetches charges, and rewrites P&L for touched positions. |
| `instrument_service.py` | `InstrumentService`: bulk upsert of Kite's instrument dump, search, deactivation of instruments that disappeared. |
| `pnl.py` | `compute_fifo_pnl()`: pure FIFO matching of fills into realised gross P&L, charges and net P&L. |

### `app/db/` — database

| File | What it contains |
|---|---|
| `base.py` | Declarative base, constraint naming rules, `Money` (`NUMERIC(18,4)`) and `JSONB` column types. |
| `models.py` | The six tables (section 12). Must match `db/migration/`; `tests/test_migrations.py` checks it. |
| `session.py` | Builds the engine from `.env` (TLS, pooling, PgBouncer mode), `get_db_session()` for routes. |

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
| `test_ledger.py` | Order recording, failures, sync, charges, P&L report, postback checksum, instrument master. |
| `test_pnl.py` | FIFO matching: partial exits, several lots, shorts, flips, delivery sells with no recorded buy. |
| `test_migrations.py` | The Flyway SQL and the models describe the same tables, columns, types, indexes and constraints. |
| `conftest.py` | Gives every test its own SQLite database built from the models. |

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
| `503 SERVICE_API_KEY is not configured` | Set `SERVICE_API_KEY` in `.env` and restart. |
| `401 Invalid or missing API key` | Send `X-API-Key` with exactly the `.env` value. |
| `401 No active Kite session` | Do the login flow (section 6) or set `KITE_ACCESS_TOKEN`. Tokens expire daily. |
| `ConfigurationError: KITE_API_KEY is not configured` | Add `KITE_API_KEY` to `.env`. |
| `502 ... failed: Incorrect api_key or access_token` | Token expired or belongs to another API key. Log in again. |
| WebSocket closes immediately | Missing/wrong `api_key` query parameter, or no Kite session. |
| `503 Order NOT placed: it could not be recorded` | The database is unreachable. Check `DB_*` in `.env`, TLS mode and that your IP is allowed by the provider. |
| `relation "orders" does not exist` | Tables not created yet: run `.\scripts\flyway.ps1 migrate`. |
| `prepared statement ... does not exist` | You connect through a transaction pooler: set `DB_USE_PGBOUNCER=true`. |
| `ModuleNotFoundError: app` | Run commands from inside `tradingBot/` with the virtualenv active. |

---

## 11. Known limitations

- The Kite access token lives only in memory; a restart needs a new login.
- Candles and analysis results are not stored; only orders, fills, charges, P&L and the instrument master are.
- P&L covers orders in the ledger only. Positions opened before the ledger existed show as `unmatched_quantity`.
- Analysis runs on demand per request; nothing is calculated on a schedule yet.
- The frontend in `../frontend` is not connected to this service yet.

---

## 12. Database: orders, charges and P&L

Orders, fills, charges, realised P&L and our own instrument master are stored
in **PostgreSQL** (any cloud provider: AWS RDS, Azure, GCP Cloud SQL, Supabase,
Neon, ...). The connection comes only from `.env` (section 5).

### Creating and changing tables: Flyway

The app never creates or alters tables. **Flyway** does, from versioned SQL
files in `db/migration/`:

| File | Purpose |
|---|---|
| `db/migration/V1__create_ledger_tables.sql` | The six tables below, indexes and column comments. |
| `flyway.toml` | Flyway settings. The URL, user and password come from the `DB_*` variables, never from the file. `cleanDisabled = true`, so `flyway clean` cannot wipe the database. `baselineOnMigrate` at version 0, because the `public` schema is shared with the news-signals project's tables: Flyway records a baseline and then applies `V1`, `V2`, ... without touching tables it doesn't own. |
| `scripts/flyway.ps1` | Loads `.env`, hands the connection to Flyway as `FLYWAY_*` variables (the password never appears on the command line) and runs the Flyway CLI, or the `flyway/flyway` Docker image if the CLI is not installed. |

```powershell
.\scripts\flyway.ps1 info       # applied and pending migrations
.\scripts\flyway.ps1 migrate    # apply pending migrations
.\scripts\flyway.ps1 validate   # fail if an applied file was edited
```

In CI or a cloud deploy, set the `DB_*` variables as secrets and run
`flyway migrate` from this folder before starting the app.

> **Current state of the Supabase database:** `V1` and `V2` were applied
> **by hand** (Flyway was not installed yet), so Flyway has no history of them.
> Before the first Flyway run against that database, record them as applied, once:
>
> ```powershell
> $env:FLYWAY_BASELINE_VERSION = "2"; .\scripts\flyway.ps1 baseline; Remove-Item Env:FLYWAY_BASELINE_VERSION
> .\scripts\flyway.ps1 info    # should show V2 as "Baseline" and nothing pending
> ```
>
> Without this, `migrate` would try to create the tables again and fail.
> A brand-new database needs none of this: `migrate` applies every file itself.

**To change the schema:** add `V3__<what_changed>.sql` (never edit a file that
was already applied), update `app/db/models.py` to match, and run the tests:
`tests/test_migrations.py` fails if the SQL and the models disagree.

### Tables

| Table | One row per | Key columns |
|---|---|---|
| `instruments` | Instrument in Kite's master | `instrument_token` (PK), `tradingsymbol`, `exchange`, `instrument_type`, `expiry`, `strike`, `lot_size`, `tick_size`, `is_active` |
| `orders` | Order (placed here, or found in Kite) | `id` (PK), `order_id` (Kite, unique), `client_tag`, `source` (`api` / `external`), all order fields, `status`, `filled_quantity`, `average_price`, `request_payload`, `kite_data` (Kite's full record), `error` |
| `order_events` | Status change / modify / cancel | `order_ref` → `orders.id`, `event_source` (`place`, `modify`, `cancel`, `sync`, `postback`), `status`, `filled_quantity`, `average_price`, `event_time` |
| `trades` | Exchange fill | `trade_id` + `exchange` (unique), `order_id`, `quantity`, `price`, `fill_timestamp` |
| `order_charges` | Filled order | `brokerage`, `transaction_tax` (STT/CTT), `exchange_turnover_charge`, `sebi_turnover_charge`, `stamp_duty`, `gst`, `total` |
| `order_pnl` | Filled order | `closed_quantity`, `opened_quantity`, `unmatched_quantity`, `avg_entry_price`, `exit_price`, `gross_pnl`, `charges`, `net_pnl`, `position_after`, `charges_complete` |

Money is `NUMERIC(18,4)` (exact, never floating point). Times are
`TIMESTAMPTZ`; Kite's times are stored as IST (+05:30).

### An order's life in the database

1. `POST /orders/place` saves the order as `SUBMITTING` **before** calling Kite,
   with a Kite `tag` of `kb<id>` unless you sent your own tag.
2. Kite accepts it → `PLACED` with its `order_id`. Kite refuses it → `FAILED`
   with the reason. The connection dies mid-request → `UNKNOWN`: Kite may have
   the order; the next sync finds it by its tag and fills the row in.
3. Status updates arrive two ways:
   - The **order tracker** (`app/services/order_tracker.py`) copies today's order book
     and trade book every `ORDER_SYNC_SECONDS` (30) from 08:55 to 16:00 IST on weekdays,
     every 10 minutes otherwise, and right after this service sends an order. It needs
     a Kite login: Kite forgets the order book overnight, so orders of a day without
     any login are never recorded. `POST /api/v1/ledger/sync` does the same on demand.
   - **Postback** (real time): set the *Postback URL* in the Kite developer
     console to `https://<your-host>/api/v1/postback`. Kite cannot send the
     `X-API-Key` header, so that route checks Kite's checksum
     (`SHA-256(order_id + order_timestamp + KITE_API_SECRET)`) instead.
   Each change adds an `order_events` row. Orders placed from the Kite app or
   web are recorded too, with `source = external`.
4. When an order is finished (`COMPLETE`, `CANCELLED` or `REJECTED`) with a
   fill, its exact charges are fetched from Kite's contract-note API into
   `order_charges`.
5. Its position (`exchange` + `tradingsymbol` + `product`) is re-matched and
   `order_pnl` rewritten.

### How P&L is calculated

Fills are matched **FIFO** within a position. A buy opens a long lot (or
covers a short); a sell closes the oldest open lots first.

- `gross_pnl` = (exit − entry) × closed quantity (reversed for shorts).
- `charges` = this order's charges for the closed part **plus** the matching
  share of the entry orders' charges, both spread per unit.
- `net_pnl` = `gross_pnl − charges`: what the round trip really made.
- An order that only opens a position has `net_pnl = 0`; its charges are
  counted when it is closed. Its own charges are in `order_charges` meanwhile.
- `CNC` (delivery) cannot go short: a CNC sell with no recorded buy (shares
  bought before the ledger existed) is `unmatched_quantity`, with no P&L but
  its charges still counted. `MIS` / `NRML` sells with nothing to close open a short.
- `charges_complete = false` means a leg's charges are not fetched yet; the
  next sync fills them in.

### Ledger endpoints (all need `X-API-Key`, except `/postback`)

| Method | Path | Description |
|---|---|---|
| POST | `/ledger/sync` | Pull orders and fills from Kite; fetch charges; recalculate P&L. |
| GET | `/ledger/orders?trade_date=&symbol=&status=&source=&limit=&offset=` | Stored orders, newest first, with charges and P&L. |
| GET | `/ledger/book?from_date=&to_date=&symbol=&status=` | The Orders screen: every order in the range with realised or live P&L, totals and the tracker's status. |
| GET | `/ledger/orders/{id}` | One order: request, Kite record, status history, fills, charges, P&L. |
| GET | `/ledger/pnl?from_date=&to_date=&symbol=` | Every closing order in the range with gross, charges and net P&L, plus totals, winners/losers and all charges paid. |
| POST | `/instruments/sync?exchange=NSE` | Refresh the instrument master (daily, after about 8:30 AM IST). |
| GET | `/instruments?q=&exchange=&instrument_type=` | Search by symbol prefix or name. |
| GET | `/instruments/{instrument_token}` | One instrument. |
| POST | `/postback` | Kite's order-update webhook. |

## 13. Market data store (candles for the analysis service)

Technical analysis runs in a separate service, **analysis-service**, which
needs a lot of history and recomputes on every new candle. It never calls
Kite: this gateway is the only holder of the Kite session and its
3-requests-per-second historical quota, so it downloads candles into
PostgreSQL and the analysis service reads them from there.

```
 Kite historical API ──► backfill worker ──┐
                                          ├──► candles_1m / candles_1d ──► analysis-service
 Kite WebSocket ticks ─► live feed ────────┘         │                       (reads)
                                                     └── NOTIFY candles_1m ─► (live analysis)
```

* **Only 1-minute and daily candles are stored.** 3, 5, 10, 15, 30 and 60
  minute candles are computed from 1-minute ones by the analysis service
  (aligned to the 09:15 open, as Kite does). Daily candles come from Kite,
  because the exchange's official close is not the last 1-minute close.
* **Backfills** are queued in `backfill_jobs` and run in the background,
  split into requests Kite accepts (60 days of minutes, 2000 days of days),
  one at a time under the rate limit. Higher `priority` runs first, so a
  request from the analysis service overtakes bulk downloads. Only days not
  already in `candle_coverage` are downloaded, so repeating a request is cheap.
  Jobs wait while Kite is not logged in, and resume after a restart.
* **Live candles**: during the session (09:10–15:35 IST, weekdays) one Kite
  WebSocket connection streams every watchlist instrument marked `live`.
  Ticks become 1-minute candles (volume from Kite's cumulative day volume); a
  candle is written about 2 seconds after its minute ends, followed by
  `NOTIFY candles_1m` with `{"ts": ..., "tokens": [...]}` for listeners.
* **After the close** (15:45 IST) today's 1-minute candles are downloaded
  again from Kite and replace the live-built ones (`source` = `kite`).
* **Every day** (and whenever the watchlist changes) missing history is
  queued so each watchlist instrument has `MINUTE_HISTORY_DAYS` (180) of
  1-minute and `DAILY_HISTORY_DAYS` (2000) of daily candles.

| Table | Holds |
|---|---|
| `candles_1m` | `(instrument_token, ts)` PK; OHLC, `volume`, `oi`, `source` (`kite` / `live`) |
| `candles_1d` | `(instrument_token, trade_date)` PK; official daily OHLC, `volume`, `oi` |
| `candle_coverage` | Per instrument and interval, the one contiguous date range fully downloaded |
| `watchlist` | Instruments kept backfilled; `live` ones are streamed during the session |
| `backfill_jobs` | Download queue: range, `priority`, `status`, progress, `error` |

**Endpoints** (`X-API-Key` required), under `/api/v1/market-data`:

| Method and path | What it does |
|---|---|
| `GET/POST /watchlist`, `DELETE /watchlist/{token}` | List, add (`{"symbols": ["NSE:INFY"], "live": true}`), remove |
| `POST /backfill` | Queue a download: `{"symbol": "NSE:INFY", "interval": "minute", "from_date": "...", "to_date": "..."}` |
| `GET /backfill`, `GET /backfill/{id}?wait=30` | Jobs; `wait` holds the request until the job finishes (up to 60 s) |
| `GET /coverage/{token}` | What is downloaded, per interval |
| `GET /candles/{token}?interval=minute&from_date=&to_date=` | Stored candles |
| `GET /feed` | Live feed and backfill worker status |

**Getting started:** log in to Kite, run `POST /api/v1/instruments/sync?exchange=NSE`
(the watchlist resolves symbols from the instrument master), then add
instruments to the watchlist. Their history starts downloading at once.

Settings: `MARKET_DATA_ENABLED`, `LIVE_FEED_ENABLED`, `MINUTE_HISTORY_DAYS`,
`DAILY_HISTORY_DAYS`, `LIVE_CANDLE_GRACE_SECONDS` (see `.env.example`).

**Storage:** about 100 bytes per 1-minute candle with its index, roughly
37,500 rows per instrument per 100 trading days: 50 instruments with a year
of minutes (~94,000 candles each) is about 0.5 GB; the Nifty 500 is about 5 GB.

**Limits:** Kite keeps no history for expired futures and options (only
continuous daily futures), so keep F&O contracts on the watchlist while they
trade. The live feed uses one of Kite's 3 WebSocket connections per API key;
each `/ws/ticks` client uses another.
