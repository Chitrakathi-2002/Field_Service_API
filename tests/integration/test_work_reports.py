"""Automatic work reports: what the nightly job saves, what changes later, and who sees it."""

from collections.abc import Awaitable, Callable, Iterable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_day_bounds_utc, business_today
from app.models.billing import Invoice, Payment, PaymentReceipt, PaymentStatus
from app.models.customer import Customer, CustomerSegment
from app.models.performance import DailyUserMetric, SalesTarget
from app.models.settings import AppSetting, Holiday
from app.models.system import AuditLog
from app.models.tracking import Attendance, LocationPing
from app.models.user import TeamAssignmentHistory, User, UserRole
from app.models.visit import FollowUp, FollowUpStatus, FollowUpType, Visit, VisitStatus
from app.models.work_report import WorkReport
from app.services import automation
from app.services.calendar_service import period_bounds
from app.services.metrics_service import MetricsService, empty_row
from app.services.work_reports import service as report_service
from app.services.work_reports.service import WorkReportService
from tests.integration.helpers import auth_headers, make_team, make_user

API = "/api/v1/work-reports"


def _ago(days: int) -> date:
    return business_today() - timedelta(days=days)


def _at(day: date, hour: float) -> datetime:
    return business_day_bounds_utc(day)[0] + timedelta(hours=hour)


class Office:
    """Two teams, and short ways to record what someone did on a past day."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users: dict[str, User] = {}
        self.teams: dict = {}
        self.bills = 0

    def __getattr__(self, name: str) -> User:
        try:
            return self.__dict__["users"][name]
        except KeyError:
            raise AttributeError(name) from None

    async def setup(self) -> "Office":
        s = self.session
        people = (
            ("admin", UserRole.SALES_ADMINISTRATOR, None),
            ("sam", UserRole.SALES_SUPERVISOR, "Alpha"),
            ("bina", UserRole.SALES_SUPERVISOR, "Beta"),
            ("asha", UserRole.FIELD_SALES_EXECUTIVE, "Alpha"),
            ("ravi", UserRole.FIELD_SALES_EXECUTIVE, "Alpha"),
            ("omar", UserRole.FIELD_SALES_EXECUTIVE, "Beta"),
        )
        for i, (name, role, team) in enumerate(people):
            user = await make_user(
                s, email=f"{name}@x.com", mobile=f"900000000{i}", role=role, name=name.title()
            )
            user.created_at = _at(_ago(60), 9)
            self.users[name] = user
            if role == UserRole.SALES_SUPERVISOR:
                self.teams[team] = await make_team(s, team, user)
        for name, _, team in people:
            if team:
                self.users[name].team_id = self.teams[team].id
        # Every day is a working day, so the tests do not depend on the day they run.
        s.add(AppSetting(key="attendance.working_days", value=[0, 1, 2, 3, 4, 5, 6]))
        self.customer = Customer(
            company_name="Sunrise Textiles",
            contact_person="P",
            mobile="9876543210",
            segment=CustomerSegment.DEALER,
            location="MG Road",
            city="Pune",
        )
        self.customer.created_at = _at(_ago(60), 9)
        s.add(self.customer)
        await s.flush()
        await self.counted(range(8, 36), {})
        return self

    async def counted(self, days_ago: Iterable[int], numbers: dict) -> None:
        """Stored numbers of older days, as earlier nights would have left them."""
        for back in days_ago:
            for user in self.users.values():
                day = _ago(back)
                old = await self.session.get(DailyUserMetric, (user.id, day))
                if old is None:
                    row = empty_row(user.id, user.team_id, day)
                    old = DailyUserMetric(**row, computed_at=_at(day, 25))
                    self.session.add(old)
                old.visits = numbers.get(user.name, 0)
        await self.session.commit()

    async def duty(self, user: User, day: date, *, until: float | None = 18, late: int = 0):
        row = Attendance(
            user_id=user.id,
            team_id=user.team_id,
            work_date=day,
            status="present",
            check_in_at=_at(day, 9),
            check_out_at=_at(day, until) if until else None,
            worked_minutes=int((until - 9) * 60) if until else None,
            late_minutes=late,
        )
        self.session.add(row)
        await self.session.commit()
        return row

    async def leave(self, user: User, day: date) -> None:
        self.session.add(
            Attendance(user_id=user.id, team_id=user.team_id, work_date=day, status="leave")
        )
        await self.session.commit()

    async def visits(self, user: User, day: date, n: int = 1, gps: str = "verified") -> None:
        for i in range(n):
            self.session.add(
                Visit(
                    customer_id=self.customer.id,
                    user_id=user.id,
                    team_id=user.team_id,
                    visit_date=day,
                    visit_time=time(10, i),
                    visit_purpose="Order",
                    status=VisitStatus.COMPLETED,
                    verification_status=gps,
                    created_at=_at(day, 10),
                )
            )
        await self.session.commit()

    async def bill(self, user: User, day: date, amount: int) -> Payment:
        self.bills += 1
        invoice = Invoice(
            invoice_number=f"INV-{self.bills}",
            customer_id=self.customer.id,
            user_id=user.id,
            team_id=user.team_id,
            invoice_date=day,
            total_amount=Decimal(amount),
        )
        self.session.add(invoice)
        await self.session.flush()
        payment = Payment(
            customer_id=self.customer.id,
            invoice_id=invoice.id,
            user_id=user.id,
            team_id=user.team_id,
            due_amount=Decimal(amount),
            payment_terms="Net 30",
            due_date=day + timedelta(days=30),
        )
        self.session.add(payment)
        await self.session.commit()
        return payment

    async def collected(self, payment: Payment, day: date, amount: int, by: User) -> None:
        self.session.add(
            PaymentReceipt(
                payment_id=payment.id,
                amount=Decimal(amount),
                received_at=_at(day, 12),
                collected_by=by.id,
            )
        )
        payment.collected_amount = (payment.collected_amount or Decimal(0)) + amount
        payment.collected_date = _at(day, 12)
        payment.status = PaymentStatus.PARTIAL
        await self.session.commit()

    async def build(self) -> dict[str, int]:
        return await WorkReportService(self.session).build_recent()

    async def saved(self, user: User, day: date) -> WorkReport | None:
        rows = await self.session.execute(
            select(WorkReport)
            .where(WorkReport.user_id == user.id, WorkReport.period_start == day)
            .execution_options(populate_existing=True)
        )
        return rows.scalar_one_or_none()

    async def count(self) -> int:
        q = select(func.count()).select_from(WorkReport)
        return (await self.session.execute(q)).scalar_one()


@pytest.fixture
async def office(db_session: AsyncSession) -> Office:
    return await Office(db_session).setup()


Get = Callable[..., Awaitable[dict]]


@pytest.fixture
def get(client: AsyncClient) -> Get:
    """GET as someone: the data, or the error code when ``status`` is not 200."""
    tokens: dict[str, dict] = {}

    async def call(name: str, path: str = "", *, status: int = 200, **params):
        if name not in tokens:
            tokens[name] = await auth_headers(client, f"{name}@x.com")
        res = await client.get(f"{API}{path}", headers=tokens[name], params=params)
        assert res.status_code == status, res.text
        body = res.json()
        return body["data"] if status == 200 else body["error"]["code"]

    return call


def _codes(report: WorkReport | None) -> list[str]:
    assert report is not None
    return [r["code"] for r in report.reasons]


# --------------------------------------------------------------------------- the job
async def test_everyone_gets_yesterdays_report(office: Office) -> None:
    day = _ago(1)
    await office.duty(office.asha, day)
    await office.visits(office.asha, day, 3)
    await office.leave(office.ravi, day)

    result = await office.build()
    assert result["failed"] == 0
    assert result["created"] == await office.count() == 21  # 3 executives, 7 days

    asha, ravi, omar = [await office.saved(u, day) for u in (office.asha, office.ravi, office.omar)]
    assert (asha.day_status, asha.rating, asha.reasons) == ("present", "good", [])
    assert asha.metrics["visits"] == 3 and asha.metrics["duty_minutes"] == 540
    assert [v["customer"] for v in asha.details["visits"]] == ["Sunrise Textiles"] * 3
    assert asha.summary == "3 visits (3 GPS verified)."
    assert (ravi.day_status, ravi.rating, ravi.summary) == ("leave", None, "On leave.")
    assert (omar.day_status, omar.rating) == ("no_record", "needs_attention")
    assert await office.saved(office.sam, day) is None  # only executives have reports


async def test_running_twice_changes_nothing(office: Office) -> None:
    await office.duty(office.asha, _ago(1))
    await office.visits(office.asha, _ago(1), 2)
    await office.bill(office.asha, _ago(1), 1180)
    first = await office.build()
    second = await office.build()
    assert second == {
        "created": 0,
        "updated": 0,
        "unchanged": first["created"],
        "removed": 0,
        "failed": 0,
    }
    assert (await office.saved(office.asha, _ago(1))).revision == 1


async def test_days_the_job_missed_are_made_up(office: Office, db_session: AsyncSession) -> None:
    await office.duty(office.asha, _ago(3))
    await office.build()
    # As if the job had last run three days ago.
    await db_session.execute(
        WorkReport.__table__.delete().where(WorkReport.period_start >= _ago(2))
    )
    await db_session.commit()
    await office.visits(office.asha, _ago(2))
    result = await office.build()
    assert result["created"] == 6 and result["unchanged"] == 15
    assert (await office.saved(office.asha, _ago(2))).metrics["visits"] == 1


async def test_one_failure_does_not_stop_the_others(
    office: Office, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.jobs import handlers

    rate = report_service.rate_day

    def broken(status, metrics, limits):
        if metrics["visits"] == 13:
            raise ValueError("broken")
        return rate(status, metrics, limits)

    await office.visits(office.asha, _ago(1), 13)
    monkeypatch.setattr(report_service, "rate_day", broken)
    with pytest.raises(RuntimeError, match="work_reports: 1 failed"):  # so the queue tries again
        await handlers.build_work_reports(db_session, {})
    assert await office.count() == 20
    monkeypatch.setattr(report_service, "rate_day", rate)
    await handlers.build_work_reports(db_session, {})
    assert await office.count() == 21


async def test_a_late_entry_updates_the_report(office: Office, get: Get) -> None:
    day = _ago(2)
    await office.duty(office.asha, day)
    await office.build()
    assert _codes(await office.saved(office.asha, day)) == ["no_visits"]

    await office.visits(office.asha, day)
    await office.leave(office.ravi, day)
    result = await office.build()
    assert result["updated"] == 2
    asha, ravi = await office.saved(office.asha, day), await office.saved(office.ravi, day)
    assert (asha.revision, asha.rating) == (2, "good")
    assert (ravi.revision, ravi.day_status, ravi.rating) == (2, "leave", None)
    shown = await get("sam", f"/{office.asha.id}/day/{day}")
    assert shown["revision"] == 2 and not shown["locked"]


async def test_after_a_week_a_report_no_longer_changes(
    office: Office, db_session: AsyncSession, get: Get
) -> None:
    old = _ago(8)
    db_session.add(
        WorkReport(
            user_id=office.asha.id,
            team_id=office.asha.team_id,
            period_type="day",
            period_start=old,
            period_end=old,
            day_status="present",
            rating="good",
            reasons=[],
            metrics={"visits": 1, "collections": 0},
            details={},
            summary="1 visit.",
            changed_at=_at(_ago(7), 2),
        )
    )
    await db_session.commit()
    await office.visits(office.asha, old, 4)
    await office.build()
    report = await office.saved(office.asha, old)
    assert (report.revision, report.metrics["visits"]) == (1, 1)
    assert (await get("sam", f"/{office.asha.id}/day/{old}"))["locked"] is True
    assert (await get("sam", f"/{office.asha.id}/day/{_ago(7)}"))["locked"] is False


# --------------------------------------------------------------------------- the numbers
async def test_a_payment_in_parts_counts_on_each_day(office: Office, client, get: Get) -> None:
    bill = await office.bill(office.asha, _ago(3), 1000)
    await office.collected(bill, _ago(2), 400, by=office.asha)
    await office.collected(bill, _ago(1), 600, by=office.asha)
    await office.build()
    asha = office.asha
    assert (await office.saved(asha, _ago(2))).metrics["collections"] == 400
    assert (await office.saved(asha, _ago(1))).metrics["collections"] == 600

    # The same numbers as Analytics.
    totals = await office.session.execute(
        select(DailyUserMetric.day, DailyUserMetric.collections)
        .where(DailyUserMetric.user_id == asha.id, DailyUserMetric.collections > 0)
        .order_by(DailyUserMetric.day)
    )
    assert [(d, int(money)) for d, money in totals] == [(_ago(2), 400), (_ago(1), 600)]


async def test_collecting_through_the_api_keeps_each_part(
    office: Office, client: AsyncClient, get: Get
) -> None:
    asha = await auth_headers(client, "asha@x.com")
    office.customer.assigned_user_id = office.asha.id
    office.customer.team_id = office.asha.team_id
    bill = await office.bill(office.asha, _ago(1), 1000)
    for amount in ("250.00", "350.00"):
        res = await client.post(
            f"/api/v1/payments/{bill.id}/collect", headers=asha, json={"collected_amount": amount}
        )
        assert res.status_code == 200, res.text
    parts = await office.session.execute(
        select(PaymentReceipt.amount, PaymentReceipt.collected_by).order_by(PaymentReceipt.amount)
    )
    assert [(int(a), by) for a, by in parts] == [(250, office.asha.id), (350, office.asha.id)]
    today = await get("asha", f"/{office.asha.id}/day/{business_today()}")
    assert today["metrics"]["collections"] == 600
    assert sorted(p["amount"] for p in today["details"]["payments"]) == [250, 350]


async def test_money_collected_for_someone_else_is_listed_but_not_counted(office: Office) -> None:
    bill = await office.bill(office.asha, _ago(2), 1000)
    await office.collected(bill, _ago(1), 1000, by=office.ravi)
    await office.build()
    asha, ravi = [await office.saved(u, _ago(1)) for u in (office.asha, office.ravi)]
    assert asha.metrics["collections"] == 1000 and ravi.metrics["collections"] == 0
    assert asha.details["payments"][0]["other_person"] == "Ravi"
    assert ravi.details["payments"][0] | {"time": ""} == {
        "time": "",
        "customer": "Sunrise Textiles",
        "invoice": "INV-1",
        "amount": 1000.0,
        "counted": False,
        "other_person": "Asha",
    }


async def test_a_forgotten_check_out_is_not_counted_as_work(office: Office, get: Get) -> None:
    day = _ago(1)
    await office.duty(office.asha, day, until=None)
    await office.visits(office.asha, day)
    await office.build()
    report = await office.saved(office.asha, day)
    assert (report.day_status, _codes(report)) == ("no_checkout", ["no_check_out"])
    assert report.metrics["duty_minutes"] is None  # not known, which is not zero
    stored = await office.session.get(DailyUserMetric, (office.asha.id, day))
    assert stored.duty_minutes == 0


async def test_follow_ups_done_later_stay_missed(office: Office, db_session: AsyncSession) -> None:
    def follow_up(due: date, done: datetime | None) -> FollowUp:
        return FollowUp(
            customer_id=office.customer.id,
            user_id=office.asha.id,
            assigned_to_user_id=office.asha.id,
            team_id=office.asha.team_id,
            follow_up_type=FollowUpType.CALL,
            scheduled_date=due,
            scheduled_time=time(11),
            objective="Call back",
            status=FollowUpStatus.DONE if done else FollowUpStatus.SCHEDULED,
            completed_at=done,
        )

    day = _ago(2)
    db_session.add_all(
        [
            follow_up(day, _at(day, 11)),
            follow_up(day, _at(_ago(1), 11)),  # a day late
            follow_up(_ago(5), _at(day, 12)),  # an old one, done that day
            follow_up(day, None),
        ]
    )
    await office.duty(office.asha, day)
    await office.visits(office.asha, day)
    await office.build()
    report = await office.saved(office.asha, day)
    assert (report.metrics["followups_due"], report.metrics["followups_due_done"]) == (3, 1)
    assert sorted(f["done"] for f in report.details["follow_ups"]) == [False, False, True, True]
    assert [r["text"] for r in report.reasons] == ["2 of 3 follow-ups not done"]


async def test_expected_visits_come_from_the_target_and_stay_fixed(
    office: Office, db_session: AsyncSession
) -> None:
    day = _ago(1)
    start, end = period_bounds("week", day)
    target = SalesTarget(
        period_type="week",
        period_start=start,
        period_end=end,
        user_id=office.asha.id,
        owner_key=f"user:{office.asha.id}",
        metric="visits",
        target_value=Decimal(42),
    )
    db_session.add(target)
    await office.duty(office.asha, day)
    await office.visits(office.asha, day, 3)
    # Ravi has no target: four visits a day on average in the last four weeks.
    await office.counted(range(8, 36), {"Ravi": 5})
    await office.visits(office.ravi, _ago(3), 5)
    await office.duty(office.ravi, day)
    await office.visits(office.ravi, day, 3)
    await office.build()
    asha, ravi = [await office.saved(u, day) for u in (office.asha, office.ravi)]
    assert asha.metrics["expected_visits"] == 6
    assert [r["text"] for r in asha.reasons] == ["3 visits, about 6 expected"]
    assert asha.rating == "needs_attention"  # below 60%
    assert ravi.metrics["expected_visits"] == 4 and ravi.rating == "ok"

    target.target_value = Decimal(7)
    await office.visits(office.asha, day)
    await office.build()
    asha = await office.saved(office.asha, day)
    assert (asha.revision, asha.metrics["visits"], asha.metrics["expected_visits"]) == (2, 4, 6)


async def test_gps_problems_and_what_is_not_held_against_them(office: Office) -> None:
    day = _ago(1)
    await office.duty(office.asha, day)
    await office.visits(office.asha, day, 2, gps="outside_radius")
    await office.visits(office.asha, day, 2)
    await office.duty(office.ravi, day)  # phone without location, customer without a pin
    await office.visits(office.ravi, day, 2, gps="no_location")
    await office.visits(office.ravi, day, 2, gps="customer_unlocated")
    await office.duty(office.omar, day)
    await office.visits(office.omar, day, 1, gps="mock_location_suspected")
    await office.build()
    asha, ravi, omar = [await office.saved(u, day) for u in (office.asha, office.ravi, office.omar)]
    assert asha.reasons[0]["text"] == "2 of 4 visits not at the customer"
    assert asha.rating == "needs_attention"
    assert ravi.rating == "good" and ravi.metrics["gps_checked"] == 0
    assert ravi.metrics["location_shared"] is False and ravi.metrics["distance_km"] is None
    assert _codes(omar)[0] == "mock_gps"


async def test_distance_is_read_from_the_points_until_the_route_is_built(
    office: Office, db_session: AsyncSession
) -> None:
    day = _ago(3)  # the nightly route job only builds yesterday's
    await office.duty(office.asha, day)
    for minute in range(11):
        db_session.add(
            LocationPing(
                user_id=office.asha.id,
                recorded_at=_at(day, 10) + timedelta(minutes=minute),
                lat=18.52 + minute * 0.0045,  # 500 m a minute
                lng=73.85,
                accuracy_m=10,
            )
        )
    await db_session.commit()
    await office.build()
    report = await office.saved(office.asha, day)
    assert report.metrics["location_shared"] is True
    assert 4.5 < report.metrics["distance_km"] < 5.5


# --------------------------------------------------------------------------- who gets one
async def test_holidays_new_joiners_and_people_who_left(
    office: Office, db_session: AsyncSession
) -> None:
    holiday = _ago(2)
    db_session.add(Holiday(holiday_date=holiday, name="Festival"))
    await office.duty(office.asha, holiday)  # worked anyway
    await office.visits(office.asha, holiday)
    office.omar.approved_at = _at(_ago(1), 11)  # joined yesterday
    office.ravi.is_active = False
    await office.visits(office.ravi, _ago(4))
    await db_session.commit()
    await office.build()
    assert (await office.saved(office.asha, holiday)).rating == "good"
    assert await office.saved(office.omar, holiday) is None
    assert await office.saved(office.omar, _ago(1)) is None
    # The last working days of someone who left are kept, the days after are not reported.
    assert (await office.saved(office.ravi, _ago(4))) is not None
    assert await office.saved(office.ravi, _ago(3)) is None


async def test_a_holiday_added_later_removes_empty_reports(
    office: Office, client: AsyncClient, db_session: AsyncSession
) -> None:
    day = _ago(2)
    await office.duty(office.asha, day)
    await office.build()
    reviewed = await office.saved(office.omar, day)
    admin = await auth_headers(client, "admin@x.com")
    res = await client.post(f"{API}/{reviewed.id}/review", headers=admin, json={})
    assert res.status_code == 200, res.text
    db_session.add(Holiday(holiday_date=day, name="Festival"))
    await db_session.commit()
    assert (await office.build())["removed"] == 1
    assert await office.saved(office.ravi, day) is None
    assert await office.saved(office.asha, day) is not None
    assert await office.saved(office.omar, day) is not None  # someone already looked at it


async def test_an_old_report_stays_with_the_team_of_that_day(
    office: Office, db_session: AsyncSession, get: Get
) -> None:
    day, asha = _ago(3), office.asha
    await office.duty(asha, day)
    alpha, beta = office.teams["Alpha"], office.teams["Beta"]
    db_session.add(
        TeamAssignmentHistory(
            user_id=asha.id,
            from_team_id=alpha.id,
            to_team_id=beta.id,
            changed_by=office.admin.id,
            created_at=_at(_ago(2), 15),
        )
    )
    asha.team_id = beta.id
    await db_session.commit()
    await office.build()
    assert (await get("sam", f"/{asha.id}/day/{day}"))["team_name"] == "Alpha"
    assert await get("bina", f"/{asha.id}/day/{day}", status=403) == "TEAM_ISOLATION_DENIED"
    assert (await get("bina", f"/{asha.id}/day/{_ago(1)}"))["team_name"] == "Beta"
    assert await get("sam", f"/{asha.id}/day/{_ago(1)}", status=403) == "TEAM_ISOLATION_DENIED"
    mine = await get("sam", user_id=asha.id)
    assert min(r["period_start"] for r in mine) == str(_ago(7))
    assert max(r["period_start"] for r in mine) == str(day)


# --------------------------------------------------------------------------- reading
@pytest.mark.parametrize("day_back", [1, 0], ids=["saved", "today"])
async def test_each_role_sees_only_its_own(office: Office, get: Get, day_back: int) -> None:
    day = _ago(day_back)
    await office.duty(office.asha, day, until=None if day_back == 0 else 18)
    await office.build()

    async def names(who: str) -> list[str]:
        return sorted(r["user_name"] for r in await get(who, date=day))

    assert await names("admin") == ["Asha", "Omar", "Ravi"]
    assert await names("sam") == ["Asha", "Ravi"]
    assert await names("bina") == ["Omar"]
    assert await names("asha") == ["Asha"]
    # Changing the address or the filters does not help.
    assert await get("sam", date=day, user_id=office.omar.id) == []
    assert await get("asha", date=day, user_id=office.ravi.id) == []
    assert await get("sam", date=day, team_id=office.teams["Beta"].id) == []
    for who, other, code in (
        ("sam", "omar", "TEAM_ISOLATION_DENIED"),
        ("bina", "asha", "TEAM_ISOLATION_DENIED"),
        ("asha", "ravi", "IDOR_DENIED"),
    ):
        path = f"/{office.users[other].id}/day/{day}"
        assert await get(who, path, status=403) == code
    assert (await get("sam", "/summary", date=day))["total"] == 2
    assert (await get("asha", "/summary", date=day))["total"] == 1


async def test_the_list_puts_attention_first_and_filters(office: Office, get: Get) -> None:
    day = _ago(1)
    await office.duty(office.asha, day)
    await office.visits(office.asha, day, 2)
    await office.leave(office.omar, day)
    await office.build()
    rows = await get("admin", date=day)
    assert [(r["user_name"], r["rating"]) for r in rows] == [
        ("Ravi", "needs_attention"),
        ("Asha", "good"),
        ("Omar", None),
    ]
    assert "details" not in rows[0]

    async def names(**params) -> list[str]:
        return [r["user_name"] for r in await get("admin", date=day, **params)]

    assert await names(rating="good") == ["Asha"]
    assert await names(day_status="leave") == ["Omar"]
    assert await names(search="rav") == ["Ravi"]
    assert await names(team_id=str(office.teams["Beta"].id)) == ["Omar"]
    assert await names(page=2, page_size=2) == ["Omar"]
    assert await get("admin", "/summary") == {
        "date": str(day),
        "live": False,
        "saved": True,
        "total": 3,
        "by_status": {"on_duty": 0, "present": 1, "no_checkout": 0, "leave": 1, "no_record": 1},
        "by_rating": {"good": 1, "ok": 0, "needs_attention": 1},
        "reviewed": 0,
        "visits": 2,
        "collections": 0,
    }


async def test_today_is_live_and_never_saved(office: Office, get: Get) -> None:
    today = business_today()
    await office.duty(office.asha, today, until=None)
    await office.visits(office.asha, today, 2)
    rows = await get("sam", date=today)
    assert [(r["user_name"], r["day_status"], r["live"]) for r in rows] == [
        ("Ravi", "no_record", True),
        ("Asha", "on_duty", True),
    ]
    assert all(r["rating"] is None and r["reasons"] == [] for r in rows)
    assert await get("sam") == rows  # without a date: today
    assert [r["user_name"] for r in await get("sam", date=today, day_status="on_duty")] == ["Asha"]
    detail = await get("asha", f"/{office.asha.id}/day/{today}")
    assert len(detail["details"]["visits"]) == 2 and detail["saved"] is False
    assert await office.count() == 0
    tomorrow = today + timedelta(days=1)
    assert await get("sam", date=tomorrow, status=400) == "INVALID_DATE"


async def test_yesterday_can_be_read_before_the_job_ran(office: Office, get: Get) -> None:
    day = _ago(1)
    await office.duty(office.asha, day)
    await office.visits(office.asha, day)
    preview = await get("sam", f"/{office.asha.id}/day/{day}")
    listed = await get("sam", date=day)
    assert await office.count() == 0
    assert [(r["user_name"], r["saved"]) for r in listed] == [("Ravi", False), ("Asha", False)]
    await office.build()
    saved = await get("sam", f"/{office.asha.id}/day/{day}")
    for key in ("rating", "reasons", "metrics", "details", "summary", "day_status"):
        assert preview[key] == saved[key], key
    assert saved["saved"] and saved["revision"] == 1


async def test_what_does_not_exist(office: Office, get: Get) -> None:
    await office.build()
    old = _ago(40)
    assert await get("sam", date=old) == []
    path = f"/{office.asha.id}/day/{old}"
    assert await get("sam", path, status=404) == "WORK_REPORT_NOT_FOUND"
    assert await get("sam", f"/{UUID(int=1)}/day/{old}", status=404) == "USER_NOT_FOUND"


async def test_executives_can_be_left_out_by_the_setting(
    office: Office, db_session: AsyncSession, get: Get
) -> None:
    await office.build()
    db_session.add(AppSetting(key="work_reports.executive_access", value=False))
    await db_session.commit()
    assert await get("asha", date=_ago(1), status=403) == "WORK_REPORTS_OFF"
    path = f"/{office.asha.id}/day/{_ago(1)}"
    assert await get("asha", path, status=403) == "WORK_REPORTS_OFF"
    assert await get("sam", path)


# --------------------------------------------------------------------------- review
async def test_review_with_a_remark(office: Office, client: AsyncClient, get: Get) -> None:
    day = _ago(1)
    await office.build()
    report = await office.saved(office.asha, day)
    headers = {n: await auth_headers(client, f"{n}@x.com") for n in ("sam", "bina", "asha")}

    async def review(who: str, note: str | None):
        body = {"note": note}
        return await client.post(f"{API}/{report.id}/review", headers=headers[who], json=body)

    assert (await review("bina", "x")).status_code == 403
    assert (await review("asha", "x")).status_code == 403
    res = await review("sam", "  Please check in from the app. ")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["review_note"] == "Please check in from the app."
    assert data["reviewed_by_name"] == "Sam" and not data["changed_after_review"]
    assert (await get("sam", "/summary", date=day))["reviewed"] == 1

    async def inbox() -> list[tuple[str, str]]:
        res = await client.get("/api/v1/notifications", headers=headers["asha"])
        return [(n["title"], n["route"]) for n in res.json()["data"] if "Remark" in n["title"]]

    path = f"/work-reports/{office.asha.id}/day/{day}"
    assert await inbox() == [(f"Remark on your work report of {day.day} {day:%b}", path)]
    assert (await get("asha", f"/{office.asha.id}/day/{day}"))["review_note"]
    # Without a remark there is nothing to tell them.
    await review("sam", None)
    assert len(await inbox()) == 1
    audited = await office.session.execute(
        select(AuditLog.new_values).where(AuditLog.action == "WORK_REPORT_REVIEWED")
    )
    assert len(audited.all()) == 2

    # A late entry afterwards is shown as such, and the remark stays.
    await review("sam", "Seen")
    await office.visits(office.asha, day)
    await office.build()
    changed = await get("sam", f"/{office.asha.id}/day/{day}")
    assert changed["changed_after_review"] and changed["review_note"] == "Seen"
    assert changed["revision"] == 2


# --------------------------------------------------------------------------- morning message
async def test_one_message_in_the_morning(
    office: Office, client: AsyncClient, db_session: AsyncSession
) -> None:
    day = _ago(1)
    await office.duty(office.asha, day)
    await office.visits(office.asha, day)
    await office.leave(office.omar, day)
    # The nightly job has not run: the message builds the reports itself.
    for _ in range(2):
        await automation.run(db_session, "notify_morning")
    assert await office.count() == 21

    async def inbox(name: str) -> list[dict]:
        headers = await auth_headers(client, f"{name}@x.com")
        res = await client.get("/api/v1/notifications", headers=headers)
        return [n for n in res.json()["data"] if n["category"] == "work_reports"]

    when = f"{day.day} {day:%b}"
    (sam,), (bina,), (admin,) = [await inbox(n) for n in ("sam", "bina", "admin")]
    assert sam["title"] == f"Work reports for {when}: 1 needs attention"
    assert sam["body"] == "2 executives, 1 without a check-in. Look at: Ravi."
    assert sam["route"] == f"/work-reports?date={day}"
    assert bina["title"] == f"Work reports for {when}: all fine"
    assert admin["body"].startswith("3 executives, 1 on leave, 1 without a check-in.")
    assert await inbox("asha") == []


async def test_the_message_can_be_turned_off(office: Office, db_session: AsyncSession) -> None:
    db_session.add(AppSetting(key="notifications.rule.work_report_summary", value=False))
    await db_session.commit()
    result = await automation.run(db_session, "notify_morning")
    assert result["work_reports"] == 0


async def test_old_reports_are_deleted_by_retention(
    office: Office, db_session: AsyncSession
) -> None:
    await office.build()
    await db_session.execute(
        update(WorkReport)
        .where(WorkReport.period_start == _ago(7))
        .values(period_end=_ago(1096), period_start=_ago(1096))
    )
    await db_session.commit()
    result = await automation.run(db_session, "retention")
    assert result["work_reports"] == 3 and await office.count() == 18


async def test_old_numbers_keep_the_team_of_that_day(
    office: Office, db_session: AsyncSession
) -> None:
    metrics, alpha = MetricsService(db_session), office.teams["Alpha"].id
    await metrics.store_day(_ago(1))
    office.asha.team_id = office.teams["Beta"].id
    await db_session.commit()
    rows = {r["user_id"]: r["team_id"] for r in await metrics.store_day(_ago(1))}
    assert rows[office.asha.id] == alpha
