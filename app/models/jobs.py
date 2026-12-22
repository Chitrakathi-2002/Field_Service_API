"""Background job queue and scheduler bookkeeping, stored in PostgreSQL.

Why PostgreSQL and not Redis/Celery: job volume is low (emails, reminders, nightly summaries),
PostgreSQL is already required, and a job row can be committed in the *same transaction* as the
business change that needs it, so a job is never lost or sent for a change that rolled back.
Workers claim rows with ``SELECT ... FOR UPDATE SKIP LOCKED``.

Payloads must never contain secrets (tokens, passwords): pass ids and let the handler load or
generate what it needs.
"""

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, UniqueConstraint, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


def _now() -> datetime:
    return datetime.now(UTC)


class JobStatus(StrEnum):
    QUEUED = "queued"  # waiting for its first run
    RUNNING = "running"  # claimed by a worker
    RETRYING = "retrying"  # failed, will run again at run_after
    SUCCEEDED = "succeeded"
    DEAD = "dead"  # failed max_attempts times; needs a human


OPEN_JOB_STATUSES = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING)


class BackgroundJob(Base):
    __tablename__ = "background_jobs"
    __table_args__ = (
        # Runnable jobs in order: the worker's claim query.
        Index("ix_background_jobs_runnable", "status", "run_after"),
        # At most one *open* job per dedupe key (duplicate-execution prevention).
        Index(
            "uq_background_jobs_open_dedupe_key",
            "dedupe_key",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running', 'retrying')"),
            sqlite_where=text("status IN ('queued', 'running', 'retrying')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    job_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=JobStatus.QUEUED)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScheduledJobRun(Base):
    """One row per schedule slot. The unique (schedule_name, scheduled_for) pair means a slot is
    triggered once even if several workers run the scheduler at the same moment."""

    __tablename__ = "scheduled_job_runs"
    __table_args__ = (
        UniqueConstraint("schedule_name", "scheduled_for", name="uq_scheduled_job_runs_slot"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    schedule_name: Mapped[str] = mapped_column(String(100), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    job_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    worker_id: Mapped[str] = mapped_column(String(100), nullable=False)


class WorkerHeartbeat(Base):
    """Each worker process upserts its row periodically; the API reports staleness."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
