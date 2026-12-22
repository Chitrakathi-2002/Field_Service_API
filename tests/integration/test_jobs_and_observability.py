"""Background jobs, scheduler, health endpoints, request ids and log redaction."""

import json
import logging
from datetime import UTC, datetime, time, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import as_utc, utcnow
from app.core.logging import JsonFormatter, redact_text
from app.jobs import queue
from app.jobs.scheduler import Schedule, Scheduler
from app.models.jobs import BackgroundJob, JobStatus, ScheduledJobRun, WorkerHeartbeat
from app.models.user import User
from app.services.email_service import EmailService
from app.worker import Worker
from tests.integration.helpers import auth_headers


@pytest.fixture
def session_factory(db_session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=db_session.bind, expire_on_commit=False)


async def _job(session: AsyncSession, job_id) -> BackgroundJob:  # noqa: ANN001
    session.expire_all()
    return (
        await session.execute(select(BackgroundJob).where(BackgroundJob.id == job_id))
    ).scalar_one()


# ---------------------------------------------------------------- queue


async def test_enqueue_dedupes_open_jobs_and_rejects_unknown_types(
    db_session: AsyncSession,
) -> None:
    a = await queue.enqueue(db_session, "system.test_job", {}, dedupe_key="k1")
    b = await queue.enqueue(db_session, "system.test_job", {}, dedupe_key="k1")
    await db_session.commit()
    assert a.id == b.id

    with pytest.raises(ValueError):
        await queue.enqueue(db_session, "no.such.job", {})


async def test_worker_runs_job_and_records_success(
    db_session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    job = await queue.enqueue(db_session, "system.test_job", {"fail": False})
    await db_session.commit()

    worker = Worker(session_factory)
    assert await worker._run_one() is True
    done = await _job(db_session, job.id)
    assert done.status == JobStatus.SUCCEEDED
    assert done.attempts == 1
    assert done.finished_at is not None
    assert await worker._run_one() is False  # queue empty


async def test_failing_job_retries_then_dead_letters_with_error_log(
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    job = await queue.enqueue(
        db_session, "system.test_job", {"fail": True}, max_attempts=2, correlation_id="req_abc"
    )
    await db_session.commit()
    worker = Worker(session_factory)

    with caplog.at_level(logging.WARNING, logger="app.worker"):
        await worker._run_one()
    first = await _job(db_session, job.id)
    assert first.status == JobStatus.RETRYING
    assert as_utc(first.run_after) > utcnow()  # backoff
    assert "Deliberate failure" in (first.last_error or "")

    # Make it due now and run the final attempt.
    await db_session.execute(
        update(BackgroundJob).where(BackgroundJob.id == job.id).values(run_after=utcnow())
    )
    await db_session.commit()
    with caplog.at_level(logging.WARNING, logger="app.worker"):
        await worker._run_one()
    final = await _job(db_session, job.id)
    assert final.status == JobStatus.DEAD
    assert final.attempts == 2

    dead_logs = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert dead_logs, "a dead job must produce an ERROR log line"
    assert getattr(dead_logs[-1], "outcome", None) == "dead"
    assert dead_logs[-1].exc_info is not None


async def test_stale_running_jobs_are_requeued(db_session: AsyncSession) -> None:
    job = await queue.enqueue(db_session, "system.test_job", {})
    await db_session.commit()
    await db_session.execute(
        update(BackgroundJob)
        .where(BackgroundJob.id == job.id)
        .values(status=JobStatus.RUNNING, locked_at=utcnow() - timedelta(hours=2))
    )
    await db_session.commit()
    assert await queue.requeue_stale(db_session) == 1
    assert (await _job(db_session, job.id)).status == JobStatus.RETRYING


async def test_password_reset_email_is_sent_by_the_worker_not_the_request(
    client: AsyncClient,
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_users: dict[str, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict] = []

    async def fake_send(self, *, to: str, subject: str, text: str) -> bool:  # noqa: ANN001
        sent.append({"to": to, "text": text})
        return True

    monkeypatch.setattr(EmailService, "send", fake_send)

    res = await client.post("/api/v1/auth/forgot-password", json={"email": "exec@example.com"})
    assert res.status_code == 202
    assert sent == []  # nothing sent inside the request

    await Worker(session_factory)._run_one()
    assert len(sent) == 1 and sent[0]["to"] == "exec@example.com"
    token = sent[0]["text"].split("Code: ")[1].split()[0]

    reset = await client.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": "Fresh1Pass"}
    )
    assert reset.status_code == 200


# ---------------------------------------------------------------- scheduler


async def test_scheduler_triggers_each_slot_once_across_workers(db_session: AsyncSession) -> None:
    schedule = (Schedule("every-minute", "system.scheduler_heartbeat", every=timedelta(minutes=1)),)
    now = datetime(2026, 12, 22, 10, 30, 42, tzinfo=UTC)

    assert await Scheduler("w1", schedule).tick(db_session, now) == ["every-minute"]
    assert await Scheduler("w2", schedule).tick(db_session, now) == []  # same slot, other worker

    runs = (await db_session.execute(select(ScheduledJobRun))).scalars().all()
    assert len(runs) == 1
    assert runs[0].scheduled_for.replace(tzinfo=UTC) == datetime(2026, 12, 22, 10, 30, tzinfo=UTC)
    jobs = (await db_session.execute(select(BackgroundJob))).scalars().all()
    assert [j.job_type for j in jobs] == ["system.scheduler_heartbeat"]


def test_daily_schedule_uses_business_timezone() -> None:
    nightly = Schedule("nightly", "system.cleanup", daily_at=time(3, 15))
    # 03:15 IST is 21:45 UTC the previous day.
    assert nightly.due_slot(datetime(2026, 12, 21, 21, 40, tzinfo=UTC)) is None
    assert nightly.due_slot(datetime(2026, 12, 21, 21, 50, tzinfo=UTC)) == datetime(
        2026, 12, 21, 21, 45, tzinfo=UTC
    )


# ---------------------------------------------------------------- health and request ids


async def test_health_endpoints(client: AsyncClient, db_session: AsyncSession) -> None:
    assert (await client.get("/api/v1/health/live")).json() == {"status": "ok"}

    ready = await client.get("/api/v1/health/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["worker"] == "unknown"
    assert set(body) == {"status", "checks"}  # nothing else (no hosts, versions, errors)

    db_session.add(
        WorkerHeartbeat(
            worker_id="w1", hostname="h", version="t", started_at=utcnow(), last_seen_at=utcnow()
        )
    )
    await db_session.commit()
    assert (await client.get("/api/v1/health/ready")).json()["checks"]["worker"] == "ok"


async def test_request_id_is_returned_and_validated(client: AsyncClient) -> None:
    own = await client.get("/api/v1/health", headers={"X-Request-ID": "client-123"})
    assert own.headers["x-request-id"] == "client-123"

    hostile = await client.get(
        "/api/v1/health", headers={"X-Request-ID": "bad id\nINJECTED log line"}
    )
    assert hostile.headers["x-request-id"].startswith("req_")


async def test_system_job_endpoints_are_admin_only(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    exec_h = await auth_headers(client, "exec@example.com")
    assert (await client.get("/api/v1/system/jobs", headers=exec_h)).status_code == 403

    admin_h = await auth_headers(client, "admin@example.com")
    created = await client.post("/api/v1/system/jobs/test", headers=admin_h, json={"fail": False})
    assert created.status_code == 202
    job_id = created.json()["data"]["id"]
    assert created.json()["data"]["correlation_id"] == created.headers["x-request-id"]

    listed = await client.get("/api/v1/system/jobs", headers=admin_h)
    assert listed.json()["meta"]["total"] == 1
    one = await client.get(f"/api/v1/system/jobs/{job_id}", headers=admin_h)
    assert one.json()["data"]["status"] == "queued"
    assert "payload" not in one.json()["data"]


# ---------------------------------------------------------------- log redaction


def test_redaction_masks_secrets_in_text() -> None:
    assert "s3cret" not in redact_text("postgresql+asyncpg://app:s3cret@db:5432/x")
    assert "abc.def" not in redact_text("Authorization: Bearer abc.def")
    assert "hunter2" not in redact_text('{"password": "hunter2"}')
    assert "zzz" not in redact_text("refresh_token=zzz&x=1")
    jwt = (
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    assert jwt not in redact_text(f"token was {jwt}")


def test_json_log_lines_mask_sensitive_extra_fields() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "login for %s", ("x",), None)
    record.password = "hunter2"
    record.payload = {"refresh_token": "abc", "user_id": "u1"}
    record.service = "api"
    record.environment = "test"
    line = json.loads(JsonFormatter().format(record))
    assert line["password"] == "***"
    assert line["payload"] == {"refresh_token": "***", "user_id": "u1"}
    assert {"timestamp", "level", "service", "environment", "logger", "message"} <= set(line)
