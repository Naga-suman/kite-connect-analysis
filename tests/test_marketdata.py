"""Market data store: range planning, live candles, backfill worker, API."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, KiteServiceError
from app.core.rate_limiter import AsyncRateLimiter
from app.db.models import BackfillJob, Candle1d, Candle1m, Instrument
from app.db.session import get_sessionmaker
from app.main import create_app
from app.marketdata import calendar
from app.marketdata.backfill import BackfillQueue, BackfillWorker
from app.marketdata.bars import MinuteBarBuilder
from app.marketdata.calendar import IST, now_ist
from app.marketdata.feed import LiveFeed
from app.marketdata.ranges import merge_coverage, plan_chunks, split_range
from app.marketdata.store import CandleStore, daily_rows, minute_rows
from app.marketdata.supervisor import MarketDataSupervisor

API_TOKEN = "test-api-token"
D = date


def at(hh: int, mm: int, ss: int = 0, day: date = D(2026, 12, 14)) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=IST)


# --------------------------------------------------------------------------- #
# Range planning
# --------------------------------------------------------------------------- #


def test_split_range_respects_kite_limits():
    chunks = split_range(D(2026, 1, 1), D(2026, 3, 31), "minute")
    assert chunks == [(D(2026, 1, 1), D(2026, 3, 1)), (D(2026, 3, 2), D(2026, 3, 31))]
    assert all((b - a).days < 60 for a, b in chunks)
    assert split_range(D(2020, 1, 1), D(2026, 1, 1), "day")[0] == (D(2020, 1, 1), D(2025, 6, 22))


def test_plan_skips_covered_days_and_grows_coverage_outward():
    have = (D(2026, 6, 1), D(2026, 6, 30))
    chunks = plan_chunks((D(2026, 3, 1), D(2026, 7, 10)), have, "minute")
    # before the coverage: newest first; after it: oldest first
    assert chunks == [
        (D(2026, 4, 2), D(2026, 5, 31)),
        (D(2026, 3, 1), D(2026, 4, 1)),
        (D(2026, 7, 1), D(2026, 7, 10)),
    ]
    assert plan_chunks((D(2026, 6, 5), D(2026, 6, 9)), have, "minute") == []
    assert plan_chunks((D(2026, 6, 5), D(2026, 6, 9)), have, "minute", force=True) == [
        (D(2026, 6, 5), D(2026, 6, 9))
    ]
    # a gap between the request and the coverage is filled too
    assert plan_chunks((D(2026, 8, 1), D(2026, 8, 5)), have, "minute") == [
        (D(2026, 7, 1), D(2026, 8, 5))
    ]


def test_coverage_only_merges_touching_ranges():
    have = (D(2026, 6, 1), D(2026, 6, 30))
    assert merge_coverage(have, (D(2026, 7, 1), D(2026, 7, 5))) == (D(2026, 6, 1), D(2026, 7, 5))
    assert merge_coverage(have, (D(2026, 7, 2), D(2026, 7, 5))) is None
    assert merge_coverage(have, (D(2026, 6, 3), D(2026, 6, 4))) is None
    assert merge_coverage(None, (D(2026, 7, 2), D(2026, 7, 5))) == (D(2026, 7, 2), D(2026, 7, 5))


def test_today_counts_as_complete_only_after_the_session():
    assert calendar.last_complete_session(at(14, 0)) == D(2026, 12, 13)
    assert calendar.last_complete_session(at(15, 40)) == D(2026, 12, 14)


# --------------------------------------------------------------------------- #
# Live candles from ticks
# --------------------------------------------------------------------------- #


def test_ticks_become_minute_candles_with_volume_from_the_day_counter():
    b = MinuteBarBuilder(grace_seconds=2)
    b.on_tick(1, at(9, 15, 1), 100.0, cum_volume=1000)  # baseline: volume before we joined
    b.on_tick(1, at(9, 15, 20), 102.0, cum_volume=1300)
    b.on_tick(1, at(9, 15, 40), 99.5, cum_volume=1450)
    assert b.flush(at(9, 16, 1)) == []  # still inside the grace period
    b.on_tick(1, at(9, 16, 5), 101.0, cum_volume=1500)  # a later minute closes 09:15
    (bar,) = b.flush(at(9, 16, 6))
    assert (bar.minute, bar.open, bar.high, bar.low, bar.close, bar.volume) == (
        at(9, 15), 100.0, 102.0, 99.5, 99.5, 450,
    )  # fmt: skip

    b.on_tick(1, at(9, 15, 59), 500.0, cum_volume=1600)  # late tick for a closed minute
    (bar,) = b.flush(at(9, 17, 3))  # 09:16 closed by the timer
    assert (bar.minute, bar.high, bar.volume) == (at(9, 16), 101.0, 50)


def test_live_candles_never_replace_kite_candles():
    async def run():
        async with get_sessionmaker()() as session:
            store = CandleStore(session)
            kite = {"date": at(9, 15), "open": 1, "high": 2, "low": 1, "close": 2, "volume": 10}
            await store.upsert_minute(minute_rows(7, [kite], "kite"))
            live = dict(kite, close=9.0, high=9.0)
            await store.upsert_minute(minute_rows(7, [live, dict(live, date=at(9, 16))], "live"))
            await session.commit()
            rows = (await session.scalars(select(Candle1m).order_by(Candle1m.ts))).all()
            assert [(r.close, r.source) for r in rows] == [(2.0, "kite"), (9.0, "live")]
            # Kite's own candle replaces a live one
            await store.upsert_minute(minute_rows(7, [dict(kite, date=at(9, 16))], "kite"))
            await session.commit()
            session.expire_all()  # the upsert bypasses the session's cached rows
            rows = (await session.scalars(select(Candle1m).order_by(Candle1m.ts))).all()
            assert [(r.close, r.source) for r in rows] == [(2.0, "kite"), (2.0, "kite")]

    asyncio.run(run())


def test_feed_writes_closed_candles_and_skips_pre_open_ticks():
    async def run():
        feed = LiveFeed(get_sessionmaker(), "key")
        feed.tokens = {5}
        tick = {"instrument_token": 5, "last_price": 10.0, "volume_traded": 100}
        feed.handle_ticks([dict(tick, last_trade_time=at(9, 10))])  # pre-open
        feed.handle_ticks([dict(tick, last_trade_time=at(9, 15, 3))])
        feed.handle_ticks(
            [dict(tick, last_price=11.0, volume_traded=160, last_trade_time=at(9, 15, 9))]
        )
        feed.handle_ticks(
            [dict(tick, instrument_token=6, last_trade_time=at(9, 15, 9))]
        )  # not ours
        assert await feed.flush(now=at(9, 16, 5)) == 1
        async with get_sessionmaker()() as session:
            (row,) = (await session.scalars(select(Candle1m))).all()
        assert (row.instrument_token, row.close, row.volume, row.source) == (5, 11.0, 60, "live")

    asyncio.run(run())


# --------------------------------------------------------------------------- #
# Backfill worker
# --------------------------------------------------------------------------- #


class FakeFetcher:
    def __init__(self) -> None:
        self.calls: list[tuple[date, date, str]] = []
        self.fail_with: Exception | None = None

    async def __call__(self, token, start, end, interval):
        if self.fail_with:
            raise self.fail_with
        self.calls.append((start.date(), end.date(), interval))
        rows, day = [], start.date()
        while day <= end.date():
            stamp = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST)
            rows.append(
                {"date": stamp, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 5}
            )
            day += timedelta(days=1)
        return rows


def make_worker(fetcher):
    async def provider():
        return fetcher

    return BackfillWorker(get_sessionmaker(), provider, retry_seconds=0)


def test_worker_downloads_in_chunks_and_only_what_is_missing(monkeypatch):
    monkeypatch.setattr("app.marketdata.backfill.last_complete_session", lambda: D(2026, 12, 31))
    fetcher = FakeFetcher()
    worker = make_worker(fetcher)

    async def run():
        async with get_sessionmaker()() as session:
            queue = BackfillQueue(session)
            first = await queue.enqueue(1, "minute", D(2026, 1, 1), D(2026, 3, 31))
            again = await queue.enqueue(1, "minute", D(2026, 2, 1), D(2026, 2, 5))
            assert again.id == first.id  # an active job already covers it
        assert await worker.run_once()
        assert len(fetcher.calls) == 2

        async with get_sessionmaker()() as session:
            job = await session.get(BackfillJob, first.id)
            assert (job.status, job.chunks_done, job.rows_written) == ("DONE", 2, 90)
            assert await CandleStore(session).coverage(1, "minute") == (
                D(2026, 1, 1), D(2026, 3, 31),
            )  # fmt: skip
            await BackfillQueue(session).enqueue(1, "minute", D(2026, 3, 1), D(2026, 4, 10))
        fetcher.calls.clear()
        assert await worker.run_once()
        assert fetcher.calls == [(D(2026, 4, 1), D(2026, 4, 10), "minute")]

        async with get_sessionmaker()() as session:
            await BackfillQueue(session).enqueue(1, "day", D(2026, 1, 1), D(2026, 1, 3))
        assert await worker.run_once()
        async with get_sessionmaker()() as session:
            days = (await session.scalars(select(Candle1d.trade_date))).all()
        assert days == [D(2026, 1, 1), D(2026, 1, 2), D(2026, 1, 3)]

    asyncio.run(run())


def test_worker_waits_for_login_and_records_kite_failures():
    fetcher = FakeFetcher()

    async def logged_out():
        raise AuthenticationError("not logged in")

    async def run():
        worker = BackfillWorker(get_sessionmaker(), logged_out)
        async with get_sessionmaker()() as session:
            job = await BackfillQueue(session).enqueue(1, "day", D(2026, 1, 1), D(2026, 1, 3))
        assert not await worker.run_once()
        assert worker.waiting_for_login

        fetcher.fail_with = KiteServiceError("Too many requests")
        assert await make_worker(fetcher).run_once()
        async with get_sessionmaker()() as session:
            job = await session.get(BackfillJob, job.id)
        assert job.status == "FAILED" and "Too many requests" in job.error

    asyncio.run(run())


def test_requests_for_one_instrument_share_a_download(monkeypatch):
    monkeypatch.setattr("app.marketdata.backfill.last_complete_session", lambda: D(2026, 12, 31))
    fetcher = FakeFetcher()

    async def run():
        async with get_sessionmaker()() as session:
            queue = BackfillQueue(session)
            a = await queue.enqueue(1, "minute", D(2026, 3, 10), D(2026, 3, 12), priority=5)
            b = await queue.enqueue(1, "minute", D(2026, 3, 5), D(2026, 3, 11), priority=20)
            assert b.id == a.id
            assert (b.from_date, b.to_date, b.priority) == (D(2026, 3, 5), D(2026, 3, 12), 20)
            # not touching, another interval, or a forced re-download: separate jobs
            others = [
                await queue.enqueue(1, "minute", D(2026, 1, 1), D(2026, 1, 2), priority=1),
                await queue.enqueue(1, "day", D(2026, 3, 5), D(2026, 3, 12), priority=1),
                await queue.enqueue(1, "minute", D(2026, 3, 5), D(2026, 3, 12), force=True),
            ]
            assert len({a.id, *(o.id for o in others)}) == 4
        assert await make_worker(fetcher).run_once()
        assert fetcher.calls == [(D(2026, 3, 5), D(2026, 3, 12), "minute")]

        async with get_sessionmaker()() as session:
            queue = BackfillQueue(session)
            again = await queue.enqueue(1, "minute", D(2026, 3, 6), D(2026, 3, 12))
            assert (again.id, again.status) == (a.id, "DONE")  # just downloaded
            (await session.get(BackfillJob, a.id)).finished_at = now_ist() - timedelta(minutes=2)
            await session.commit()
            later = await queue.enqueue(1, "minute", D(2026, 3, 6), D(2026, 3, 12))
            assert later.id != a.id

    asyncio.run(run())


def test_a_day_listed_twice_keeps_the_last_candle():
    row = {"date": D(2026, 1, 5), "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 5}

    async def run():
        async with get_sessionmaker()() as session:
            await CandleStore(session).upsert_daily(daily_rows(1, [row, {**row, "close": 1.8}]))
            await session.commit()
            assert (await session.scalars(select(Candle1d.close))).all() == [1.8]

    asyncio.run(run())


def test_a_crashed_job_fails_instead_of_running_forever():
    fetcher = FakeFetcher()
    fetcher.fail_with = RuntimeError("boom")

    async def run():
        async with get_sessionmaker()() as session:
            job = await BackfillQueue(session).enqueue(1, "day", D(2026, 1, 1), D(2026, 1, 3))
        worker = make_worker(fetcher)
        assert await worker.run_once()
        assert worker.current_job is None
        async with get_sessionmaker()() as session:
            job = await session.get(BackfillJob, job.id)
        assert job.status == "FAILED" and "boom" in job.error

    asyncio.run(run())


def test_downloads_run_side_by_side():
    active: list[int] = []
    most, fetched = 0, []

    async def fetch(token, start, end, interval):
        nonlocal most
        assert token not in active
        active.append(token)
        fetched.append((token, start.date()))
        most = max(most, len(active))
        await asyncio.sleep(0.2)
        active.remove(token)
        return []

    async def provider():
        return fetch

    async def run():
        async with get_sessionmaker()() as session:
            for token in range(1, 5):
                await BackfillQueue(session).enqueue(token, "day", D(2026, 1, 1), D(2026, 1, 3))
            # far from token 1's first range, so a separate job: must not overlap with it
            await BackfillQueue(session).enqueue(1, "day", D(2026, 6, 1), D(2026, 6, 3))
        worker = BackfillWorker(get_sessionmaker(), provider, idle_seconds=0.05, workers=3)
        worker.start()
        try:
            async with asyncio.timeout(10):
                while True:
                    async with get_sessionmaker()() as session:
                        states = (await session.scalars(select(BackfillJob.status))).all()
                    if set(states) == {"DONE"}:
                        break
                    await asyncio.sleep(0.05)
        finally:
            await worker.stop()
        assert 2 <= most <= 3
        assert len(fetched) == len(set(fetched)) == 5  # each job ran once

    asyncio.run(run())


def test_background_requests_let_live_ones_go_first():
    order: list[str] = []

    async def run():
        limiter = AsyncRateLimiter(1, period=0.1)
        await limiter.acquire()

        async def call(name, background):
            await limiter.acquire(background=background)
            order.append(name)

        scan = asyncio.create_task(call("scan", True))
        await asyncio.sleep(0.01)
        await asyncio.gather(call("live1", False), call("live2", False))
        await scan

    asyncio.run(run())
    assert order == ["live1", "live2", "scan"]


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #


def test_supervisor_queues_history_and_the_evening_redownload(monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "testkey")
    get_settings.cache_clear()
    settings = get_settings()

    async def run():
        async with get_sessionmaker()() as session:
            from app.db.models import WatchlistItem

            session.add(
                WatchlistItem(instrument_token=9, exchange="NSE", tradingsymbol="X", live=True)
            )
            await session.commit()
        sup = MarketDataSupervisor(settings, get_sessionmaker())
        sup.feed.start = None  # must not be called: no Kite login
        await sup.tick(at(10, 0))
        await sup.tick(at(15, 50))
        async with get_sessionmaker()() as session:
            jobs = (await session.scalars(select(BackfillJob).order_by(BackfillJob.id))).all()
        assert [(j.interval, j.requested_by, j.force) for j in jobs] == [
            ("day", "watchlist", False),
            ("minute", "watchlist", False),
            ("minute", "reconcile", True),
        ]
        assert jobs[2].from_date == jobs[2].to_date == D(2026, 12, 14)

    asyncio.run(run())


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #


@pytest.fixture()
def client(monkeypatch) -> TestClient:
    monkeypatch.setenv("SERVICE_API_KEY", API_TOKEN)
    monkeypatch.setenv("KITE_API_KEY", "testkey")
    get_settings.cache_clear()
    with TestClient(create_app(), headers={"X-API-Key": API_TOKEN}) as c:
        yield c


def _add_instrument(token=408065, symbol="INFY"):
    async def run():
        async with get_sessionmaker()() as session:
            session.add(Instrument(instrument_token=token, tradingsymbol=symbol, exchange="NSE"))
            await session.commit()

    asyncio.run(run())


def test_watchlist_needs_the_instrument_master(client):
    resp = client.post("/api/v1/market-data/watchlist", json={"symbols": ["NSE:INFY"]})
    assert resp.status_code == 404 and "instruments/sync" in resp.json()["detail"]

    _add_instrument()
    resp = client.post("/api/v1/market-data/watchlist", json={"symbols": ["NSE:INFY"]})
    assert resp.status_code == 200
    assert resp.json()[0]["instrument_token"] == 408065
    assert len(client.get("/api/v1/market-data/watchlist").json()) == 1
    assert client.delete("/api/v1/market-data/watchlist/408065").json() == {"removed": True}


def test_backfill_job_and_stored_candles(client):
    _add_instrument()
    body = {
        "symbol": "INFY",
        "interval": "minute",
        "from_date": "2026-12-01",
        "to_date": "2026-12-05",
    }
    job = client.post("/api/v1/market-data/backfill", json=body).json()
    assert (job["status"], job["instrument_token"], job["priority"]) == ("PENDING", 408065, 10)
    assert client.get(f"/api/v1/market-data/backfill/{job['id']}").json()["id"] == job["id"]
    assert client.get("/api/v1/market-data/backfill/999").status_code == 404
    bad = dict(body, from_date="2026-12-09")
    assert client.post("/api/v1/market-data/backfill", json=bad).status_code == 422

    async def seed():
        async with get_sessionmaker()() as session:
            row = {
                "date": at(9, 15, day=D(2026, 12, 2)),
                "open": 1,
                "high": 2,
                "low": 1,
                "close": 2,
            }
            await CandleStore(session).upsert_minute(minute_rows(408065, [row], "kite"))
            await session.commit()

    asyncio.run(seed())
    candles = client.get(
        "/api/v1/market-data/candles/408065",
        params={"interval": "minute", "from_date": "2026-12-01", "to_date": "2026-12-05"},
    ).json()
    assert [(c["close"], c["source"]) for c in candles] == [(2.0, "kite")]
    cov = client.get("/api/v1/market-data/coverage/408065").json()
    assert {c["interval"] for c in cov} == {"minute", "day"}
    assert client.get("/api/v1/market-data/feed").json()["enabled"] is False



def test_waiting_for_a_backfill_job_holds_no_transaction_while_it_sleeps(client, monkeypatch):
    """`?wait=` must not keep a pooled connection while it waits (a breadth check waits on
    ~50 jobs at once), and must still see the job finish."""
    from app.api.v1 import market_data
    from app.db.session import get_db_session

    _add_instrument()
    body = {"symbol": "INFY", "interval": "day", "from_date": "2026-12-01", "to_date": "2026-12-05"}
    job = client.post("/api/v1/market-data/backfill", json=body).json()

    sessions = []

    async def tracked_session():
        async for session in get_db_session():
            sessions.append(session)
            yield session

    client.app.dependency_overrides[get_db_session] = tracked_session
    in_transaction_while_sleeping: list[bool] = []
    real_sleep = asyncio.sleep

    async def watching_sleep(delay):
        in_transaction_while_sleeping.append(sessions[-1].in_transaction())
        if len(in_transaction_while_sleeping) == 2:  # another session finishes the job meanwhile
            async with get_sessionmaker()() as other:
                (await other.get(BackfillJob, job["id"])).status = "DONE"
                await other.commit()
        await real_sleep(0)

    monkeypatch.setattr(market_data.asyncio, "sleep", watching_sleep)
    try:
        got = client.get(f"/api/v1/market-data/backfill/{job['id']}", params={"wait": 30}).json()
    finally:
        client.app.dependency_overrides.pop(get_db_session, None)
    assert got["status"] == "DONE"
    assert in_transaction_while_sleeping == [False, False]
