"""Demo data for trying the premium features locally (never in production).

Adds, once (it checks for its own marker customer first):
* a second executive and customers in Pune with map coordinates, including a near-duplicate
  pair for the admin duplicate review screen;
* leads with values, sources, expected close dates and stages (then scores them);
* 120 days of visits, invoices and payments so analytics, targets, alerts and the forecast
  have history (the forecast needs ``forecast.min_history_days`` = 90 days). The demo
  executives' join date is moved back too: alerts skip people who joined recently;
* two weeks of check-ins with a late day, a forgotten check-out and a leave, so the automatic
  work reports have something to say;
* this month's team targets split across the executives, and a holiday;
* overdue and upcoming follow-ups so reminders fire.

Run after ``scripts/seed_dev.py``:  python -m scripts.seed_premium_demo
Then, as admin, POST /api/v1/automation/run/{task} (or use the Automation screen) to build
metrics, scores, alerts and notifications right away instead of waiting for the schedule.
"""

import asyncio
import random
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select

import app.models  # noqa: F401  (registers every table)
from app.core.clock import as_utc, business_day_bounds_utc, business_today
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.core.text_match import normalize_mobile
from app.models.billing import Invoice, Payment, PaymentReceipt, PaymentStatus
from app.models.customer import Customer, CustomerSegment, RiskLevel
from app.models.lead import Lead, LeadStatus
from app.models.settings import Holiday
from app.models.tracking import Attendance, AttendanceStatus
from app.models.user import Team, User, UserRole
from app.models.visit import FollowUp, FollowUpStatus, FollowUpType, Visit, VisitStatus
from app.services.lead_scoring_service import LeadScoringService
from app.services.target_service import TargetService

MARKER = "Demo: Sunrise Textiles"
HISTORY_DAYS = 120
CHECK_IN_DAYS = 14

# Real-looking Pune business areas (approximate centres).
PLACES = [
    (MARKER, "Sanjay Patil", "9822100001", 18.6298, 73.8478, "Bhosari MIDC"),
    ("Demo: Kothrud Fabrics", "Meena Joshi", "9822100002", 18.5074, 73.8077, "Kothrud"),
    ("Demo: Hadapsar Stitch Works", "Imran Shaikh", "9822100003", 18.5089, 73.9260, "Hadapsar"),
    ("Demo: Chakan Apparel Hub", "Vikas More", "9822100004", 18.7606, 73.8636, "Chakan MIDC"),
    ("Demo: Wakad Designer Studio", "Neha Kulkarni", "9822100005", 18.5986, 73.7600, "Wakad"),
    ("Demo: Camp Tailors & Co", "Farhan Ali", "9822100006", 18.5167, 73.8786, "Camp"),
    # Near-duplicate of the first (different number, almost the same name and place).
    ("Demo: Sunrise Textile", "S. Patil", "9822100007", 18.6300, 73.8480, "Bhosari"),
]

LEADS = [
    ("Demo: Pimpri Uniforms", "referral", 450_000, LeadStatus.TRIAL_RUNNING, 5),
    ("Demo: Baner Boutique", "walk_in", 80_000, LeadStatus.SAMPLE_GIVEN, 20),
    ("Demo: Talegaon Exports", "exhibition", 1_200_000, LeadStatus.NEW, 45),
    ("Demo: Aundh Kids Wear", "referral", 150_000, LeadStatus.SAMPLE_GIVEN, -3),
    ("Demo: Nigdi Workwear", "cold_call", 30_000, LeadStatus.NEW, None),
    ("Demo: Viman Nagar Linen", "referral", 260_000, LeadStatus.CONVERTED, None),
    ("Demo: Kharadi Sportswear", "cold_call", 90_000, LeadStatus.LOST, None),
]


def check_in(person: User, day: date, *, late: bool, forgot: bool) -> Attendance:
    """A working day from 09:20 (or 10:05) to 18:30."""
    midnight = business_day_bounds_utc(day)[0]
    start = midnight + timedelta(hours=10, minutes=5) if late else midnight + timedelta(hours=9.3)
    end = None if forgot else midnight + timedelta(hours=18.5)
    return Attendance(
        user_id=person.id,
        team_id=person.team_id,
        work_date=day,
        status=AttendanceStatus.PRESENT.value,
        check_in_at=start,
        check_out_at=end,
        worked_minutes=int((end - start).total_seconds() // 60) if end else None,
        late_minutes=35 if late else 0,
    )


async def seed() -> None:
    if settings.app_env == "production":
        raise SystemExit("Refusing to seed demo data into a production environment.")
    rng = random.Random(42)
    today = business_today()
    async with AsyncSessionLocal() as session:
        if (
            await session.execute(select(Customer).where(Customer.company_name == MARKER))
        ).scalar_one_or_none():
            print("Premium demo data already exists.")
            return
        admin = (
            await session.execute(select(User).where(User.email == "admin@fieldservice.com"))
        ).scalar_one_or_none()
        supervisor = (
            await session.execute(select(User).where(User.email == "supervisor@fieldservice.com"))
        ).scalar_one_or_none()
        executive = (
            await session.execute(select(User).where(User.email == "exec@fieldservice.com"))
        ).scalar_one_or_none()
        if not (admin and supervisor and executive):
            raise SystemExit("Run scripts/seed_dev.py first (it creates the test accounts).")
        team = await session.get(Team, executive.team_id)
        assert team is not None

        second = (
            await session.execute(select(User).where(User.email == "exec2@fieldservice.com"))
        ).scalar_one_or_none()
        if second is None:
            second = User(
                name="Sneha Rao (Executive)",
                email="exec2@fieldservice.com",
                mobile="9000000004",
                password_hash=hash_password("Exec@123"),
                role=UserRole.FIELD_SALES_EXECUTIVE,
                territory_id=executive.territory_id,
                team_id=team.id,
                region=executive.region,
                is_active=True,
            )
            session.add(second)
            await session.flush()
        people = [executive, second]
        # Alerts ignore new joiners; these demo accounts have "worked" here for half a year.
        for person in people:
            joined = datetime.now(UTC) - timedelta(days=180)
            person.created_at = min(as_utc(person.created_at) or joined, joined)

        # Existing customers get their normalised number (used by duplicate detection).
        for c in (await session.execute(select(Customer))).scalars():
            c.normalized_mobile = c.normalized_mobile or normalize_mobile(c.mobile)

        customers: list[Customer] = []
        for i, (name, contact, mobile, lat, lng, area) in enumerate(PLACES):
            owner = people[i % 2] if i < len(PLACES) - 1 else people[1]
            c = Customer(
                company_name=name,
                contact_person=contact,
                mobile=mobile,
                normalized_mobile=normalize_mobile(mobile),
                segment=CustomerSegment.GARMENT if i % 2 == 0 else CustomerSegment.DEALER,
                location=area,
                city="Pune",
                territory_id=executive.territory_id,
                team_id=team.id,
                assigned_user_id=owner.id,
                risk_category=RiskLevel.LOW,
                status="clear",
                latitude=lat,
                longitude=lng,
                geofence_radius_m=150,
            )
            customers.append(c)
        session.add_all(customers)
        await session.flush()
        real = customers[:-1]  # leave the near-duplicate without history

        # 120 days of visits, invoices and payments. The second executive logs many visits
        # away from the customer's pin, which opens an "unverified visits" alert.
        invoice_no = 0
        for back in range(HISTORY_DAYS, 0, -1):
            day = today - timedelta(days=back)
            if day.weekday() == 6:
                continue
            for person in people:
                if back <= CHECK_IN_DAYS:
                    if person is second and back in (4, 5):
                        session.add(
                            Attendance(
                                user_id=person.id,
                                team_id=team.id,
                                work_date=day,
                                status=AttendanceStatus.LEAVE.value,
                                note="Family function",
                            )
                        )
                        continue
                    session.add(
                        check_in(
                            person,
                            day,
                            late=person is executive and back % 5 == 2,
                            forgot=person is second and back % 7 == 1,
                        )
                    )
                mine = [c for c in real if c.assigned_user_id == person.id] or real
                for _ in range(rng.randint(1, 3)):
                    c = rng.choice(mine)
                    jitter = rng.uniform(-0.0004, 0.0004)
                    outside = rng.random() < (0.12 if person is executive else 0.45)
                    lat = c.latitude + (0.02 if outside else jitter)
                    session.add(
                        Visit(
                            customer_id=c.id,
                            user_id=person.id,
                            team_id=team.id,
                            visit_date=day,
                            visit_time=time(rng.randint(10, 17), rng.choice([0, 15, 30, 45])),
                            location_lat=Decimal(f"{lat:.6f}"),
                            location_lng=Decimal(f"{c.longitude + jitter:.6f}"),
                            location_accuracy_m=rng.uniform(8, 35),
                            distance_from_customer_m=2200.0 if outside else rng.uniform(5, 60),
                            verification_status="outside_radius" if outside else "verified",
                            geofence_verified=not outside,
                            visit_purpose=rng.choice(["Order collection", "Follow-up", "Demo"]),
                            status=VisitStatus.COMPLETED,
                        )
                    )
                if rng.random() < 0.35:
                    invoice_no += 1
                    c = rng.choice(mine)
                    amount = Decimal(rng.randrange(8_000, 60_000, 500))
                    inv = Invoice(
                        invoice_number=f"DEMO-{invoice_no:05d}",
                        customer_id=c.id,
                        user_id=person.id,
                        team_id=team.id,
                        invoice_date=day,
                        total_amount=amount,
                    )
                    session.add(inv)
                    await session.flush()
                    due = day + timedelta(days=30)
                    paid = due < today and rng.random() < 0.7
                    paid_at = datetime.combine(due, time(12), tzinfo=UTC) if paid else None
                    payment = Payment(
                        customer_id=c.id,
                        invoice_id=inv.id,
                        user_id=person.id,
                        team_id=team.id,
                        due_amount=amount,
                        payment_terms="30 days",
                        due_date=due,
                        status=PaymentStatus.COLLECTED
                        if paid
                        else (PaymentStatus.OVERDUE if due < today else PaymentStatus.PENDING),
                        collected_amount=amount if paid else Decimal("0.00"),
                        collected_date=paid_at,
                    )
                    session.add(payment)
                    if paid_at is not None:
                        await session.flush()
                        session.add(
                            PaymentReceipt(
                                payment_id=payment.id,
                                amount=amount,
                                received_at=paid_at,
                                collected_by=person.id,
                            )
                        )

        # Leads with scoring inputs.
        now = datetime.now(UTC)
        leads: list[Lead] = []
        for i, (name, source, value, status, close_in) in enumerate(LEADS):
            idle = 2 if i % 3 == 0 else 25
            lead = Lead(
                company_name=name,
                contact_person="Purchase Manager",
                phone=f"98221100{i:02d}",
                segment=CustomerSegment.GARMENT,
                user_id=people[i % 2].id,
                team_id=team.id,
                territory_id=executive.territory_id,
                deal_value=Decimal(value),
                status=status,
                source=source,
                expected_close_date=today + timedelta(days=close_in) if close_in else None,
                stage_changed_at=now - timedelta(days=idle + 5),
                last_activity_at=now - timedelta(days=idle),
            )
            leads.append(lead)
        session.add_all(leads)
        await session.flush()

        # Follow-ups: some overdue, some today, one on a lead.
        for i, c in enumerate(real[:4]):
            session.add(
                FollowUp(
                    customer_id=c.id,
                    user_id=c.assigned_user_id,
                    assigned_to_user_id=c.assigned_user_id,
                    team_id=team.id,
                    follow_up_type=FollowUpType.CALL if i % 2 else FollowUpType.PAYMENT,
                    scheduled_date=today - timedelta(days=2 - i),
                    scheduled_time=time(11, 0),
                    objective="Discuss next order" if i % 2 else "Collect pending payment",
                    status=FollowUpStatus.SCHEDULED,
                )
            )
        session.add(
            FollowUp(
                lead_id=leads[0].id,
                user_id=leads[0].user_id,
                assigned_to_user_id=leads[0].user_id,
                team_id=team.id,
                follow_up_type=FollowUpType.VISIT,
                scheduled_date=today,
                scheduled_time=time(15, 0),
                objective="Collect trial feedback",
                status=FollowUpStatus.SCHEDULED,
            )
        )

        upcoming = [d for d in (date(today.year, 1, 26), date(today.year + 1, 1, 26)) if d > today]
        if (
            upcoming
            and not (
                await session.execute(select(Holiday).where(Holiday.holiday_date == upcoming[0]))
            ).scalar_one_or_none()
        ):
            session.add(Holiday(holiday_date=upcoming[0], name="Republic Day"))
        await session.commit()

        await LeadScoringService(session).recompute()
        await session.commit()

        targets = TargetService(session)
        month_start = today.replace(day=1)
        for metric, value in (("revenue", Decimal("600000")), ("visits", Decimal("120"))):
            t = await targets.create(
                actor=supervisor,
                period_type="month",
                period_start=month_start,
                metric=metric,
                target_value=value,
                user_id=None,
                team_id=team.id,
            )
            await targets.split(actor=supervisor, target_id=t.id, method="last_period")
        print(
            "Premium demo data added: 7 customers (with map pins), 7 leads, 120 days of history, "
            "targets and follow-ups. Second executive: exec2@fieldservice.com / Exec@123."
        )


if __name__ == "__main__":
    asyncio.run(seed())
