"""In-worker scheduler. Schedules are declared in code; each due *slot* is claimed by inserting a
``scheduled_job_runs`` row whose (schedule_name, scheduled_for) pair is unique, so a slot is
triggered exactly once even when several workers tick at the same moment. Triggering means
enqueueing an ordinary job, so retries, logging and metrics are the same as for any job.

Add new schedules (follow-up reminders, daily summaries ...) to ``SCHEDULES``.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metrics
from app.core.config import settings
from app.jobs.queue import enqueue
from app.models.jobs import ScheduledJobRun

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Schedule:
    name: str
    job_type: str
    every: timedelta | None = None  # fixed interval, aligned to the UTC epoch
    daily_at: time | None = None  # wall-clock time in BUSINESS_TIMEZONE
    max_attempts: int = 3

    def due_slot(self, now: datetime) -> datetime | None:
        """The most recent slot at or before ``now`` (UTC), or None if today's has not come."""
        if self.every is not None:
            step = int(self.every.total_seconds())
            return datetime.fromtimestamp(int(now.timestamp()) // step * step, UTC)
        assert self.daily_at is not None
        local = now.astimezone(settings.tz)
        slot = datetime.combine(local.date(), self.daily_at, tzinfo=settings.tz)
        return slot.astimezone(UTC) if local >= slot else None


SCHEDULES: tuple[Schedule, ...] = (
    Schedule("scheduler-heartbeat", "system.scheduler_heartbeat", every=timedelta(minutes=1)),
    Schedule("daily-cleanup", "system.cleanup", daily_at=time(3, 15)),
    # Premium automation (times are BUSINESS_TIMEZONE). Order overnight: metrics -> routes ->
    # scores -> alerts -> work reports -> forecast, so each sees yesterday's stored numbers.
    Schedule("notify-dispatch", "automation.dispatch", every=timedelta(minutes=1)),
    Schedule("notify-frequent", "automation.notify_frequent", every=timedelta(minutes=5)),
    Schedule("metrics-rollup", "automation.metrics", daily_at=time(0, 30)),
    Schedule("routes-build", "automation.routes", daily_at=time(0, 45)),
    Schedule("lead-scores", "automation.lead_scores", daily_at=time(1, 0)),
    Schedule("alerts-evaluate", "automation.alerts", daily_at=time(1, 30)),
    Schedule("work-reports", "automation.work_reports", daily_at=time(1, 45)),
    Schedule("forecast-snapshot", "automation.forecast", daily_at=time(2, 0)),
    Schedule("premium-retention", "automation.retention", daily_at=time(3, 30)),
    Schedule("notify-morning", "automation.notify_morning", daily_at=time(8, 30)),
    Schedule("notify-midmorning", "automation.notify_midmorning", daily_at=time(11, 0)),
    Schedule("notify-evening", "automation.notify_evening", daily_at=time(19, 0)),
)


class Scheduler:
    def __init__(self, worker_id: str, schedules: tuple[Schedule, ...] = SCHEDULES) -> None:
        self.worker_id = worker_id
        self.schedules = schedules
        self._last_slot: dict[str, datetime] = {}

    async def tick(self, session: AsyncSession, now: datetime) -> list[str]:
        """Trigger every schedule whose current slot has not been triggered yet."""
        triggered: list[str] = []
        for schedule in self.schedules:
            slot = schedule.due_slot(now)
            if slot is None or self._last_slot.get(schedule.name) == slot:
                continue
            try:
                job = await enqueue(
                    session,
                    schedule.job_type,
                    {"schedule": schedule.name, "slot": slot.isoformat()},
                    dedupe_key=f"schedule:{schedule.name}:{slot.isoformat()}",
                    max_attempts=schedule.max_attempts,
                    correlation_id=f"sched_{schedule.name}_{int(slot.timestamp())}"[:64],
                )
                session.add(
                    ScheduledJobRun(
                        schedule_name=schedule.name,
                        scheduled_for=slot,
                        job_id=job.id,
                        worker_id=self.worker_id,
                    )
                )
                await session.commit()
            except IntegrityError:
                await session.rollback()  # another worker already triggered this slot
            else:
                triggered.append(schedule.name)
                metrics.SCHEDULE_LAST_SUCCESS.labels(schedule.name).set(now.timestamp())
                logger.info(
                    "Schedule triggered",
                    extra={"schedule": schedule.name, "slot": slot.isoformat()},
                )
            self._last_slot[schedule.name] = slot
        return triggered
