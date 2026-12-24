from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.core.scope import resolve_scope
from app.models.user import User, UserRole
from app.repositories.field_ops_repository import FieldOpsRepository
from app.repositories.team_repository import TeamRepository
from app.repositories.user_repository import UserRepository
from app.schemas.dashboard import DashboardMetric, DashboardResponse


class DashboardService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.team_repo = TeamRepository(session)
        self.ops_repo = FieldOpsRepository(session)

    async def get_dashboard(self, *, current_user: User) -> DashboardResponse:
        # "Today" is the business-local day (e.g. IST), not the UTC date.
        today = business_today()
        scope = await resolve_scope(self.session, current_user)
        todays_visits = await self.ops_repo.count_visits_for_date(scope=scope, target_date=today)
        total_customers = await self.ops_repo.count_customers(scope=scope)
        active_leads = await self.ops_repo.count_active_leads(scope=scope)

        if current_user.role == UserRole.SALES_ADMINISTRATOR:
            total_users = await self.user_repo.count_by_role(active_only=False)
            _, total_teams = await self.team_repo.list_teams(page=1, page_size=1)
            return DashboardResponse(
                role=current_user.role,
                scope_label="Organization Overview",
                metrics=[
                    DashboardMetric(key="total_users", label="Total Users", value=str(total_users)),
                    DashboardMetric(key="total_teams", label="Sales Teams", value=str(total_teams)),
                    DashboardMetric(
                        key="total_customers", label="Customers", value=str(total_customers)
                    ),
                    DashboardMetric(
                        key="active_leads", label="Active Leads", value=str(active_leads)
                    ),
                ],
            )

        if current_user.role == UserRole.SALES_SUPERVISOR:
            teams = await self.team_repo.list_by_ids(scope.team_ids)
            member_count = sum(
                1
                for t in teams
                for m in t.members
                if m.role == UserRole.FIELD_SALES_EXECUTIVE and m.is_active
            )
            if not teams:
                label = "Unassigned Team"
            elif len(teams) == 1:
                label = teams[0].name
            else:
                label = f"{len(teams)} teams"
            return DashboardResponse(
                role=current_user.role,
                scope_label=label,
                metrics=[
                    DashboardMetric(
                        key="team_members", label="Team Members", value=str(member_count)
                    ),
                    DashboardMetric(
                        key="todays_visits", label="Today's Visits", value=str(todays_visits)
                    ),
                    DashboardMetric(
                        key="team_customers", label="Team Customers", value=str(total_customers)
                    ),
                    DashboardMetric(
                        key="active_leads", label="Team Leads", value=str(active_leads)
                    ),
                ],
            )

        team = (
            await self.team_repo.get_by_id(current_user.team_id)
            if current_user.team_id is not None
            else None
        )
        return DashboardResponse(
            role=current_user.role,
            scope_label=team.name if team else "Personal Workspace",
            metrics=[
                DashboardMetric(
                    key="todays_visits", label="Today's Visits", value=str(todays_visits)
                ),
                DashboardMetric(
                    key="my_customers", label="My Customers", value=str(total_customers)
                ),
                DashboardMetric(key="my_leads", label="Active Leads", value=str(active_leads)),
                DashboardMetric(
                    key="region", label="Region", value=current_user.region or "Unassigned"
                ),
            ],
        )
