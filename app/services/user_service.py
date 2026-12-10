from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException, NotFoundException
from app.core.security import hash_password
from app.models.user import User, UserRole
from app.repositories.team_repository import TeamRepository
from app.repositories.user_repository import UserRepository
from app.schemas.user import AdminUserCreate, AdminUserUpdate, UserProfileUpdate, UserSummary
from app.services.audit_service import AuditService


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.team_repo = TeamRepository(session)
        self.audit = AuditService(session)

    async def list_users(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        role: UserRole | None = None,
        team_id: UUID | None = None,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> tuple[list[UserSummary], int]:
        users, total = await self.user_repo.list_users(
            page=page,
            page_size=page_size,
            role=role,
            team_id=team_id,
            is_active=is_active,
            search=search,
        )
        return [UserSummary.model_validate(u) for u in users], total

    async def get_user(self, user_id: UUID) -> UserSummary:
        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundException("User not found", code="USER_NOT_FOUND")
        return UserSummary.model_validate(user)

    async def create_user(
        self,
        *,
        payload: AdminUserCreate,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        if await self.user_repo.get_by_email(payload.email) is not None:
            raise ConflictException("Email is already registered", code="EMAIL_EXISTS")
        if await self.user_repo.get_by_mobile(payload.mobile) is not None:
            raise ConflictException("Mobile number is already registered", code="MOBILE_EXISTS")
        if payload.team_id is not None and await self.team_repo.get_by_id(payload.team_id) is None:
            raise NotFoundException("Assigned team not found", code="TEAM_NOT_FOUND")

        user = User(
            name=payload.name.strip(),
            email=payload.email.lower().strip(),
            mobile=payload.mobile.strip(),
            password_hash=hash_password(payload.password),
            role=payload.role,
            territory_id=payload.territory_id,
            team_id=payload.team_id,
            region=payload.region,
            is_active=True,
        )
        await self.user_repo.create_user(user)
        await self.audit.record(
            action="USER_CREATED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"email": user.email, "role": user.role.value, "team_id": str(user.team_id)},
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        return UserSummary.model_validate(user)

    async def admin_update_user(
        self,
        *,
        user_id: UUID,
        payload: AdminUserUpdate,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundException("User not found", code="USER_NOT_FOUND")

        old_values = {
            "role": user.role.value,
            "team_id": str(user.team_id) if user.team_id else None,
            "is_active": user.is_active,
        }

        if payload.name is not None:
            user.name = payload.name.strip()
        if payload.mobile is not None:
            existing_mobile = await self.user_repo.get_by_mobile(payload.mobile)
            if existing_mobile is not None and existing_mobile.id != user.id:
                raise ConflictException("Mobile number is already in use", code="MOBILE_EXISTS")
            user.mobile = payload.mobile.strip()
        if payload.role is not None:
            user.role = payload.role
        if payload.territory_id is not None:
            user.territory_id = payload.territory_id
        if payload.team_id is not None:
            if await self.team_repo.get_by_id(payload.team_id) is None:
                raise NotFoundException("Assigned team not found", code="TEAM_NOT_FOUND")
            user.team_id = payload.team_id
        if payload.region is not None:
            user.region = payload.region
        if payload.is_active is not None:
            user.is_active = payload.is_active

        await self.audit.record(
            action="USER_UPDATED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values=old_values,
            new_values={
                "role": user.role.value,
                "team_id": str(user.team_id) if user.team_id else None,
                "is_active": user.is_active,
            },
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        return UserSummary.model_validate(user)

    async def update_own_profile(self, *, user: User, payload: UserProfileUpdate) -> UserSummary:
        existing_mobile = await self.user_repo.get_by_mobile(payload.mobile)
        if existing_mobile is not None and existing_mobile.id != user.id:
            raise ConflictException("Mobile number is already in use", code="MOBILE_EXISTS")

        user.name = payload.name.strip()
        user.mobile = payload.mobile.strip()
        user.region = payload.region
        await self.session.commit()
        return UserSummary.model_validate(user)
