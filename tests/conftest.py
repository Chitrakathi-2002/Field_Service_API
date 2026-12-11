from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db
from app.core.security import hash_password
from app.main import app
from app.models.base import Base
from app.models.user import AccountStatus, RoleName, User
from app.repositories.user_repository import UserRepository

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
    repo = UserRepository(db_session)
    roles = await repo.ensure_default_roles()

    admin = User(
        full_name="Admin User",
        email="admin@example.com",
        mobile_number="9000000001",
        password_hash=hash_password("Secret123!"),
        role_id=roles[RoleName.SALES_ADMINISTRATOR].id,
        account_status=AccountStatus.ACTIVE.value,
    )
    supervisor_a = User(
        full_name="Supervisor Alpha",
        email="sup_a@example.com",
        mobile_number="9000000002",
        password_hash=hash_password("Secret123!"),
        role_id=roles[RoleName.SALES_SUPERVISOR].id,
        account_status=AccountStatus.ACTIVE.value,
    )
    supervisor_b = User(
        full_name="Supervisor Beta",
        email="sup_b@example.com",
        mobile_number="9000000003",
        password_hash=hash_password("Secret123!"),
        role_id=roles[RoleName.SALES_SUPERVISOR].id,
        account_status=AccountStatus.ACTIVE.value,
    )
    executive_1 = User(
        full_name="Executive One",
        email="exec1@example.com",
        mobile_number="9000000004",
        password_hash=hash_password("Secret123!"),
        role_id=roles[RoleName.FIELD_SALES_EXECUTIVE].id,
        account_status=AccountStatus.ACTIVE.value,
    )
    executive_2 = User(
        full_name="Executive Two",
        email="exec2@example.com",
        mobile_number="9000000005",
        password_hash=hash_password("Secret123!"),
        role_id=roles[RoleName.FIELD_SALES_EXECUTIVE].id,
        account_status=AccountStatus.ACTIVE.value,
    )
    inactive = User(
        full_name="Inactive User",
        email="inactive@example.com",
        mobile_number="9000000006",
        password_hash=hash_password("Secret123!"),
        role_id=roles[RoleName.FIELD_SALES_EXECUTIVE].id,
        account_status=AccountStatus.INACTIVE.value,
    )
    db_session.add_all([admin, supervisor_a, supervisor_b, executive_1, executive_2, inactive])
    await db_session.commit()

    for u in (admin, supervisor_a, supervisor_b, executive_1, executive_2, inactive):
        await db_session.refresh(u)

    return {
        "admin": admin,
        "supervisor_a": supervisor_a,
        "supervisor_b": supervisor_b,
        "executive_1": executive_1,
        "executive_2": executive_2,
        "inactive": inactive,
    }
