"""The automated notification rules. Each rule is idempotent: its dedupe keys make a second run
in the same slot (retry, second worker) create nothing new. Every rule can be switched off in
settings (``notifications.rule.<key>``)."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, business_today, utcnow
from app.core.config import settings as app_settings
from app.core.formatting import format_inr
from app.models.billing import ExpenseClaim, ExpenseStatus, Payment, PaymentStatus
from app.models.customer import Customer
from app.models.lead import CLOSED_LEAD_STATUSES, Lead
from app.models.notification import NotificationCategory as Cat
from app.models.notification import NotificationPriority
from app.models.performance import SalesTarget
from app.models.tracking import Attendance, AttendanceStatus, GeofenceEvent
from app.models.user import Team, User, UserRole
from app.models.visit import FollowUp, FollowUpStatus, Visit, VisitStatus
from app.repositories.team_repository import TeamRepository
from app.services.calendar_service import load_calendar, period_bounds
from app.services.name_lookup import names_by_id
from app.services.notification_service import NotificationService


def _local(now: datetime) -> datetime:
    return now.astimezone(app_settings.tz)


async def _active_users(session: AsyncSession, role: UserRole | None = None) -> list[User]:
    q = select(User).where(User.is_enabled)
    if role is not None:
        q = q.where(User.role == role)
    return list((await session.execute(q)).scalars().all())


async def _supervisors_by_team(session: AsyncSession) -> dict[UUID, UUID]:
    rows = await session.execute(
        select(Team.id, Team.supervisor_id).where(Team.supervisor_id.is_not(None))
    )
    return {t: s for t, s in rows.all() if s is not None}


# ---------------------------------------------------------------------- follow-ups
async def followup_reminders(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    today = business_today()
    svc = NotificationService(session)
    rows = (
        (
            await session.execute(
                select(FollowUp).where(
                    FollowUp.status == FollowUpStatus.SCHEDULED,
                    FollowUp.reminder_enabled.is_(True),
                    FollowUp.scheduled_date >= today - timedelta(days=1),
                    FollowUp.scheduled_date <= today + timedelta(days=8),
                )
            )
        )
        .scalars()
        .all()
    )
    customers = await names_by_id(
        session, Customer.id, Customer.company_name, {f.customer_id for f in rows if f.customer_id}
    )
    leads = await names_by_id(
        session, Lead.id, Lead.company_name, {f.lead_id for f in rows if f.lead_id}
    )
    created = 0
    for f in rows:
        due = datetime.combine(f.scheduled_date, f.scheduled_time, tzinfo=app_settings.tz)
        remind_at = due - timedelta(minutes=f.reminder_offset_minutes)
        if not (remind_at <= now < due + timedelta(hours=1)):
            continue
        who = customers.get(f.customer_id) if f.customer_id else leads.get(f.lead_id)
        n = await svc.notify(
            user_id=f.assigned_to_user_id,
            category=Cat.FOLLOW_UPS.value,
            rule_key="followup_reminder",
            title=f"Follow-up at {f.scheduled_time.strftime('%H:%M')}",
            body=f"{f.follow_up_type.value.title()}: {f.objective}"
            + (f" with {who}" if who else ""),
            dedupe_key=f"followup:{f.id}:reminder",
            entity_type="follow_up",
            entity_id=str(f.id),
            route=f"/customers/{f.customer_id}" if f.customer_id else "/leads",
            now=now,
        )
        created += n is not None
    await session.commit()
    return created


async def overdue_followup_digest(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    today = business_today()
    svc = NotificationService(session)
    rows = (
        await session.execute(
            select(FollowUp.assigned_to_user_id, FollowUp.team_id).where(
                FollowUp.status == FollowUpStatus.SCHEDULED, FollowUp.scheduled_date < today
            )
        )
    ).all()
    per_user: dict[UUID, int] = defaultdict(int)
    per_team: dict[UUID, dict[UUID, int]] = defaultdict(lambda: defaultdict(int))
    for uid, tid in rows:
        per_user[uid] += 1
        if tid is not None:
            per_team[tid][uid] += 1
    created = 0
    for uid, n in per_user.items():
        res = await svc.notify(
            user_id=uid,
            category=Cat.FOLLOW_UPS.value,
            rule_key="followup_overdue_digest",
            title=f"{n} overdue follow-up{'s' if n != 1 else ''}",
            body="Open your follow-ups to reschedule or complete them.",
            dedupe_key=f"followup_overdue:{uid}:{today.isoformat()}",
            route="/visits",
            now=now,
        )
        created += res is not None
    supervisors = await _supervisors_by_team(session)
    names = dict((await session.execute(select(User.id, User.name))).all())
    for tid, counts in per_team.items():
        sup = supervisors.get(tid)
        if sup is None:
            continue
        total = sum(counts.values())
        top = ", ".join(
            f"{names.get(u, 'Unknown')}: {c}"
            for u, c in sorted(counts.items(), key=lambda x: -x[1])[:5]
        )
        res = await svc.notify(
            user_id=sup,
            category=Cat.FOLLOW_UPS.value,
            rule_key="followup_overdue_digest",
            title=f"Team: {total} overdue follow-up{'s' if total != 1 else ''}",
            body=top,
            dedupe_key=f"followup_overdue_team:{tid}:{today.isoformat()}",
            route="/my-team",
            now=now,
        )
        created += res is not None
    await session.commit()
    return created


async def tomorrow_plan(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    tomorrow = business_today() + timedelta(days=1)
    svc = NotificationService(session)
    rows = (
        (
            await session.execute(
                select(FollowUp.assigned_to_user_id).where(
                    FollowUp.status == FollowUpStatus.SCHEDULED, FollowUp.scheduled_date == tomorrow
                )
            )
        )
        .scalars()
        .all()
    )
    counts: dict[UUID, int] = defaultdict(int)
    for uid in rows:
        counts[uid] += 1
    created = 0
    for uid, n in counts.items():
        res = await svc.notify(
            user_id=uid,
            category=Cat.FOLLOW_UPS.value,
            rule_key="tomorrow_plan",
            title=f"Tomorrow: {n} follow-up{'s' if n != 1 else ''} planned",
            body="Check your journey plan for tomorrow.",
            dedupe_key=f"tomorrow_plan:{uid}:{tomorrow.isoformat()}",
            route="/visits",
            priority=NotificationPriority.LOW.value,
            now=now,
        )
        created += res is not None
    await session.commit()
    return created


# ---------------------------------------------------------------------- attendance
async def _attendance_today(session: AsyncSession, day: date) -> dict[UUID, Attendance]:
    rows = (
        (await session.execute(select(Attendance).where(Attendance.work_date == day)))
        .scalars()
        .all()
    )
    return {a.user_id: a for a in rows}


async def attendance_reminders(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    today = business_today()
    cal = await load_calendar(session, today, today)
    if not cal.is_working_day(today):
        return 0
    svc = NotificationService(session)
    s = await svc.settings()
    local = _local(now)
    start = datetime.combine(today, s.get_time("attendance.shift_start"), tzinfo=app_settings.tz)
    end = datetime.combine(today, s.get_time("attendance.shift_end"), tzinfo=app_settings.tz)
    grace = timedelta(minutes=s["attendance.grace_minutes"])
    attendance = await _attendance_today(session, today)
    executives = await _active_users(session, UserRole.FIELD_SALES_EXECUTIVE)
    created = 0
    if start + grace <= local < end:
        for u in executives:
            if u.id in attendance:
                continue  # checked in, or on leave
            res = await svc.notify(
                user_id=u.id,
                category=Cat.ATTENDANCE.value,
                rule_key="checkin_reminder",
                title="You haven't checked in yet",
                body=f"Shift started at {start.strftime('%H:%M')}. Check in when you start work.",
                dedupe_key=f"checkin:{u.id}:{today.isoformat()}",
                route="/dashboard",
                now=now,
            )
            created += res is not None
    if local >= end + timedelta(minutes=60):
        open_rows = [
            a
            for a in attendance.values()
            if a.status == AttendanceStatus.PRESENT.value and a.check_in_at and not a.check_out_at
        ]
        for a in open_rows:
            res = await svc.notify(
                user_id=a.user_id,
                category=Cat.ATTENDANCE.value,
                rule_key="missing_checkout",
                title="Did you forget to check out?",
                body="Your shift has ended. Check out to stop location sharing.",
                dedupe_key=f"checkout:{a.user_id}:{today.isoformat()}",
                route="/dashboard",
                now=now,
            )
            created += res is not None
        if local >= end + timedelta(minutes=120) and open_rows:
            supervisors = await _supervisors_by_team(session)
            names = dict((await session.execute(select(User.id, User.name))).all())
            by_team: dict[UUID, list[str]] = defaultdict(list)
            for a in open_rows:
                if a.team_id is not None:
                    by_team[a.team_id].append(names.get(a.user_id, "Unknown"))
            for tid, people in by_team.items():
                sup = supervisors.get(tid)
                if sup is None:
                    continue
                res = await svc.notify(
                    user_id=sup,
                    category=Cat.ATTENDANCE.value,
                    rule_key="missing_checkout",
                    title=f"{len(people)} team member(s) still checked in",
                    body=", ".join(people[:10]),
                    dedupe_key=f"checkout_team:{tid}:{today.isoformat()}",
                    route="/my-team",
                    now=now,
                )
                created += res is not None
    await session.commit()
    return created


# ---------------------------------------------------------------------- targets
async def target_pace(
    session: AsyncSession, now: datetime | None = None, force: bool = False
) -> int:
    """Monday: weekly targets. The 15th: monthly targets behind pace."""
    from app.services.target_service import TargetService

    now = now or utcnow()
    today = business_today()
    cal = await load_calendar(session, today, today)
    if not force and not cal.is_working_day(today):
        return 0
    kinds = []
    if force or today.weekday() == 0:
        kinds.append("week")
    if force or today.day == 15:
        kinds.append("month")
    svc = NotificationService(session)
    supervisors = await _supervisors_by_team(session)
    created = 0
    for kind in kinds:
        start, _ = period_bounds(kind, today)
        targets = list(
            (
                await session.execute(
                    select(SalesTarget).where(
                        SalesTarget.period_type == kind, SalesTarget.period_start == start
                    )
                )
            )
            .scalars()
            .all()
        )
        progress = await TargetService(session)._with_progress(targets)
        by_owner: dict[UUID, list[dict]] = defaultdict(list)
        for p in progress:
            if p["user_id"]:
                by_owner[UUID(p["user_id"])].append(p)
            elif p["team_id"] and UUID(p["team_id"]) in supervisors:
                by_owner[supervisors[UUID(p["team_id"])]].append(p)
        for uid, items in by_owner.items():
            if kind == "month" and not any(i["status"] == "behind" for i in items):
                continue
            lines = "; ".join(
                f"{i['metric'].replace('_', ' ')} {i['progress_pct']:.0f}% "
                f"({i['status'].replace('_', ' ')})"
                for i in items[:4]
            )
            res = await svc.notify(
                user_id=uid,
                category=Cat.TARGETS.value,
                rule_key="target_pace",
                title="Weekly targets" if kind == "week" else "Monthly targets: behind pace",
                body=lines,
                dedupe_key=f"target_pace:{uid}:{kind}:{start.isoformat()}:{today.isoformat()}",
                route="/targets",
                now=now,
            )
            created += res is not None
    await session.commit()
    return created


# ---------------------------------------------------------------------- leads
async def stale_hot_leads(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    svc = NotificationService(session)
    s = await svc.settings()
    days = s["notifications.stale_hot_lead_days"]
    cutoff = now - timedelta(days=days)
    leads = (
        (
            await session.execute(
                select(Lead).where(
                    Lead.score_band == "hot",
                    Lead.status.notin_(CLOSED_LEAD_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    created = 0
    week = business_today().isocalendar()
    for lead in leads:
        last = as_utc(lead.last_activity_at) or as_utc(lead.created_at)
        if last is None or last > cutoff:
            continue
        res = await svc.notify(
            user_id=lead.user_id,
            category=Cat.LEADS.value,
            rule_key="stale_hot_lead",
            title=f"Hot lead waiting: {lead.company_name}",
            body=f"No activity for {(now - last).days} days. Score {lead.score}.",
            dedupe_key=f"stale_lead:{lead.id}:{week.year}-{week.week}",
            entity_type="lead",
            entity_id=str(lead.id),
            route="/leads",
            now=now,
        )
        created += res is not None
    await session.commit()
    return created


# ---------------------------------------------------------------------- visits
async def visits_still_open(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    svc = NotificationService(session)
    s = await svc.settings()
    minutes = s["notifications.visit_open_minutes"]
    today = business_today()
    visits = (
        (
            await session.execute(
                select(Visit).where(Visit.visit_date == today, Visit.status == VisitStatus.PENDING)
            )
        )
        .scalars()
        .all()
    )
    created = 0
    for v in visits:
        event = (
            await session.execute(
                select(GeofenceEvent)
                .where(
                    GeofenceEvent.user_id == v.user_id,
                    GeofenceEvent.customer_id == v.customer_id,
                    GeofenceEvent.exited_at.is_not(None),
                    GeofenceEvent.is_pass_by.is_(False),
                )
                .order_by(GeofenceEvent.exited_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if event is None or (exited := as_utc(event.exited_at)) is None:
            continue
        if now - exited < timedelta(minutes=minutes):
            continue
        name = (
            await names_by_id(session, Customer.id, Customer.company_name, {v.customer_id})
        ).get(v.customer_id, "the customer")
        res = await svc.notify(
            user_id=v.user_id,
            category=Cat.VISITS.value,
            rule_key="visit_still_open",
            title="Finish your visit log",
            body=(
                f"You left {name} {int((now - exited).total_seconds() // 60)} min ago. "
                f"Mark the visit completed."
            ),
            dedupe_key=f"visit_open:{v.id}",
            entity_type="visit",
            entity_id=str(v.id),
            route="/visits",
            now=now,
        )
        created += res is not None
    await session.commit()
    return created


# ---------------------------------------------------------------------- expenses / invoices
async def notify_expense_submitted(session: AsyncSession, claim: ExpenseClaim) -> None:
    """Immediate notice to the claimant's supervisor (called when a claim is created)."""
    if claim.team_id is None:
        return
    sup = await TeamRepository(session).supervisor_id_of(claim.team_id)
    if sup is None or sup == claim.user_id:
        return
    owner = await session.get(User, claim.user_id)
    await NotificationService(session).notify(
        user_id=sup,
        category=Cat.EXPENSES.value,
        rule_key="expense_pending",
        title="Expense claim to approve",
        body=(
            f"{owner.name if owner else 'A team member'}: {format_inr(claim.amount)} "
            f"({claim.category.value})"
        ),
        dedupe_key=f"expense:{claim.id}:submitted",
        entity_type="expense",
        entity_id=str(claim.id),
        route="/expenses",
    )


async def pending_expense_digest(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    svc = NotificationService(session)
    rows = (
        (
            await session.execute(
                select(ExpenseClaim).where(
                    ExpenseClaim.status == ExpenseStatus.PENDING,
                    ExpenseClaim.created_at < now - timedelta(days=2),
                )
            )
        )
        .scalars()
        .all()
    )
    supervisors = await _supervisors_by_team(session)
    per_sup: dict[UUID, int] = defaultdict(int)
    for c in rows:
        if c.team_id in supervisors:
            per_sup[supervisors[c.team_id]] += 1
    created = 0
    today = business_today().isoformat()
    for sup, n in per_sup.items():
        res = await svc.notify(
            user_id=sup,
            category=Cat.EXPENSES.value,
            rule_key="expense_pending",
            title=f"{n} expense claim(s) waiting more than 2 days",
            body="Open Expense Approvals to decide them.",
            dedupe_key=f"expense_digest:{sup}:{today}",
            route="/expenses",
            now=now,
        )
        created += res is not None
    await session.commit()
    return created


async def invoice_overdue(session: AsyncSession, now: datetime | None = None) -> int:
    now = now or utcnow()
    today = business_today()
    svc = NotificationService(session)
    marks = {today - timedelta(days=d): d for d in (1, 7, 30)}
    rows = (
        (
            await session.execute(
                select(Payment).where(
                    Payment.status != PaymentStatus.COLLECTED, Payment.due_date.in_(list(marks))
                )
            )
        )
        .scalars()
        .all()
    )
    ids = {p.customer_id for p in rows}
    customers = await names_by_id(session, Customer.id, Customer.company_name, ids)
    # The executive who looks after the customer collects, whoever raised the invoice.
    owners = dict(
        (
            await session.execute(
                select(Customer.id, Customer.assigned_user_id).where(Customer.id.in_(ids))
            )
        ).all()
    )
    created = 0
    for p in rows:
        collector = owners.get(p.customer_id) or p.user_id
        if collector is None:
            continue
        outstanding = p.due_amount - (p.collected_amount or 0)
        if outstanding <= 0:
            continue
        days = marks[p.due_date]
        res = await svc.notify(
            user_id=collector,
            category=Cat.INVOICES.value,
            rule_key="invoice_overdue",
            title=f"Payment overdue by {days} day{'s' if days != 1 else ''}",
            body=(
                f"{customers.get(p.customer_id, 'Customer')}: {format_inr(outstanding)} outstanding"
            ),
            dedupe_key=f"invoice_overdue:{p.id}:{days}",
            entity_type="payment",
            entity_id=str(p.id),
            route="/payments",
            now=now,
        )
        created += res is not None
    await session.commit()
    return created


# ---------------------------------------------------------------------- work reports
async def work_report_summary(session: AsyncSession, now: datetime | None = None) -> int:
    """One message about yesterday's reports to each supervisor (their teams) and administrator
    (everyone), however many executives there are."""
    from app.services.work_reports.service import WorkReportService

    now = now or utcnow()
    day = business_today() - timedelta(days=1)
    digests = await WorkReportService(session).digests(day)
    svc = NotificationService(session)
    created = 0
    for user_id, (title, body) in digests.items():
        res = await svc.notify(
            user_id=user_id,
            category=Cat.WORK_REPORTS.value,
            rule_key="work_report_summary",
            title=title,
            body=body,
            dedupe_key=f"work_reports:{user_id}:{day.isoformat()}",
            route=f"/work-reports?date={day.isoformat()}",
            now=now,
        )
        created += res is not None
    await session.commit()
    return created


async def run_frequent(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    return {
        "followup_reminders": await followup_reminders(session, now),
        "attendance": await attendance_reminders(session, now),
        "visits_still_open": await visits_still_open(session, now),
    }


async def run_morning(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    return {
        "overdue_digest": await overdue_followup_digest(session, now),
        "expense_digest": await pending_expense_digest(session, now),
        "target_pace": await target_pace(session, now),
        "work_reports": await work_report_summary(session, now),
    }


async def run_midmorning(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    return {
        "stale_hot_leads": await stale_hot_leads(session, now),
        "invoice_overdue": await invoice_overdue(session, now),
    }
