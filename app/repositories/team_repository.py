from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.user import Team, Territory, User
from app.repositories.base import contains, paginate_query


class TeamRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, team_id: UUID) -> Team | None:
        result = await self.session.execute(
            select(Team).options(selectinload(Team.members)).where(Team.id == team_id)
        )
        return result.scalar_one_or_none()

    async def get_by_name(self, name: str) -> Team | None:
        result = await self.session.execute(select(Team).where(Team.name == name.strip()))
        return result.scalar_one_or_none()

    async def get_by_supervisor(self, supervisor_id: UUID) -> Team | None:
        """First team (by name) supervised by this user; supervisors may oversee several."""
        teams = await self.list_by_supervisor(supervisor_id)
        return teams[0] if teams else None

    async def list_by_supervisor(self, supervisor_id: UUID) -> list[Team]:
        result = await self.session.execute(
            select(Team)
            .options(selectinload(Team.members))
            .where(Team.supervisor_id == supervisor_id)
            .order_by(Team.name)
        )
        return list(result.scalars().all())

    async def list_by_ids(self, team_ids: set[UUID] | frozenset[UUID]) -> list[Team]:
        if not team_ids:
            return []
        result = await self.session.execute(
            select(Team)
            .options(selectinload(Team.members))
            .where(Team.id.in_(team_ids))
            .order_by(Team.name)
        )
        return list(result.scalars().all())

    async def list_teams(
        self, *, search: str | None = None, page: int = 1, page_size: int = 20
    ) -> tuple[list[Team], int]:
        query = select(Team).options(selectinload(Team.members)).order_by(Team.name, Team.id)
        if search and search.strip():
            query = query.where(
                or_(
                    contains(search, Team.name),
                    Team.supervisor_id.in_(select(User.id).where(contains(search, User.name))),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def list_territories(self) -> list[Territory]:
        result = await self.session.execute(
            select(Territory).where(Territory.is_active.is_(True)).order_by(Territory.name)
        )
        return list(result.scalars().all())

    async def get_territory_by_id(self, territory_id: UUID) -> Territory | None:
        result = await self.session.execute(select(Territory).where(Territory.id == territory_id))
        return result.scalar_one_or_none()

    async def create_team(self, team: Team) -> Team:
        self.session.add(team)
        await self.session.flush()
        return team
