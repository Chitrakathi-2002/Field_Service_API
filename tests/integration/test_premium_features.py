"""End-to-end checks of the premium features through the HTTP API, per role."""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today, utcnow
from app.models.tracking import Attendance
from app.models.user import UserRole
from tests.integration.helpers import auth_headers, create_customer, make_team, make_user

API = "/api/v1"
SHOP = (18.5204, 73.8567)


def _north(meters: float) -> tuple[float, float]:
    return SHOP[0] + meters / 111_320, SHOP[1]


@pytest.fixture
async def org(db_session: AsyncSession) -> dict:
    admin = await make_user(
        db_session, email="admin@ex.com", mobile="9100000001", role=UserRole.SALES_ADMINISTRATOR
    )
    sup = await make_user(
        db_session, email="sup@ex.com", mobile="9100000002", role=UserRole.SALES_SUPERVISOR
    )
    team = await make_team(db_session, "North", supervisor=sup)
    sup.team_id = team.id
    other_sup = await make_user(
        db_session, email="sup2@ex.com", mobile="9100000003", role=UserRole.SALES_SUPERVISOR
    )
    other_team = await make_team(db_session, "South", supervisor=other_sup)
    ex1 = await make_user(
        db_session,
        email="ex1@ex.com",
        mobile="9100000004",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=team,
    )
    ex2 = await make_user(
        db_session,
        email="ex2@ex.com",
        mobile="9100000005",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=team,
    )
    ex3 = await make_user(
        db_session,
        email="ex3@ex.com",
        mobile="9100000006",
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team=other_team,
    )
    await db_session.commit()
    return {
        "admin": admin,
        "sup": sup,
        "other_sup": other_sup,
        "team": team,
        "other_team": other_team,
        "ex1": ex1,
        "ex2": ex2,
        "ex3": ex3,
    }


async def _h(client: AsyncClient, email: str) -> dict:
    return await auth_headers(client, email)


# --------------------------------------------------------------------------- duplicates
async def test_duplicate_detection_blocks_same_mobile_and_hides_other_scopes(
    client: AsyncClient, org: dict
) -> None:
    ex1, ex3 = await _h(client, "ex1@ex.com"), await _h(client, "ex3@ex.com")
    await create_customer(client, ex1, "Sharma Traders", "9876543210")

    # Same number, different formatting -> blocked with the match in the details.
    res = await client.post(
        f"{API}/customers",
        headers=ex1,
        json={
            "company_name": "Sharma Traders Pvt Ltd",
            "contact_person": "R Sharma",
            "mobile": "+91 98765-43210",
            "segment": "dealer",
            "location": "Main Road",
            "city": "Pune",
        },
    )
    assert res.status_code == 409, res.text
    err = res.json()["error"]
    assert err["code"] == "CUSTOMER_DUPLICATE"
    assert err["details"]

    # Check-as-you-type: a similar name in the same city is a (non-blocking) warning.
    res = await client.get(
        f"{API}/customers/duplicates",
        headers=ex1,
        params={"name": "Sharma Tradres", "city": "Pune"},
    )
    assert res.status_code == 200
    matches = res.json()["data"]
    assert matches and matches[0]["match"] == "similar_name"
    assert not matches[0]["blocking"]

    # Another team's executive learns only that the number exists, not whose it is.
    res = await client.get(
        f"{API}/customers/duplicates", headers=ex3, params={"mobile": "09876543210"}
    )
    hidden = res.json()["data"]
    assert hidden and hidden[0]["visible"] is False
    assert "Sharma" not in str(hidden[0])


async def test_admin_merges_duplicate_customers(client: AsyncClient, org: dict) -> None:
    ex1, ex2, admin = (
        await _h(client, "ex1@ex.com"),
        await _h(client, "ex2@ex.com"),
        await _h(client, "admin@ex.com"),
    )
    keep = await create_customer(client, ex1, "Sunrise Textiles", "9811112222")
    dupe = await create_customer(client, ex2, "Sunrise Textile", "9811113333")
    visit = await client.post(
        f"{API}/visits",
        headers=ex2,
        json={
            "customer_id": dupe["id"],
            "visit_date": str(business_today()),
            "visit_time": "10:30:00",
            "visit_purpose": "Intro",
        },
    )
    assert visit.status_code == 201, visit.text

    groups = await client.get(f"{API}/customers/duplicate-groups", headers=admin)
    assert groups.status_code == 200
    assert any(
        {c["id"] for c in g["customers"]} == {keep["id"], dupe["id"]} for g in groups.json()["data"]
    )
    assert (await client.get(f"{API}/customers/duplicate-groups", headers=ex1)).status_code == 403

    res = await client.post(f"{API}/customers/{dupe['id']}/merge-into/{keep['id']}", headers=admin)
    assert res.status_code == 200, res.text
    visits = await client.get(f"{API}/visits", headers=admin, params={"customer_id": keep["id"]})
    assert visits.json()["meta"]["total"] == 1
    history = await client.get(f"{API}/audit/entity/customer/{keep['id']}", headers=admin)
    assert "CUSTOMER_MERGED" in {e["action"] for e in history.json()["data"]}


# --------------------------------------------------------------------------- tracking
async def test_consent_attendance_pings_geofence_and_verified_visit(
    client: AsyncClient, db_session: AsyncSession, org: dict
) -> None:
    ex1 = await _h(client, "ex1@ex.com")
    customer = await create_customer(
        client, ex1, "Geo Mart", "9822223333", latitude=SHOP[0], longitude=SHOP[1]
    )

    status = (await client.get(f"{API}/tracking/status", headers=ex1)).json()["data"]
    assert status["consent_required"] and not status["tracking_allowed"]

    # Without consent nothing is stored.
    now = utcnow()
    early = {"pings": [{"recorded_at": now.isoformat(), "lat": SHOP[0], "lng": SHOP[1]}]}
    res = await client.post(f"{API}/locations/batch", headers=ex1, json=early)
    assert res.json()["data"]["reason"] == "no_consent"

    res = await client.post(
        f"{API}/tracking/consent",
        headers=ex1,
        json={"granted": True, "policy_version": status["policy_version"]},
    )
    assert res.status_code == 200 and res.json()["data"]["consent_granted"]

    # Consent but off duty: still nothing stored.
    res = await client.post(f"{API}/locations/batch", headers=ex1, json=early)
    assert res.json()["data"]["reason"] == "not_on_duty"

    res = await client.post(
        f"{API}/attendance/check-in",
        headers=ex1,
        json={"lat": SHOP[0], "lng": SHOP[1], "accuracy_m": 12},
    )
    assert res.status_code == 200, res.text
    again = await client.post(f"{API}/attendance/check-in", headers=ex1, json={})
    assert again.status_code == 409

    # Pretend the shift started an hour ago so a realistic trace fits inside it.
    row = (
        await db_session.execute(select(Attendance).where(Attendance.user_id == org["ex1"].id))
    ).scalar_one()
    row.check_in_at = now - timedelta(hours=1)
    await db_session.commit()

    def ping(minutes_ago: float, north_m: float, acc: float = 10) -> dict:
        lat, lng = _north(north_m)
        at = now - timedelta(minutes=minutes_ago)
        return {"recorded_at": at.isoformat(), "lat": lat, "lng": lng, "accuracy_m": acc}

    trace = [ping(50, 800), ping(40, 10), ping(38, 5), ping(30, 0), ping(22, 8)]
    trace += [ping(20, 400), ping(18, 700)]
    res = await client.post(f"{API}/locations/batch", headers=ex1, json={"pings": trace})
    body = res.json()["data"]
    assert res.status_code == 200, res.text
    assert body["accepted"] == len(trace)
    assert [a["customer_id"] for a in body["arrivals"]] == [customer["id"]]
    assert [d["customer_id"] for d in body["departures"]] == [customer["id"]]

    # Re-sending the same batch (offline retry) stores nothing twice.
    res = await client.post(f"{API}/locations/batch", headers=ex1, json={"pings": trace})
    assert res.json()["data"]["accepted"] == 0

    visit = await client.post(
        f"{API}/visits",
        headers=ex1,
        json={
            "customer_id": customer["id"],
            "visit_date": str(business_today()),
            "visit_time": "11:00:00",
            "visit_purpose": "Order",
            "location_lat": SHOP[0],
            "location_lng": SHOP[1],
            "location_accuracy_m": 15,
        },
    )
    assert visit.status_code == 201, visit.text
    assert visit.json()["data"]["verification_status"] == "verified"

    far = await client.post(
        f"{API}/visits",
        headers=ex1,
        json={
            "customer_id": customer["id"],
            "visit_date": str(business_today()),
            "visit_time": "12:00:00",
            "visit_purpose": "Order",
            "location_lat": _north(3000)[0],
            "location_lng": SHOP[1],
            "location_accuracy_m": 15,
        },
    )
    assert far.json()["data"]["verification_status"] == "outside_radius"

    # History: the executive sees their own day; a peer cannot; the supervisor can.
    params = {"user_id": str(org["ex1"].id), "date": str(business_today())}
    own = await client.get(f"{API}/locations/history", headers=ex1, params=params)
    assert own.status_code == 200, own.text
    day = own.json()["data"]
    assert day["ping_count"] >= len(trace)
    assert day["geofence_events"] and day["geofence_events"][0]["customer_id"] == customer["id"]
    peer = await client.get(
        f"{API}/locations/history", headers=await _h(client, "ex2@ex.com"), params=params
    )
    assert peer.status_code == 403
    sup = await _h(client, "sup@ex.com")
    assert (
        await client.get(f"{API}/locations/history", headers=sup, params=params)
    ).status_code == 200
    live = await client.get(f"{API}/locations/live", headers=sup)
    assert str(org["ex1"].id) in {str(p["user_id"]) for p in live.json()["data"]}
    other = await client.get(f"{API}/locations/live", headers=await _h(client, "sup2@ex.com"))
    assert str(org["ex1"].id) not in {str(p["user_id"]) for p in other.json()["data"]}
    assert (await client.get(f"{API}/locations/live", headers=ex1)).status_code == 403

    res = await client.post(f"{API}/attendance/check-out", headers=ex1, json={})
    assert res.status_code == 200 and res.json()["data"]["worked_minutes"] >= 59
    assert (
        await client.post(f"{API}/locations/batch", headers=ex1, json={"pings": [ping(0, 0)]})
    ).json()["data"]["reason"] == "not_on_duty"


async def test_supervisor_marks_leave_and_check_in_is_refused(
    client: AsyncClient, org: dict
) -> None:
    sup, ex1 = await _h(client, "sup@ex.com"), await _h(client, "ex1@ex.com")
    res = await client.post(
        f"{API}/attendance/leave",
        headers=sup,
        json={"user_id": str(org["ex1"].id), "work_date": str(business_today())},
    )
    assert res.status_code == 200, res.text
    res = await client.post(f"{API}/attendance/check-in", headers=ex1, json={})
    assert res.status_code == 409 and res.json()["error"]["code"] == "ON_LEAVE"
    # A supervisor of another team cannot mark this person.
    res = await client.post(
        f"{API}/attendance/leave",
        headers=await _h(client, "sup2@ex.com"),
        json={"user_id": str(org["ex2"].id), "work_date": str(business_today())},
    )
    assert res.status_code == 403


# --------------------------------------------------------------------------- leads
async def _lead(client: AsyncClient, headers: dict, name: str, phone: str, **extra) -> dict:
    body = {
        "company_name": name,
        "contact_person": "Buyer",
        "phone": phone,
        "segment": "dealer",
        **extra,
    }
    res = await client.post(f"{API}/leads", headers=headers, json=body)
    assert res.status_code == 201, res.text
    return res.json()["data"]


async def test_lead_scoring_sorting_editing_and_lead_follow_ups(
    client: AsyncClient, org: dict
) -> None:
    ex1 = await _h(client, "ex1@ex.com")
    soon = str(business_today() + timedelta(days=3))
    big = await _lead(
        client,
        ex1,
        "Big Buyer",
        "9833334444",
        deal_value="500000",
        status="trial_running",
        expected_close_date=soon,
        source="Referral",
    )
    small = await _lead(client, ex1, "Small Buyer", "9833335555", deal_value="5000")
    assert big["score"] is not None and big["score_band"] in {"hot", "warm", "cold"}
    assert big["score"] > small["score"]
    assert big["score_factors"] and all("label" in f for f in big["score_factors"])
    assert big["source"] == "referral"

    res = await client.get(f"{API}/leads", headers=ex1, params={"sort": "score"})
    assert [lead["id"] for lead in res.json()["data"]][:2] == [big["id"], small["id"]]
    band = big["score_band"]
    res = await client.get(f"{API}/leads", headers=ex1, params={"band": band})
    assert big["id"] in {lead["id"] for lead in res.json()["data"]}

    res = await client.patch(
        f"{API}/leads/{small['id']}", headers=ex1, json={"deal_value": "900000"}
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["score"] > small["score"]

    # A follow-up on a lead (no customer), then completing it.
    res = await client.post(
        f"{API}/follow-ups",
        headers=ex1,
        json={
            "lead_id": big["id"],
            "follow_up_type": "call",
            "scheduled_date": str(business_today() - timedelta(days=1)),
            "scheduled_time": "10:00:00",
            "objective": "Confirm trial result",
        },
    )
    assert res.status_code == 201, res.text
    fu = res.json()["data"]
    assert fu["lead_id"] == big["id"] and fu["customer_id"] is None
    overdue = await client.get(f"{API}/follow-ups", headers=ex1, params={"due": "overdue"})
    assert fu["id"] in {f["id"] for f in overdue.json()["data"]}
    both = await client.post(
        f"{API}/follow-ups",
        headers=ex1,
        json={
            "lead_id": big["id"],
            "customer_id": big["id"],
            "follow_up_type": "call",
            "scheduled_date": str(business_today()),
            "scheduled_time": "10:00:00",
            "objective": "Invalid",
        },
    )
    assert both.status_code == 422
    done = await client.post(
        f"{API}/follow-ups/{fu['id']}/complete", headers=ex1, json={"outcome": "Positive"}
    )
    assert done.status_code == 200 and done.json()["data"]["status"] == "done"
    again = await client.post(f"{API}/follow-ups/{fu['id']}/complete", headers=ex1, json={})
    assert again.status_code == 409

    # Another team cannot edit it.
    res = await client.patch(
        f"{API}/leads/{big['id']}", headers=await _h(client, "ex3@ex.com"), json={"notes": "x"}
    )
    assert res.status_code in (403, 404)


# --------------------------------------------------------------------------- targets
async def test_targets_create_split_progress_and_permissions(
    client: AsyncClient, org: dict
) -> None:
    sup, ex1 = await _h(client, "sup@ex.com"), await _h(client, "ex1@ex.com")
    month_start = business_today().replace(day=1)
    body = {
        "period_type": "month",
        "period_start": str(month_start),
        "metric": "visits",
        "target_value": "40",
        "team_id": str(org["team"].id),
    }
    assert (await client.post(f"{API}/targets", headers=ex1, json=body)).status_code == 403
    other = await client.post(f"{API}/targets", headers=await _h(client, "sup2@ex.com"), json=body)
    assert other.status_code == 403

    res = await client.post(f"{API}/targets", headers=sup, json=body)
    assert res.status_code == 201, res.text
    target = res.json()["data"]
    assert target["status"] and "progress_pct" in target
    dup = await client.post(f"{API}/targets", headers=sup, json=body)
    assert dup.status_code == 409

    bad_start = {**body, "period_start": str(month_start + timedelta(days=1))}
    if month_start + timedelta(days=1) != month_start:
        assert (await client.post(f"{API}/targets", headers=sup, json=bad_start)).status_code == 400

    res = await client.post(
        f"{API}/targets/{target['id']}/split", headers=sup, json={"method": "equal"}
    )
    assert res.status_code == 200, res.text
    parts = [r for r in res.json()["data"] if r["user_id"] is not None]
    assert {p["user_id"] for p in parts} == {str(org["ex1"].id), str(org["ex2"].id)}
    assert sum(float(p["target_value"]) for p in parts) == pytest.approx(40)

    mine = await client.get(f"{API}/targets", headers=ex1)
    assert mine.status_code == 200
    rows = mine.json()["data"]
    assert any(r["user_id"] == str(org["ex1"].id) for r in rows)
    assert all(r["user_id"] in (None, str(org["ex1"].id)) for r in rows)

    # The period has started, so a revision needs a reason, and it is kept.
    res = await client.patch(
        f"{API}/targets/{target['id']}", headers=sup, json={"target_value": "50"}
    )
    assert res.status_code == 400
    res = await client.patch(
        f"{API}/targets/{target['id']}",
        headers=sup,
        json={"target_value": "50", "reason": "New distributor onboarded"},
    )
    assert res.status_code == 200, res.text
    revs = await client.get(f"{API}/targets/{target['id']}/revisions", headers=sup)
    assert revs.json()["data"][0]["reason"] == "New distributor onboarded"
    # Started targets cannot be deleted.
    assert (await client.delete(f"{API}/targets/{target['id']}", headers=sup)).status_code == 409


# --------------------------------------------------------------------------- analytics
async def test_role_based_analytics_scope(client: AsyncClient, org: dict) -> None:
    ex1, ex3 = await _h(client, "ex1@ex.com"), await _h(client, "ex3@ex.com")
    sup, admin = await _h(client, "sup@ex.com"), await _h(client, "admin@ex.com")
    await create_customer(client, ex1, "Alpha Co", "9844445555")
    await create_customer(client, ex3, "Beta Co", "9844446666")

    def total(res) -> float:
        assert res.status_code == 200, res.text
        return res.json()["data"]["current"]["new_customers"]

    assert total(await client.get(f"{API}/analytics/kpis", headers=ex1)) == 1
    assert total(await client.get(f"{API}/analytics/kpis", headers=sup)) == 1
    assert total(await client.get(f"{API}/analytics/kpis", headers=admin)) == 2

    board = await client.get(
        f"{API}/analytics/leaderboard", headers=ex1, params={"metric": "new_customers"}
    )
    assert board.status_code == 200, board.text
    data = board.json()["data"]
    assert len(data.get("rows", [])) <= 1  # an executive sees only their own rank
    assert (await client.get(f"{API}/analytics/members", headers=ex1)).status_code == 403
    members = await client.get(f"{API}/analytics/members", headers=sup)
    assert {m["user_id"] for m in members.json()["data"]} >= {str(org["ex1"].id)}
    assert str(org["ex3"].id) not in {m["user_id"] for m in members.json()["data"]}
    for path in ("teams", "funnel", "trend", "ageing", "cities"):
        res = await client.get(f"{API}/analytics/{path}", headers=admin)
        assert res.status_code == 200, (path, res.text)
    res = await client.get(f"{API}/forecast", headers=sup)
    assert res.status_code == 200, res.text


# --------------------------------------------------------------------------- automation
async def test_every_automation_task_runs_and_notifications_reach_the_inbox(
    client: AsyncClient, org: dict
) -> None:
    admin, ex1 = await _h(client, "admin@ex.com"), await _h(client, "ex1@ex.com")
    customer = await create_customer(client, ex1, "Remind Me Co", "9855556666")
    res = await client.post(
        f"{API}/follow-ups",
        headers=ex1,
        json={
            "customer_id": customer["id"],
            "follow_up_type": "call",
            "scheduled_date": str(business_today() - timedelta(days=2)),
            "scheduled_time": "10:00:00",
            "objective": "Collect payment",
        },
    )
    assert res.status_code == 201
    res = await client.post(
        f"{API}/expenses",
        headers=ex1,
        json={"category": "fuel", "amount": "450", "description": "Fuel for visits"},
    )
    assert res.status_code == 201, res.text

    tasks = (await client.get(f"{API}/automation/tasks", headers=admin)).json()["data"]
    assert {t["task"] for t in tasks} >= {"metrics", "alerts", "forecast", "routes", "dispatch"}
    for t in tasks:
        res = await client.post(f"{API}/automation/run/{t['task']}", headers=admin)
        assert res.status_code == 200, (t["task"], res.text)
    assert (await client.post(f"{API}/automation/run/metrics", headers=ex1)).status_code == 403
    assert (await client.post(f"{API}/automation/run/nope", headers=admin)).status_code == 404

    inbox = await client.get(f"{API}/notifications", headers=ex1)
    assert inbox.status_code == 200, inbox.text
    page = inbox.json()
    assert page["total"] >= 1, page
    first = page["data"][0]
    res = await client.post(f"{API}/notifications/{first['id']}/read", headers=ex1)
    assert res.status_code == 200 and res.json()["data"]["read_at"]
    peer = await client.post(
        f"{API}/notifications/{first['id']}/read", headers=await _h(client, "ex2@ex.com")
    )
    assert peer.status_code == 404
    assert (await client.post(f"{API}/notifications/read-all", headers=ex1)).status_code == 200
    after = (await client.get(f"{API}/notifications", headers=ex1)).json()
    assert after["unread_count"] == 0

    prefs = await client.put(
        f"{API}/notifications/preferences", headers=ex1, json={"muted": {"follow_ups": True}}
    )
    assert prefs.status_code == 200, prefs.text
    assert {p["category"]: p["muted"] for p in prefs.json()["data"]}["follow_ups"] is True
    dev = await client.post(
        f"{API}/devices", headers=ex1, json={"token": "x" * 40, "platform": "android"}
    )
    assert dev.status_code == 200
    assert (await client.delete(f"{API}/devices/{'x' * 40}", headers=ex1)).status_code == 200

    # Running a task twice must not duplicate notifications (dedupe keys).
    before = page["total"]
    await client.post(f"{API}/automation/run/notify_morning", headers=admin)
    await client.post(f"{API}/automation/run/notify_frequent", headers=admin)
    assert (await client.get(f"{API}/notifications", headers=ex1)).json()["total"] == before

    alerts = await client.get(f"{API}/alerts", headers=await _h(client, "sup@ex.com"))
    assert alerts.status_code == 200, alerts.text


# --------------------------------------------------------------------------- audit & settings
async def test_audit_trail_search_export_and_entity_history(client: AsyncClient, org: dict) -> None:
    admin, ex1 = await _h(client, "admin@ex.com"), await _h(client, "ex1@ex.com")
    customer = await create_customer(client, ex1, "Audit Me", "9866667777")
    await client.patch(f"{API}/customers/{customer['id']}", headers=ex1, json={"city": "Nashik"})

    assert (await client.get(f"{API}/audit", headers=ex1)).status_code == 403
    res = await client.get(f"{API}/audit", headers=admin, params={"entity_type": "customer"})
    assert res.status_code == 200, res.text
    assert res.json()["meta"]["total"] >= 2
    actions = (await client.get(f"{API}/audit/actions", headers=admin)).json()["data"]
    assert "CUSTOMER_CREATED" in actions

    export = await client.get(f"{API}/audit/export", headers=admin)
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/csv")
    assert "CUSTOMER_CREATED" in export.text

    own = await client.get(f"{API}/audit/entity/customer/{customer['id']}", headers=ex1)
    assert own.status_code == 200
    assert {"CUSTOMER_CREATED", "CUSTOMER_UPDATED"} <= {e["action"] for e in own.json()["data"]}
    other = await client.get(
        f"{API}/audit/entity/customer/{customer['id']}", headers=await _h(client, "ex3@ex.com")
    )
    assert other.status_code in (403, 404)


async def test_settings_and_holidays_are_admin_only_and_validated(
    client: AsyncClient, org: dict
) -> None:
    admin, sup = await _h(client, "admin@ex.com"), await _h(client, "sup@ex.com")
    assert (await client.get(f"{API}/settings", headers=sup)).status_code == 403
    res = await client.get(f"{API}/settings", headers=admin)
    assert res.status_code == 200
    keys = {s["key"] for s in res.json()["data"]}
    assert "geofence.default_radius_m" in keys

    ok = await client.put(
        f"{API}/settings", headers=admin, json={"values": {"geofence.default_radius_m": 200}}
    )
    assert ok.status_code == 200, ok.text
    value = {s["key"]: s["value"] for s in ok.json()["data"]}["geofence.default_radius_m"]
    assert value == 200
    bad = await client.put(
        f"{API}/settings", headers=admin, json={"values": {"geofence.default_radius_m": 1}}
    )
    assert bad.status_code == 400
    unknown = await client.put(f"{API}/settings", headers=admin, json={"values": {"nope": 1}})
    assert unknown.status_code == 400

    day = str(business_today() + timedelta(days=10))
    res = await client.post(
        f"{API}/holidays", headers=admin, json={"holiday_date": day, "name": "Festival"}
    )
    assert res.status_code == 201, res.text
    dup = await client.post(
        f"{API}/holidays", headers=admin, json={"holiday_date": day, "name": "Again"}
    )
    assert dup.status_code == 409
    listed = await client.get(f"{API}/holidays", headers=sup)
    assert day in {h["holiday_date"] for h in listed.json()["data"]}
    hid = res.json()["data"]["id"]
    assert (await client.delete(f"{API}/holidays/{hid}", headers=sup)).status_code == 403
    assert (await client.delete(f"{API}/holidays/{hid}", headers=admin)).status_code == 200
