import os
from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.main import app
from app.models.base import Base
from app.models.user import Team, Territory, User, UserRole

# Default: fast in-memory SQLite. Set TEST_DATABASE_URL to a disposable PostgreSQL database to
# run the same suite against the production engine (enums, FK RESTRICT, row locks).
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:")

# The suite DROPS every table in that database. Refuse anything that does not look disposable,
# so pointing it at the development or production database by mistake cannot destroy data.
if not TEST_DATABASE_URL.startswith("sqlite"):
    _db_name = make_url(TEST_DATABASE_URL).database or ""
    if "test" not in _db_name.lower():
        raise RuntimeError(
            f"TEST_DATABASE_URL database '{_db_name}' does not contain 'test'. The test suite "
            "drops all tables; use a dedicated, disposable database (e.g. field_service_test)."
        )


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    """The in-process limiter is module-global; isolate tests from each other."""
    limiter.reset()


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine(TEST_DATABASE_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session

    if not TEST_DATABASE_URL.startswith("sqlite"):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
async def seeded_users(db_session: AsyncSession) -> dict[str, User]:
    territory = Territory(name="Pune Central", cluster="West", zone="Zone A", region="West (MH)")
    db_session.add(territory)
    await db_session.flush()

    team = Team(name="Alpha Team", territory_id=territory.id)
    db_session.add(team)
    await db_session.flush()

    admin = User(
        name="Admin User",
        email="admin@example.com",
        mobile="9000000001",
        password_hash=hash_password("Secret123!"),
        role=UserRole.SALES_ADMINISTRATOR,
        is_active=True,
    )
    supervisor = User(
        name="Supervisor User",
        email="supervisor@example.com",
        mobile="9000000002",
        password_hash=hash_password("Secret123!"),
        role=UserRole.SALES_SUPERVISOR,
        team_id=team.id,
        territory_id=territory.id,
        is_active=True,
    )
    executive = User(
        name="Executive User",
        email="exec@example.com",
        mobile="9000000003",
        password_hash=hash_password("Secret123!"),
        role=UserRole.FIELD_SALES_EXECUTIVE,
        team_id=team.id,
        territory_id=territory.id,
        is_active=True,
    )
    inactive = User(
        name="Inactive User",
        email="inactive@example.com",
        mobile="9000000004",
        password_hash=hash_password("Secret123!"),
        role=UserRole.FIELD_SALES_EXECUTIVE,
        is_active=False,
    )
    db_session.add_all([admin, supervisor, executive, inactive])
    await db_session.commit()

    return {
        "admin": admin,
        "supervisor": supervisor,
        "executive": executive,
        "inactive": inactive,
    }
