from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.models.user import Team, Territory
from app.repositories.base import BaseRepository, contains, paginate_query, user_named


class TeamRepository(BaseRepository):
    async def get_by_id(self, team_id: UUID) -> Team | None:
        return await self._one(
            select(Team).options(selectinload(Team.members)).where(Team.id == team_id)
        )

    async def get_by_name(self, name: str) -> Team | None:
        return await self._one(select(Team).where(Team.name == name.strip()))

    async def get_by_supervisor(self, supervisor_id: UUID) -> Team | None:
        """First team (by name) supervised by this user; supervisors may oversee several."""
        teams = await self.list_by_supervisor(supervisor_id)
        return teams[0] if teams else None

    async def supervisor_id_of(self, team_id: UUID) -> UUID | None:
        return await self._one(select(Team.supervisor_id).where(Team.id == team_id))

    async def list_by_supervisor(self, supervisor_id: UUID) -> list[Team]:
        return await self._all(
            select(Team)
            .options(selectinload(Team.members))
            .where(Team.supervisor_id == supervisor_id)
            .order_by(Team.name)
        )

    async def list_by_ids(self, team_ids: set[UUID] | frozenset[UUID]) -> list[Team]:
        if not team_ids:
            return []
        return await self._all(
            select(Team)
            .options(selectinload(Team.members))
            .where(Team.id.in_(team_ids))
            .order_by(Team.name)
        )

    async def list_teams(
        self, *, search: str | None = None, page: int = 1, page_size: int = 20
    ) -> tuple[list[Team], int]:
        query = select(Team).options(selectinload(Team.members)).order_by(Team.name, Team.id)
        if search and search.strip():
            query = query.where(
                or_(
                    contains(search, Team.name),
                    user_named(search, Team.supervisor_id),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def list_territories(self) -> list[Territory]:
        return await self._all(
            select(Territory).where(Territory.is_active.is_(True)).order_by(Territory.name)
        )

    async def get_territory_by_id(self, territory_id: UUID) -> Territory | None:
        return await self._one(select(Territory).where(Territory.id == territory_id))

    async def create_team(self, team: Team) -> Team:
        return await self._add(team)
