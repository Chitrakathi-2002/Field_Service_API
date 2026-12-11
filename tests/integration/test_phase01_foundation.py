from httpx import AsyncClient

from app.models.user import User


async def _login(client: AsyncClient, email: str, password: str = "Secret123!") -> str:
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["data"]["access_token"]


async def test_public_registration_roles_and_restrictions(client: AsyncClient) -> None:
    # Sales Supervisor can register
    sup_res = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "New Supervisor",
            "email": "newsup@example.com",
            "mobile_number": "9111111111",
            "password": "Password1",
            "confirm_password": "Password1",
            "role": "SALES_SUPERVISOR",
        },
    )
    assert sup_res.status_code == 201
    assert sup_res.json()["data"]["role"] == "SALES_SUPERVISOR"

    # Field Sales Executive can register
    exe_res = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "New Executive",
            "email": "newexec@example.com",
            "mobile_number": "9222222222",
            "password": "Password1",
            "confirm_password": "Password1",
            "role": "FIELD_SALES_EXECUTIVE",
        },
    )
    assert exe_res.status_code == 201
    assert exe_res.json()["data"]["role"] == "FIELD_SALES_EXECUTIVE"

    # Public registration CANNOT create Sales Administrator
    admin_res = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Fake Admin",
            "email": "fakeadmin@example.com",
            "mobile_number": "9333333333",
            "password": "Password1",
            "confirm_password": "Password1",
            "role": "SALES_ADMINISTRATOR",
        },
    )
    assert admin_res.status_code == 422

    # Duplicate email & mobile rejected
    dup_email = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Dup Email",
            "email": "newexec@example.com",
            "mobile_number": "9444444444",
            "password": "Password1",
            "confirm_password": "Password1",
            "role": "FIELD_SALES_EXECUTIVE",
        },
    )
    assert dup_email.status_code == 409

    dup_mobile = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Dup Mobile",
            "email": "unique@example.com",
            "mobile_number": "9222222222",
            "password": "Password1",
            "confirm_password": "Password1",
            "role": "FIELD_SALES_EXECUTIVE",
        },
    )
    assert dup_mobile.status_code == 409


async def test_unauthenticated_and_invalid_login_rejected(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    # Unauthenticated access rejected
    for path in (
        "/api/v1/auth/me",
        "/api/v1/dashboard/admin",
        "/api/v1/dashboard/supervisor",
        "/api/v1/dashboard/executive",
        "/api/v1/admin/supervisors",
        "/api/v1/supervisor/my-team",
        "/api/v1/customers/my",
    ):
        res = await client.get(path)
        assert res.status_code == 401, f"Expected 401 for {path}, got {res.status_code}"

    # Invalid login rejected
    bad = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "WrongPassword1"},
    )
    assert bad.status_code == 401

    # Inactive user login rejected
    inactive = await client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@example.com", "password": "Secret123!"},
    )
    assert inactive.status_code == 403


async def test_rbac_enforcement_across_roles(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    sup_token = await _login(client, "sup_a@example.com")
    exec_token = await _login(client, "exec1@example.com")

    # Supervisor cannot access Admin endpoints or Executive customer creation
    assert (
        await client.get(
            "/api/v1/dashboard/admin", headers={"Authorization": f"Bearer {sup_token}"}
        )
    ).status_code == 403
    assert (
        await client.get(
            "/api/v1/admin/supervisors", headers={"Authorization": f"Bearer {sup_token}"}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/v1/customers",
            headers={"Authorization": f"Bearer {sup_token}"},
            json={"customer_name": "Test", "mobile_number": "9888888888"},
        )
    ).status_code == 403

    # Executive cannot access Admin or Supervisor endpoints
    assert (
        await client.get(
            "/api/v1/dashboard/admin", headers={"Authorization": f"Bearer {exec_token}"}
        )
    ).status_code == 403
    assert (
        await client.get(
            "/api/v1/supervisor/my-team", headers={"Authorization": f"Bearer {exec_token}"}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/v1/admin/assignments",
            headers={"Authorization": f"Bearer {exec_token}"},
            json={
                "executive_id": str(seeded_users["executive_1"].id),
                "supervisor_id": str(seeded_users["supervisor_a"].id),
            },
        )
    ).status_code == 403


async def test_assignments_team_isolation_and_customer_counts(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    admin_token = await _login(client, "admin@example.com")
    sup_a_token = await _login(client, "sup_a@example.com")
    sup_b_token = await _login(client, "sup_b@example.com")
    exec1_token = await _login(client, "exec1@example.com")
    exec2_token = await _login(client, "exec2@example.com")

    # Initial Admin dashboard: 2 supervisors, 3 executives (exec1, exec2, inactive), 0 assigned
    dash0 = await client.get(
        "/api/v1/dashboard/admin", headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert dash0.status_code == 200
    assert dash0.json()["data"]["total_supervisors"] == 2
    assert dash0.json()["data"]["total_executives"] == 3
    assert dash0.json()["data"]["assigned_executives"] == 0
    assert dash0.json()["data"]["unassigned_executives"] == 3

    # Admin assigns exec1 to supervisor_a
    assign1 = await client.post(
        "/api/v1/admin/assignments",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "executive_id": str(seeded_users["executive_1"].id),
            "supervisor_id": str(seeded_users["supervisor_a"].id),
        },
    )
    assert assign1.status_code == 200
    assert assign1.json()["data"]["assignment_status"] == "ACTIVE"

    # Duplicate active assignment to same supervisor is prevented
    dup_assign = await client.post(
        "/api/v1/admin/assignments",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "executive_id": str(seeded_users["executive_1"].id),
            "supervisor_id": str(seeded_users["supervisor_a"].id),
        },
    )
    assert dup_assign.status_code == 409

    # Supervisor A sees exec1; Supervisor B does NOT see exec1
    team_a = await client.get(
        "/api/v1/supervisor/my-team", headers={"Authorization": f"Bearer {sup_a_token}"}
    )
    assert len(team_a.json()["data"]) == 1
    assert team_a.json()["data"][0]["id"] == str(seeded_users["executive_1"].id)

    team_b = await client.get(
        "/api/v1/supervisor/my-team", headers={"Authorization": f"Bearer {sup_b_token}"}
    )
    assert len(team_b.json()["data"]) == 0

    # Executive 1 adds a customer -> attributed to exec1 and supervisor_a
    cust_res = await client.post(
        "/api/v1/customers",
        headers={"Authorization": f"Bearer {exec1_token}"},
        json={
            "customer_name": "Apex Textiles",
            "mobile_number": "9876543210",
            "email": "apex@textiles.com",
            "address": "12 Industrial Area",
        },
    )
    assert cust_res.status_code == 201
    assert cust_res.json()["data"]["created_by_executive_id"] == str(seeded_users["executive_1"].id)
    assert cust_res.json()["data"]["supervisor_id"] == str(seeded_users["supervisor_a"].id)

    # Executive 2 sees 0 customers (strict ownership isolation)
    exec2_custs = await client.get(
        "/api/v1/customers/my", headers={"Authorization": f"Bearer {exec2_token}"}
    )
    assert exec2_custs.status_code == 200
    assert exec2_custs.json()["meta"]["total"] == 0

    # Customer counts across Admin, Supervisor A, Supervisor B, Executive 1
    admin_dash = (
        await client.get(
            "/api/v1/dashboard/admin", headers={"Authorization": f"Bearer {admin_token}"}
        )
    ).json()["data"]
    assert admin_dash["total_customers"] == 1
    assert admin_dash["assigned_executives"] == 1

    sup_a_dash = (
        await client.get(
            "/api/v1/dashboard/supervisor", headers={"Authorization": f"Bearer {sup_a_token}"}
        )
    ).json()["data"]
    assert sup_a_dash["total_assigned_executives"] == 1
    assert sup_a_dash["total_team_customers"] == 1

    sup_b_dash = (
        await client.get(
            "/api/v1/dashboard/supervisor", headers={"Authorization": f"Bearer {sup_b_token}"}
        )
    ).json()["data"]
    assert sup_b_dash["total_assigned_executives"] == 0
    assert sup_b_dash["total_team_customers"] == 0

    exec1_dash = (
        await client.get(
            "/api/v1/dashboard/executive", headers={"Authorization": f"Bearer {exec1_token}"}
        )
    ).json()["data"]
    assert exec1_dash["my_total_customers"] == 1
    assert exec1_dash["assigned_supervisor"]["id"] == str(seeded_users["supervisor_a"].id)

    # Admin reassigns exec1 from supervisor_a to supervisor_b
    reassign = await client.post(
        "/api/v1/admin/assignments",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "executive_id": str(seeded_users["executive_1"].id),
            "supervisor_id": str(seeded_users["supervisor_b"].id),
        },
    )
    assert reassign.status_code == 200
    assert (
        len(
            (
                await client.get(
                    "/api/v1/supervisor/my-team", headers={"Authorization": f"Bearer {sup_a_token}"}
                )
            ).json()["data"]
        )
        == 0
    )
    assert (
        len(
            (
                await client.get(
                    "/api/v1/supervisor/my-team", headers={"Authorization": f"Bearer {sup_b_token}"}
                )
            ).json()["data"]
        )
        == 1
    )
