"""M1 authentication tests: registration + approval, token rotation, logout, lockout,
rate limiting and password reset (defects D7, D8 and the registration gap)."""

import asyncio

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.jobs import BackgroundJob
from app.models.user import User
from app.services.auth_service import AuthService
from tests.integration.helpers import auth_headers, login

REGISTER = {
    "name": "New Person",
    "email": "newbie@example.com",
    "mobile": "9600000001",
    "password": "Welcome123",
}


async def _register(client: AsyncClient, **override) -> None:
    res = await client.post("/api/v1/auth/register", json={**REGISTER, **override})
    assert res.status_code == 202, res.text


async def test_registration_requires_admin_approval_and_role_is_admin_chosen(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    # The payload may try to pick a role; it is ignored.
    await _register(client, role="sales_administrator")

    res = await client.post(
        "/api/v1/auth/login", json={"email": REGISTER["email"], "password": REGISTER["password"]}
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "ACCOUNT_PENDING"

    admin_h = await auth_headers(client, "admin@example.com")
    pending = (await client.get("/api/v1/users?status=pending", headers=admin_h)).json()
    assert pending["meta"]["total"] == 1
    user_id = pending["data"][0]["id"]

    team_id = str(seeded_users["executive"].team_id)
    res = await client.post(
        f"/api/v1/users/{user_id}/approve",
        headers=admin_h,
        json={"role": "field_sales_executive", "team_id": team_id},
    )
    assert res.status_code == 200
    assert res.json()["data"]["status"] == "active"
    assert res.json()["data"]["team_id"] == team_id

    tokens = await login(client, REGISTER["email"], REGISTER["password"])
    assert tokens["user"]["role"] == "field_sales_executive"

    # Approving twice is rejected.
    again = await client.post(
        f"/api/v1/users/{user_id}/approve", headers=admin_h, json={"role": "sales_supervisor"}
    )
    assert again.status_code == 409


async def test_rejected_registration_cannot_sign_in(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    await _register(client)
    admin_h = await auth_headers(client, "admin@example.com")
    user_id = (await client.get("/api/v1/users?status=pending", headers=admin_h)).json()["data"][0][
        "id"
    ]
    res = await client.post(
        f"/api/v1/users/{user_id}/reject", headers=admin_h, json={"reason": "Not an employee"}
    )
    assert res.status_code == 200
    res = await client.post(
        "/api/v1/auth/login", json={"email": REGISTER["email"], "password": REGISTER["password"]}
    )
    assert res.json()["error"]["code"] == "ACCOUNT_REJECTED"


async def test_registration_does_not_reveal_existing_accounts_and_enforces_password_policy(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    dup = await client.post("/api/v1/auth/register", json={**REGISTER, "email": "exec@example.com"})
    fresh = await client.post("/api/v1/auth/register", json=REGISTER)
    assert dup.status_code == fresh.status_code == 202
    assert dup.json() == fresh.json()

    weak = await client.post(
        "/api/v1/auth/register",
        json={
            **REGISTER,
            "email": "weak@example.com",
            "mobile": "9600000099",
            "password": "abcdefgh",
        },
    )
    assert weak.status_code == 422


async def test_refresh_rotation_and_reuse_detection(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    first = await login(client, "exec@example.com")
    rotated = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert rotated.status_code == 200
    second = rotated.json()["data"]
    assert second["refresh_token"] != first["refresh_token"]

    # Replaying the already-rotated token is treated as theft...
    replay = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "TOKEN_REUSED"
    # ...and the legitimate newer token is revoked as well.
    after = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": second["refresh_token"]}
    )
    assert after.status_code == 401


async def test_logout_revokes_refresh_token(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    tokens = await login(client, "exec@example.com")
    res = await client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert res.status_code == 200
    res = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert res.status_code == 401


async def test_account_locks_after_repeated_failures(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    for _ in range(settings.login_max_failed_attempts):
        res = await client.post(
            "/api/v1/auth/login", json={"email": "exec@example.com", "password": "WrongPass1"}
        )
        assert res.status_code == 401
    # Even the correct password is refused while locked.
    res = await client.post(
        "/api/v1/auth/login", json={"email": "exec@example.com", "password": "Secret123!"}
    )
    assert res.status_code == 423
    assert res.json()["error"]["code"] == "ACCOUNT_LOCKED"


async def test_login_is_rate_limited_per_ip(
    client: AsyncClient, seeded_users: dict[str, User], monkeypatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_login_per_minute", 3)
    statuses = []
    for i in range(4):
        res = await client.post(
            "/api/v1/auth/login", json={"email": f"nobody{i}@example.com", "password": "x" * 8}
        )
        statuses.append(res.status_code)
    assert statuses == [401, 401, 401, 429]
    assert "Retry-After" in res.headers


async def test_password_reset_flow_is_single_use_and_ends_sessions(
    client: AsyncClient, db_session: AsyncSession, seeded_users: dict[str, User]
) -> None:
    old = await login(client, "exec@example.com")

    # Unknown email: same response, no token.
    unknown = await client.post("/api/v1/auth/forgot-password", json={"email": "no@example.com"})
    assert unknown.status_code == 202
    assert await AuthService(db_session).request_password_reset(email="no@example.com") is False

    # The request only queues a job (deduplicated); the worker issues the token and emails it.
    service = AuthService(db_session)
    assert await service.request_password_reset(email="exec@example.com") is True
    assert await service.request_password_reset(email="exec@example.com") is True
    jobs = (
        (
            await db_session.execute(
                select(BackgroundJob).where(BackgroundJob.job_type == "auth.password_reset_email")
            )
        )
        .scalars()
        .all()
    )
    assert len(jobs) == 1
    assert "token" not in str(jobs[0].payload)

    issued = await service.issue_password_reset(seeded_users["executive"].id)
    assert issued is not None
    raw = issued[1]

    await asyncio.sleep(1.1)  # JWT iat has 1-second resolution
    res = await client.post(
        "/api/v1/auth/reset-password", json={"token": raw, "new_password": "Brand1New"}
    )
    assert res.status_code == 200

    # Single use.
    again = await client.post(
        "/api/v1/auth/reset-password", json={"token": raw, "new_password": "Other1Pass"}
    )
    assert again.json()["error"]["code"] == "RESET_TOKEN_INVALID"

    # Old sessions are gone: the refresh token is revoked and the access token is rejected.
    assert (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": old["refresh_token"]})
    ).status_code == 401
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {old['access_token']}"}
    )
    assert me.status_code == 401

    await login(client, "exec@example.com", "Brand1New")


async def test_deactivation_ends_sessions_immediately(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    tokens = await login(client, "exec@example.com")
    admin_h = await auth_headers(client, "admin@example.com")
    res = await client.patch(
        f"/api/v1/users/{seeded_users['executive'].id}", headers=admin_h, json={"is_active": False}
    )
    assert res.status_code == 200
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert me.status_code == 403
    refresh = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refresh.status_code in (401, 403)
