"""Downloads: who may take what, totals that match the records, and files that are safe to open."""

import io
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient, Response
from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.core.config import settings
from app.models.billing import (
    ExpenseCategory,
    ExpenseClaim,
    ExpenseStatus,
    Invoice,
    InvoiceItem,
    Payment,
    PaymentStatus,
)
from app.models.customer import Customer, CustomerSegment, Product, ProductCategory
from app.models.system import AuditLog
from app.models.tracking import Attendance
from app.models.user import UserRole
from app.services import report_service
from tests.integration.helpers import auth_headers, make_team, make_user

API = "/api/v1"
FORMULA = '=HYPERLINK("http://evil.example","Click")'


@pytest_asyncio.fixture
async def world(client: AsyncClient, db_session: AsyncSession) -> dict:
    """Team One (Sunil leads; Asha) and Team Two (Bina). Asha's three invoices of 1,000 are
    overdue and part paid (400), not due, and paid. Bina has one of 5,000."""
    s = db_session
    executive = UserRole.FIELD_SALES_EXECUTIVE
    await make_user(s, email="admin@r.com", mobile="9000000001", role=UserRole.SALES_ADMINISTRATOR)
    sunil = await make_user(
        s, email="sup@r.com", mobile="9000000002", role=UserRole.SALES_SUPERVISOR, name="Sunil"
    )
    one, two = await make_team(s, "Team One", sunil), await make_team(s, "Team Two")
    asha = await make_user(
        s, email="asha@r.com", mobile="9000000003", role=executive, team=one, name="Asha"
    )
    bina = await make_user(
        s, email="bina@r.com", mobile="9000000004", role=executive, team=two, name="Bina"
    )
    s.add(
        Product(
            sku="POLY-1",
            name="Polyester",
            category=ProductCategory.POLYESTER,
            unit="cone",
            rate=Decimal("10"),
        )
    )
    await s.flush()
    today = business_today()
    invoices: dict[str, Invoice] = {}

    async def bill(number: str, user, name: str, total: str, due_in: int, received: str) -> None:
        customer = Customer(
            company_name=name,
            contact_person="Contact <b>",
            mobile=f"98{len(invoices):08d}",
            segment=CustomerSegment.DEALER,
            location="Main Road",
            city="Pune",
            assigned_user_id=user.id,
            team_id=user.team_id,
        )
        s.add(customer)
        await s.flush()
        invoice = Invoice(
            invoice_number=number,
            customer_id=customer.id,
            user_id=user.id,
            team_id=user.team_id,
            invoice_date=today,
            total_amount=Decimal(total),
            items=[
                InvoiceItem(
                    product_name="Polyester & Co <x>",
                    product_sku="POLY-1",
                    quantity=int(Decimal(total) / 10),
                    rate=Decimal("10"),
                    amount=Decimal(total),
                )
            ],
        )
        s.add(invoice)
        await s.flush()
        paid = Decimal(received)
        s.add(
            Payment(
                customer_id=customer.id,
                invoice_id=invoice.id,
                user_id=user.id,
                team_id=user.team_id,
                due_amount=Decimal(total),
                collected_amount=paid,
                payment_terms="Net 30",
                due_date=today + timedelta(days=due_in),
                status=PaymentStatus.COLLECTED
                if paid == Decimal(total)
                else PaymentStatus.PARTIAL
                if paid
                else PaymentStatus.PENDING,
            )
        )
        invoices[number] = invoice

    await bill("INV-A1", asha, FORMULA, "1000", -45, "400")
    await bill("INV-A2", asha, "Mehta & Sons", "1000", 10, "0")
    await bill("INV-A3", asha, "Paid Traders", "1000", 10, "1000")
    await bill("INV-B1", bina, "Beta Mills", "5000", -5, "0")
    for user, amount, status in (
        (asha, "250.50", ExpenseStatus.APPROVED),
        (asha, "100", ExpenseStatus.REJECTED),
        (bina, "900", ExpenseStatus.PENDING),
    ):
        s.add(
            ExpenseClaim(
                user_id=user.id,
                team_id=user.team_id,
                category=ExpenseCategory.FUEL,
                amount=Decimal(amount),
                description="Fuel " + "long note " * 400,
                status=status,
            )
        )
    await s.commit()
    return {
        "invoices": invoices,
        "asha": asha,
        "bina": bina,
        "sunil": sunil,
        "one": one,
        "two": two,
        **{n: await auth_headers(client, f"{n}@r.com") for n in ("admin", "sup")},
        "h_asha": await auth_headers(client, "asha@r.com"),
        "h_bina": await auth_headers(client, "bina@r.com"),
    }


def _utc(day: date, hour: int, minute: int) -> datetime:
    """Business time as the app stores it."""
    return datetime.combine(day, time(hour, minute), settings.tz).astimezone(UTC)


async def _get(client: AsyncClient, headers: dict, key: str, **params) -> Response:
    return await client.get(f"{API}/reports/{key}", headers=headers, params=params)


async def _sheet(client: AsyncClient, headers: dict, key: str, **params) -> list[dict]:
    """The rows of the first sheet, without the total line. Checks each total on the way."""
    res = await _get(client, headers, key, **params)
    assert res.status_code == 200, res.text
    values = list(load_workbook(io.BytesIO(res.content), data_only=True).worksheets[0].values)
    head, body = values[0], values[1:]
    if not body:
        return []
    rows, total = [dict(zip(head, r, strict=True)) for r in body[:-1]], body[-1]
    assert total[0] == "Total"
    for name, value in zip(head, total, strict=True):
        if isinstance(value, int | float):
            assert value == pytest.approx(sum(r[name] or 0 for r in rows)), name
    return rows


def _text(res: Response) -> str:
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/pdf"
    pages = PdfReader(io.BytesIO(res.content)).pages
    return " ".join(" ".join(p.extract_text() for p in pages).split())


async def test_each_role_gets_only_its_own_rows(client: AsyncClient, world: dict) -> None:
    async def numbers(who: str, key: str) -> set[str]:
        return {r["Invoice no"] for r in await _sheet(client, world[who], key)}

    assert await numbers("admin", "invoices") == {"INV-A1", "INV-A2", "INV-A3", "INV-B1"}
    assert await numbers("sup", "invoices") == {"INV-A1", "INV-A2", "INV-A3"}
    assert await numbers("h_asha", "invoices") == {"INV-A1", "INV-A2", "INV-A3"}
    assert await numbers("h_bina", "invoices") == {"INV-B1"}
    assert await numbers("admin", "outstanding") == {"INV-A1", "INV-A2", "INV-B1"}
    assert await numbers("h_bina", "outstanding") == {"INV-B1"}


async def test_an_executive_also_gets_invoices_of_customers_assigned_to_them(
    client: AsyncClient, world: dict, db_session: AsyncSession
) -> None:
    invoice = world["invoices"]["INV-B1"]
    customer = await db_session.get(Customer, invoice.customer_id)
    customer.assigned_user_id = world["asha"].id
    await db_session.commit()
    rows = await _sheet(client, world["h_asha"], "invoices")
    assert "INV-B1" in {r["Invoice no"] for r in rows}
    res = await client.get(f"{API}/invoices/{invoice.id}/pdf", headers=world["h_asha"])
    assert res.status_code == 200


@pytest.mark.parametrize("key", ["invoices", "outstanding", "expenses", "attendance"])
async def test_filters_cannot_reach_another_team_or_person(
    client: AsyncClient, world: dict, key: str
) -> None:
    for who, params, code in (
        ("sup", {"team_id": world["two"].id}, "TEAM_ISOLATION_DENIED"),
        ("sup", {"user_id": world["bina"].id}, "TEAM_ISOLATION_DENIED"),
        ("h_asha", {"user_id": world["bina"].id}, "IDOR_DENIED"),
        ("h_asha", {"team_id": world["one"].id}, "TEAM_ISOLATION_DENIED"),
    ):
        res = await _get(client, world[who], key, **params)
        assert (res.status_code, res.json()["error"]["code"]) == (403, code), (who, params)
    assert (await client.get(f"{API}/reports/{key}")).status_code == 401


async def test_supervisor_without_a_team_gets_no_invoices(
    client: AsyncClient, world: dict, db_session: AsyncSession
) -> None:
    await make_user(
        db_session, email="free@r.com", mobile="9000000009", role=UserRole.SALES_SUPERVISOR
    )
    await db_session.commit()
    headers = await auth_headers(client, "free@r.com")
    assert await _sheet(client, headers, "invoices") == []
    assert "no records" in _text(await _get(client, headers, "invoices", format="pdf"))


async def test_invoice_register_amounts_and_status(client: AsyncClient, world: dict) -> None:
    rows = {r["Invoice no"]: r for r in await _sheet(client, world["admin"], "invoices")}
    seen = {
        n: (r["Total (₹)"], r["Received (₹)"], r["Balance (₹)"], r["Status"])
        for n, r in rows.items()
    }
    assert seen == {
        "INV-A1": (1000, 400, 600, "Overdue"),
        "INV-A2": (1000, 0, 1000, "Not paid"),
        "INV-A3": (1000, 1000, 0, "Paid"),
        "INV-B1": (5000, 0, 5000, "Overdue"),
    }
    assert rows["INV-A1"]["Date"].date() == business_today()
    # The filters of the Invoices screen apply here too.
    found = await _sheet(client, world["admin"], "invoices", search="mehta")
    assert [r["Invoice no"] for r in found] == ["INV-A2"]
    team = await _sheet(client, world["admin"], "invoices", team_id=world["two"].id)
    assert [r["Invoice no"] for r in team] == ["INV-B1"]
    past = {"from": "2020-01-01", "to": "2020-12-31"}
    assert await _sheet(client, world["admin"], "invoices", **past) == []


async def test_outstanding_matches_the_ageing_chart(client: AsyncClient, world: dict) -> None:
    rows = await _sheet(client, world["admin"], "outstanding")
    assert [(r["Invoice no"], r["Days late"], r["Age"]) for r in rows] == [
        ("INV-A1", 45, "31-60 days"),
        ("INV-B1", 5, "1-30 days"),
        ("INV-A2", 0, "Not due yet"),
    ]
    chart = (await client.get(f"{API}/analytics/ageing", headers=world["admin"])).json()["data"]
    assert sum(r["Balance (₹)"] for r in rows) == chart["total_outstanding"] == 6600
    for status, expected in (("overdue", {"INV-A1", "INV-B1"}), ("partial", {"INV-A1"})):
        some = await _sheet(client, world["admin"], "outstanding", status=status)
        assert {r["Invoice no"] for r in some} == expected


async def test_expense_report(client: AsyncClient, world: dict) -> None:
    rows = await _sheet(client, world["sup"], "expenses")
    assert sorted((r["Amount (₹)"], r["Status"], r["Bill"]) for r in rows) == [
        (100, "Rejected", "No"),
        (250.5, "Approved", "No"),
    ]
    assert len(rows[0]["Description"]) > 3000  # Excel keeps the whole text
    # A very long text must not break the PDF page.
    assert "Fuel long note" in _text(await _get(client, world["sup"], "expenses", format="pdf"))
    approved = await _sheet(client, world["sup"], "expenses", status="approved")
    assert [r["Amount (₹)"] for r in approved] == [250.5]


async def test_attendance_counts_missing_days(
    client: AsyncClient, world: dict, db_session: AsyncSession
) -> None:
    asha, bina = world["asha"], world["bina"]
    monday = date(2026, 6, 1)
    for person in (asha, bina, world["sunil"]):
        person.created_at = datetime(2026, 1, 1, 6).astimezone()
    db_session.add_all(
        [
            Attendance(
                user_id=asha.id,
                team_id=asha.team_id,
                work_date=monday,
                status="present",
                check_in_at=_utc(monday, 9, 50),
                check_out_at=_utc(monday, 18, 5),
                late_minutes=20,
                worked_minutes=495,
            ),
            Attendance(
                user_id=asha.id,
                team_id=asha.team_id,
                work_date=monday + timedelta(days=1),
                status="present",
                check_in_at=_utc(monday + timedelta(days=1), 9, 20),
            ),
            Attendance(
                user_id=asha.id,
                team_id=asha.team_id,
                work_date=monday + timedelta(days=2),
                status="leave",
                note="Family function",
            ),
        ]
    )
    await db_session.commit()
    week = {"from": "2026-06-01", "to": "2026-06-07"}
    res = await _get(client, world["sup"], "attendance", **week)
    book = load_workbook(io.BytesIO(res.content), data_only=True)
    rows = list(book["Attendance"].values)
    assert [r[4] for r in rows[1:-1]] == ["Present", "No check-out", "Leave"]
    assert (rows[1][5], rows[1][6], rows[1][8]) == (time(9, 50), time(18, 5), 20)
    assert rows[1][7] == timedelta(minutes=495)
    summary = {r[0]: r[1:5] for r in list(book["Summary"].values)[2:]}
    # Working days: Monday to Saturday. Sunil never checked in and is still listed.
    assert summary == {"Asha": (2, 1, 3, 1), "Sunil": (0, 0, 6, 0)}

    own = await _get(client, world["h_bina"], "attendance", **week)
    names = {r[0] for r in load_workbook(io.BytesIO(own.content))["Summary"].values}
    assert "Bina" in names and "Asha" not in names


async def test_user_text_never_becomes_a_formula(client: AsyncClient, world: dict) -> None:
    res = await _get(client, world["admin"], "invoices")
    sheet = load_workbook(io.BytesIO(res.content)).worksheets[0]
    cell = next(c for c in sheet["C"] if c.value == FORMULA)
    assert cell.data_type == "s"


async def test_invoice_pdf(client: AsyncClient, world: dict, db_session: AsyncSession) -> None:
    company = {
        "company.name": "Shree Threads & Co",
        "company.address": "Plot 5, MIDC\nPune 411026",
        "company.gstin": "27abcde1234f1z5",
        "company.bank_details": "HDFC 0001",
    }
    saved = await client.put(f"{API}/settings", headers=world["admin"], json={"values": company})
    assert saved.status_code == 200, saved.text

    invoice = world["invoices"]["INV-A1"]
    path = f"{API}/invoices/{invoice.id}/pdf"
    for who in ("admin", "sup", "h_asha"):
        res = await client.get(path, headers=world[who])
        assert res.headers["content-disposition"] == 'attachment; filename="INV-A1.pdf"'
        text = _text(res)
    for expected in (
        "Shree Threads & Co",
        "Plot 5, MIDC",
        "GSTIN: 27ABCDE1234F1Z5",
        "INVOICE",
        "INV-A1",
        "Polyester & Co <x>",
        "₹1,000.00",
        "₹400.00",
        "₹600.00",
        "Rupees One Thousand Only",
        "HDFC 0001",
        "Prepared by Asha",
    ):
        assert expected in text, expected
    assert "TAX INVOICE" not in text.upper()

    denied = await client.get(path, headers=world["h_bina"])
    assert (denied.status_code, denied.json()["error"]["code"]) == (403, "IDOR_DENIED")
    assert (await client.get(path)).status_code == 401
    missing = await client.get(f"{API}/invoices/{world['asha'].id}/pdf", headers=world["admin"])
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "INVOICE_NOT_FOUND")

    log = (
        await db_session.execute(select(AuditLog).where(AuditLog.action == "INVOICE_DOWNLOADED"))
    ).scalars()
    assert len(list(log)) == 3


async def test_every_download_is_audited(
    client: AsyncClient, world: dict, db_session: AsyncSession
) -> None:
    await _sheet(client, world["sup"], "invoices", user_id=world["asha"].id)
    entry = (
        await db_session.execute(select(AuditLog).where(AuditLog.action == "REPORT_EXPORTED"))
    ).scalar_one()
    assert (entry.entity_id, entry.actor_user_id) == ("invoices", world["sunil"].id)
    assert entry.new_values["rows"] == 3
    assert entry.new_values["user_id"] == str(world["asha"].id)


async def test_too_many_rows_is_an_error_and_never_a_cut_file(
    client: AsyncClient, world: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(report_service.MAX_ROWS, "pdf", 3)
    res = await _get(client, world["admin"], "invoices", format="pdf")
    assert (res.status_code, res.json()["error"]["code"]) == (400, "REPORT_TOO_LARGE")
    assert "Excel" in res.json()["error"]["message"]
    monkeypatch.setitem(report_service.MAX_ROWS, "pdf", 4)
    assert "INV-B1" in _text(await _get(client, world["admin"], "invoices", format="pdf"))


async def test_bad_requests(client: AsyncClient, world: dict) -> None:
    for key, params, status, code in (
        ("nope", {}, 404, "REPORT_NOT_FOUND"),
        ("invoices", {"from": "2026-05-02", "to": "2026-05-01"}, 400, "INVALID_RANGE"),
        ("invoices", {"from": "2024-01-01", "to": "2026-05-01"}, 400, "INVALID_RANGE"),
        ("expenses", {"status": "paid"}, 400, "INVALID_STATUS"),
    ):
        res = await _get(client, world["admin"], key, **params)
        assert (res.status_code, res.json()["error"]["code"]) == (status, code)
    assert (await _get(client, world["admin"], "invoices", format="docx")).status_code == 422
    # A whole financial year is allowed.
    year = {"from": "2023-04-01", "to": "2024-03-31"}
    assert (await _get(client, world["admin"], "invoices", **year)).status_code == 200


async def test_downloads_are_limited_per_person(
    client: AsyncClient, world: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_downloads_per_minute", 2)
    codes = [(await _get(client, world["sup"], "expenses")).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert (await _get(client, world["admin"], "expenses")).status_code == 200


async def test_catalogue_follows_the_role(client: AsyncClient, world: dict) -> None:
    async def listed(who: str) -> dict[str, dict]:
        res = await client.get(f"{API}/reports", headers=world[who])
        return {r["key"]: r for r in res.json()["data"]}

    everything = {"invoices", "outstanding", "expenses", "attendance"}
    admin, sup, asha = await listed("admin"), await listed("sup"), await listed("h_asha")
    assert set(admin) == set(sup) == set(asha) == everything
    flags = [(r["invoices"]["teams"], r["invoices"]["people"]) for r in (admin, sup, asha)]
    assert flags == [(True, True), (False, True), (False, False)]


async def test_company_details_are_validated(client: AsyncClient, world: dict) -> None:
    for key, value in (
        ("company.name", ""),
        ("company.gstin", "123"),
        ("company.address", "x" * 301),
        ("company.phone", 5),
    ):
        res = await client.put(
            f"{API}/settings", headers=world["admin"], json={"values": {key: value}}
        )
        assert (res.status_code, res.json()["error"]["code"]) == (400, "INVALID_SETTING"), key
