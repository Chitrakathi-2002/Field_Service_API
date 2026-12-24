"""Behaviour that shared code must never change: endpoints with no other test, exact not-found
messages, the order of checks, what the audit trail stores and each list's default page size."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today, utcnow
from app.models.customer import Product, ProductCategory
from app.models.notification import Notification
from app.models.performance import AlertStatus, PerformanceAlert, SalesTarget
from app.models.system import AuditLog
from app.models.tracking import GeofenceEvent
from app.models.user import Territory, User, UserRole
from app.services.calendar_service import period_bounds, previous_period
from tests.integration.helpers import auth_headers, create_customer, make_team, make_user

API = "/api/v1"


@pytest.fixture
async def org(db_session: AsyncSession) -> dict:
    admin = await make_user(
        db_session, email="admin@ex.com", mobile="9200000001", role=UserRole.SALES_ADMINISTRATOR
    )
    sup = await make_user(
        db_session, email="sup@ex.com", mobile="9200000002", role=UserRole.SALES_SUPERVISOR
    )
    north = await make_team(db_session, "North", supervisor=sup)
    south = await make_team(db_session, "South")
    asha = await make_user(
        db_session,
        email="asha@ex.com",
        mobile="9200000003",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=north,
    )
    ravi = await make_user(
        db_session,
        email="ravi@ex.com",
        mobile="9200000004",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=south,
    )
    db_session.add_all(
        [
            Product(
                sku="SKU-1", name="Thread", category=list(ProductCategory)[0], unit="box", rate=100
            ),
            Territory(name="Pune", cluster="West", zone="A", region="MH"),
        ]
    )
    await db_session.commit()
    return {"admin": admin, "sup": sup, "asha": asha, "ravi": ravi, "north": north, "south": south}


@pytest.fixture
async def h(client: AsyncClient, org: dict) -> dict[str, dict]:
    return {k: await auth_headers(client, f"{k}@ex.com") for k in ("admin", "sup", "asha", "ravi")}


def _error(res) -> tuple[int, str, str]:
    error = res.json()["error"]
    return res.status_code, error["code"], error["message"]


async def _audit(session: AsyncSession, action: str) -> AuditLog:
    rows = await session.execute(select(AuditLog).where(AuditLog.action == action))
    return rows.scalars().one()


# ------------------------------------------------------------------ endpoints without a test
async def test_products_territories_and_sample_trials(client: AsyncClient, h: dict) -> None:
    products = await client.get(f"{API}/products", headers=h["asha"])
    assert [p["sku"] for p in products.json()["data"]] == ["SKU-1"]
    territories = await client.get(f"{API}/teams/territories", headers=h["asha"])
    assert [t["name"] for t in territories.json()["data"]] == ["Pune"]

    customer = await create_customer(client, h["asha"], "Trial Shop", "9811100001")
    trial = {"customer_id": customer["id"], "product_sku": "SKU-1", "quantity": 2}
    created = await client.post(f"{API}/sample-trials", headers=h["asha"], json=trial)
    assert created.status_code == 201, created.text
    mine = (await client.get(f"{API}/sample-trials", headers=h["asha"])).json()
    assert [t["id"] for t in mine["data"]] == [created.json()["data"]["id"]]
    assert mine["meta"] == {"page": 1, "page_size": 50, "total": 1}
    others = (await client.get(f"{API}/sample-trials", headers=h["ravi"])).json()
    assert others["meta"]["total"] == 0


async def test_team_detail_and_update(
    client: AsyncClient, h: dict, org: dict, db_session: AsyncSession
) -> None:
    north, south = f"{API}/teams/{org['north'].id}", f"{API}/teams/{org['south'].id}"
    seen = (await client.get(north, headers=h["sup"])).json()["data"]
    assert (seen["name"], seen["member_count"]) == ("North", 1)
    assert [m["name"] for m in seen["members"]] == ["asha"]
    assert _error(await client.get(south, headers=h["sup"])) == (
        403,
        "TEAM_ISOLATION_DENIED",
        "You can only access your own assigned team",
    )

    headers = {**h["admin"], "X-Request-ID": "guard-team"}
    renamed = await client.patch(north, headers=headers, json={"name": " North West "})
    assert renamed.json()["data"]["name"] == "North West"
    entry = await _audit(db_session, "TEAM_UPDATED")
    assert (entry.actor_user_id, entry.actor_role) == (org["admin"].id, "sales_administrator")
    assert (entry.ip_address, entry.request_id) == ("127.0.0.1", "guard-team")
    assert entry.old_values == {"name": "North", "supervisor_id": str(org["sup"].id)}
    assert entry.new_values == {"name": "North West", "supervisor_id": str(org["sup"].id)}
    taken = await client.patch(north, headers=h["admin"], json={"name": "South"})
    assert _error(taken) == (409, "TEAM_EXISTS", "Team name already exists")


async def test_get_user(client: AsyncClient, h: dict, org: dict) -> None:
    path = f"{API}/users/{org['asha'].id}"
    assert (await client.get(path, headers=h["admin"])).json()["data"]["email"] == "asha@ex.com"
    assert (await client.get(path, headers=h["sup"])).status_code == 403


async def test_attendance_list_and_geofence_reads(
    client: AsyncClient, h: dict, org: dict, db_session: AsyncSession
) -> None:
    spot = {"latitude": 18.52, "longitude": 73.85}
    customer = await create_customer(client, h["asha"], "Mapped Shop", "9811100002", **spot)
    await client.post(f"{API}/attendance/check-in", headers=h["asha"], json={})
    own = (await client.get(f"{API}/attendance", headers=h["asha"])).json()["data"]
    assert [a["user_id"] for a in own] == [str(org["asha"].id)]
    assert len((await client.get(f"{API}/attendance", headers=h["sup"])).json()["data"]) == 1
    assert (await client.get(f"{API}/attendance", headers=h["ravi"])).json()["data"] == []
    params = {"user_id": str(org["asha"].id)}
    denied = await client.get(f"{API}/attendance", headers=h["ravi"], params=params)
    assert _error(denied)[:2] == (403, "IDOR_DENIED")

    fences = (await client.get(f"{API}/tracking/geofences", headers=h["asha"])).json()["data"]
    assert fences == [
        {
            "customer_id": customer["id"],
            "company_name": "Mapped Shop",
            "latitude": 18.52,
            "longitude": 73.85,
            "radius_m": fences[0]["radius_m"],
            "planned_today": False,
        }
    ]
    now = utcnow()
    db_session.add(
        GeofenceEvent(
            user_id=org["asha"].id,
            team_id=org["north"].id,
            customer_id=UUID(customer["id"]),
            entered_at=now,
            last_inside_at=now,
            min_distance_m=3.0,
            source="server",
        )
    )
    await db_session.commit()
    events = (await client.get(f"{API}/tracking/events", headers=h["sup"])).json()["data"]
    assert [(e["user_name"], e["customer_name"]) for e in events] == [("asha", "Mapped Shop")]
    assert (await client.get(f"{API}/tracking/events", headers=h["ravi"])).json()["data"] == []


async def test_notification_preferences_and_job_stats(client: AsyncClient, h: dict) -> None:
    path = f"{API}/notifications/preferences"
    before = (await client.get(path, headers=h["asha"])).json()["data"]
    assert before and not any(p["muted"] for p in before)
    await client.put(path, headers=h["asha"], json={"muted": {"leads": True}})
    after = (await client.get(path, headers=h["asha"])).json()["data"]
    assert [p["category"] for p in after if p["muted"]] == ["leads"]

    await client.post(f"{API}/system/jobs/test", headers=h["admin"], json={})
    stats = await client.get(f"{API}/system/jobs/stats", headers=h["admin"])
    assert stats.json()["data"]["by_status"]["queued"] == 1
    assert (await client.get(f"{API}/system/jobs/stats", headers=h["sup"])).status_code == 403


async def test_alert_list_and_acknowledge(
    client: AsyncClient, h: dict, org: dict, db_session: AsyncSession
) -> None:
    start, end = period_bounds("week", business_today())
    alert = PerformanceAlert(
        rule_key="low_visits",
        subject_user_id=org["asha"].id,
        team_id=org["north"].id,
        period_start=start,
        period_end=end,
        metric_value=1,
        threshold=60,
        message="Few visits",
        status=AlertStatus.OPEN.value,
        opened_at=utcnow(),
    )
    db_session.add(alert)
    await db_session.commit()
    path = f"{API}/alerts/{alert.id}/acknowledge"
    listed = (await client.get(f"{API}/alerts", headers=h["sup"])).json()
    assert [a["user_name"] for a in listed["data"]] == ["asha"]
    assert listed["meta"] == {"page": 1, "page_size": 50, "total": 1}
    assert _error(await client.post(path, headers=h["asha"], json={})) == (
        403,
        "ROLE_FORBIDDEN",
        "Your supervisor acknowledges alerts",
    )
    done = await client.post(path, headers=h["sup"], json={"note": " spoke to them "})
    assert (done.json()["data"]["status"], done.json()["data"]["note"]) == (
        "acknowledged",
        "spoke to them",
    )
    entry = await _audit(db_session, "ALERT_ACKNOWLEDGED")
    assert (entry.actor_user_id, entry.actor_role) == (org["sup"].id, "sales_supervisor")


async def test_copy_and_delete_targets(
    client: AsyncClient, h: dict, org: dict, db_session: AsyncSession
) -> None:
    _, this_end = period_bounds("month", business_today())
    start, _ = period_bounds("month", this_end + timedelta(days=1))
    prev_start, prev_end = previous_period("month", start)
    db_session.add(
        SalesTarget(
            period_type="month",
            period_start=prev_start,
            period_end=prev_end,
            user_id=org["asha"].id,
            owner_key=f"user:{org['asha'].id}",
            metric="visits",
            target_value=20,
            created_by=org["sup"].id,
        )
    )
    await db_session.commit()
    body = {"period_type": "month", "period_start": start.isoformat()}
    copy = f"{API}/targets/copy-previous"
    assert (await client.post(copy, headers=h["asha"], json=body)).status_code == 403
    for expected in (1, 0):  # the second run keeps the existing copy
        res = await client.post(copy, headers=h["sup"], json=body)
        assert res.json()["data"] == {"created": expected}
    params = {"period_type": "month", "period_start": start.isoformat()}
    listed = (await client.get(f"{API}/targets", headers=h["sup"], params=params)).json()["data"]
    path = f"{API}/targets/{listed[0]['id']}"
    assert (await client.delete(path, headers=h["ravi"])).status_code == 403
    deleted = await client.delete(path, headers=h["sup"])
    assert deleted.json()["data"] == {"message": "Target deleted"}


# ------------------------------------------------------------------ errors and order of checks
async def test_not_found_messages(client: AsyncClient, h: dict, org: dict) -> None:
    missing = uuid4()
    asha = str(org["asha"].id)
    today = business_today().isoformat()
    visit = {
        "customer_id": str(missing),
        "visit_date": today,
        "visit_time": "10:00",
        "visit_purpose": "Demo",
    }
    follow = {
        "follow_up_type": "call",
        "scheduled_date": today,
        "scheduled_time": "10:00",
        "objective": "Check",
    }
    lines = [{"product_sku": "NOPE", "quantity": 1}]
    invoice = {"customer_id": str(missing), "invoice_date": today, "items": lines}
    complaint = {
        "customer_id": str(missing),
        "product_sku": "SKU-1",
        "batch_number": "B-1",
        "complaint_type": "thread_breakage",
        "description": "Broken",
    }
    customer = await create_customer(client, h["asha"], "Known Shop", "9811100003")
    known = {"customer_id": customer["id"]}
    lead_status = {"status": "lost"}
    team = {"name": "Newer", "supervisor_id": str(missing)}
    cases = [
        ("GET", f"/customers/{missing}", None, "CUSTOMER_NOT_FOUND", "Customer not found"),
        ("POST", "/visits", visit, "CUSTOMER_NOT_FOUND", "Customer not found"),
        (
            "PATCH",
            f"/visits/{missing}/status",
            {"status": "completed"},
            "VISIT_NOT_FOUND",
            "Visit not found",
        ),
        (
            "POST",
            "/follow-ups",
            {**follow, "customer_id": str(missing)},
            "CUSTOMER_NOT_FOUND",
            "Customer not found",
        ),
        (
            "POST",
            "/follow-ups",
            {**follow, "lead_id": str(missing)},
            "LEAD_NOT_FOUND",
            "Lead not found",
        ),
        (
            "POST",
            "/follow-ups",
            {**follow, **known, "assigned_to_user_id": str(missing)},
            "USER_NOT_FOUND",
            "Assigned user not found",
        ),
        (
            "POST",
            f"/follow-ups/{missing}/complete",
            {},
            "FOLLOW_UP_NOT_FOUND",
            "Follow-up not found",
        ),
        ("PATCH", f"/leads/{missing}", {}, "LEAD_NOT_FOUND", "Lead not found"),
        ("PATCH", f"/leads/{missing}/status", lead_status, "LEAD_NOT_FOUND", "Lead not found"),
        ("POST", "/invoices", invoice, "CUSTOMER_NOT_FOUND", "Customer not found"),
        ("POST", "/invoices", {**invoice, **known}, "PRODUCT_NOT_FOUND", "Product NOPE not found"),
        ("POST", "/complaints", complaint, "CUSTOMER_NOT_FOUND", "Customer not found"),
        (
            "POST",
            "/complaints",
            {**complaint, **known, "product_sku": "NOPE"},
            "PRODUCT_NOT_FOUND",
            "Product SKU not found",
        ),
        (
            "PATCH",
            f"/complaints/{missing}/status",
            {"status": "resolved"},
            "COMPLAINT_NOT_FOUND",
            "Complaint not found",
        ),
        (
            "POST",
            f"/complaints/{missing}/comments",
            {"comment": "Hi"},
            "COMPLAINT_NOT_FOUND",
            "Complaint not found",
        ),
        (
            "POST",
            f"/payments/{missing}/collect",
            {"collected_amount": 1},
            "PAYMENT_NOT_FOUND",
            "Payment not found",
        ),
        (
            "POST",
            f"/expenses/{missing}/decide",
            {"approved": True},
            "EXPENSE_NOT_FOUND",
            "Expense claim not found",
        ),
        ("GET", f"/users/{missing}", None, "USER_NOT_FOUND", "User not found"),
        (
            "PATCH",
            f"/users/{asha}",
            {"team_id": str(missing)},
            "TEAM_NOT_FOUND",
            "Assigned team not found",
        ),
        ("GET", f"/teams/{missing}", None, "TEAM_NOT_FOUND", "Team not found"),
        ("PATCH", f"/teams/{missing}", {}, "TEAM_NOT_FOUND", "Team not found"),
        ("POST", "/teams", team, "USER_NOT_FOUND", "Supervisor user not found"),
        (
            "POST",
            f"/teams/{missing}/members",
            {"user_id": asha},
            "TEAM_NOT_FOUND",
            "Team not found",
        ),
        (
            "POST",
            f"/teams/{org['north'].id}/members",
            {"user_id": str(missing)},
            "USER_NOT_FOUND",
            "User not found",
        ),
        (
            "DELETE",
            f"/teams/{org['north'].id}/members/{missing}",
            None,
            "USER_NOT_FOUND",
            "User not found",
        ),
        (
            "DELETE",
            f"/teams/{org['south'].id}/members/{asha}",
            None,
            "NOT_A_MEMBER",
            "User is not an executive in this team",
        ),
        ("GET", "/teams/my-team", None, "TEAM_NOT_ASSIGNED", "No team assigned to your account"),
        (
            "PATCH",
            f"/targets/{missing}",
            {"target_value": 1},
            "TARGET_NOT_FOUND",
            "Target not found",
        ),
        ("GET", f"/targets/{missing}/revisions", None, "TARGET_NOT_FOUND", "Target not found"),
        (
            "POST",
            "/targets",
            {
                "period_type": "month",
                "metric": "visits",
                "target_value": 5,
                "period_start": business_today().replace(day=1).isoformat(),
                "team_id": str(missing),
            },
            "TEAM_NOT_FOUND",
            "Team not found",
        ),
        ("DELETE", f"/holidays/{missing}", None, "HOLIDAY_NOT_FOUND", "Holiday not found"),
        ("POST", f"/alerts/{missing}/acknowledge", {}, "ALERT_NOT_FOUND", "Alert not found"),
        (
            "POST",
            f"/notifications/{missing}/read",
            None,
            "NOTIFICATION_NOT_FOUND",
            "Notification not found",
        ),
        ("GET", f"/locations/history?user_id={missing}", None, "USER_NOT_FOUND", "User not found"),
        (
            "POST",
            f"/customers/{missing}/merge-into/{customer['id']}",
            None,
            "CUSTOMER_NOT_FOUND",
            "Customer not found",
        ),
        ("GET", f"/system/jobs/{missing}", None, "JOB_NOT_FOUND", "Job not found"),
        ("POST", "/automation/run/nope", None, "UNKNOWN_TASK", "Unknown task"),
    ]
    for method, path, body, code, message in cases:
        res = await client.request(method, f"{API}{path}", headers=h["admin"], json=body)
        assert _error(res) == (404, code, message), f"{method} {path}: {res.text}"
    record = await client.get(f"{API}/audit/entity/lead/{missing}", headers=h["asha"])
    assert _error(record) == (404, "NOT_FOUND", "Record not found")


async def test_archived_customer_is_reported_before_access(client: AsyncClient, h: dict) -> None:
    """An archived customer answers 409 even to someone who could not open it (then 403)."""
    today = business_today().isoformat()
    customer = await create_customer(client, h["asha"], "Closed Shop", "9811100004")
    known = {"customer_id": customer["id"]}
    calls = [
        ("/visits", {**known, "visit_date": today, "visit_time": "10:00", "visit_purpose": "Demo"}),
        (
            "/follow-ups",
            {
                **known,
                "follow_up_type": "call",
                "scheduled_date": today,
                "scheduled_time": "10:00",
                "objective": "Check",
            },
        ),
        (
            "/invoices",
            {
                **known,
                "invoice_date": today,
                "items": [{"product_sku": "SKU-1", "quantity": 1}],
            },
        ),
        (
            "/complaints",
            {
                **known,
                "product_sku": "SKU-1",
                "batch_number": "B-1",
                "complaint_type": "thread_breakage",
                "description": "Broken",
            },
        ),
    ]
    for path, body in calls:
        denied = await client.post(f"{API}{path}", headers=h["ravi"], json=body)
        assert _error(denied) == (
            403,
            "IDOR_DENIED",
            "Access denied for another executive's record",
        )
    await client.post(f"{API}/customers/{customer['id']}/archive", headers=h["asha"])
    for path, body in calls:
        gone = await client.post(f"{API}{path}", headers=h["ravi"], json=body)
        assert _error(gone) == (
            409,
            "CUSTOMER_ARCHIVED",
            "This customer is archived. Restore it first.",
        )
    edit = await client.patch(
        f"{API}/customers/{customer['id']}", headers=h["asha"], json={"city": "Goa"}
    )
    assert _error(edit) == (409, "CUSTOMER_ARCHIVED", "Restore the customer before editing")


async def test_new_records_return_ids_and_lists_add_names(client: AsyncClient, h: dict) -> None:
    today = business_today().isoformat()
    customer = await create_customer(client, h["asha"], "Named Shop", "9811100005")
    visit = {
        "customer_id": customer["id"],
        "visit_date": today,
        "visit_time": "10:00",
        "visit_purpose": "Demo",
    }
    created = (await client.post(f"{API}/visits", headers=h["asha"], json=visit)).json()["data"]
    assert (created["customer_name"], created["user_name"]) == (None, None)
    listed = (await client.get(f"{API}/visits", headers=h["asha"])).json()["data"][0]
    assert (listed["customer_name"], listed["user_name"]) == ("Named Shop", "asha")


async def test_inactive_assignee_and_supervisor(
    client: AsyncClient, h: dict, org: dict, db_session: AsyncSession
) -> None:
    off = await make_user(
        db_session,
        email="off@ex.com",
        mobile="9200000009",
        role=UserRole.SALES_SUPERVISOR,
        team=org["north"],
    )
    off.is_active = False
    await db_session.commit()
    lead = {
        "company_name": "Lead Co",
        "contact_person": "Someone",
        "phone": "9811100006",
        "segment": "dealer",
        "assigned_user_id": str(off.id),
    }
    res = await client.post(f"{API}/leads", headers=h["admin"], json=lead)
    assert _error(res) == (400, "USER_NOT_ACTIVE", "Assigned user is not active")
    team = {"name": "West", "supervisor_id": str(off.id)}
    res = await client.post(f"{API}/teams", headers=h["admin"], json=team)
    assert _error(res) == (400, "USER_NOT_ACTIVE", "Supervisor account is not active")


# ------------------------------------------------------------------ audit trail and page sizes
async def test_audit_entries_keep_their_actor(
    client: AsyncClient, h: dict, org: dict, db_session: AsyncSession
) -> None:
    await create_customer(client, h["asha"], "Audited Shop", "9811100007")
    entry = await _audit(db_session, "CUSTOMER_CREATED")
    assert (entry.actor_user_id, entry.actor_role) == (org["asha"].id, "field_sales_executive")
    assert entry.ip_address is None and entry.request_id
    await client.post(f"{API}/auth/forgot-password", json={"email": "asha@ex.com"})
    entry = await _audit(db_session, "PASSWORD_RESET_REQUESTED")
    assert (entry.actor_user_id, entry.actor_role) == (org["asha"].id, None)
    assert entry.ip_address == "127.0.0.1"


async def test_default_page_sizes(
    client: AsyncClient, h: dict, org: dict, db_session: AsyncSession
) -> None:
    lists = {
        "/customers": 20,
        "/teams": 20,
        "/users": 20,
        "/alerts": 50,
        "/audit": 50,
        "/complaints": 50,
        "/customers/duplicate-groups": 50,
        "/expenses": 50,
        "/follow-ups": 50,
        "/invoices": 50,
        "/leads": 50,
        "/payments": 50,
        "/sample-trials": 50,
        "/system/jobs": 50,
        "/targets": 50,
        "/visits": 50,
    }
    for path, size in lists.items():
        res = await client.get(f"{API}{path}", headers=h["admin"])
        assert res.json()["meta"]["page_size"] == size, path
        limit = 200 if path == "/audit" else 100
        for params, status in (
            ({"page_size": limit}, 200),
            ({"page_size": limit + 1}, 422),
            ({"page_size": 0}, 422),
            ({"page": 0}, 422),
        ):
            res = await client.get(f"{API}{path}", headers=h["admin"], params=params)
            assert res.status_code == status, (path, params)

    now = utcnow()
    me: User = org["asha"]
    db_session.add_all(
        Notification(
            user_id=me.id,
            category="system",
            rule_key="guard",
            priority="normal",
            title=f"Notice {i}",
            body="Body",
            dedupe_key=f"guard:{i}",
            deliver_after=now,
            push_state="sent",
            created_at=now - timedelta(minutes=i),
        )
        for i in range(35)
    )
    await db_session.commit()
    inbox = (await client.get(f"{API}/notifications", headers=h["asha"])).json()
    assert (len(inbox["data"]), inbox["total"], inbox["unread_count"]) == (30, 35, 35)
    second = await client.get(f"{API}/notifications", headers=h["asha"], params={"page": 2})
    assert [n["title"] for n in second.json()["data"]] == [f"Notice {i}" for i in range(30, 35)]
