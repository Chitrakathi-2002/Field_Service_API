from uuid import UUID

from sqlalchemy import func, or_, select

from app.core.clock import utcnow
from app.models.user import User, UserRole, UserStatus
from app.repositories.base import BaseRepository, contains, paginate_query


class UserRepository(BaseRepository):
    async def get_by_id(self, user_id: UUID) -> User | None:
        return await self._one(select(User).where(User.id == user_id))

    async def get_by_email(self, email: str) -> User | None:
        return await self._one(select(User).where(User.email == email.lower().strip()))

    async def get_by_mobile(self, mobile: str) -> User | None:
        return await self._one(select(User).where(User.mobile == mobile.strip()))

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
        return await self._count(query)

    async def create_user(self, user: User) -> User:
        return await self._add(user)

    async def update_last_login(self, user: User) -> None:
        user.last_login_at = utcnow()
        await self.session.flush()

    async def update_password_hash(self, user: User, password_hash: str) -> None:
        user.password_hash = password_hash
        await self.session.flush()

    async def list_active_staff(self, team_ids: frozenset[UUID] | None, me: UUID) -> list[User]:
        """Supervisors and executives who can work: in these teams plus ``me``, or (None) all."""
        query = select(User).where(
            User.role != UserRole.SALES_ADMINISTRATOR,
            User.is_enabled,
        )
        if team_ids is not None:
            query = query.where(or_(User.team_id.in_(team_ids), User.id == me))
        return await self._all(query.order_by(User.name, User.id))

    async def count_active_admins(self, *, exclude_user_id: UUID | None = None) -> int:
        query = select(func.count(User.id)).where(
            User.role == UserRole.SALES_ADMINISTRATOR,
            User.is_enabled,
        )
        if exclude_user_id is not None:
            query = query.where(User.id != exclude_user_id)
        return await self._count(query)
