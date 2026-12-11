from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import AccountStatus, Role, RoleName, User, UserSession
from app.repositories.base import paginate_query


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_role_by_name(self, role_name: RoleName) -> Role | None:
        result = await self.session.execute(select(Role).where(Role.role_name == role_name.value))
        return result.scalar_one_or_none()

    async def ensure_default_roles(self) -> dict[RoleName, Role]:
        """Ensure the 3 Phase 01 roles exist in the database (idempotent)."""
        descriptions = {
            RoleName.SALES_ADMINISTRATOR: (
                "Highest-level role managing supervisors, executives, and assignments."
            ),
            RoleName.SALES_SUPERVISOR: (
                "Monitors assigned team of field sales executives and team customers."
            ),
            RoleName.FIELD_SALES_EXECUTIVE: "Creates and manages their own field customers.",
        }
        roles: dict[RoleName, Role] = {}
        for role_name, desc in descriptions.items():
            existing = await self.get_role_by_name(role_name)
            if existing is None:
                existing = Role(role_name=role_name.value, description=desc)
                self.session.add(existing)
                await self.session.flush()
            roles[role_name] = existing
        return roles

    async def get_by_id(self, user_id: UUID) -> User | None:
        result = await self.session.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.execute(
            select(User).where(User.email == email.lower().strip())
        )
        return result.scalar_one_or_none()

    async def get_by_mobile(self, mobile_number: str) -> User | None:
        result = await self.session.execute(
            select(User).where(User.mobile_number == mobile_number.strip())
        )
        return result.scalar_one_or_none()

    async def list_by_role(
        self,
        *,
        role_name: RoleName,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
    ) -> tuple[list[User], int]:
        query = (
            select(User)
            .join(Role, User.role_id == Role.id)
            .where(Role.role_name == role_name.value)
            .order_by(User.created_at.desc())
        )
        if search:
            term = f"%{search.strip()}%"
            query = query.where(
                or_(
                    User.full_name.ilike(term),
                    User.email.ilike(term),
                    User.mobile_number.ilike(term),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def count_by_role(
        self, role_name: RoleName | None = None, *, active_only: bool = False
    ) -> int:
        query = select(func.count(User.id)).join(Role, User.role_id == Role.id)
        if role_name is not None:
            query = query.where(Role.role_name == role_name.value)
        if active_only:
            query = query.where(User.account_status == AccountStatus.ACTIVE.value)
        return int((await self.session.execute(query)).scalar_one())

    async def create_user(self, user: User) -> User:
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def update_last_login(self, user: User) -> None:
        user.last_login_at = datetime.now(UTC)
        await self.session.flush()

    async def update_password_hash(self, user: User, password_hash: str) -> None:
        user.password_hash = password_hash
        await self.session.flush()

    async def create_session(self, session_obj: UserSession) -> UserSession:
        self.session.add(session_obj)
        await self.session.flush()
        return session_obj

    async def get_session_by_jti(self, jti: str) -> UserSession | None:
        result = await self.session.execute(
            select(UserSession).where(UserSession.refresh_token_jti == jti)
        )
        return result.scalar_one_or_none()

    async def revoke_session(self, session_obj: UserSession) -> None:
        session_obj.revoked_at = datetime.now(UTC)
        await self.session.flush()
