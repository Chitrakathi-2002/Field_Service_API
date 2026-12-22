from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.exceptions import AppException, ConflictException, NotFoundException
from app.core.security import hash_password
from app.models.user import Team, User, UserRole, UserStatus
from app.repositories.team_repository import TeamRepository
from app.repositories.token_repository import TokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.user import (
    AdminUserCreate,
    AdminUserUpdate,
    UserApproveRequest,
    UserProfileUpdate,
    UserRejectRequest,
    UserSummary,
)
from app.services.audit_service import AuditService
from app.services.team_service import TeamService


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.team_repo = TeamRepository(session)
        self.tokens = TokenRepository(session)
        self.teams = TeamService(session)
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
        status: UserStatus | None = None,
    ) -> tuple[list[UserSummary], int]:
        users, total = await self.user_repo.list_users(
            page=page,
            page_size=page_size,
            role=role,
            team_id=team_id,
            is_active=is_active,
            search=search,
            status=status,
        )
        return [UserSummary.model_validate(u) for u in users], total

    async def _get(self, user_id: UUID) -> User:
        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundException("User not found", code="USER_NOT_FOUND")
        return user

    async def get_user(self, user_id: UUID) -> UserSummary:
        return UserSummary.model_validate(await self._get(user_id))

    async def _team_or_404(self, team_id: UUID) -> Team:
        team = await self.team_repo.get_by_id(team_id)
        if team is None:
            raise NotFoundException("Assigned team not found", code="TEAM_NOT_FOUND")
        return team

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
        team = await self._team_or_404(payload.team_id) if payload.team_id else None
        if team is not None and payload.role == UserRole.SALES_ADMINISTRATOR:
            raise AppException("Administrators cannot belong to a team", code="INVALID_ROLE")

        user = User(
            name=payload.name.strip(),
            email=payload.email.lower().strip(),
            mobile=payload.mobile.strip(),
            password_hash=hash_password(payload.password),
            role=payload.role,
            territory_id=payload.territory_id,
            region=payload.region,
            is_active=True,
            status=UserStatus.ACTIVE,
            approved_by=actor.id,
            approved_at=utcnow(),
            password_changed_at=utcnow(),
        )
        await self.user_repo.create_user(user)
        if team is not None:
            await self.teams.change_membership(user=user, team=team, actor=actor)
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

    async def _guard_admin_removal(self, *, target: User, actor: User, demoting: bool) -> None:
        """Never allow the organisation to lose its last active administrator, and never let an
        administrator lock themselves out."""
        if target.role != UserRole.SALES_ADMINISTRATOR or not demoting:
            return
        if target.id == actor.id:
            raise AppException(
                "You cannot demote or deactivate your own administrator account",
                code="SELF_LOCKOUT_DENIED",
            )
        if await self.user_repo.count_active_admins(exclude_user_id=target.id) == 0:
            raise ConflictException(
                "At least one active Sales Administrator must remain", code="LAST_ADMIN"
            )

    async def admin_update_user(
        self,
        *,
        user_id: UUID,
        payload: AdminUserUpdate,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        user = await self._get(user_id)
        fields = payload.model_fields_set
        old_values = {
            "role": user.role.value,
            "team_id": str(user.team_id) if user.team_id else None,
            "is_active": user.is_active,
        }

        demoting = (
            payload.role is not None and payload.role != UserRole.SALES_ADMINISTRATOR
        ) or payload.is_active is False
        await self._guard_admin_removal(target=user, actor=actor, demoting=demoting)

        if payload.name is not None:
            user.name = payload.name.strip()
        if payload.mobile is not None:
            existing_mobile = await self.user_repo.get_by_mobile(payload.mobile)
            if existing_mobile is not None and existing_mobile.id != user.id:
                raise ConflictException("Mobile number is already in use", code="MOBILE_EXISTS")
            user.mobile = payload.mobile.strip()

        role_changed = payload.role is not None and payload.role != user.role
        if role_changed:
            if user.role == UserRole.SALES_SUPERVISOR:
                for team in await self.team_repo.list_by_supervisor(user.id):
                    await self.teams.set_supervisor(team=team, supervisor=None)
            user.role = payload.role
            if user.role == UserRole.SALES_ADMINISTRATOR:
                user.team_id = None

        if "territory_id" in fields:
            user.territory_id = payload.territory_id
        if "team_id" in fields:
            team = await self._team_or_404(payload.team_id) if payload.team_id else None
            await self.teams.change_membership(
                user=user, team=team, actor=actor, ip_address=ip_address, request_id=request_id
            )
        if "region" in fields:
            user.region = payload.region

        deactivated = payload.is_active is False and user.is_active
        if payload.is_active is not None:
            user.is_active = payload.is_active
        if deactivated or role_changed:
            # Force a fresh sign-in so the change takes effect on every device.
            await self.tokens.revoke_all_for_user(user.id)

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

    async def approve_registration(
        self,
        *,
        user_id: UUID,
        payload: UserApproveRequest,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        user = await self._get(user_id)
        if user.status != UserStatus.PENDING:
            raise ConflictException("Registration is not pending", code="NOT_PENDING")
        team = await self._team_or_404(payload.team_id) if payload.team_id else None
        if team is not None and payload.role == UserRole.SALES_ADMINISTRATOR:
            raise AppException("Administrators cannot belong to a team", code="INVALID_ROLE")

        user.role = payload.role
        user.status = UserStatus.ACTIVE
        user.approved_by = actor.id
        user.approved_at = utcnow()
        user.rejection_reason = None
        if payload.territory_id is not None:
            user.territory_id = payload.territory_id
        if payload.region is not None:
            user.region = payload.region
        if team is not None:
            await self.teams.change_membership(user=user, team=team, actor=actor)

        await self.audit.record(
            action="USER_APPROVED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"role": user.role.value, "team_id": str(user.team_id)},
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        return UserSummary.model_validate(user)

    async def reject_registration(
        self,
        *,
        user_id: UUID,
        payload: UserRejectRequest,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        user = await self._get(user_id)
        if user.status != UserStatus.PENDING:
            raise ConflictException("Registration is not pending", code="NOT_PENDING")
        user.status = UserStatus.REJECTED
        user.rejection_reason = payload.reason.strip()
        user.approved_by = actor.id
        user.approved_at = utcnow()
        await self.audit.record(
            action="USER_REJECTED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"reason": user.rejection_reason},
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
