"""Periods, working days and the holiday calendar (used by targets, alerts, reminders)."""

from calendar import monthrange
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ConflictException, NotFoundException
from app.models.performance import PeriodType
from app.models.settings import Holiday
from app.models.tracking import Attendance, AttendanceStatus
from app.models.user import User
from app.services.audit_service import AuditService
from app.services.settings_service import load_settings


def period_bounds(period_type: str, day: date) -> tuple[date, date]:
    """[start, end] (inclusive) of the week (Mon-Sun) or month containing ``day``."""
    if period_type == PeriodType.WEEK.value:
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=6)
    if period_type == PeriodType.MONTH.value:
        return day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])
    raise AppException("period_type must be 'week' or 'month'", code="INVALID_PERIOD")


def previous_period(period_type: str, start: date) -> tuple[date, date]:
    return period_bounds(period_type, start - timedelta(days=1))


def validate_period_start(period_type: str, start: date) -> date:
    expected, _ = period_bounds(period_type, start)
    if expected != start:
        what = "a Monday" if period_type == PeriodType.WEEK.value else "the 1st of a month"
        raise AppException(f"A {period_type} target must start on {what}", code="INVALID_PERIOD")
    return start


class WorkCalendar:
    def __init__(self, working_weekdays: list[int], holidays: set[date]) -> None:
        self.weekdays = set(working_weekdays)
        self.holidays = holidays

    def is_working_day(self, day: date) -> bool:
        return day.weekday() in self.weekdays and day not in self.holidays

    def working_days(self, start: date, end: date) -> list[date]:
        out, day = [], start
        while day <= end:
            if self.is_working_day(day):
                out.append(day)
            day += timedelta(days=1)
        return out


async def load_calendar(session: AsyncSession, start: date, end: date) -> WorkCalendar:
    s = await load_settings(session)
    rows = (
        (
            await session.execute(
                select(Holiday.holiday_date).where(
                    Holiday.holiday_date >= start - timedelta(days=62),
                    Holiday.holiday_date <= end + timedelta(days=62),
                )
            )
        )
        .scalars()
        .all()
    )
    return WorkCalendar(s["attendance.working_days"], set(rows))


async def leave_days(session: AsyncSession, user_ids: set, start: date, end: date) -> dict:
    """user_id -> set of days on leave in [start, end]."""
    if not user_ids:
        return {}
    rows = (
        await session.execute(
            select(Attendance.user_id, Attendance.work_date).where(
                Attendance.user_id.in_(user_ids),
                Attendance.status == AttendanceStatus.LEAVE.value,
                Attendance.work_date >= start,
                Attendance.work_date <= end,
            )
        )
    ).all()
    out: dict = {}
    for uid, day in rows:
        out.setdefault(uid, set()).add(day)
    return out


class HolidayService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list(self, year: int | None = None) -> list[Holiday]:
        q = select(Holiday).order_by(Holiday.holiday_date)
        if year is not None:
            q = q.where(
                Holiday.holiday_date >= date(year, 1, 1), Holiday.holiday_date <= date(year, 12, 31)
            )
        return list((await self.session.execute(q)).scalars().all())

    async def create(self, *, holiday_date: date, name: str, actor: User) -> Holiday:
        exists = (
            await self.session.execute(select(Holiday).where(Holiday.holiday_date == holiday_date))
        ).scalar_one_or_none()
        if exists is not None:
            raise ConflictException("That date is already a holiday", code="HOLIDAY_EXISTS")
        row = Holiday(holiday_date=holiday_date, name=name.strip())
        self.session.add(row)
        await self.session.flush()
        await AuditService(self.session).record(
            action="HOLIDAY_CREATED",
            entity_type="holiday",
            entity_id=str(row.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"date": holiday_date.isoformat(), "name": row.name},
        )
        await self.session.commit()
        return row

    async def delete(self, *, holiday_id, actor: User) -> None:
        row = await self.session.get(Holiday, holiday_id)
        if row is None:
            raise NotFoundException("Holiday not found", code="HOLIDAY_NOT_FOUND")
        await AuditService(self.session).record(
            action="HOLIDAY_DELETED",
            entity_type="holiday",
            entity_id=str(row.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"date": row.holiday_date.isoformat(), "name": row.name},
        )
        await self.session.delete(row)
        await self.session.commit()
