"""Lightweight in-process sliding-window rate limiter for public auth endpoints.

This is the first line of defence (per client IP). It is per-process, so with several API
replicas the effective limit is multiplied by the replica count; the durable, cross-replica
protection is the per-account lockout stored in PostgreSQL (``users.failed_login_attempts``).
"""

import time
from collections import defaultdict, deque
from collections.abc import Callable
from threading import Lock

from fastapi import Request, status

from app.core.config import settings
from app.core.exceptions import AppException


class RateLimitExceeded(AppException):
    def __init__(self, retry_after: int) -> None:
        super().__init__(
            message="Too many requests. Please wait a moment and try again.",
            code="RATE_LIMITED",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        self.retry_after = retry_after


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def hit(self, key: str, *, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= now - window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = int(window_seconds - (now - bucket[0])) + 1
                raise RateLimitExceeded(retry_after=retry_after)
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindowLimiter()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limit(scope: str, limit_getter: Callable[[], int], window_seconds: int = 60):
    """FastAPI dependency factory: limit requests to `scope` per client IP."""

    async def _dependency(request: Request) -> None:
        if not settings.rate_limit_enabled:
            return
        limiter.hit(
            f"{scope}:{client_ip(request)}", limit=limit_getter(), window_seconds=window_seconds
        )

    return _dependency
