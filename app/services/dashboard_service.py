from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import AccountStatus, RoleName, User
from app.repositories.assignment_repository import AssignmentRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.user_repository import UserRepository
from app.schemas.dashboard import (
    AdminDashboardResponse,
    ExecutiveDashboardResponse,
    SupervisorDashboardResponse,
)
from app.schemas.user import SupervisorBrief, UserSummary


class DashboardService:
    def __init__(self, session: AsyncSession) -> None:
        self.user_repo = UserRepository(session)
        self.assignment_repo = AssignmentRepository(session)
        self.customer_repo = CustomerRepository(session)

    async def get_admin_dashboard(self) -> AdminDashboardResponse:
        total_supervisors = await self.user_repo.count_by_role(RoleName.SALES_SUPERVISOR)
        total_executives = await self.user_repo.count_by_role(RoleName.FIELD_SALES_EXECUTIVE)
        total_customers = await self.customer_repo.count_all()
        assigned_executives = await self.assignment_repo.count_active_assignments()
        unassigned_executives = max(0, total_executives - assigned_executives)
        return AdminDashboardResponse(
            total_supervisors=total_supervisors,
            total_executives=total_executives,
            total_customers=total_customers,
            assigned_executives=assigned_executives,
            unassigned_executives=unassigned_executives,
        )

    async def get_supervisor_dashboard(self, *, supervisor: User) -> SupervisorDashboardResponse:
        assignments = await self.assignment_repo.list_active_for_supervisor(supervisor.id)
        total_assigned = len(assignments)
        active_members = sum(
            1 for a in assignments if a.executive.account_status == AccountStatus.ACTIVE.value
        )
        inactive_or_pending = total_assigned - active_members
        total_team_customers = await self.customer_repo.count_by_supervisor(supervisor.id)
        return SupervisorDashboardResponse(
            total_assigned_executives=total_assigned,
            total_team_customers=total_team_customers,
            active_team_members=active_members,
            inactive_or_pending_team_members=inactive_or_pending,
        )

    async def get_executive_dashboard(self, *, executive: User) -> ExecutiveDashboardResponse:
        my_total_customers = await self.customer_repo.count_by_executive(executive.id)
        active_assignment = await self.assignment_repo.get_active_for_executive(executive.id)
        supervisor_brief = (
            SupervisorBrief(
                id=active_assignment.supervisor.id,
                full_name=active_assignment.supervisor.full_name,
                email=active_assignment.supervisor.email,
                mobile_number=active_assignment.supervisor.mobile_number,
            )
            if active_assignment
            else None
        )
        return ExecutiveDashboardResponse(
            my_total_customers=my_total_customers,
            assigned_supervisor=supervisor_brief,
            account_info=UserSummary.model_validate(executive),
        )
