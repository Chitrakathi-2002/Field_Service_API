import pytest
from httpx import AsyncClient

from app.models.user import User


@pytest.mark.asyncio
async def test_health_check(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "X-Request-ID" in response.headers


@pytest.mark.asyncio
async def test_login_and_me_success(client: AsyncClient, seeded_users: dict[str, User]) -> None:
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "exec@example.com", "password": "Secret123!"},
    )
    assert login_res.status_code == 200
    body = login_res.json()["data"]
    assert body["user"]["role"] == "field_sales_executive"
    access_token = body["access_token"]

    me_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["data"]["email"] == "exec@example.com"


@pytest.mark.asyncio
async def test_login_invalid_password(client: AsyncClient, seeded_users: dict[str, User]) -> None:
    res = await client.post(
        "/api/v1/auth/login",
        json={"email": "exec@example.com", "password": "WrongPassword!"},
    )
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "INVALID_CREDENTIALS"


@pytest.mark.asyncio
async def test_login_inactive_user_blocked(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    res = await client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@example.com", "password": "Secret123!"},
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "ACCOUNT_INACTIVE"


@pytest.mark.asyncio
async def test_refresh_token_and_change_password(
    client: AsyncClient, seeded_users: dict[str, User]
) -> None:
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "supervisor@example.com", "password": "Secret123!"},
    )
    tokens = login_res.json()["data"]

    refresh_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refresh_res.status_code == 200
    new_access = refresh_res.json()["data"]["access_token"]

    cp_res = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {new_access}"},
        json={"current_password": "Secret123!", "new_password": "NewSecret456!"},
    )
    assert cp_res.status_code == 200

    relogin = await client.post(
        "/api/v1/auth/login",
        json={"email": "supervisor@example.com", "password": "NewSecret456!"},
    )
    assert relogin.status_code == 200


@pytest.mark.asyncio
async def test_me_requires_token(client: AsyncClient) -> None:
    res = await client.get("/api/v1/auth/me")
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "MISSING_TOKEN"
