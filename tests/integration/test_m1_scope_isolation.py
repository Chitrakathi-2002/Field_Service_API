"""M1 regression tests for row-level visibility (defects D1, D5, D6)."""

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole
from tests.integration.helpers import auth_headers, create_customer, make_team, make_user


async def test_unassigned_supervisor_sees_no_records(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    """D1: a supervisor with no team used to match every record whose team_id IS NULL."""
    # An executive with no team creates a customer and a lead (team_id = NULL).
    loner = await make_user(
        db_session,
        email="loner@example.com",
        mobile="9500000001",
        role=UserRole.FIELD_SALES_EXECUTIVE,
    )
    await make_user(
        db_session,
        email="nosup@example.com",
        mobile="9500000002",
        role=UserRole.SALES_SUPERVISOR,
    )
    await db_session.commit()
    loner_h = await auth_headers(client, loner.email)
    await create_customer(client, loner_h, "Teamless Traders", "9811111111")
    lead = await client.post(
        "/api/v1/leads",
        headers=loner_h,
        json={
            "company_name": "Teamless Lead",
            "contact_person": "Amit",
            "phone": "9822222222",
            "segment": "dealer",
        },
    )
    assert lead.status_code == 201

    sup_h = await auth_headers(client, "nosup@example.com")
    customers = await client.get("/api/v1/customers", headers=sup_h)
    assert customers.status_code == 200
    assert customers.json()["meta"]["total"] == 0
    leads = await client.get("/api/v1/leads", headers=sup_h)
    assert leads.json()["data"] == []
    dash = (await client.get("/api/v1/dashboard", headers=sup_h)).json()["data"]
    metrics = {m["key"]: m["value"] for m in dash["metrics"]}
    assert metrics["team_customers"] == "0"
    assert metrics["active_leads"] == "0"
    assert dash["scope_label"] == "Unassigned Team"


async def test_supervisor_of_two_teams_sees_both_and_nothing_else(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    sup = await make_user(
        db_session,
        email="multi@example.com",
        mobile="9500000010",
        role=UserRole.SALES_SUPERVISOR,
    )
    north = await make_team(db_session, "North", supervisor=sup)
    south = await make_team(db_session, "South", supervisor=sup)
    other = await make_team(db_session, "Other")
    e1 = await make_user(
        db_session,
        email="n1@example.com",
        mobile="9500000011",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=north,
    )
    e2 = await make_user(
        db_session,
        email="s1@example.com",
        mobile="9500000012",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=south,
    )
    e3 = await make_user(
        db_session,
        email="o1@example.com",
        mobile="9500000013",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=other,
    )
    # The supervisor's home team points at a team that names nobody as supervisor: must not leak.
    sup.team_id = other.id
    other.supervisor_id = seeded_users["supervisor"].id
    await db_session.commit()

    for i, ex in enumerate((e1, e2, e3)):
        headers = await auth_headers(client, ex.email)
        await create_customer(client, headers, f"Cust {i}", f"98000000{i}0")

    sup_h = await auth_headers(client, sup.email)
    res = await client.get("/api/v1/customers", headers=sup_h)
    names = sorted(c["company_name"] for c in res.json()["data"])
    assert names == ["Cust 0", "Cust 1"]

    teams = (await client.get("/api/v1/teams/my-teams", headers=sup_h)).json()["data"]
    assert sorted(t["name"] for t in teams) == ["North", "South"]
    assert (await client.get(f"/api/v1/teams/{other.id}", headers=sup_h)).status_code == 403


async def test_follow_up_cannot_be_assigned_outside_scope(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    """D5: assigned_to_user_id was accepted for any user id."""
    team_b = await make_team(db_session, "Bravo")
    outsider = await make_user(
        db_session,
        email="out@example.com",
        mobile="9500000020",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=team_b,
    )
    await db_session.commit()

    exec_h = await auth_headers(client, "exec@example.com")
    cust = await create_customer(client, exec_h, "Scope Co", "9811110000")
    body = {
        "customer_id": cust["id"],
        "follow_up_type": "call",
        "scheduled_date": "2027-01-05",
        "scheduled_time": "10:00:00",
        "objective": "Discuss order",
    }
    res = await client.post(
        "/api/v1/follow-ups", headers=exec_h, json={**body, "assigned_to_user_id": str(outsider.id)}
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "ASSIGNEE_OUT_OF_SCOPE"

    # A supervisor may assign to an executive in their own team, and that executive sees it.
    sup_h = await auth_headers(client, "supervisor@example.com")
    res = await client.post(
        "/api/v1/follow-ups",
        headers=sup_h,
        json={**body, "assigned_to_user_id": str(seeded_users["executive"].id)},
    )
    assert res.status_code == 201
    mine = (await client.get("/api/v1/follow-ups", headers=exec_h)).json()
    assert mine["meta"]["total"] == 1


async def test_admin_reassigning_customer_moves_it_to_new_owners_team(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    """D6: reassignment used to leave team_id behind, so the old team kept seeing it."""
    sup_b = await make_user(
        db_session, email="supb2@example.com", mobile="9500000030", role=UserRole.SALES_SUPERVISOR
    )
    team_b = await make_team(db_session, "Bravo Two", supervisor=sup_b)
    exec_b = await make_user(
        db_session,
        email="execb2@example.com",
        mobile="9500000031",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=team_b,
    )
    await db_session.commit()

    exec_h = await auth_headers(client, "exec@example.com")
    cust = await create_customer(client, exec_h, "Moving Co", "9811112222")

    admin_h = await auth_headers(client, "admin@example.com")
    res = await client.patch(
        f"/api/v1/customers/{cust['id']}",
        headers=admin_h,
        json={"assigned_user_id": str(exec_b.id)},
    )
    assert res.status_code == 200
    assert res.json()["data"]["team_id"] == str(team_b.id)

    sup_a_h = await auth_headers(client, "supervisor@example.com")
    assert (await client.get(f"/api/v1/customers/{cust['id']}", headers=sup_a_h)).status_code == 403
    sup_b_h = await auth_headers(client, sup_b.email)
    assert (await client.get(f"/api/v1/customers/{cust['id']}", headers=sup_b_h)).status_code == 200

    # An executive may not reassign.
    exec_b_h = await auth_headers(client, exec_b.email)
    res = await client.patch(
        f"/api/v1/customers/{cust['id']}",
        headers=exec_b_h,
        json={"assigned_user_id": str(seeded_users["executive"].id)},
    )
    assert res.status_code == 403
