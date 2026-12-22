"""Job type -> handler registry. Handlers are async callables taking (session, payload)."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

Handler = Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]


class PermanentJobError(Exception):
    """Raise from a handler when retrying cannot help (bad payload, record gone)."""


@dataclass(frozen=True)
class JobDefinition:
    job_type: str
    handler: Handler
    timeout_seconds: int | None = None


_HANDLERS: dict[str, JobDefinition] = {}


def job(job_type: str, *, timeout_seconds: int | None = None) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        if job_type in _HANDLERS:
            raise RuntimeError(f"Duplicate job handler: {job_type}")
        _HANDLERS[job_type] = JobDefinition(job_type, fn, timeout_seconds)
        return fn

    return decorator


def get_handler(job_type: str) -> JobDefinition:
    _load_handlers()
    try:
        return _HANDLERS[job_type]
    except KeyError as exc:
        raise ValueError(f"Unknown job type: {job_type}") from exc


def registered_job_types() -> list[str]:
    _load_handlers()
    return sorted(_HANDLERS)


def _load_handlers() -> None:
    # Import for side effects (registration). Kept lazy to avoid import cycles with services.
    from app.jobs import handlers  # noqa: F401
