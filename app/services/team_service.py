from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AppException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
)
from app.core.scope import resolve_scope
from app.models.customer import Customer
from app.models.lead import Lead, LeadStatus
from app.models.user import Team, TeamAssignmentHistory, User, UserRole, UserStatus
from app.models.visit import FollowUp, FollowUpStatus
from app.repositories.team_repository import TeamRepository
from app.repositories.user_repository import UserRepository
from app.schemas.team import (
    TeamCreate,
    TeamDetail,
    TeamPerson,
    TeamSummary,
    TeamUpdate,
    TerritorySummary,
)
from app.schemas.user import UserSummary
from app.services.audit_service import AuditService
from app.services.notices import Notices


def _summary(team: Team) -> TeamSummary:
    return TeamSummary(
        id=team.id,
        name=team.name,
        territory_id=team.territory_id,
        supervisor_id=team.supervisor_id,
        is_active=team.is_active,
        member_count=len(team.members),
    )


def _detail(team: Team) -> TeamDetail:
    return TeamDetail(
        **_summary(team).model_dump(),
        members=[UserSummary.model_validate(m) for m in team.members],
    )


class TeamService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.team_repo = TeamRepository(session)
        self.user_repo = UserRepository(session)
        self.audit = AuditService(session)

    # ------------------------------------------------------------------ reads
    async def list_territories(self) -> list[TerritorySummary]:
        territories = await self.team_repo.list_territories()
        return [TerritorySummary.model_validate(t) for t in territories]

    async def list_teams(
        self, *, search: str | None = None, page: int = 1, page_size: int = 20
    ) -> tuple[list[TeamSummary], int]:
        teams, total = await self.team_repo.list_teams(
            search=search, page=page, page_size=page_size
        )
        return [_summary(t) for t in teams], total

    async def get_team_detail(self, *, team_id: UUID, actor: User) -> TeamDetail:
        team = await self.team_repo.get_by_id(team_id)
        if team is None:
            raise NotFoundException("Team not found", code="TEAM_NOT_FOUND")
        scope = await resolve_scope(self.session, actor)
        if not scope.is_admin and team.id not in scope.team_ids:
            raise ForbiddenException(
                "You can only access your own assigned team", code="TEAM_ISOLATION_DENIED"
            )
        return _detail(team)

    async def get_my_teams(self, *, actor: User) -> list[TeamDetail]:
        scope = await resolve_scope(self.session, actor)
        if scope.is_admin:
            return []
        return [_detail(t) for t in await self.team_repo.list_by_ids(scope.team_ids)]

    async def get_my_team(self, *, actor: User) -> TeamDetail:
        teams = await self.get_my_teams(actor=actor)
        if not teams:
            raise NotFoundException("No team assigned to your account", code="TEAM_NOT_ASSIGNED")
        return teams[0]

    async def list_people(self, *, actor: User) -> list[TeamPerson]:
        """Active supervisors and executives the actor manages, for pickers."""
        scope = await resolve_scope(self.session, actor)
        return [
            TeamPerson.model_validate(u)
            for u in await self.user_repo.list_active_staff(
                None if scope.is_admin else scope.team_ids, me=actor.id
            )
        ]

    # ------------------------------------------------------------------ supervisor
    async def _validated_supervisor(self, supervisor_id: UUID) -> User:
        supervisor = await self.user_repo.get_by_id(supervisor_id)
        if supervisor is None:
            raise NotFoundException("Supervisor user not found", code="USER_NOT_FOUND")
        if supervisor.role != UserRole.SALES_SUPERVISOR:
            raise AppException(
                "Assigned supervisor must have SALES_SUPERVISOR role", code="INVALID_ROLE"
            )
        if not supervisor.is_active or supervisor.status != UserStatus.ACTIVE:
            raise AppException("Supervisor account is not active", code="USER_NOT_ACTIVE")
        return supervisor

    async def set_supervisor(self, *, team: Team, supervisor: User | None) -> None:
        """Make `supervisor` the (single) supervisor of `team`. A supervisor may lead several
        teams; ``users.team_id`` is kept as their home team for display only."""
        previous_id = team.supervisor_id
        if previous_id is not None and (supervisor is None or previous_id != supervisor.id):
            previous = await self.user_repo.get_by_id(previous_id)
            if previous is not None and previous.team_id == team.id:
                previous.team_id = None
        team.supervisor_id = supervisor.id if supervisor else None
        if supervisor is not None and supervisor.team_id is None:
            supervisor.team_id = team.id

    # ------------------------------------------------------------------ membership
    async def change_membership(
        self,
        *,
        user: User,
        team: Team | None,
        actor: User,
        transfer_records: bool = True,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> int:
        """Move an executive into `team` (or out of any team when None).

        With ``transfer_records`` the executive's open work (active customers, open leads,
        scheduled follow-ups) moves to the new team so the new supervisor can see it and the old
        one no longer can. Historical visits and invoices stay attributed to the old team.
        Returns the number of records transferred.
        """
        if user.role == UserRole.SALES_ADMINISTRATOR:
            raise AppException(
                "Administrators are organisation-wide and cannot join a team",
                code="INVALID_ROLE",
            )
        if user.role == UserRole.SALES_SUPERVISOR:
            if team is None:
                raise AppException(
                    "Remove a supervisor by changing the team's supervisor", code="INVALID_ROLE"
                )
            await self.set_supervisor(team=team, supervisor=user)
            user.team_id = team.id
            return 0

        from_team_id = user.team_id
        to_team_id = team.id if team else None
        if from_team_id == to_team_id:
            return 0
        if team is not None and not team.is_active:
            raise AppException("Cannot assign members to an inactive team", code="TEAM_INACTIVE")

        user.team_id = to_team_id
        transferred = 0
        if transfer_records and to_team_id is not None:
            for stmt in (
                update(Customer)
                .where(Customer.assigned_user_id == user.id, Customer.archived_at.is_(None))
                .values(team_id=to_team_id),
                update(Lead)
                .where(
                    Lead.user_id == user.id,
                    Lead.status.notin_([LeadStatus.CONVERTED, LeadStatus.LOST]),
                )
                .values(team_id=to_team_id),
                update(FollowUp)
                .where(
                    FollowUp.assigned_to_user_id == user.id,
                    FollowUp.status == FollowUpStatus.SCHEDULED,
                )
                .values(team_id=to_team_id),
            ):
                result = await self.session.execute(
                    stmt.execution_options(synchronize_session=False)
                )
                transferred += int(result.rowcount or 0)

        self.session.add(
            TeamAssignmentHistory(
                user_id=user.id,
                from_team_id=from_team_id,
                to_team_id=to_team_id,
                changed_by=actor.id,
                records_transferred=transferred,
            )
        )
        await self.audit.record(
            action="TEAM_MEMBER_ASSIGNED" if to_team_id else "TEAM_MEMBER_REMOVED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"team_id": str(from_team_id) if from_team_id else None},
            new_values={
                "team_id": str(to_team_id) if to_team_id else None,
                "records_transferred": transferred,
            },
            ip_address=ip_address,
            request_id=request_id,
        )
        await Notices(self.session).team_changed(user, team, actor)
        return transferred

    # ------------------------------------------------------------------ writes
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
        supervisor = (
            await self._validated_supervisor(payload.supervisor_id)
            if payload.supervisor_id is not None
            else None
        )

        team = Team(name=payload.name.strip(), territory_id=payload.territory_id, is_active=True)
        await self.team_repo.create_team(team)
        if supervisor is not None:
            await self.set_supervisor(team=team, supervisor=supervisor)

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
        refreshed = await self.team_repo.get_by_id(team.id)
        assert refreshed is not None
        return _summary(refreshed)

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
        old = {"name": team.name, "supervisor_id": str(team.supervisor_id)}
        fields = payload.model_fields_set

        if payload.name is not None and payload.name.strip() != team.name:
            existing = await self.team_repo.get_by_name(payload.name)
            if existing is not None and existing.id != team.id:
                raise ConflictException("Team name already exists", code="TEAM_EXISTS")
            team.name = payload.name.strip()
        if "territory_id" in fields:
            team.territory_id = payload.territory_id
        if payload.is_active is not None:
            team.is_active = payload.is_active
        if "supervisor_id" in fields:
            supervisor = (
                await self._validated_supervisor(payload.supervisor_id)
                if payload.supervisor_id is not None
                else None
            )
            await self.set_supervisor(team=team, supervisor=supervisor)

        await self.audit.record(
            action="TEAM_UPDATED",
            entity_type="team",
            entity_id=str(team.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values=old,
            new_values={"name": team.name, "supervisor_id": str(team.supervisor_id)},
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        refreshed = await self.team_repo.get_by_id(team.id)
        assert refreshed is not None
        return _summary(refreshed)

    async def assign_member(
        self,
        *,
        team_id: UUID,
        user_id: UUID,
        actor: User,
        transfer_records: bool = True,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        team = await self.team_repo.get_by_id(team_id)
        if team is None:
            raise NotFoundException("Team not found", code="TEAM_NOT_FOUND")
        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundException("User not found", code="USER_NOT_FOUND")
        if user.role != UserRole.FIELD_SALES_EXECUTIVE:
            raise AppException(
                "Only Field Sales Executives can be added as team members. "
                "Assign supervisors through the team's supervisor.",
                code="INVALID_ROLE",
            )
        await self.change_membership(
            user=user,
            team=team,
            actor=actor,
            transfer_records=transfer_records,
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        return UserSummary.model_validate(user)

    async def remove_member(
        self,
        *,
        team_id: UUID,
        user_id: UUID,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundException("User not found", code="USER_NOT_FOUND")
        if user.team_id != team_id or user.role != UserRole.FIELD_SALES_EXECUTIVE:
            raise NotFoundException("User is not an executive in this team", code="NOT_A_MEMBER")
        await self.change_membership(
            user=user, team=None, actor=actor, ip_address=ip_address, request_id=request_id
        )
        await self.session.commit()
        return UserSummary.model_validate(user)
