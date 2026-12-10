from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole
from app.repositories.field_ops_repository import FieldOpsRepository
from app.repositories.team_repository import TeamRepository
from app.repositories.user_repository import UserRepository
from app.schemas.dashboard import DashboardMetric, DashboardResponse


class DashboardService:
    def __init__(self, session: AsyncSession) -> None:
        self.user_repo = UserRepository(session)
        self.team_repo = TeamRepository(session)
        self.ops_repo = FieldOpsRepository(session)

    async def get_dashboard(self, *, current_user: User) -> DashboardResponse:
        today = datetime.now(UTC).date()
        todays_visits = await self.ops_repo.count_visits_for_date(
            actor=current_user, target_date=today
        )
        total_customers = await self.ops_repo.count_customers(actor=current_user)
        active_leads = await self.ops_repo.count_active_leads(actor=current_user)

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
            team = await self.team_repo.get_by_supervisor(current_user.id)
            if team is None and current_user.team_id is not None:
                team = await self.team_repo.get_by_id(current_user.team_id)
            member_count = len(team.members) if team else 0
            return DashboardResponse(
                role=current_user.role,
                scope_label=team.name if team else "Unassigned Team",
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
