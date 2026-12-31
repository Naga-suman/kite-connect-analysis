"""Market data store: watchlist, historical backfills, stored candles, live feed.

These routes manage the candles that the analysis service reads. The
analysis service calls ``POST /market-data/backfill`` and then
``GET /market-data/backfill/{id}?wait=30`` when it finds history missing.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, TradingBotError
from app.db.models import Instrument, WatchlistItem
from app.db.session import get_db_session
from app.marketdata.backfill import TERMINAL_STATUSES, BackfillQueue
from app.marketdata.calendar import IST
from app.marketdata.ranges import STORED_INTERVALS
from app.marketdata.schemas import (
    BackfillJobOut,
    BackfillRequest,
    CoverageOut,
    FeedStatus,
    StoredCandle,
    StoredInterval,
    WatchlistAdd,
    WatchlistItemOut,
)
from app.marketdata.store import CandleStore

router = APIRouter(prefix="/market-data", tags=["market-data"])

MAX_CANDLES = 50_000


class ValidationFailed(TradingBotError):
    status_code = 422


def _supervisor(request: Request):
    return getattr(request.app.state, "market_data", None)


def _wake(request: Request):
    supervisor = _supervisor(request)
    return supervisor.worker.wake if supervisor else None


async def _resolve(session: AsyncSession, symbols: list[str]) -> list[Instrument]:
    found: list[Instrument] = []
    missing: list[str] = []
    for raw in symbols:
        exchange, _, symbol = raw.upper().rpartition(":")
        exchange = exchange or "NSE"
        inst = await session.scalar(
            select(Instrument)
            .where(Instrument.exchange == exchange, Instrument.tradingsymbol == symbol)
            .order_by(Instrument.is_active.desc())
            .limit(1)
        )
        if inst is None:
            missing.append(f"{exchange}:{symbol}")
        else:
            found.append(inst)
    if missing:
        raise NotFoundError(
            f"Not in the instrument master: {', '.join(missing)}. "
            "Run POST /api/v1/instruments/sync?exchange=NSE first."
        )
    return found


# --------------------------------------------------------------------------- #
# Watchlist
# --------------------------------------------------------------------------- #


@router.get("/watchlist", response_model=list[WatchlistItemOut], summary="List the watchlist")
async def list_watchlist(session: AsyncSession = Depends(get_db_session)):
    return list(
        (await session.scalars(select(WatchlistItem).order_by(WatchlistItem.tradingsymbol))).all()
    )


@router.post(
    "/watchlist",
    response_model=list[WatchlistItemOut],
    summary="Add instruments: keeps their history backfilled and streams them live",
)
async def add_to_watchlist(
    body: WatchlistAdd, request: Request, session: AsyncSession = Depends(get_db_session)
):
    instruments = await _resolve(session, body.symbols)
    for token in body.instrument_tokens:
        inst = await session.get(Instrument, token)
        if inst is None:
            raise NotFoundError(f"Instrument {token} is not in the instrument master.")
        instruments.append(inst)

    items = []
    for inst in instruments:
        item = await session.get(WatchlistItem, inst.instrument_token)
        if item is None:
            item = WatchlistItem(
                instrument_token=inst.instrument_token,
                exchange=inst.exchange,
                tradingsymbol=inst.tradingsymbol,
                live=body.live,
            )
            session.add(item)
        else:
            item.live = body.live
        items.append(item)
    await session.commit()
    for item in items:
        await session.refresh(item)
    if (supervisor := _supervisor(request)) is not None:
        supervisor.watchlist_changed()
    return items


@router.delete("/watchlist/{instrument_token}", summary="Remove an instrument (keeps its candles)")
async def remove_from_watchlist(
    instrument_token: int, request: Request, session: AsyncSession = Depends(get_db_session)
) -> dict[str, bool]:
    item = await session.get(WatchlistItem, instrument_token)
    if item is None:
        raise NotFoundError(f"Instrument {instrument_token} is not on the watchlist.")
    await session.delete(item)
    await session.commit()
    if (supervisor := _supervisor(request)) is not None:
        supervisor.watchlist_changed()
    return {"removed": True}


# --------------------------------------------------------------------------- #
# Backfill
# --------------------------------------------------------------------------- #


@router.post("/backfill", response_model=BackfillJobOut, summary="Queue a historical download")
async def queue_backfill(
    body: BackfillRequest, request: Request, session: AsyncSession = Depends(get_db_session)
):
    token = body.instrument_token
    if token is None:
        token = (await _resolve(session, [body.symbol or ""]))[0].instrument_token
    queue = BackfillQueue(session, _wake(request))
    return await queue.enqueue(
        token,
        body.interval,
        body.from_date,
        body.to_date,
        priority=body.priority,
        requested_by="api",
        force=body.force,
    )


@router.get("/backfill", response_model=list[BackfillJobOut], summary="Recent backfill jobs")
async def list_backfills(
    status: str | None = Query(default=None, description="PENDING, RUNNING, DONE or FAILED."),
    limit: int = Query(default=50, ge=1, le=500),
    session: AsyncSession = Depends(get_db_session),
):
    return await BackfillQueue(session).list(status, limit)


@router.get("/backfill/{job_id}", response_model=BackfillJobOut, summary="One backfill job")
async def get_backfill(
    job_id: int,
    wait: float = Query(
        default=0, ge=0, le=60, description="Wait up to this many seconds for it to finish."
    ),
    session: AsyncSession = Depends(get_db_session),
):
    queue = BackfillQueue(session)
    job = await queue.get(job_id)
    if job is None:
        raise NotFoundError(f"Backfill job {job_id} not found.")
    # End the read transaction before every sleep: the connection goes back to the pool
    # while this request waits. Otherwise each waiting caller holds one for up to `wait`
    # seconds, and a breadth check that waits on ~50 jobs at once empties the pool.
    # (The sessionmaker uses expire_on_commit=False, so `job` keeps its values.)
    await session.commit()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    pause = 0.5  # most jobs finish at once; back off so many waiters don't swamp the service
    while job.status not in TERMINAL_STATUSES and loop.time() < deadline:
        await asyncio.sleep(min(pause, max(deadline - loop.time(), 0)))
        pause = min(pause * 1.5, 3.0)
        await session.refresh(job)
        await session.commit()
    return job


# --------------------------------------------------------------------------- #
# Stored candles
# --------------------------------------------------------------------------- #


@router.get(
    "/coverage/{instrument_token}",
    response_model=list[CoverageOut],
    summary="Date ranges fully downloaded for an instrument",
)
async def coverage(instrument_token: int, session: AsyncSession = Depends(get_db_session)):
    store = CandleStore(session)
    out = []
    for interval in STORED_INTERVALS:
        have = await store.coverage(instrument_token, interval)
        out.append(
            CoverageOut(
                instrument_token=instrument_token,
                interval=interval,
                from_date=have[0] if have else None,
                to_date=have[1] if have else None,
            )
        )
    return out


@router.get(
    "/candles/{instrument_token}",
    response_model=list[StoredCandle],
    summary="Stored 1-minute or daily candles (other intervals: the analysis service)",
)
async def stored_candles(
    instrument_token: int,
    interval: StoredInterval = Query(default="minute"),
    from_date: date = Query(...),
    to_date: date = Query(...),
    limit: int = Query(default=MAX_CANDLES, ge=1, le=MAX_CANDLES),
    session: AsyncSession = Depends(get_db_session),
):
    if to_date < from_date:
        raise ValidationFailed("to_date is before from_date")
    store = CandleStore(session)
    if interval == "day":
        rows = await store.read_daily(instrument_token, from_date, to_date, limit=limit)
        return [
            StoredCandle(
                ts=r.trade_date, open=r.open, high=r.high, low=r.low,
                close=r.close, volume=r.volume, oi=r.oi,
            )
            for r in rows
        ]  # fmt: skip
    start = datetime.combine(from_date, time.min, tzinfo=IST)
    end = datetime.combine(to_date, time(23, 59, 59), tzinfo=IST)
    rows = await store.read_minute(instrument_token, start, end, limit=limit)
    return [
        StoredCandle(
            ts=r.ts, open=r.open, high=r.high, low=r.low,
            close=r.close, volume=r.volume, oi=r.oi, source=r.source,
        )
        for r in rows
    ]  # fmt: skip


# --------------------------------------------------------------------------- #
# Live feed
# --------------------------------------------------------------------------- #


@router.get("/feed", response_model=FeedStatus, summary="Live candle feed status")
async def feed_status(request: Request) -> FeedStatus:
    supervisor = _supervisor(request)
    if supervisor is None:
        return FeedStatus(
            enabled=False, running=False, connected=False, instruments=0,
            candles_written=0, pending_writes=0,
        )  # fmt: skip
    return FeedStatus(
        enabled=supervisor.settings.live_feed_enabled,
        backfill_job_running=supervisor.worker.current_job,
        backfill_waiting_for_login=supervisor.worker.waiting_for_login,
        **supervisor.feed.status(),
    )
