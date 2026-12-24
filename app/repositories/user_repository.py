from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole, UserStatus
from app.repositories.base import contains, paginate_query


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: UUID) -> User | None:
        result = await self.session.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.execute(select(User).where(User.email == email.lower().strip()))
        return result.scalar_one_or_none()

    async def get_by_mobile(self, mobile: str) -> User | None:
        result = await self.session.execute(select(User).where(User.mobile == mobile.strip()))
        return result.scalar_one_or_none()

    async def list_users(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        role: UserRole | None = None,
        team_id: UUID | None = None,
        is_active: bool | None = None,
        search: str | None = None,
        status: UserStatus | None = None,
    ) -> tuple[list[User], int]:
        query = select(User).order_by(User.created_at.desc(), User.id)
        if status is not None:
            query = query.where(User.status == status)
        if role is not None:
            query = query.where(User.role == role)
        if team_id is not None:
            query = query.where(User.team_id == team_id)
        if is_active is not None:
            query = query.where(User.is_active == is_active)
        if search and search.strip():
            query = query.where(contains(search, User.name, User.email, User.mobile))
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def count_by_role(self, role: UserRole | None = None, *, active_only: bool = True) -> int:
        query = select(func.count(User.id)).where(User.status == UserStatus.ACTIVE)
        if role is not None:
            query = query.where(User.role == role)
        if active_only:
            query = query.where(User.is_active.is_(True))
        return int((await self.session.execute(query)).scalar_one())

    async def create_user(self, user: User) -> User:
        self.session.add(user)
        await self.session.flush()
        return user

    async def update_last_login(self, user: User) -> None:
        user.last_login_at = datetime.now(UTC)
        await self.session.flush()

    async def update_password_hash(self, user: User, password_hash: str) -> None:
        user.password_hash = password_hash
        await self.session.flush()

    async def list_active_staff(self, team_ids: frozenset[UUID] | None, me: UUID) -> list[User]:
        """Supervisors and executives who can work: in these teams plus ``me``, or (None) all."""
        query = select(User).where(
            User.role != UserRole.SALES_ADMINISTRATOR,
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE,
        )
        if team_ids is not None:
            query = query.where(or_(User.team_id.in_(team_ids), User.id == me))
        res = await self.session.execute(query.order_by(User.name, User.id))
        return list(res.scalars().all())

    async def count_active_admins(self, *, exclude_user_id: UUID | None = None) -> int:
        query = select(func.count(User.id)).where(
            User.role == UserRole.SALES_ADMINISTRATOR,
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE,
        )
        if exclude_user_id is not None:
            query = query.where(User.id != exclude_user_id)
        return int((await self.session.execute(query)).scalar_one())
