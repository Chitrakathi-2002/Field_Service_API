from functools import lru_cache

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.user import Team, User, UserRole

PASSWORD = "Secret123!"


@lru_cache
def _password_hash() -> str:
    """Hashing is slow on purpose; every test user has the same password."""
    return hash_password(PASSWORD)


async def login(client: AsyncClient, email: str, password: str = PASSWORD) -> dict:
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["data"]


async def auth_headers(client: AsyncClient, email: str, password: str = PASSWORD) -> dict:
    tokens = await login(client, email, password)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def make_user(
    session: AsyncSession,
    *,
    email: str,
    mobile: str,
    role: UserRole,
    team: Team | None = None,
    name: str | None = None,
) -> User:
    user = User(
        name=name or email.split("@")[0],
        email=email,
        mobile=mobile,
        password_hash=_password_hash(),
        role=role,
        team_id=team.id if team else None,
        is_active=True,
    )
    session.add(user)
    await session.flush()
    return user


async def make_team(session: AsyncSession, name: str, supervisor: User | None = None) -> Team:
    team = Team(name=name, supervisor_id=supervisor.id if supervisor else None)
    session.add(team)
    await session.flush()
    return team


async def create_customer(client: AsyncClient, headers: dict, name: str, mobile: str, **extra):
    body = {
        "company_name": name,
        "contact_person": "Contact Person",
        "mobile": mobile,
        "segment": "dealer",
        "location": "Main Road",
        "city": "Pune",
        **extra,
    }
    res = await client.post("/api/v1/customers", headers=headers, json=body)
    assert res.status_code == 201, res.text
    return res.json()["data"]
