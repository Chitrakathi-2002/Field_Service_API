import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.customer import Product, ProductCategory
from app.models.user import Team, User, UserRole


async def _login(client: AsyncClient, email: str) -> str:
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": "Secret123!"})
    assert res.status_code == 200
    return str(res.json()["data"]["access_token"])


@pytest.mark.asyncio
async def test_customer_visit_followup_lead_and_trial_flow(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    db_session.add(
        Product(
            sku="POLY-001",
            name="Polyester Thread Red",
            category=ProductCategory.POLYESTER,
            unit="cone",
            rate=120.00,
        )
    )
    await db_session.commit()

    exec_token = await _login(client, "exec@example.com")
    headers = {"Authorization": f"Bearer {exec_token}"}

    # 1. Create Customer
    cust_res = await client.post(
        "/api/v1/customers",
        headers=headers,
        json={
            "company_name": "Sunrise Textiles",
            "contact_person": "Vikram Mehta",
            "mobile": "9811112222",
            "segment": "garment",
            "location": "MIDC Phase 2",
            "city": "Pune",
            "estimated_monthly_consumption": 250.0,
            "consumption_unit": "cone",
            "product_interest": "Embroidery Thread",
        },
    )
    assert cust_res.status_code == 201
    customer_id = cust_res.json()["data"]["id"]

    # 2. Update Customer (verifying EditCustomer persistence)
    patch_res = await client.patch(
        f"/api/v1/customers/{customer_id}",
        headers=headers,
        json={"city": "Mumbai", "status": "overdue"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["data"]["city"] == "Mumbai"

    # 3. Create Visit & Update Status
    visit_res = await client.post(
        "/api/v1/visits",
        headers=headers,
        json={
            "customer_id": customer_id,
            "visit_date": "2026-12-10",
            "visit_time": "10:30:00",
            "visit_purpose": "Order Collection",
            "location_lat": 18.5204,
            "location_lng": 73.8567,
            "order_expected": True,
        },
    )
    assert visit_res.status_code == 201
    visit_id = visit_res.json()["data"]["id"]

    v_patch = await client.patch(
        f"/api/v1/visits/{visit_id}/status",
        headers=headers,
        json={"status": "completed", "discussion_summary": "Confirmed 50 boxes"},
    )
    assert v_patch.status_code == 200
    assert v_patch.json()["data"]["status"] == "completed"

    # 4. Schedule Follow-up
    fu_res = await client.post(
        "/api/v1/follow-ups",
        headers=headers,
        json={
            "customer_id": customer_id,
            "follow_up_type": "call",
            "scheduled_date": "2026-12-12",
            "scheduled_time": "11:00:00",
            "objective": "Confirm dispatch",
        },
    )
    assert fu_res.status_code == 201

    # 5. Create Lead, Update Stage & Log Sample Trial
    lead_res = await client.post(
        "/api/v1/leads",
        headers=headers,
        json={
            "company_name": "Metro Apparels",
            "contact_person": "Suresh",
            "phone": "9822223333",
            "segment": "exporter",
            "estimated_monthly_consumption": 100.0,
            "notes": "High potential",
        },
    )
    assert lead_res.status_code == 201
    lead_id = lead_res.json()["data"]["id"]

    lead_patch = await client.patch(
        f"/api/v1/leads/{lead_id}/status",
        headers=headers,
        json={"status": "trial_running"},
    )
    assert lead_patch.status_code == 200
    assert lead_patch.json()["data"]["status"] == "trial_running"

    trial_res = await client.post(
        "/api/v1/sample-trials",
        headers=headers,
        json={
            "lead_id": lead_id,
            "product_sku": "POLY-001",
            "quantity": 5,
            "machine_rpm": 1200,
            "thread_tension": "Medium",
        },
    )
    assert trial_res.status_code == 201


@pytest.mark.asyncio
async def test_field_ops_idor_and_team_isolation(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    team_b = Team(name="Team Gamma")
    db_session.add(team_b)
    await db_session.flush()

    sup_b = User(
        name="Sup Gamma",
        email="supgamma@example.com",
        mobile="9333333331",
        password_hash=hash_password("Secret123!"),
        role=UserRole.SALES_SUPERVISOR,
        team_id=team_b.id,
        is_active=True,
    )
    exec_b = User(
        name="Exec Gamma",
        email="execgamma@example.com",
        mobile="9333333332",
        password_hash=hash_password("Secret123!"),
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team_id=team_b.id,
        is_active=True,
    )
    db_session.add_all([sup_b, exec_b])
    await db_session.commit()

    exec_a_token = await _login(client, "exec@example.com")
    exec_b_token = await _login(client, "execgamma@example.com")
    sup_a_token = await _login(client, "supervisor@example.com")

    # Exec B creates a customer in Team Gamma
    cust_res = await client.post(
        "/api/v1/customers",
        headers={"Authorization": f"Bearer {exec_b_token}"},
        json={
            "company_name": "Gamma Fashion",
            "contact_person": "Anita",
            "mobile": "9444444444",
            "segment": "d2c",
            "location": "Ring Road",
            "city": "Surat",
        },
    )
    assert cust_res.status_code == 201
    gamma_cust_id = cust_res.json()["data"]["id"]

    # Exec A cannot access Exec B's customer (IDOR blocked)
    assert (
        await client.get(
            f"/api/v1/customers/{gamma_cust_id}",
            headers={"Authorization": f"Bearer {exec_a_token}"},
        )
    ).status_code == 403

    # Supervisor A cannot access Team Gamma's customer (Team isolation blocked)
    assert (
        await client.get(
            f"/api/v1/customers/{gamma_cust_id}",
            headers={"Authorization": f"Bearer {sup_a_token}"},
        )
    ).status_code == 403
