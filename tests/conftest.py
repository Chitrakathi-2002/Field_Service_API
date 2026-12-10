from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db
from app.core.security import hash_password
from app.main import app
from app.models.base import Base
from app.models.user import Team, Territory, User, UserRole

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine(TEST_DATABASE_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session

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
