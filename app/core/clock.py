"""Timezone-aware business clock.

All "today" / period boundaries are computed in the configured business timezone
(default Asia/Kolkata), never in UTC, so counts near midnight land on the right day.
"""

from datetime import UTC, date, datetime, time, timedelta

from app.core.config import settings


def utcnow() -> datetime:
    return datetime.now(UTC)


def business_now() -> datetime:
    return datetime.now(settings.tz)


def business_today() -> date:
    return business_now().date()


def business_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """Return [start, end) of a business-local day expressed in UTC."""
    start_local = datetime.combine(day, time.min, tzinfo=settings.tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def as_utc(value: datetime | None) -> datetime | None:
    """Normalise a DB datetime to aware UTC (SQLite returns naive values)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
