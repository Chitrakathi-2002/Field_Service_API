"""Health endpoints for Docker, load balancers and humans.

* ``/health``, ``/health/live``: the process is up and serving. Never touches dependencies,
  so a database outage does not get the API container restarted in a loop.
* ``/health/ready``: whether this instance can safely process requests: the database answers
  and its schema is at the migration head. Also *reports* the background worker's heartbeat
  (``ok``/``stale``/``unknown``) without failing on it: the API still serves requests while
  the worker is down; only queued work is delayed.

Responses contain status words only: no hostnames, versions, error texts or credentials.
"""

import logging
from datetime import timedelta
from functools import lru_cache

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metrics
from app.core.clock import as_utc, utcnow
from app.core.config import settings
from app.core.database import get_db
from app.models.jobs import WorkerHeartbeat

router = APIRouter(tags=["Health"])
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _migration_head() -> str | None:
    """Head revision from the migration scripts shipped with this build (None if unavailable)."""
    try:
        from pathlib import Path

        from alembic.config import Config
        from alembic.script import ScriptDirectory

        ini = Path(__file__).resolve().parents[4] / "alembic.ini"
        if not ini.exists():
            return None
        return ScriptDirectory.from_config(Config(str(ini))).get_current_head()
    except Exception:  # noqa: BLE001
        logger.warning("Could not determine migration head", exc_info=True)
        return None


@router.get("/health")
@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness: the process is up."""
    return {"status": "ok"}


async def _schema_state(db: AsyncSession) -> str:
    head = _migration_head()
    try:
        current = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    except Exception:  # noqa: BLE001 - table absent (e.g. test DB built without Alembic)
        await db.rollback()
        return "unknown"
    if head is None or current is None:
        return "unknown"
    return "ok" if current == head else "pending"


async def _worker_state(db: AsyncSession) -> str:
    try:
        last_seen = (await db.execute(select(func.max(WorkerHeartbeat.last_seen_at)))).scalar()
    except Exception:  # noqa: BLE001
        await db.rollback()
        return "unknown"
    if last_seen is None:
        return "unknown"
    fresh = utcnow() - as_utc(last_seen) < timedelta(seconds=settings.worker_stale_after_seconds)
    return "ok" if fresh else "stale"


@router.get("/health/ready")
async def readiness(db: AsyncSession = Depends(get_db)) -> JSONResponse:
    """Readiness: database reachable and schema migrated; worker heartbeat reported."""
    try:
        await db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        metrics.DB_UP.set(0)
        logger.error("Readiness: database unreachable", extra={"event": "db.unavailable"})
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unavailable", "checks": {"database": "unreachable"}},
        )
    metrics.DB_UP.set(1)

    checks = {
        "database": "ok",
        "migrations": await _schema_state(db),
        "worker": await _worker_state(db),
    }
    ready = checks["migrations"] != "pending"
    return JSONResponse(
        status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "ok" if ready else "unavailable", "checks": checks},
    )
