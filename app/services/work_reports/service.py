"""Builds, lists and reviews the automatic work reports.

Today is read live and never saved. A finished day is saved by the nightly job, which keeps it up
to date for ``work_reports.refresh_days`` days while late entries come in; after that the report
no longer changes. Until the job has run, a finished day is shown the same way without saving.
"""

import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.clock import as_utc, business_today, utcnow
from app.core.exceptions import (
    AppException,
    ForbiddenException,
    NotFoundException,
    require_found,
)
from app.core.scope import DataScope, resolve_scope
from app.models.user import Team, User, UserRole
from app.models.work_report import DayStatus, Rating, ReportPeriod, WorkReport
from app.repositories.base import contains, paginate_rows
from app.services.audit_service import AuditService
from app.services.calendar_service import WorkCalendar, load_calendar
from app.services.metrics_service import MetricsService
from app.services.name_lookup import names_by_id
from app.services.notices import Notices
from app.services.settings_service import Settings, load_settings
from app.services.work_reports.builder import (
    HISTORY_DAYS,
    DayReader,
    DayReport,
    ExpectedVisits,
)
from app.services.work_reports.rating import Limits, plural, rate_day, summarize_day

logger = logging.getLogger(__name__)

DAY = ReportPeriod.DAY.value
_RATING_ORDER = {Rating.NEEDS_ATTENTION.value: 0, Rating.OK.value: 1, Rating.GOOD.value: 2}
_LIVE_ORDER = {
    DayStatus.NO_RECORD.value: 0,
    DayStatus.ON_DUTY.value: 1,
    DayStatus.PRESENT.value: 2,
    DayStatus.LEAVE.value: 3,
}


@dataclass(frozen=True)
class ReportFilter:
    team_id: UUID | None = None
    user_id: UUID | None = None
    rating: str | None = None
    day_status: str | None = None
    search: str | None = None


def _facts(day_status: str | None, metrics: dict, details: dict) -> tuple:
    """What a report says happened. The expected visits are left out: they are fixed when the
    report is first built, so a later change of target does not change old reports."""
    return day_status, {k: v for k, v in metrics.items() if k != "expected_visits"}, details


def _show(day: date) -> str:
    return f"{day.day} {day:%b}"


class WorkReportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.metrics = MetricsService(session)

    # ------------------------------------------------------------------ building
    def _rated(
        self, report: DayReport, expected: int | None, limits: Limits, *, live: bool = False
    ) -> dict[str, Any]:
        """The columns of a saved report. A day that is not over has no rating."""
        metrics = {**report.metrics, "expected_visits": expected}
        rating, reasons = (None, []) if live else rate_day(report.status, metrics, limits)
        return {
            "team_id": report.team_id,
            "day_status": report.status,
            "rating": rating.value if rating else None,
            "reasons": reasons,
            "metrics": metrics,
            "details": report.details,
            "summary": summarize_day(report.status, metrics, live=live),
        }

    async def build_recent(self) -> dict[str, int]:
        """Save the reports of the last days that have none, and update those that changed.

        One person's failure does not stop the others; the caller tries again when ``failed`` is
        not zero. Running it twice changes nothing the second time.
        """
        s = await load_settings(self.session)
        limits = Limits.of(s)
        today = business_today()
        days = [today - timedelta(days=b) for b in range(s["work_reports.refresh_days"], 0, -1)]
        before = days[0] - timedelta(days=HISTORY_DAYS)
        # Stored again here, so a report and Analytics show the same numbers.
        numbers = {day: await self.metrics.store_day(day) for day in days}
        await self.session.commit()
        await self.metrics.fill_missing(before, days[-1])

        calendar = await load_calendar(self.session, before, today)
        saved = {
            (r.user_id, r.period_start): r
            for r in (
                await self.session.execute(
                    select(WorkReport).where(
                        WorkReport.period_type == DAY, WorkReport.period_start.in_(days)
                    )
                )
            ).scalars()
        }
        reader = DayReader(self.session, calendar)
        expected: ExpectedVisits | None = None
        count: Counter[str] = Counter()
        for day in days:
            data = await reader.load(day, numbers[day])
            if expected is None:
                expected = await ExpectedVisits.load(
                    self.session, calendar, {u.id for u in data.people}, days
                )
            for user in data.people:
                old = saved.get((user.id, day))
                try:
                    if data.is_due(user):
                        count[self._save(old, data.report(user), expected, limits)] += 1
                    elif old is not None and user.is_enabled and old.reviewed_at is None:
                        # Not a working day after all: a holiday was added later.
                        await self.session.delete(old)
                        count["removed"] += 1
                except Exception:
                    logger.exception(
                        "Work report failed", extra={"user_id": str(user.id), "day": str(day)}
                    )
                    count["failed"] += 1
        await self.session.commit()
        return {k: count[k] for k in ("created", "updated", "unchanged", "removed", "failed")}

    def _save(
        self,
        old: WorkReport | None,
        report: DayReport,
        expected: ExpectedVisits,
        limits: Limits,
    ) -> str:
        now = utcnow()
        if old is None:
            columns = self._rated(report, expected.on(report.user, report.day), limits)
            self.session.add(
                WorkReport(
                    user_id=report.user.id,
                    period_type=DAY,
                    period_start=report.day,
                    period_end=report.day,
                    revision=1,
                    changed_at=now,
                    **columns,
                )
            )
            return "created"
        if _facts(report.status, report.metrics, report.details) == _facts(
            old.day_status, old.metrics, old.details
        ):
            return "unchanged"
        for name, value in self._rated(report, old.metrics.get("expected_visits"), limits).items():
            setattr(old, name, value)
        old.revision += 1
        old.changed_at = now
        return "updated"

    # ------------------------------------------------------------------ access
    async def _scope(self, actor: User, settings: Settings) -> DataScope:
        if (
            actor.role == UserRole.FIELD_SALES_EXECUTIVE
            and not settings["work_reports.executive_access"]
        ):
            raise ForbiddenException(
                "Your administrator has turned off work reports for executives",
                code="WORK_REPORTS_OFF",
            )
        return await resolve_scope(self.session, actor)

    # ------------------------------------------------------------------ reading
    async def _is_unsaved(self, day: date, settings: Settings) -> bool:
        """True for today, and for a recent day the nightly job has not reached yet."""
        today = business_today()
        if day > today:
            raise AppException("There are no reports for a future day", code="INVALID_DATE")
        if day == today:
            return True
        if day < today - timedelta(days=settings["work_reports.refresh_days"]):
            return False
        found = await self.session.execute(
            select(WorkReport.id)
            .where(WorkReport.period_type == DAY, WorkReport.period_start == day)
            .limit(1)
        )
        return found.first() is None

    async def _read_day(
        self, day: date, scope: DataScope, settings: Settings, *, user_id: UUID | None = None
    ) -> list[dict[str, Any]]:
        """The reports of an unsaved day as this person may see them, without saving anything.
        With ``user_id`` that person's report is there even if the day does not call for one."""
        live = day == business_today()
        only: set[UUID] | None = None
        if user_id is not None:
            only = {user_id}
        elif scope.is_executive:
            only = {scope.user_id}
        elif live and scope.is_supervisor:
            team = select(User.id).where(User.team_id.in_(scope.team_ids))
            only = set((await self.session.execute(team)).scalars())
        numbers = await self.metrics.compute_day(day, from_pings=not live)
        calendar = await load_calendar(self.session, day - timedelta(days=HISTORY_DAYS), day)
        data = await DayReader(self.session, calendar, only).load(day, numbers)
        people = [
            u for u in data.people if data.is_due(u) or (live and u.is_enabled and u.id == user_id)
        ]
        # Today's list leaves the expected visits out; it is read again every minute.
        expected = None
        if people and not (live and user_id is None):
            expected = await self._expected(calendar, {u.id for u in people}, day)
        limits = Limits.of(settings)
        out = []
        for user in people:
            report = data.report(user)
            if not scope.can_access(owner_id=user.id, team_id=report.team_id):
                continue
            wanted = expected.on(user, day) if expected else None
            out.append(
                {
                    "id": None,
                    "user_id": str(user.id),
                    "user_name": user.name,
                    "period_type": DAY,
                    "period_start": day.isoformat(),
                    "period_end": day.isoformat(),
                    **self._rated(report, wanted, limits, live=live),
                    "saved": False,
                    "live": live,
                    "locked": False,
                    "revision": 0,
                    "changed_at": None,
                    "reviewed_at": None,
                    "reviewed_by_name": None,
                    "review_note": None,
                    "changed_after_review": False,
                }
            )
        teams = await names_by_id(
            self.session, Team.id, Team.name, {r["team_id"] for r in out if r["team_id"]}
        )
        for r in out:
            r["team_name"] = teams.get(r["team_id"])
            r["team_id"] = str(r["team_id"]) if r["team_id"] else None
        return out

    async def _expected(
        self, calendar: WorkCalendar, people: set[UUID], day: date
    ) -> ExpectedVisits:
        yesterday = business_today() - timedelta(days=1)
        await self.metrics.fill_missing(
            day - timedelta(days=HISTORY_DAYS), min(day - timedelta(days=1), yesterday)
        )
        return await ExpectedVisits.load(self.session, calendar, people, [day])

    @staticmethod
    def _out(
        r: WorkReport,
        user_name: str,
        team_name: str | None,
        reviewer: str | None,
        settings: Settings,
    ) -> dict[str, Any]:
        reviewed, changed = as_utc(r.reviewed_at), as_utc(r.changed_at)
        assert changed is not None
        open_since = business_today() - timedelta(days=settings["work_reports.refresh_days"])
        return {
            "id": str(r.id),
            "user_id": str(r.user_id),
            "user_name": user_name,
            "team_id": str(r.team_id) if r.team_id else None,
            "team_name": team_name,
            "period_type": r.period_type,
            "period_start": r.period_start.isoformat(),
            "period_end": r.period_end.isoformat(),
            "day_status": r.day_status,
            "rating": r.rating,
            "reasons": r.reasons,
            "metrics": r.metrics,
            "summary": r.summary,
            "saved": True,
            "live": False,
            "locked": r.period_end < open_since,
            "revision": r.revision,
            "changed_at": changed.isoformat(),
            "reviewed_at": reviewed.isoformat() if reviewed else None,
            "reviewed_by_name": reviewer,
            "review_note": r.review_note,
            "changed_after_review": reviewed is not None and changed > reviewed,
        }

    @staticmethod
    def _matches(r: dict[str, Any], f: ReportFilter) -> bool:
        return (
            (f.team_id is None or r["team_id"] == str(f.team_id))
            and (f.user_id is None or r["user_id"] == str(f.user_id))
            and (f.rating is None or r["rating"] == f.rating)
            and (f.day_status is None or r["day_status"] == f.day_status)
            and (not f.search or f.search.strip().lower() in r["user_name"].lower())
        )

    def _saved_query(self, scope: DataScope, f: ReportFilter):
        q = (
            select(WorkReport, User.name, Team.name)
            .join(User, User.id == WorkReport.user_id)
            .outerjoin(Team, Team.id == WorkReport.team_id)
            .where(WorkReport.period_type == DAY)
        )
        q = scope.apply(q, WorkReport)
        if f.team_id is not None:
            q = q.where(WorkReport.team_id == f.team_id)
        if f.user_id is not None:
            q = q.where(WorkReport.user_id == f.user_id)
        if f.rating is not None:
            q = q.where(WorkReport.rating == f.rating)
        if f.day_status is not None:
            q = q.where(WorkReport.day_status == f.day_status)
        if f.search and f.search.strip():
            q = q.where(contains(f.search, User.name))
        return q

    async def _page(
        self, q, settings: Settings, order_by: tuple, page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int]:
        rows, total = await paginate_rows(
            self.session,
            q.options(defer(WorkReport.details)),
            order_by=order_by,
            page=page,
            page_size=page_size,
        )
        found = rows.all()
        reviewers = await names_by_id(
            self.session, User.id, User.name, {r.reviewed_by for r, _, _ in found if r.reviewed_by}
        )
        return [
            self._out(r, name, team, reviewers.get(r.reviewed_by), settings)
            for r, name, team in found
        ], total

    async def list(
        self, *, actor: User, day: date | None, filters: ReportFilter, page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int]:
        """One day of everyone the actor may see, those needing attention first; or without a day
        one person's saved reports, newest first."""
        settings = await load_settings(self.session)
        scope = await self._scope(actor, settings)
        if day is None and filters.user_id is None and not scope.is_executive:
            day = business_today()
        if day is not None and await self._is_unsaved(day, settings):
            rows = [
                r for r in await self._read_day(day, scope, settings) if self._matches(r, filters)
            ]
            if day == business_today():
                rows.sort(key=lambda r: (_LIVE_ORDER[r["day_status"]], r["user_name"].lower()))
            else:
                rows.sort(key=lambda r: (_RATING_ORDER.get(r["rating"], 3), r["user_name"].lower()))
            for r in rows:
                del r["details"]
            start = (page - 1) * page_size
            return rows[start : start + page_size], len(rows)
        q = self._saved_query(scope, filters)
        if day is None:
            order = (WorkReport.period_start.desc(), User.name, WorkReport.id)
        else:
            q = q.where(WorkReport.period_start == day)
            order = (
                case(_RATING_ORDER, value=WorkReport.rating, else_=3),
                func.lower(User.name),
                WorkReport.id,
            )
        return await self._page(q, settings, order, page, page_size)

    async def summary(
        self, *, actor: User, day: date | None, team_id: UUID | None = None
    ) -> dict[str, Any]:
        """The counts of one day. Without a day: the latest one that has saved reports."""
        settings = await load_settings(self.session)
        scope = await self._scope(actor, settings)
        f = ReportFilter(team_id=team_id)
        q = self._saved_query(scope, f)
        if day is None:
            latest = q.with_only_columns(func.max(WorkReport.period_start))
            day = (await self.session.execute(latest)).scalar_one_or_none()
        rows: list[dict[str, Any]] = []
        saved = True
        if day is not None and await self._is_unsaved(day, settings):
            saved = False
            rows = [r for r in await self._read_day(day, scope, settings) if self._matches(r, f)]
        elif day is not None:
            found = await self.session.execute(
                q.where(WorkReport.period_start == day).with_only_columns(
                    WorkReport.day_status,
                    WorkReport.rating,
                    WorkReport.metrics,
                    WorkReport.reviewed_at,
                )
            )
            rows = [
                {"day_status": s, "rating": r, "metrics": m, "reviewed_at": at}
                for s, r, m, at in found
            ]
        status = Counter(r["day_status"] for r in rows)
        rating = Counter(r["rating"] for r in rows if r["rating"])
        return {
            "date": day.isoformat() if day else None,
            "live": day == business_today(),
            "saved": saved,
            "total": len(rows),
            "by_status": {s.value: status[s.value] for s in DayStatus},
            "by_rating": {r.value: rating[r.value] for r in Rating},
            "reviewed": sum(1 for r in rows if r["reviewed_at"]),
            "visits": sum(r["metrics"]["visits"] for r in rows),
            "collections": round(sum(r["metrics"]["collections"] for r in rows), 2),
        }

    async def detail(self, *, actor: User, user_id: UUID, day: date) -> dict[str, Any]:
        settings = await load_settings(self.session)
        scope = await self._scope(actor, settings)
        row = (
            await self.session.execute(
                select(WorkReport, User.name, Team.name)
                .join(User, User.id == WorkReport.user_id)
                .outerjoin(Team, Team.id == WorkReport.team_id)
                .where(
                    WorkReport.period_type == DAY,
                    WorkReport.user_id == user_id,
                    WorkReport.period_start == day,
                )
            )
        ).first()
        if row is not None:
            return await self._full(row[0], row[1], row[2], scope, settings)
        person = require_found(
            await self.session.get(User, user_id), "User not found", "USER_NOT_FOUND"
        )
        if await self._is_unsaved(day, settings):
            found = await self._read_day(day, scope, settings, user_id=user_id)
            if found:
                return found[0]
        # Refused before "not found", so the answer says nothing about other teams.
        scope.assert_access(owner_id=person.id, team_id=person.team_id)
        raise NotFoundException("There is no report for this day", code="WORK_REPORT_NOT_FOUND")

    async def _full(
        self,
        r: WorkReport,
        user_name: str,
        team_name: str | None,
        scope: DataScope,
        settings: Settings,
    ) -> dict[str, Any]:
        scope.assert_access(owner_id=r.user_id, team_id=r.team_id)
        reviewer = None
        if r.reviewed_by is not None:
            reviewer = (await names_by_id(self.session, User.id, User.name, {r.reviewed_by})).get(
                r.reviewed_by
            )
        return {**self._out(r, user_name, team_name, reviewer, settings), "details": r.details}

    # ------------------------------------------------------------------ review
    async def review(self, *, actor: User, report_id: UUID, note: str | None) -> dict[str, Any]:
        """Mark a report as reviewed, with an optional remark the executive can read."""
        if actor.role == UserRole.FIELD_SALES_EXECUTIVE:
            raise ForbiddenException("Your supervisor reviews work reports", code="ROLE_FORBIDDEN")
        report = require_found(
            await self.session.get(WorkReport, report_id),
            "Work report not found",
            "WORK_REPORT_NOT_FOUND",
        )
        scope = await resolve_scope(self.session, actor)
        scope.assert_access(owner_id=report.user_id, team_id=report.team_id)
        settings = await load_settings(self.session)
        old_note = report.review_note
        report.review_note = (note or "").strip() or None
        report.reviewed_by = actor.id
        report.reviewed_at = utcnow()
        await AuditService(self.session).record(
            action="WORK_REPORT_REVIEWED",
            entity_type="work_report",
            entity_id=str(report.id),
            actor=actor,
            old_values={"note": old_note},
            new_values={
                "note": report.review_note,
                "user_id": str(report.user_id),
                "date": report.period_start.isoformat(),
            },
        )
        if (
            report.review_note
            and report.review_note != old_note
            and settings["work_reports.executive_access"]
        ):
            await Notices(self.session).work_report_reviewed(report, actor)
        await self.session.commit()
        user = await self.session.get(User, report.user_id)
        assert user is not None  # foreign key
        team = await self.session.get(Team, report.team_id) if report.team_id else None
        return await self._full(report, user.name, team.name if team else None, scope, settings)

    # ------------------------------------------------------------------ morning message
    async def digests(self, day: date) -> dict[UUID, tuple[str, str]]:
        """The title and text about one day for every supervisor and administrator who has
        reports to look at. Builds the reports first if the nightly job has not run."""
        if await self._is_unsaved(day, await load_settings(self.session)):
            await self.build_recent()
        rows = (
            await self.session.execute(
                select(User.name, WorkReport.team_id, WorkReport.day_status, WorkReport.rating)
                .join(User, User.id == WorkReport.user_id)
                .where(WorkReport.period_type == DAY, WorkReport.period_start == day)
                .order_by(User.name, User.id)
            )
        ).all()
        if not rows:
            return {}
        managers = await self.session.execute(
            select(User).where(User.is_enabled, User.role != UserRole.FIELD_SALES_EXECUTIVE)
        )
        out = {}
        for manager in managers.scalars().all():
            scope = await resolve_scope(self.session, manager)
            mine = [r for r in rows if scope.can_access(owner_id=None, team_id=r.team_id)]
            if mine:
                out[manager.id] = self._digest(day, mine)
        return out

    @staticmethod
    def _digest(day: date, rows: Iterable[Any]) -> tuple[str, str]:
        rows = list(rows)
        attention = [r.name for r in rows if r.rating == Rating.NEEDS_ATTENTION.value]
        status = Counter(r.day_status for r in rows)
        title = f"Work reports for {_show(day)}: " + (
            f"{plural(len(attention), 'needs', 'need')} attention" if attention else "all fine"
        )
        parts = [plural(len(rows), "executive")]
        if status[DayStatus.LEAVE.value]:
            parts.append(f"{status[DayStatus.LEAVE.value]} on leave")
        if status[DayStatus.NO_RECORD.value]:
            parts.append(f"{status[DayStatus.NO_RECORD.value]} without a check-in")
        body = ", ".join(parts) + "."
        if attention:
            more = f" and {len(attention) - 5} more" if len(attention) > 5 else ""
            body += f" Look at: {', '.join(attention[:5])}{more}."
        return title, body
