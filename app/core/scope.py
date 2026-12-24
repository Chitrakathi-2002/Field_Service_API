"""Single source of truth for row-level data visibility (RBAC + team isolation).

Every list query and every per-record access check goes through a `DataScope`:

* Sales Administrator  -> everything.
* Sales Supervisor     -> records whose ``team_id`` is one of the teams they supervise.
                          A supervisor with no team sees **nothing** (never ``team_id IS NULL``).
* Field Sales Executive -> records they own, and the invoices, payments and complaints of the
                          customers assigned to them.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, false, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.models.customer import Customer
from app.models.user import Team, User, UserRole


@dataclass(frozen=True, slots=True)
class DataScope:
    user_id: UUID
    role: UserRole
    team_ids: frozenset[UUID]

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.SALES_ADMINISTRATOR

    @property
    def is_supervisor(self) -> bool:
        return self.role == UserRole.SALES_SUPERVISOR

    @property
    def is_executive(self) -> bool:
        return self.role == UserRole.FIELD_SALES_EXECUTIVE

    def apply(
        self,
        query: Select,
        model: type,
        *,
        owner_field: str = "user_id",
        extra_owner_fields: tuple[str, ...] = (),
    ) -> Select:
        """Restrict a SELECT to rows visible to this scope."""
        if self.is_admin:
            return query
        if self.is_supervisor:
            if not self.team_ids:
                return query.where(false())
            return query.where(model.team_id.in_(self.team_ids))
        owner_columns = [getattr(model, owner_field)] + [
            getattr(model, f) for f in extra_owner_fields
        ]
        return query.where(or_(*[col == self.user_id for col in owner_columns]))

    def apply_to_customer_records(self, query: Select, model: type) -> Select:
        """Invoices, payments and complaints. An executive sees the ones they recorded and also
        everything recorded for the customers assigned to them, whoever recorded it."""
        if not self.is_executive:
            return self.apply(query, model)
        mine = select(Customer.id).where(Customer.assigned_user_id == self.user_id)
        return query.where(or_(model.user_id == self.user_id, model.customer_id.in_(mine)))

    def can_access(
        self, *, owner_id: UUID | None, team_id: UUID | None, extra_owner_ids: tuple = ()
    ) -> bool:
        if self.is_admin:
            return True
        if self.is_supervisor:
            return team_id is not None and team_id in self.team_ids
        return owner_id == self.user_id or self.user_id in extra_owner_ids

    def assert_access(
        self, *, owner_id: UUID | None, team_id: UUID | None, extra_owner_ids: tuple = ()
    ) -> None:
        if self.can_access(owner_id=owner_id, team_id=team_id, extra_owner_ids=extra_owner_ids):
            return
        if self.is_supervisor:
            raise ForbiddenException(
                "Access denied for another team's record", code="TEAM_ISOLATION_DENIED"
            )
        raise ForbiddenException("Access denied for another executive's record", code="IDOR_DENIED")


async def supervised_team_ids(session: AsyncSession, supervisor: User) -> frozenset[UUID]:
    """Teams a supervisor oversees.

    ``teams.supervisor_id`` is authoritative. For legacy data where a supervisor was only
    linked through ``users.team_id`` and the team has no supervisor recorded, that team is
    included as well; a team that names a *different* supervisor is never included.
    """
    rows = await session.execute(select(Team.id).where(Team.supervisor_id == supervisor.id))
    ids = {r[0] for r in rows}
    if supervisor.team_id is not None and supervisor.team_id not in ids:
        legacy = await session.execute(
            select(Team.id).where(Team.id == supervisor.team_id, Team.supervisor_id.is_(None))
        )
        ids.update(r[0] for r in legacy)
    return frozenset(ids)


async def resolve_scope(session: AsyncSession, actor: User) -> DataScope:
    team_ids: frozenset[UUID] = frozenset()
    if actor.role == UserRole.SALES_SUPERVISOR:
        team_ids = await supervised_team_ids(session, actor)
    elif actor.team_id is not None:
        team_ids = frozenset({actor.team_id})
    return DataScope(user_id=actor.id, role=actor.role, team_ids=team_ids)
