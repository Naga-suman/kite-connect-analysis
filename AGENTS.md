# Agent notes for kite_trading_bot

## Environment
- Python 3.13, virtualenv at `.venv/`.
- Install deps: `.venv/bin/python -m pip install -r requirements.txt`
  - NOTE: numpy must be `>=2.1` — older numpy (2.0.x) fails to compile from source
    with the newer Apple clang on this machine. Prefer prebuilt wheels.

## Verification
- Tests: `KITE_API_KEY=testkey .venv/bin/python -m pytest -q`
  - `KITE_API_KEY` must be set because `KiteService` requires it at construction.
- Lint: `.venv/bin/python -m ruff check app tests`

## Run the app
- `.venv/bin/uvicorn app.main:app --reload`
- Docs at `/docs`; health at `/health`.


## Conventions
- Services are async; blocking Kite SDK calls go through `asyncio.to_thread`.
- Domain errors subclass `TradingBotError` and carry an HTTP `status_code`;
  they are translated to JSON by a handler in `app/main.py`.
- `B008` (FastAPI `Depends`/`Query` in defaults) is intentionally ignored in ruff.
