"""Background worker: runs queued jobs and the scheduler in one process.

    python -m app.worker

* Claims one job at a time (``FOR UPDATE SKIP LOCKED``), so more workers can be added safely.
* Retries failed jobs with exponential backoff, then marks them ``dead``.
* Requeues jobs left ``running`` by a worker that died.
* Survives database outages: errors are logged and retried with backoff; nothing exits.
* Graceful shutdown on SIGTERM/SIGINT: stops claiming, lets the current job finish (up to the
  container's stop grace period), then exits.
* Liveness: touches ``WORKER_HEARTBEAT_FILE`` (Docker health check) and upserts a row in
  ``worker_heartbeats`` (reported by the API's readiness endpoint).
"""

import asyncio
import logging
import os
import signal
import socket
import time
from pathlib import Path
from uuid import uuid4

from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import metrics
from app.core.clock import utcnow
from app.core.config import settings
from app.core.logging import configure_logging, job_id_var, request_id_var
from app.jobs import queue
from app.jobs.registry import PermanentJobError, get_handler, registered_job_types
from app.jobs.scheduler import Scheduler
from app.models.jobs import WorkerHeartbeat

logger = logging.getLogger("app.worker")

_DB_ERRORS = (OperationalError, DBAPIError, OSError, ConnectionError)


class Worker:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:6]}"[:100]
        self.started_at = utcnow()
        self.scheduler = Scheduler(self.worker_id)
        self.stopping = asyncio.Event()
        self._db_backoff = 1.0
        self._last_heartbeat = 0.0

    # ------------------------------------------------------------------ lifecycle
    def request_stop(self, signame: str) -> None:
        if not self.stopping.is_set():
            logger.info("Shutdown requested; finishing current work", extra={"signal": signame})
            self.stopping.set()

    async def run(self) -> None:
        logger.info(
            "Worker started",
            extra={"worker_id": self.worker_id, "job_types": registered_job_types()},
        )
        while not self.stopping.is_set():
            try:
                await self._maybe_heartbeat()
                async with self.session_factory() as session:
                    await self.scheduler.tick(session, utcnow())
                ran = await self._run_one()
                self._db_backoff = 1.0
                if not ran:
                    await self._sleep(settings.worker_poll_seconds)
            except _DB_ERRORS as exc:
                metrics.DB_UP.set(0)
                logger.error(
                    "Database unavailable; retrying in %.0fs",
                    self._db_backoff,
                    extra={"event": "db.unavailable", "error_type": type(exc).__name__},
                )
                await self._sleep(self._db_backoff)
                self._db_backoff = min(self._db_backoff * 2, 30.0)
            except Exception:
                logger.exception("Unexpected worker loop error")
                await self._sleep(5)
        logger.info("Worker stopped", extra={"worker_id": self.worker_id})

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stopping.wait(), timeout=seconds)
        except TimeoutError:
            pass

    # ------------------------------------------------------------------ heartbeat
    async def _maybe_heartbeat(self) -> None:
        if time.monotonic() - self._last_heartbeat < settings.worker_heartbeat_seconds:
            return
        async with self.session_factory() as session:
            row = await session.get(WorkerHeartbeat, self.worker_id)
            now = utcnow()
            if row is None:
                session.add(
                    WorkerHeartbeat(
                        worker_id=self.worker_id,
                        hostname=socket.gethostname()[:255],
                        version=settings.app_version,
                        started_at=self.started_at,
                        last_seen_at=now,
                    )
                )
            else:
                row.last_seen_at = now
            await session.commit()
            await queue.requeue_stale(session)
            for status, count in (await queue.count_by_status(session)).items():
                metrics.JOBS_IN_QUEUE.labels(status).set(count)
        metrics.DB_UP.set(1)
        metrics.WORKER_HEARTBEAT.set(now.timestamp())
        Path(settings.worker_heartbeat_file).touch()
        self._last_heartbeat = time.monotonic()

    # ------------------------------------------------------------------ jobs
    async def _run_one(self) -> bool:
        async with self.session_factory() as session:
            job = await queue.claim_next(session, self.worker_id)
        if job is None:
            return False

        job_token = job_id_var.set(str(job.id))
        req_token = request_id_var.set(job.correlation_id)
        log_extra = {"job_type": job.job_type, "attempt": job.attempts}
        started = time.perf_counter()
        try:
            try:
                definition = get_handler(job.job_type)
            except ValueError as exc:
                raise PermanentJobError(str(exc)) from exc
            timeout = definition.timeout_seconds or settings.job_timeout_seconds
            logger.info("Job started", extra=log_extra)
            async with self.session_factory() as session:
                await asyncio.wait_for(definition.handler(session, dict(job.payload)), timeout)
        except _DB_ERRORS as exc:
            # Usually the database went away mid-job. Try to schedule a retry; if the database
            # is still down, the job stays 'running' and requeue_stale() picks it up later.
            try:
                async with self.session_factory() as session:
                    await queue.mark_failed(session, job, exc)
            except _DB_ERRORS:
                pass
            raise
        except Exception as exc:  # noqa: BLE001 - every failure must be recorded
            permanent = isinstance(exc, PermanentJobError)
            async with self.session_factory() as session:
                outcome = await queue.mark_failed(session, job, exc, permanent=permanent)
            metrics.JOBS_PROCESSED.labels(job.job_type, outcome).inc()
            level = logging.ERROR if outcome == "dead" else logging.WARNING
            logger.log(
                level,
                "Job failed (%s)",
                outcome,
                exc_info=exc,
                extra={**log_extra, "outcome": outcome, "max_attempts": job.max_attempts},
            )
        else:
            async with self.session_factory() as session:
                await queue.mark_succeeded(session, job.id)
            metrics.JOBS_PROCESSED.labels(job.job_type, "succeeded").inc()
            logger.info(
                "Job succeeded",
                extra={**log_extra, "duration_ms": round((time.perf_counter() - started) * 1000)},
            )
        finally:
            metrics.JOB_DURATION.labels(job.job_type).observe(time.perf_counter() - started)
            job_id_var.reset(job_token)
            request_id_var.reset(req_token)
        return True


async def _main() -> None:
    from app.core.database import AsyncSessionLocal, engine

    worker = Worker(AsyncSessionLocal)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, worker.request_stop, sig.name)
        except NotImplementedError:  # Windows event loop
            signal.signal(sig, lambda *_: worker.request_stop("signal"))
    metrics.bind_pool_metrics(engine)
    metrics.start_metrics_server(
        settings.metrics_port,
        service=settings.service_name,
        version=settings.app_version,
        environment=settings.app_env,
    )
    try:
        await worker.run()
    finally:
        await engine.dispose()


def main() -> None:
    configure_logging(
        service=settings.service_name,
        environment=settings.app_env,
        level=settings.log_level,
        fmt=settings.log_format,
    )
    asyncio.run(_main())


if __name__ == "__main__":
    main()
