import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer, CustomerSegment, Product, ProductCategory
from app.models.user import User


async def _login(client: AsyncClient, email: str) -> str:
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": "Secret123!"})
    assert res.status_code == 200
    return str(res.json()["data"]["access_token"])


@pytest.mark.asyncio
async def test_invoice_auto_payment_and_collection(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    exec_user = seeded_users["executive"]
    db_session.add(
        Product(
            sku="POLY-001",
            name="Polyester Thread Red",
            category=ProductCategory.POLYESTER,
            unit="cone",
            rate=120.00,
        )
    )
    customer = Customer(
        company_name="Apex Garments",
        contact_person="Rajesh",
        mobile="9800000001",
        segment=CustomerSegment.GARMENT,
        location="MIDC",
        city="Pune",
        team_id=exec_user.team_id,
        assigned_user_id=exec_user.id,
    )
    db_session.add(customer)
    await db_session.commit()

    exec_token = await _login(client, "exec@example.com")
    headers = {"Authorization": f"Bearer {exec_token}"}

    inv_res = await client.post(
        "/api/v1/invoices",
        headers=headers,
        json={
            "customer_id": str(customer.id),
            "invoice_date": "2026-12-10",
            "items": [{"product_sku": "POLY-001", "quantity": 10}],
        },
    )
    assert inv_res.status_code == 201
    assert float(inv_res.json()["data"]["total_amount"]) == 1200.0

    # Auto-created payment should appear
    pay_list = await client.get("/api/v1/payments?status=pending", headers=headers)
    assert pay_list.status_code == 200
    assert len(pay_list.json()["data"]) == 1
    payment_id = pay_list.json()["data"][0]["id"]

    collect_res = await client.post(
        f"/api/v1/payments/{payment_id}/collect",
        headers=headers,
        json={"collected_amount": 1200.0},
    )
    assert collect_res.status_code == 200
    assert collect_res.json()["data"]["status"] == "collected"

    # Lists carry names for display, and what is still to collect comes before what is not
    second = await client.post(
        "/api/v1/invoices",
        headers=headers,
        json={
            "customer_id": str(customer.id),
            "invoice_date": "2030-01-01",
            "items": [{"product_sku": "POLY-001", "quantity": 1}],
        },
    )
    assert second.status_code == 201
    payments = (await client.get("/api/v1/payments", headers=headers)).json()["data"]
    assert [p["status"] for p in payments] == ["pending", "collected"]
    assert payments[0]["customer_name"] == customer.company_name
    assert payments[0]["invoice_number"] == second.json()["data"]["invoice_number"]
    invoices = (await client.get("/api/v1/invoices", headers=headers)).json()["data"]
    assert {i["customer_name"] for i in invoices} == {customer.company_name}


@pytest.mark.asyncio
async def test_expense_approval_rbac_and_complaint_comments(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    exec_user = seeded_users["executive"]
    db_session.add(
        Product(
            sku="COTT-001",
            name="Cotton Thread Natural",
            category=ProductCategory.COTTON,
            unit="cone",
            rate=150.00,
        )
    )
    customer = Customer(
        company_name="Mehta Exports",
        contact_person="Mehta",
        mobile="9800000002",
        segment=CustomerSegment.EXPORTER,
        location="Ring Road",
        city="Surat",
        team_id=exec_user.team_id,
        assigned_user_id=exec_user.id,
    )
    db_session.add(customer)
    await db_session.commit()

    exec_token = await _login(client, "exec@example.com")
    sup_token = await _login(client, "supervisor@example.com")

    # Exec creates expense claim
    exp_res = await client.post(
        "/api/v1/expenses",
        headers={"Authorization": f"Bearer {exec_token}"},
        json={"category": "fuel", "amount": 550.0, "description": "Pune client visit fuel"},
    )
    assert exp_res.status_code == 201
    expense_id = exp_res.json()["data"]["id"]

    # Exec cannot approve own claim (403)
    assert (
        await client.post(
            f"/api/v1/expenses/{expense_id}/decide",
            headers={"Authorization": f"Bearer {exec_token}"},
            json={"approved": True},
        )
    ).status_code == 403

    # Supervisor of same team approves claim
    approve_res = await client.post(
        f"/api/v1/expenses/{expense_id}/decide",
        headers={"Authorization": f"Bearer {sup_token}"},
        json={"approved": True},
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["data"]["status"] == "approved"

    # A decided claim cannot be flipped afterwards
    again = await client.post(
        f"/api/v1/expenses/{expense_id}/decide",
        headers={"Authorization": f"Bearer {sup_token}"},
        json={"approved": False},
    )
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "ALREADY_DECIDED"

    # The approver sees who the claim belongs to
    claims = await client.get("/api/v1/expenses", headers={"Authorization": f"Bearer {sup_token}"})
    assert claims.json()["data"][0]["user_name"] == exec_user.name

    # Exec logs complaint and adds comment
    cmp_res = await client.post(
        "/api/v1/complaints",
        headers={"Authorization": f"Bearer {exec_token}"},
        json={
            "customer_id": str(customer.id),
            "product_sku": "COTT-001",
            "batch_number": "BATCH-99",
            "complaint_type": "thread_breakage",
            "description": "Thread snaps at high RPM",
        },
    )
    assert cmp_res.status_code == 201
    cmp_id = cmp_res.json()["data"]["id"]

    comment_res = await client.post(
        f"/api/v1/complaints/{cmp_id}/comments",
        headers={"Authorization": f"Bearer {sup_token}"},
        json={"comment": "Reviewing batch sample with customer"},
    )
    assert comment_res.status_code == 201
