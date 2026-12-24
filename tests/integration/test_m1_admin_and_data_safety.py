"""M1 tests: team assignment, admin guards, customer archiving (D2), payments (D10),
pagination (D4) and business timezone (D3)."""

from datetime import date

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_day_bounds_utc
from app.models.billing import Invoice
from app.models.customer import Product, ProductCategory
from app.models.user import TeamAssignmentHistory, User, UserRole
from tests.integration.helpers import auth_headers, create_customer, make_team, make_user


async def test_last_admin_and_self_lockout_guards(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    admin_h = await auth_headers(client, "admin@example.com")
    admin_id = seeded_users["admin"].id

    res = await client.patch(
        f"/api/v1/users/{admin_id}", headers=admin_h, json={"is_active": False}
    )
    assert res.json()["error"]["code"] == "SELF_LOCKOUT_DENIED"

    # A second admin cannot remove the first if that would leave none... but can when two exist.
    second = await client.post(
        "/api/v1/users",
        headers=admin_h,
        json={
            "name": "Second Admin",
            "email": "admin2@example.com",
            "mobile": "9700000001",
            "password": "Admin2Pass",
            "role": "sales_administrator",
        },
    )
    assert second.status_code == 201
    second_h = await auth_headers(client, "admin2@example.com", "Admin2Pass")
    res = await client.patch(
        f"/api/v1/users/{admin_id}", headers=second_h, json={"role": "sales_supervisor"}
    )
    assert res.status_code == 200
    # Now admin2 is the only admin; the (demoted) first user cannot act as admin any more.
    res = await client.patch(
        f"/api/v1/users/{second.json()['data']['id']}", headers=second_h, json={"is_active": False}
    )
    assert res.json()["error"]["code"] == "SELF_LOCKOUT_DENIED"


async def test_team_membership_rules_history_and_record_transfer(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    sup_b = await make_user(
        db_session, email="supx@example.com", mobile="9700000010", role=UserRole.SALES_SUPERVISOR
    )
    team_b = await make_team(db_session, "Xray", supervisor=sup_b)
    await db_session.commit()

    admin_h = await auth_headers(client, "admin@example.com")
    exec_h = await auth_headers(client, "exec@example.com")
    cust = await create_customer(client, exec_h, "Follows Owner", "9811113333")

    # Supervisors cannot be added as plain members.
    res = await client.post(
        f"/api/v1/teams/{team_b.id}/members",
        headers=admin_h,
        json={"user_id": str(seeded_users["supervisor"].id)},
    )
    assert res.json()["error"]["code"] == "INVALID_ROLE"

    exec_id = seeded_users["executive"].id
    res = await client.post(
        f"/api/v1/teams/{team_b.id}/members", headers=admin_h, json={"user_id": str(exec_id)}
    )
    assert res.status_code == 200

    # The executive's open customer moved with them.
    sup_a_h = await auth_headers(client, "supervisor@example.com")
    sup_b_h = await auth_headers(client, sup_b.email)
    assert (await client.get(f"/api/v1/customers/{cust['id']}", headers=sup_a_h)).status_code == 403
    assert (await client.get(f"/api/v1/customers/{cust['id']}", headers=sup_b_h)).status_code == 200

    history = (
        (
            await db_session.execute(
                select(TeamAssignmentHistory).where(TeamAssignmentHistory.user_id == exec_id)
            )
        )
        .scalars()
        .all()
    )
    assert len(history) == 1 and history[0].records_transferred >= 1

    # Remove from team, and explicit null via PATCH works too.
    res = await client.delete(f"/api/v1/teams/{team_b.id}/members/{exec_id}", headers=admin_h)
    assert res.status_code == 200 and res.json()["data"]["team_id"] is None
    res = await client.patch(
        f"/api/v1/users/{exec_id}", headers=admin_h, json={"team_id": str(team_b.id)}
    )
    assert res.json()["data"]["team_id"] == str(team_b.id)
    res = await client.patch(f"/api/v1/users/{exec_id}", headers=admin_h, json={"team_id": None})
    assert res.json()["data"]["team_id"] is None


async def test_customer_delete_never_destroys_financial_records(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    """D2: deleting a customer cascaded into invoices and payments."""
    db_session.add(
        Product(sku="SKU-1", name="Widget", category=ProductCategory.OTHER, unit="pc", rate=100)
    )
    await db_session.commit()
    exec_h = await auth_headers(client, "exec@example.com")
    cust = await create_customer(client, exec_h, "Billed Co", "9811114444")
    inv = await client.post(
        "/api/v1/invoices",
        headers=exec_h,
        json={
            "customer_id": cust["id"],
            "invoice_date": "2026-12-01",
            "items": [{"product_sku": "SKU-1", "quantity": 3}],
        },
    )
    assert inv.status_code == 201

    # Executive "delete" archives.
    res = await client.delete(f"/api/v1/customers/{cust['id']}", headers=exec_h)
    assert res.json()["data"]["message"] == "Customer archived"
    listed = (await client.get("/api/v1/customers", headers=exec_h)).json()
    assert all(c["id"] != cust["id"] for c in listed["data"])
    # New activity on an archived customer is blocked.
    visit = await client.post(
        "/api/v1/visits",
        headers=exec_h,
        json={
            "customer_id": cust["id"],
            "visit_date": "2026-12-02",
            "visit_time": "10:00:00",
            "visit_purpose": "Check",
        },
    )
    assert visit.json()["error"]["code"] == "CUSTOMER_ARCHIVED"

    # Executives cannot restore; admins can.
    assert (
        await client.post(f"/api/v1/customers/{cust['id']}/restore", headers=exec_h)
    ).status_code == 403
    admin_h = await auth_headers(client, "admin@example.com")
    assert (
        await client.post(f"/api/v1/customers/{cust['id']}/restore", headers=admin_h)
    ).status_code == 200

    # Admin hard delete is refused while financial records exist.
    res = await client.delete(f"/api/v1/customers/{cust['id']}", headers=admin_h)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "CUSTOMER_HAS_RECORDS"
    count = (await db_session.execute(select(func.count(Invoice.id)))).scalar_one()
    assert count == 1

    # A customer with no financial history can be deleted by an admin.
    plain = await create_customer(client, exec_h, "Plain Co", "9811115555")
    res = await client.delete(f"/api/v1/customers/{plain['id']}", headers=admin_h)
    assert res.json()["data"]["message"] == "Customer deleted"


async def test_partial_payments_and_overpayment_rejected(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    """D10: collection ignored the amount due and could be repeated."""
    db_session.add(
        Product(sku="SKU-2", name="Gadget", category=ProductCategory.OTHER, unit="pc", rate=500)
    )
    await db_session.commit()
    exec_h = await auth_headers(client, "exec@example.com")
    cust = await create_customer(client, exec_h, "Pay Co", "9811116666")
    await client.post(
        "/api/v1/invoices",
        headers=exec_h,
        json={
            "customer_id": cust["id"],
            "invoice_date": "2026-12-01",
            "items": [{"product_sku": "SKU-2", "quantity": 2}],
        },
    )
    payment = (await client.get("/api/v1/payments", headers=exec_h)).json()["data"][0]
    url = f"/api/v1/payments/{payment['id']}/collect"

    res = await client.post(url, headers=exec_h, json={"collected_amount": "400"})
    assert res.json()["data"]["status"] == "partial"
    res = await client.post(url, headers=exec_h, json={"collected_amount": "700"})
    assert res.json()["error"]["code"] == "AMOUNT_EXCEEDS_DUE"
    res = await client.post(url, headers=exec_h, json={"collected_amount": "600"})
    assert res.json()["data"]["status"] == "collected"
    assert float(res.json()["data"]["collected_amount"]) == 1000.0
    res = await client.post(url, headers=exec_h, json={"collected_amount": "1"})
    assert res.json()["error"]["code"] == "ALREADY_PAID"


async def test_list_endpoints_paginate_beyond_fifty(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    """D4: leads were silently truncated at 50 with no paging metadata."""
    exec_h = await auth_headers(client, "exec@example.com")
    for i in range(55):
        res = await client.post(
            "/api/v1/leads",
            headers=exec_h,
            json={
                "company_name": f"Lead {i:02d}",
                "contact_person": "Someone",
                "phone": f"98{i:08d}",
                "segment": "dealer",
            },
        )
        assert res.status_code == 201
    page1 = (await client.get("/api/v1/leads?page=1&page_size=50", headers=exec_h)).json()
    page2 = (await client.get("/api/v1/leads?page=2&page_size=50", headers=exec_h)).json()
    assert page1["meta"]["total"] == 55
    assert len(page1["data"]) == 50 and len(page2["data"]) == 5


def test_business_day_is_ist_not_utc() -> None:
    """D3: 'today' must be the India day; IST midnight is 18:30 UTC the previous day."""
    start, end = business_day_bounds_utc(date(2026, 12, 22))
    assert start.isoformat() == "2026-12-21T18:30:00+00:00"
    assert end.isoformat() == "2026-12-22T18:30:00+00:00"
