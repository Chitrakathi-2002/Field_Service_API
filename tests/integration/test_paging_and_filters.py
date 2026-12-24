"""Every list keeps its page size, its order and its total while filters and search are on."""

from datetime import date, time, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.models.billing import (
    ExpenseCategory,
    ExpenseClaim,
    ExpenseStatus,
    Invoice,
    Payment,
    PaymentStatus,
)
from app.models.complaint import Complaint, ComplaintStatus, ComplaintType
from app.models.customer import Customer, CustomerSegment, Product, ProductCategory
from app.models.lead import Lead, LeadStatus
from app.models.performance import SalesTarget
from app.models.user import User, UserRole
from app.models.visit import Visit, VisitStatus
from app.services.calendar_service import period_bounds
from tests.integration.helpers import auth_headers, make_team, make_user

API = "/api/v1"
SIZE = 15
MONTH_START, MONTH_END = date(2026, 1, 1), date(2026, 1, 31)


async def _pages(client: AsyncClient, headers: dict, path: str, **params) -> list[dict]:
    """Walk every page; check sizes, totals and that no record is repeated or skipped."""
    seen: list[dict] = []
    page, total = 1, None
    while total is None or len(seen) < total:
        res = await client.get(
            f"{API}{path}", headers=headers, params={**params, "page": page, "page_size": SIZE}
        )
        assert res.status_code == 200, res.text
        body = res.json()
        meta = body["meta"]
        assert total in (None, meta["total"])
        assert (meta["page"], meta["page_size"]) == (page, SIZE)
        total = meta["total"]
        assert len(body["data"]) == min(SIZE, total - len(seen))
        seen += body["data"]
        if total == 0:
            break
        page += 1
    # The page after the last is empty but still reports the total, so clients can step back.
    after = await client.get(
        f"{API}{path}", headers=headers, params={**params, "page": page, "page_size": SIZE}
    )
    if total:
        assert (after.json()["data"], after.json()["meta"]["total"]) == ([], total)
    if seen and "id" in seen[0]:
        assert len({r["id"] for r in seen}) == total
    return seen


@pytest_asyncio.fixture
async def data(client: AsyncClient, db_session: AsyncSession) -> dict[str, dict]:
    """Two teams. Asha (team one) owns 40 of everything, Bina (team two) owns 5."""
    s = db_session
    await make_user(s, email="admin@pg.com", mobile="9000000001", role=UserRole.SALES_ADMINISTRATOR)
    sup = await make_user(
        s, email="sup@pg.com", mobile="9000000002", role=UserRole.SALES_SUPERVISOR, name="Sunil"
    )
    one, two = await make_team(s, "Team One", sup), await make_team(s, "Team Two")
    role = UserRole.FIELD_SALES_EXECUTIVE
    asha = await make_user(
        s, email="asha@pg.com", mobile="9000000003", role=role, team=one, name="Asha"
    )
    bina = await make_user(
        s, email="bina@pg.com", mobile="9000000004", role=role, team=two, name="Bina"
    )
    s.add(
        Product(
            sku="POLY-001",
            name="Polyester",
            category=ProductCategory.POLYESTER,
            unit="cone",
            rate=Decimal("10"),
        )
    )
    await s.flush()
    today = business_today()
    for user, count, prefix in ((asha, 40, "A"), (bina, 5, "B")):
        for i in range(count):
            owner = {"user_id": user.id, "team_id": user.team_id}
            kind = "Mills" if i % 2 == 0 else "Traders"
            customer = Customer(
                company_name=f"{prefix}{i:02d} 100% {kind}",
                contact_person="Contact",
                mobile=f"98{ord(prefix)}{i:06d}",
                segment=CustomerSegment.DEALER if i % 4 == 0 else CustomerSegment.GARMENT,
                location="Main Road",
                city="Pune",
                assigned_user_id=user.id,
                team_id=user.team_id,
            )
            s.add(customer)
            await s.flush()
            invoice = Invoice(
                invoice_number=f"INV-{prefix}-{i:03d}",
                customer_id=customer.id,
                # All on one of two days, so only the id breaks ties inside a page.
                invoice_date=MONTH_START if i % 2 == 0 else date(2026, 2, 10),
                total_amount=Decimal("100"),
                **owner,
            )
            s.add(invoice)
            await s.flush()
            s.add_all(
                [
                    Payment(
                        customer_id=customer.id,
                        invoice_id=invoice.id,
                        due_amount=Decimal("100"),
                        payment_terms="Net 30",
                        due_date=today + timedelta(days=-3 if i % 2 == 0 else 3),
                        status=PaymentStatus.COLLECTED if i % 4 == 0 else PaymentStatus.PENDING,
                        collected_amount=Decimal("0"),
                        **owner,
                    ),
                    Visit(
                        customer_id=customer.id,
                        visit_date=today,
                        visit_time=time(10, 0),
                        visit_purpose="Demo" if i % 2 == 0 else "Collection",
                        status=VisitStatus.COMPLETED if i % 4 == 0 else VisitStatus.PENDING,
                        **owner,
                    ),
                    ExpenseClaim(
                        category=ExpenseCategory.FUEL,
                        amount=Decimal("50"),
                        description="Diesel" if i % 2 == 0 else "Petrol",
                        status=ExpenseStatus.APPROVED if i % 4 == 0 else ExpenseStatus.PENDING,
                        **owner,
                    ),
                    Complaint(
                        complaint_number=f"CMP-{prefix}-{i:03d}",
                        customer_id=customer.id,
                        product_sku="POLY-001",
                        batch_number=f"BATCH_{i:03d}",
                        complaint_type=ComplaintType.THREAD_BREAKAGE,
                        description="Breaks at speed",
                        status=ComplaintStatus.CLOSED if i % 4 == 0 else ComplaintStatus.LOGGED,
                        **owner,
                    ),
                    Lead(
                        company_name=f"{prefix}{i:02d} Prospect {kind}",
                        contact_person="Contact",
                        phone=f"97{ord(prefix)}{i:06d}",
                        segment=CustomerSegment.DEALER,
                        status=LeadStatus.LOST if i % 4 == 0 else LeadStatus.NEW,
                        **owner,
                    ),
                ]
            )
    await s.commit()
    return {k: await auth_headers(client, f"{k}@pg.com") for k in ("admin", "sup", "asha", "bina")}


FILTERS = [
    ("/customers", {"segment": "dealer"}),
    ("/leads", {"status": "lost"}),
    ("/visits", {"status": "completed"}),
    ("/payments", {"status": "collected"}),
    ("/expenses", {"status": "approved"}),
    ("/complaints", {"status": "closed"}),
    ("/invoices", {"from": str(MONTH_START), "to": str(MONTH_END)}),
]


@pytest.mark.asyncio
async def test_filters_and_scope_keep_pages_whole(client: AsyncClient, data: dict) -> None:
    for path, status in FILTERS:
        await _check_filter(client, data, path, status)


async def _check_filter(client: AsyncClient, data: dict, path: str, status: dict) -> None:
    per_four = 2 if path == "/invoices" else 1  # half of the invoices, a quarter of the rest
    assert len(await _pages(client, data["asha"], path)) == 40
    assert len(await _pages(client, data["asha"], path, **status)) == 10 * per_four
    # The supervisor sees team one only, whatever is filtered or searched.
    assert len(await _pages(client, data["sup"], path)) == 40
    assert len(await _pages(client, data["sup"], path, **status)) == 10 * per_four
    assert len(await _pages(client, data["admin"], path)) == 45


# path, search, how many Asha finds, how many the administrator finds
SEARCHES = [
    ("/customers", "mills", 20, 23),
    ("/customers", "98", 40, 45),
    ("/leads", "PROSPECT mills", 20, 23),
    ("/visits", "demo", 20, 23),
    ("/visits", "traders", 20, 22),
    ("/visits", "bina", 0, 5),
    ("/invoices", "inv-a", 40, 40),
    ("/invoices", " mills ", 20, 23),
    ("/payments", "INV-A-01", 10, 10),
    ("/payments", "mills", 20, 23),
    ("/expenses", "diesel", 20, 23),
    ("/expenses", "bina", 0, 5),
    ("/complaints", "cmp-a-00", 10, 10),
    ("/complaints", "traders", 20, 22),
    # LIKE wildcards are ordinary characters in a search.
    ("/customers", "%", 40, 45),
    ("/customers", "_", 0, 0),
    ("/complaints", "BATCH_00", 10, 15),
    ("/leads", "%", 0, 0),
    ("/customers", "   ", 40, 45),
]


@pytest.mark.asyncio
async def test_search_is_paged_and_scoped(client: AsyncClient, data: dict) -> None:
    for path, search, asha, admin in SEARCHES:
        found = len(await _pages(client, data["asha"], path, search=search))
        assert (path, search, found) == (path, search, asha)
        found = len(await _pages(client, data["admin"], path, search=search))
        assert (path, search, found) == (path, search, admin)


@pytest.mark.asyncio
async def test_filter_and_search_combine(client: AsyncClient, data: dict) -> None:
    h = data["asha"]
    rows = await _pages(client, h, "/visits", search="mills", status="pending")
    assert len(rows) == 10
    rows = await _pages(client, h, "/visits", visit_date=str(business_today()), search="traders")
    assert len(rows) == 20
    # Overdue is worked out from the due date; stored statuses stay "pending".
    rows = await _pages(client, h, "/payments", status="overdue")
    assert len(rows) == 10
    assert all(r["due_date"] < str(business_today()) for r in rows)
    assert len(await _pages(client, h, "/payments", status="overdue", search="traders")) == 0


@pytest.mark.asyncio
async def test_teams_users_targets_and_duplicates_are_paged(
    client: AsyncClient, db_session: AsyncSession, data: dict
) -> None:
    s, admin = db_session, data["admin"]
    start, end = period_bounds("month", business_today())
    teams = [await make_team(s, f"Region {i:02d}") for i in range(20)]
    asha_id = (await client.get(f"{API}/auth/me", headers=data["asha"])).json()["data"]["id"]
    owners = [("team", t.id) for t in teams] + [("user", asha_id)]
    for kind, owner_id in owners:
        user = await s.get(User, UUID(str(owner_id))) if kind == "user" else None
        s.add(
            SalesTarget(
                period_type="month",
                period_start=start,
                period_end=end,
                metric="visits",
                target_value=Decimal("10"),
                owner_key=f"{kind}:{owner_id}",
                user_id=user.id if user else None,
                team_id=None if user else owner_id,
            )
        )
    for i in range(17):
        for name in ("First", "Second"):
            s.add(
                Customer(
                    company_name=f"{name} {i}",
                    contact_person="Contact",
                    mobile=f"9700000{i:03d}",
                    normalized_mobile=f"9700000{i:03d}",
                    segment=CustomerSegment.DEALER,
                    location="Road",
                    city=f"City {name} {i}",
                )
            )
    await s.commit()

    assert len(await _pages(client, admin, "/teams")) == 22
    assert len(await _pages(client, admin, "/teams", search="region 1")) == 10
    found = await _pages(client, admin, "/teams", search="sunil")
    assert [t["name"] for t in found] == ["Team One"]
    assert len(await _pages(client, admin, "/users", search="@pg.com")) == 4

    targets = await _pages(client, admin, "/targets")
    assert [t["owner_type"] for t in targets] == ["team"] * 20 + ["user"]
    assert [t["owner_name"] for t in targets[:20]] == [f"Region {i:02d}" for i in range(20)]
    assert len(await _pages(client, admin, "/targets", kind="team")) == 20
    assert len(await _pages(client, admin, "/targets", kind="individual")) == 1
    assert len(await _pages(client, data["asha"], "/targets")) == 1

    groups = await _pages(client, admin, "/customers/duplicate-groups")
    mobiles = [g["customers"][0]["mobile"] for g in groups if g["reason"] == "exact_mobile"]
    assert mobiles == sorted(mobiles) and len(set(mobiles)) == 17
