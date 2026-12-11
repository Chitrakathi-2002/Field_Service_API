from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import AccountStatus, User
from app.repositories.assignment_repository import AssignmentRepository
from app.repositories.customer_repository import CustomerRepository
from app.schemas.user import ExecutiveSummary


class SupervisorService:
    def __init__(self, session: AsyncSession) -> None:
        self.assignment_repo = AssignmentRepository(session)
        self.customer_repo = CustomerRepository(session)

    async def get_my_team(self, *, supervisor: User) -> list[ExecutiveSummary]:
        assignments = await self.assignment_repo.list_active_for_supervisor(supervisor.id)
        team: list[ExecutiveSummary] = []
        for assignment in assignments:
            exe = assignment.executive
            cust_count = await self.customer_repo.count_by_executive(exe.id)
            team.append(
                ExecutiveSummary(
                    id=exe.id,
                    full_name=exe.full_name,
                    email=exe.email,
                    mobile_number=exe.mobile_number,
                    account_status=AccountStatus(exe.account_status),
                    assigned_supervisor_id=supervisor.id,
                    assigned_supervisor_name=supervisor.full_name,
                    total_customers_added=cust_count,
                    created_at=exe.created_at,
                )
            )
        return team
