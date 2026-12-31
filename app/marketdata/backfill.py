"""Historical download queue.

A *job* asks for one instrument, interval (``minute`` or ``day``) and date
range. :class:`BackfillQueue` stores jobs in ``backfill_jobs``;
:class:`BackfillWorker` runs a few at a time in the background, highest
``priority`` first, so on-demand requests overtake bulk watchlist backfills.

Kite allows about 3 historical requests per second for the whole API key;
the worker goes through :class:`~app.services.kite_service.KiteService`,
whose rate limiter enforces that for every caller in this process.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import AuthenticationError, ConfigurationError, KiteServiceError
from app.core.logging import get_logger
from app.db.models import BackfillJob
from app.marketdata.calendar import IST, last_complete_session, now_ist
from app.marketdata.ranges import STORED_INTERVALS, DateRange, merge_coverage, plan_chunks
from app.marketdata.store import SOURCE_KITE, CandleStore, daily_rows, minute_rows

logger = get_logger(__name__)

PENDING, RUNNING, DONE, FAILED = "PENDING", "RUNNING", "DONE", "FAILED"
ACTIVE_STATUSES = (PENDING, RUNNING)
TERMINAL_STATUSES = (DONE, FAILED)

#: Priorities used by the gateway itself. API callers default to ON_DEMAND.
PRIORITY_BULK = 0
PRIORITY_RECONCILE = 5
PRIORITY_ON_DEMAND = 10

CHUNK_ATTEMPTS = 3
#: A finished download answers the same request again for this long.
REUSE_DONE = timedelta(seconds=60)


class BackfillQueue:
    """Create and read backfill jobs. The caller's session is committed here."""

    def __init__(self, session: AsyncSession, on_enqueue: Callable[[], None] | None = None) -> None:
        self.session = session
        self._on_enqueue = on_enqueue

    async def enqueue(
        self,
        instrument_token: int,
        interval: str,
        from_date: date,
        to_date: date,
        *,
        priority: int = PRIORITY_ON_DEMAND,
        requested_by: str = "api",
        force: bool = False,
    ) -> BackfillJob:
        """Queue a download, or return a job that already covers it.

        That is an active job, or one that finished less than ``REUSE_DONE`` ago. A
        job still waiting for the same instrument is widened to cover this request
        too when the ranges touch, so several callers share one download.

        A matching job that is still waiting is promoted to ``priority`` if
        that is higher, so an on-demand request is never stuck behind bulk work.
        """
        if interval not in STORED_INTERVALS:
            raise ValueError(f"interval must be one of {STORED_INTERVALS}")
        if to_date < from_date:
            raise ValueError("to_date is before from_date")

        # Callers often ask for several ranges of one instrument at once. Without this
        # lock each request checks for a covering job before the others have saved
        # theirs, and overlapping duplicates pile up in the queue. Held until commit.
        if self.session.get_bind().dialect.name == "postgresql":
            key = f"backfill_jobs:{instrument_token}:{interval}"
            await self.session.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0)))
            )

        conditions = [
            BackfillJob.instrument_token == instrument_token,
            BackfillJob.interval == interval,
            BackfillJob.status.in_(ACTIVE_STATUSES)
            | ((BackfillJob.status == DONE) & (BackfillJob.finished_at >= now_ist() - REUSE_DONE)),
            BackfillJob.from_date <= from_date,
            BackfillJob.to_date >= to_date,
        ]
        if force:  # a plain job may skip covered days, so it cannot stand in
            conditions.append(BackfillJob.force.is_(True))
        existing = await self.session.scalar(
            select(BackfillJob).where(*conditions).order_by(BackfillJob.id).limit(1)
        )
        if existing is not None:
            if existing.status == PENDING and existing.priority < priority:
                existing.priority = priority
            await self.session.commit()  # also releases the lock
            return existing

        waiting = await self.session.scalar(
            select(BackfillJob)
            .where(
                BackfillJob.instrument_token == instrument_token,
                BackfillJob.interval == interval,
                BackfillJob.status == PENDING,
                BackfillJob.force.is_(force),
                BackfillJob.from_date <= to_date + timedelta(days=1),
                BackfillJob.to_date >= from_date - timedelta(days=1),
            )
            .order_by(BackfillJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)  # a worker may be claiming it right now
        )
        if waiting is not None:
            waiting.from_date = min(waiting.from_date, from_date)
            waiting.to_date = max(waiting.to_date, to_date)
            waiting.priority = max(waiting.priority, priority)
            await self.session.commit()
            return waiting

        job = BackfillJob(
            instrument_token=instrument_token,
            interval=interval,
            from_date=from_date,
            to_date=to_date,
            priority=priority,
            status=PENDING,
            requested_by=requested_by,
            force=force,
            chunks_total=0,
            chunks_done=0,
            rows_written=0,
        )
        self.session.add(job)
        await self.session.commit()
        await self.session.refresh(job)
        if self._on_enqueue is not None:
            self._on_enqueue()
        return job

    async def get(self, job_id: int) -> BackfillJob | None:
        return await self.session.get(BackfillJob, job_id)

    async def list(self, status: str | None = None, limit: int = 100) -> list[BackfillJob]:
        stmt = select(BackfillJob).order_by(BackfillJob.id.desc()).limit(limit)
        if status:
            stmt = stmt.where(BackfillJob.status == status)
        return list((await self.session.scalars(stmt)).all())


#: Fetches raw Kite candles: (token, from, to, interval) -> rows.
Fetcher = Callable[[int, datetime, datetime, str], Awaitable[list[dict]]]
#: Returns a fetcher once Kite is logged in, else raises AuthenticationError.
FetcherProvider = Callable[[], Awaitable[Fetcher]]


async def kite_fetcher() -> Fetcher:
    """The production fetcher: :class:`KiteService` once a session is active."""
    from app.services.kite_service import KiteService

    kite = await KiteService.get_instance()
    if not kite.is_authenticated:
        raise AuthenticationError("Kite is not logged in.")

    async def fetch(token: int, start: datetime, end: datetime, interval: str) -> list[dict]:
        return await kite.get_historical_rows(token, start, end, interval, oi=True)

    return fetch


class BackfillWorker:
    """Runs up to ``workers`` queued jobs at a time, never two for the same candles."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        fetcher_provider: FetcherProvider = kite_fetcher,
        *,
        idle_seconds: float = 30.0,
        logged_out_seconds: float = 30.0,
        retry_seconds: float = 2.0,
        workers: int = 1,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._fetcher_provider = fetcher_provider
        self._idle = idle_seconds
        self._logged_out = logged_out_seconds
        self._retry = retry_seconds
        self._wake = asyncio.Event()
        self._workers = workers
        self._task: asyncio.Task | None = None
        self._running: dict[int, tuple[int, str]] = {}  # job id -> (instrument, interval)
        self._claiming = asyncio.Lock()
        self.waiting_for_login = False

    @property
    def current_job(self) -> int | None:
        """The oldest job being downloaded now."""
        return min(self._running, default=None)

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="backfill-worker")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    def wake(self) -> None:
        """Called after a job is queued, so it starts without waiting for the poll."""
        self._wake.set()

    # -- loop ------------------------------------------------------------

    async def _loop(self) -> None:
        await self._requeue_interrupted()
        async with asyncio.TaskGroup() as group:
            for _ in range(self._workers):
                group.create_task(self._work())

    async def _work(self) -> None:
        while True:
            # Cleared before looking, so a job queued while looking is not missed.
            self._wake.clear()
            try:
                ran = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep the worker alive
                logger.exception("Backfill worker error")
                ran = False
            if not ran:
                delay = self._logged_out if self.waiting_for_login else self._idle
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=delay)
                except TimeoutError:
                    pass

    async def _requeue_interrupted(self) -> None:
        """Jobs left RUNNING by a crash or restart go back to the queue."""
        async with self._sessionmaker() as session:
            await session.execute(
                update(BackfillJob).where(BackfillJob.status == RUNNING).values(status=PENDING)
            )
            await session.commit()

    async def run_once(self) -> bool:
        """Run the next job, if any and if Kite is logged in. True if one ran."""
        try:
            fetch = await self._fetcher_provider()
        except (AuthenticationError, ConfigurationError):
            if not self.waiting_for_login:
                logger.info("Backfill waiting for a Kite login.")
            self.waiting_for_login = True
            return False
        self.waiting_for_login = False

        job_id = await self._claim_next()
        if job_id is None:
            return False
        try:
            await self._run_job(job_id, fetch)
        except Exception as exc:  # noqa: BLE001 - callers must not wait for a dead job
            logger.exception("Backfill #%s crashed", job_id)
            await self._mark_failed(job_id, f"{type(exc).__name__}: {exc}"[:500])
        finally:
            self._running.pop(job_id, None)
        return True

    async def _mark_failed(self, job_id: int, error: str) -> None:
        async with self._sessionmaker() as session:
            await session.execute(
                update(BackfillJob)
                .where(BackfillJob.id == job_id)
                .values(status=FAILED, error=error, finished_at=now_ist())
            )
            await session.commit()

    async def _claim_next(self) -> int | None:
        # One claim at a time. Two jobs for the same candles would overwrite each
        # other's coverage, so the second waits for the first.
        async with self._claiming, self._sessionmaker() as session:
            stmt = (
                select(BackfillJob)
                .where(BackfillJob.status == PENDING)
                .where(
                    *(
                        (BackfillJob.instrument_token != token) | (BackfillJob.interval != interval)
                        for token, interval in self._running.values()
                    )
                )
                .order_by(BackfillJob.priority.desc(), BackfillJob.id)
                .limit(1)
            )
            if session.bind.dialect.name == "postgresql":
                stmt = stmt.with_for_update(skip_locked=True)
            job = await session.scalar(stmt)
            if job is None:
                return None
            job.status = RUNNING
            job.started_at = job.started_at or now_ist()
            job.error = None
            await session.commit()
            self._running[job.id] = (job.instrument_token, job.interval)
            return job.id

    async def _run_job(self, job_id: int, fetch: Fetcher) -> None:
        async with self._sessionmaker() as session:
            job = await session.get(BackfillJob, job_id)
            store = CandleStore(session)
            want: DateRange = (job.from_date, job.to_date)
            have = await store.coverage(job.instrument_token, job.interval)
            chunks = plan_chunks(want, have, job.interval, force=job.force)
            job.chunks_total = job.chunks_done + len(chunks)
            await session.commit()
            logger.info(
                "Backfill #%s: %s %s %s..%s in %d request(s)",
                job.id, job.instrument_token, job.interval, *want, len(chunks),
            )  # fmt: skip

            for chunk in chunks:
                try:
                    written = await self._fetch_chunk(store, job, chunk, fetch)
                except AuthenticationError:
                    job.status = PENDING
                    await session.commit()
                    self.waiting_for_login = True
                    return
                except KiteServiceError as exc:
                    job.status, job.error, job.finished_at = FAILED, str(exc), now_ist()
                    await session.commit()
                    logger.warning("Backfill #%s failed: %s", job.id, exc)
                    return
                job.chunks_done += 1
                job.rows_written += written
                await session.commit()

            job.status, job.finished_at = DONE, now_ist()
            await session.commit()
            logger.info("Backfill #%s done: %d rows", job.id, job.rows_written)

    async def _fetch_chunk(
        self, store: CandleStore, job: BackfillJob, chunk: DateRange, fetch: Fetcher
    ) -> int:
        """Download one chunk, store it and extend coverage, in one transaction."""
        start = datetime.combine(chunk[0], time.min, tzinfo=IST)
        end = datetime.combine(chunk[1], time(23, 59, 59), tzinfo=IST)
        for attempt in range(1, CHUNK_ATTEMPTS + 1):
            try:
                rows = await fetch(job.instrument_token, start, end, job.interval)
                break
            except KiteServiceError:
                if attempt == CHUNK_ATTEMPTS:
                    raise
                await asyncio.sleep(self._retry * attempt)

        token = job.instrument_token
        if job.interval == "minute":
            written = await store.upsert_minute(minute_rows(token, rows, SOURCE_KITE))
        else:
            written = await store.upsert_daily(daily_rows(token, rows))

        # Only finished sessions count as covered: today's candles may still change.
        settled = (chunk[0], min(chunk[1], last_complete_session()))
        if settled[1] >= settled[0]:
            merged = merge_coverage(await store.coverage(token, job.interval), settled)
            if merged is not None:
                await store.set_coverage(token, job.interval, merged)
        return written


def default_history(days: int) -> DateRange:
    """``days`` calendar days ending with the last complete session."""
    end = last_complete_session()
    return end - timedelta(days=days - 1), end
