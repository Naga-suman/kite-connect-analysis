# Agent notes for kite_trading_bot

## Environment
- Python 3.12+ on Windows, virtualenv at `.venv/` (use `.venv\Scripts\python`;
  on macOS/Linux `.venv/bin/python`).
- Install deps: `.venv\Scripts\python -m pip install -r requirements-dev.txt`
  - NOTE: numpy must be `>=2.1` — older numpy (2.0.x) fails to compile from source
    with the newer Apple clang on this machine. Prefer prebuilt wheels.

## Verification
- Tests (PowerShell): `$env:KITE_API_KEY='testkey'; .venv\Scripts\python -m pytest -q`
  - `KITE_API_KEY` must be set because `KiteService` requires it at construction.
  - Tests need no PostgreSQL: `tests/conftest.py` gives each test a SQLite file.
- Lint: `.venv\Scripts\python -m ruff check app tests`

## Database
- PostgreSQL (cloud), settings `DB_*` in `.env`. Tables are owned by **Flyway**:
  `db/migration/V<n>__<name>.sql`, applied with `.\scripts\flyway.ps1 migrate`.
- Never edit an applied migration; add a new `V<n+1>__...sql` and update
  `app/db/models.py` to match (`tests/test_migrations.py` enforces this).
- The app never runs `create_all` against PostgreSQL.
- `app/marketdata/` owns the candle store (`candles_1m`, `candles_1d`, ...),
  shared read-only with the separate analysis-service repository: changing
  those tables or the `NOTIFY candles_1m` payload is a contract change.
- Tests set `MARKET_DATA_ENABLED=false` (no background workers).

## Run the app
- `.venv\Scripts\uvicorn app.main:app --reload`
- Docs at `/docs`; health at `/health`.


## Conventions
- Services are async; blocking Kite SDK calls go through `asyncio.to_thread`.
- Domain errors subclass `TradingBotError` and carry an HTTP `status_code`;
  they are translated to JSON by a handler in `app/main.py`.
- `B008` (FastAPI `Depends`/`Query` in defaults) is intentionally ignored in ruff.
