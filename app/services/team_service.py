from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AppException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
)
from app.models.user import Team, User, UserRole
from app.repositories.team_repository import TeamRepository
from app.repositories.user_repository import UserRepository
from app.schemas.team import TeamCreate, TeamDetail, TeamSummary, TeamUpdate, TerritorySummary
from app.schemas.user import UserSummary
from app.services.audit_service import AuditService


class TeamService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.team_repo = TeamRepository(session)
        self.user_repo = UserRepository(session)
        self.audit = AuditService(session)

    async def list_territories(self) -> list[TerritorySummary]:
        territories = await self.team_repo.list_territories()
        return [TerritorySummary.model_validate(t) for t in territories]

    async def list_teams(
        self, *, page: int = 1, page_size: int = 20
    ) -> tuple[list[TeamSummary], int]:
        teams, total = await self.team_repo.list_teams(page=page, page_size=page_size)
        summaries = [
            TeamSummary(
                id=t.id,
                name=t.name,
                territory_id=t.territory_id,
                supervisor_id=t.supervisor_id,
                is_active=t.is_active,
                member_count=len(t.members),
            )
            for t in teams
        ]
        return summaries, total

    async def get_team_detail(self, *, team_id: UUID, actor: User) -> TeamDetail:
        team = await self.team_repo.get_by_id(team_id)
        if team is None:
            raise NotFoundException("Team not found", code="TEAM_NOT_FOUND")

        if (
            actor.role == UserRole.SALES_SUPERVISOR
            and team.supervisor_id != actor.id
            and actor.team_id != team.id
        ):
            raise ForbiddenException(
                "You can only access your own assigned team", code="TEAM_ISOLATION_DENIED"
            )
        if actor.role == UserRole.FIELD_SALES_EXECUTIVE and actor.team_id != team.id:
            raise ForbiddenException(
                "You can only access your own team", code="TEAM_ISOLATION_DENIED"
            )

        return TeamDetail(
            id=team.id,
            name=team.name,
            territory_id=team.territory_id,
            supervisor_id=team.supervisor_id,
            is_active=team.is_active,
            member_count=len(team.members),
            members=[UserSummary.model_validate(m) for m in team.members],
        )

    async def get_my_team(self, *, actor: User) -> TeamDetail:
        team: Team | None = None
        if actor.role == UserRole.SALES_SUPERVISOR:
            team = await self.team_repo.get_by_supervisor(actor.id)
        if team is None and actor.team_id is not None:
            team = await self.team_repo.get_by_id(actor.team_id)
        if team is None:
            raise NotFoundException("No team assigned to your account", code="TEAM_NOT_ASSIGNED")

        return TeamDetail(
            id=team.id,
            name=team.name,
            territory_id=team.territory_id,
            supervisor_id=team.supervisor_id,
            is_active=team.is_active,
            member_count=len(team.members),
            members=[UserSummary.model_validate(m) for m in team.members],
        )

    async def create_team(
        self,
        *,
        payload: TeamCreate,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> TeamSummary:
        if await self.team_repo.get_by_name(payload.name) is not None:
            raise ConflictException("Team name already exists", code="TEAM_EXISTS")

        if payload.supervisor_id is not None:
            supervisor = await self.user_repo.get_by_id(payload.supervisor_id)
            if supervisor is None:
                raise NotFoundException("Supervisor user not found", code="USER_NOT_FOUND")
            if supervisor.role != UserRole.SALES_SUPERVISOR:
                raise AppException(
                    "Assigned supervisor must have SALES_SUPERVISOR role", code="INVALID_ROLE"
                )

        team = Team(
            name=payload.name.strip(),
            territory_id=payload.territory_id,
            supervisor_id=payload.supervisor_id,
            is_active=True,
        )
        await self.team_repo.create_team(team)

        if payload.supervisor_id is not None:
            supervisor = await self.user_repo.get_by_id(payload.supervisor_id)
            if supervisor is not None:
                supervisor.team_id = team.id

        await self.audit.record(
            action="TEAM_CREATED",
            entity_type="team",
            entity_id=str(team.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"name": team.name, "supervisor_id": str(team.supervisor_id)},
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()

        return TeamSummary(
            id=team.id,
            name=team.name,
            territory_id=team.territory_id,
            supervisor_id=team.supervisor_id,
            is_active=team.is_active,
            member_count=1 if payload.supervisor_id else 0,
        )

    async def update_team(
        self,
        *,
        team_id: UUID,
        payload: TeamUpdate,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> TeamSummary:
        team = await self.team_repo.get_by_id(team_id)
        if team is None:
            raise NotFoundException("Team not found", code="TEAM_NOT_FOUND")

        if payload.name is not None:
            team.name = payload.name.strip()
        if payload.territory_id is not None:
            team.territory_id = payload.territory_id
        if payload.is_active is not None:
            team.is_active = payload.is_active
        if payload.supervisor_id is not None:
            supervisor = await self.user_repo.get_by_id(payload.supervisor_id)
            if supervisor is None:
                raise NotFoundException("Supervisor user not found", code="USER_NOT_FOUND")
            if supervisor.role != UserRole.SALES_SUPERVISOR:
                raise AppException(
                    "Assigned supervisor must have SALES_SUPERVISOR role", code="INVALID_ROLE"
                )
            team.supervisor_id = supervisor.id
            supervisor.team_id = team.id

        await self.audit.record(
            action="TEAM_UPDATED",
            entity_type="team",
            entity_id=str(team.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"name": team.name, "supervisor_id": str(team.supervisor_id)},
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        refreshed = await self.team_repo.get_by_id(team.id)
        member_count = len(refreshed.members) if refreshed else 0
        return TeamSummary(
            id=team.id,
            name=team.name,
            territory_id=team.territory_id,
            supervisor_id=team.supervisor_id,
            is_active=team.is_active,
            member_count=member_count,
        )

    async def assign_member(
        self,
        *,
        team_id: UUID,
        user_id: UUID,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        team = await self.team_repo.get_by_id(team_id)
        if team is None:
            raise NotFoundException("Team not found", code="TEAM_NOT_FOUND")

        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundException("User not found", code="USER_NOT_FOUND")

        old_team = str(user.team_id) if user.team_id else None
        user.team_id = team.id

        await self.audit.record(
            action="TEAM_MEMBER_ASSIGNED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"team_id": old_team},
            new_values={"team_id": str(team.id)},
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        return UserSummary.model_validate(user)
