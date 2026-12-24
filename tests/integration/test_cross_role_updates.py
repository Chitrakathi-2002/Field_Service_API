"""What one role changes must reach the other roles: in their lists and in their inbox."""

from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.models.billing import Payment
from app.models.customer import Product, ProductCategory
from app.models.user import UserRole
from app.services.calendar_service import period_bounds
from app.services.notification_rules import invoice_overdue
from tests.integration.helpers import auth_headers, create_customer, make_team, make_user

API = "/api/v1"


@pytest_asyncio.fixture
async def org(client: AsyncClient, db_session: AsyncSession) -> dict:
    """One admin; team Alpha (supervisor sam, executives asha and ravi); team Beta (sup bina)."""
    users = {
        "admin": await make_user(
            db_session, email="admin@x.com", mobile="9000000001", role=UserRole.SALES_ADMINISTRATOR
        )
    }
    teams = {}
    for i, (team, sup) in enumerate((("Alpha", "sam"), ("Beta", "bina"))):
        users[sup] = await make_user(
            db_session,
            email=f"{sup}@x.com",
            mobile=f"900000001{i}",
            role=UserRole.SALES_SUPERVISOR,
        )
        teams[team] = await make_team(db_session, team, users[sup])
        users[sup].team_id = teams[team].id
    for i, name in enumerate(("asha", "ravi")):
        users[name] = await make_user(
            db_session,
            email=f"{name}@x.com",
            mobile=f"900000002{i}",
            role=UserRole.FIELD_SALES_EXECUTIVE,
            team=teams["Alpha"],
        )
    db_session.add(
        Product(
            sku="THR-1",
            name="Thread",
            category=ProductCategory.POLYESTER,
            unit="cone",
            rate=Decimal("100"),
        )
    )
    await db_session.commit()
    headers = {name: await auth_headers(client, u.email) for name, u in users.items()}
    return {"users": users, "teams": teams, "headers": headers}


async def _rows(client: AsyncClient, headers: dict, path: str, **params) -> list[dict]:
    res = await client.get(f"{API}{path}", headers=headers, params=params)
    assert res.status_code == 200, res.text
    return res.json()["data"]


async def _inbox(client: AsyncClient, headers: dict) -> list[str]:
    return [n["title"] for n in await _rows(client, headers, "/notifications")]


async def _post(client: AsyncClient, headers: dict, path: str, body: dict | None = None) -> dict:
    res = await client.post(f"{API}{path}", headers=headers, json=body or {})
    assert res.status_code in (200, 201), res.text
    return res.json()["data"]


@pytest.mark.asyncio
async def test_customer_assigned_by_a_manager_reaches_the_executive(
    client: AsyncClient, org: dict
) -> None:
    h, users = org["headers"], org["users"]
    customer = await create_customer(
        client, h["admin"], "Zenith Mills", "9811100001", assigned_user_id=str(users["asha"].id)
    )
    assert customer["assigned_user_name"] == "asha"
    path = f"/customers/{customer['id']}"
    for who, sees in (("asha", True), ("sam", True), ("ravi", False), ("bina", False)):
        names = [c["company_name"] for c in await _rows(client, h[who], "/customers")]
        assert ("Zenith Mills" in names) is sees, who
    assert await _inbox(client, h["asha"]) == ["New customer: Zenith Mills"]

    # The supervisor hands it to the other executive: it moves from one list to the other.
    res = await client.patch(
        f"{API}{path}", headers=h["sam"], json={"assigned_user_id": str(users["ravi"].id)}
    )
    assert res.json()["data"]["assigned_user_name"] == "ravi"
    assert await _rows(client, h["asha"], "/customers") == []
    assert len(await _rows(client, h["ravi"], "/customers")) == 1
    assert await _inbox(client, h["ravi"]) == ["New customer: Zenith Mills"]

    # Archived by the executive, found and restored by the supervisor.
    await _post(client, h["ravi"], f"{path}/archive")
    assert await _rows(client, h["sam"], "/customers") == []
    archived = await _rows(client, h["sam"], "/customers", archived=True)
    assert [c["id"] for c in archived] == [customer["id"]]
    await _post(client, h["sam"], f"{path}/restore")
    assert len(await _rows(client, h["ravi"], "/customers")) == 1


@pytest.mark.asyncio
async def test_lead_assigned_by_a_manager_reaches_the_executive(
    client: AsyncClient, org: dict
) -> None:
    h, users = org["headers"], org["users"]
    body = {
        "company_name": "Nova Textiles",
        "contact_person": "Nita",
        "phone": "9811100002",
        "segment": "dealer",
    }
    lead = await _post(
        client, h["admin"], "/leads", {**body, "assigned_user_id": str(users["asha"].id)}
    )
    assert lead["user_name"] == "asha"
    assert len(await _rows(client, h["asha"], "/leads")) == 1
    assert len(await _rows(client, h["sam"], "/leads")) == 1
    assert await _rows(client, h["bina"], "/leads") == []
    assert await _inbox(client, h["asha"]) == ["New lead: Nova Textiles"]

    change = {"assigned_user_id": str(users["ravi"].id)}
    denied = await client.patch(f"{API}/leads/{lead['id']}", headers=h["asha"], json=change)
    assert denied.status_code == 403
    moved = await client.patch(f"{API}/leads/{lead['id']}", headers=h["sam"], json=change)
    assert moved.json()["data"]["user_name"] == "ravi"
    assert await _rows(client, h["asha"], "/leads") == []
    assert len(await _rows(client, h["ravi"], "/leads")) == 1


@pytest.mark.asyncio
async def test_records_a_manager_adds_show_up_for_the_customers_executive(
    client: AsyncClient, db_session: AsyncSession, org: dict
) -> None:
    h = org["headers"]
    customer = await create_customer(client, h["asha"], "Orbit Garments", "9811100003")
    invoice = await _post(
        client,
        h["admin"],
        "/invoices",
        {
            "customer_id": customer["id"],
            "invoice_date": business_today().isoformat(),
            "items": [{"product_sku": "THR-1", "quantity": 10}],
        },
    )
    complaint = await _post(
        client,
        h["sam"],
        "/complaints",
        {
            "customer_id": customer["id"],
            "product_sku": "THR-1",
            "batch_number": "B-1",
            "complaint_type": "oil_leakage",
            "description": "Oil marks on cones",
        },
    )
    for path in ("/invoices", "/payments", "/complaints"):
        for who, count in (("asha", 1), ("sam", 1), ("admin", 1), ("ravi", 0), ("bina", 0)):
            assert len(await _rows(client, h[who], path)) == count, (path, who)
    assert "New complaint: Orbit Garments" in await _inbox(client, h["asha"])

    # The executive works on both; the managers see the result.
    payment = (await _rows(client, h["asha"], "/payments"))[0]
    await _post(
        client, h["asha"], f"/payments/{payment['id']}/collect", {"collected_amount": "400"}
    )
    for who in ("sam", "admin"):
        row = (await _rows(client, h[who], "/payments"))[0]
        assert (row["status"], Decimal(row["collected_amount"])) == ("partial", Decimal("400"))
    ageing = await _rows(client, h["asha"], "/analytics/ageing")
    assert ageing["total_outstanding"] == 600.0

    path = f"/complaints/{complaint['id']}"
    await _post(client, h["asha"], f"{path}/comments", {"comment": "Visiting tomorrow"})
    assert "New comment: Orbit Garments" in await _inbox(client, h["sam"])
    res = await client.patch(
        f"{API}{path}/status",
        headers=h["asha"],
        json={"status": "investigating", "is_escalated": True},
    )
    assert res.status_code == 200, res.text
    assert "Complaint escalated: Orbit Garments" in await _inbox(client, h["sam"])
    denied = await client.patch(
        f"{API}{path}/status", headers=h["ravi"], json={"status": "resolved"}
    )
    assert denied.status_code == 403

    # The overdue reminder goes to the executive who looks after the customer.
    row = await db_session.get(Payment, UUID(payment["id"]))
    assert row is not None and str(row.invoice_id) == invoice["id"]
    row.due_date = business_today() - timedelta(days=1)
    await db_session.commit()
    assert await invoice_overdue(db_session) == 1
    assert "Payment overdue by 1 day" in await _inbox(client, h["asha"])


@pytest.mark.asyncio
async def test_decisions_targets_and_team_changes_are_announced(
    client: AsyncClient, org: dict
) -> None:
    h, users, teams = org["headers"], org["users"], org["teams"]
    claims = [
        await _post(
            client,
            h["asha"],
            "/expenses",
            {"category": "fuel", "amount": "500", "description": f"Trip {i}"},
        )
        for i in range(2)
    ]
    await _post(client, h["sam"], f"/expenses/{claims[0]['id']}/decide", {"approved": True})
    await _post(
        client,
        h["admin"],
        f"/expenses/{claims[1]['id']}/decide",
        {"approved": False, "rejection_reason": "No receipt"},
    )
    inbox = await _rows(client, h["asha"], "/notifications")
    assert {n["title"] for n in inbox} == {"Expense claim approved", "Expense claim rejected"}
    assert any("No receipt" in n["body"] for n in inbox)

    start, _ = period_bounds("month", business_today())
    target = await _post(
        client,
        h["sam"],
        "/targets",
        {
            "period_type": "month",
            "period_start": start.isoformat(),
            "metric": "visits",
            "target_value": "20",
            "user_id": str(users["asha"].id),
        },
    )
    await client.patch(
        f"{API}/targets/{target['id']}",
        headers=h["admin"],
        json={"target_value": "25", "reason": "New season"},
    )
    titles = await _inbox(client, h["asha"])
    assert "New target: visits" in titles and "Target changed: visits" in titles

    # Moving to another team tells the executive and the new supervisor.
    beta = teams["Beta"].id
    await _post(client, h["admin"], f"/teams/{beta}/members", {"user_id": str(users["asha"].id)})
    assert "You are now in team Beta" in await _inbox(client, h["asha"])
    assert "asha joined Beta" in await _inbox(client, h["bina"])

    # Nobody is told about their own action.
    assert "Expense claim approved" not in await _inbox(client, h["sam"])


@pytest.mark.asyncio
async def test_access_request_reaches_administrators_only(client: AsyncClient, org: dict) -> None:
    h = org["headers"]
    await client.post(
        f"{API}/auth/register",
        json={
            "name": "Neha New",
            "email": "neha@x.com",
            "mobile": "9811100009",
            "password": "Secret123!",
        },
    )
    assert await _inbox(client, h["admin"]) == ["Access request: Neha New"]
    assert await _inbox(client, h["sam"]) == []


@pytest.mark.asyncio
async def test_people_list_has_new_members_before_any_activity(
    client: AsyncClient, org: dict
) -> None:
    h = org["headers"]
    assert {p["name"] for p in await _rows(client, h["sam"], "/teams/people")} == {
        "sam",
        "asha",
        "ravi",
    }
    everyone = {p["name"] for p in await _rows(client, h["admin"], "/teams/people")}
    assert everyone == {"sam", "asha", "ravi", "bina"}
    res = await client.get(f"{API}/teams/people", headers=h["asha"])
    assert res.status_code == 403
