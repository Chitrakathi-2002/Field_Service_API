import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.user import Team, User, UserRole


async def _login(client: AsyncClient, email: str, password: str = "Secret123!") -> str:
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200
    return str(res.json()["data"]["access_token"])


@pytest.mark.asyncio
async def test_admin_user_and_team_management(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    admin_token = await _login(client, "admin@example.com")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Create a new supervisor
    sup_res = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "name": "Supervisor Two",
            "email": "sup2@example.com",
            "mobile": "9111111111",
            "password": "Password123!",
            "role": "sales_supervisor",
        },
    )
    assert sup_res.status_code == 201
    sup2_id = sup_res.json()["data"]["id"]

    # Create Team Beta with Supervisor Two
    team_res = await client.post(
        "/api/v1/teams",
        headers=headers,
        json={"name": "Beta Team", "supervisor_id": sup2_id},
    )
    assert team_res.status_code == 201
    team_id = team_res.json()["data"]["id"]

    # Create an executive and assign to Beta Team
    exec_res = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "name": "Exec Two",
            "email": "exec2@example.com",
            "mobile": "9111111112",
            "password": "Password123!",
            "role": "field_sales_executive",
        },
    )
    assert exec_res.status_code == 201
    exec2_id = exec_res.json()["data"]["id"]

    assign_res = await client.post(
        f"/api/v1/teams/{team_id}/members",
        headers=headers,
        json={"user_id": exec2_id},
    )
    assert assign_res.status_code == 200
    assert assign_res.json()["data"]["team_id"] == team_id


@pytest.mark.asyncio
async def test_rbac_blocks_non_admins_from_admin_endpoints(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    sup_token = await _login(client, "supervisor@example.com")
    exec_token = await _login(client, "exec@example.com")

    for token in (sup_token, exec_token):
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/v1/users", headers=headers)).status_code == 403
        assert (
            await client.post(
                "/api/v1/teams",
                headers=headers,
                json={"name": "Unauthorized Team"},
            )
        ).status_code == 403


@pytest.mark.asyncio
async def test_supervisor_team_isolation_prevents_idor(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    # Seed a second team + supervisor B directly
    team_b = Team(name="Team Bravo")
    db_session.add(team_b)
    await db_session.flush()

    sup_b = User(
        name="Supervisor Bravo",
        email="supb@example.com",
        mobile="9222222222",
        password_hash=hash_password("Secret123!"),
        role=UserRole.SALES_SUPERVISOR,
        team_id=team_b.id,
        is_active=True,
    )
    db_session.add(sup_b)
    await db_session.flush()
    team_b.supervisor_id = sup_b.id
    await db_session.commit()

    sup_a_token = await _login(client, "supervisor@example.com")
    headers_a = {"Authorization": f"Bearer {sup_a_token}"}

    # Supervisor A can access their own team
    my_team_res = await client.get("/api/v1/teams/my-team", headers=headers_a)
    assert my_team_res.status_code == 200
    assert my_team_res.json()["data"]["name"] == "Alpha Team"

    # Supervisor A CANNOT access Team Bravo (IDOR blocked)
    other_team_res = await client.get(f"/api/v1/teams/{team_b.id}", headers=headers_a)
    assert other_team_res.status_code == 403
    assert other_team_res.json()["error"]["code"] == "TEAM_ISOLATION_DENIED"


@pytest.mark.asyncio
async def test_profile_update_cannot_escalate_role_and_dashboards_work(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    exec_token = await _login(client, "exec@example.com")
    headers = {"Authorization": f"Bearer {exec_token}"}

    # Attempt to send role in PATCH /auth/me (ignored by schema, role stays executive)
    patch_res = await client.patch(
        "/api/v1/auth/me",
        headers=headers,
        json={
            "name": "Updated Exec",
            "mobile": "9000000099",
            "region": "West",
            "role": "sales_administrator",
        },
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["data"]["name"] == "Updated Exec"
    assert patch_res.json()["data"]["role"] == "field_sales_executive"

    # Dashboard returns role-specific scope
    dash_res = await client.get("/api/v1/dashboard", headers=headers)
    assert dash_res.status_code == 200
    assert dash_res.json()["data"]["role"] == "field_sales_executive"
