from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ConflictException, NotFoundException
from app.models.user import AccountStatus, AssignmentStatus, RoleName, User
from app.repositories.assignment_repository import AssignmentRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.user_repository import UserRepository
from app.schemas.assignment import AssignmentResponse
from app.schemas.user import ExecutiveSummary, SupervisorSummary
from app.services.audit_service import AuditService


class AdminService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.assignment_repo = AssignmentRepository(session)
        self.customer_repo = CustomerRepository(session)
        self.audit = AuditService(session)

    async def list_supervisors(
        self, *, page: int = 1, page_size: int = 20, search: str | None = None
    ) -> tuple[list[SupervisorSummary], int]:
        supervisors, total = await self.user_repo.list_by_role(
            role_name=RoleName.SALES_SUPERVISOR,
            page=page,
            page_size=page_size,
            search=search,
        )
        summaries: list[SupervisorSummary] = []
        for sup in supervisors:
            exec_count = await self.assignment_repo.count_for_supervisor(sup.id)
            cust_count = await self.customer_repo.count_by_supervisor(sup.id)
            summaries.append(
                SupervisorSummary(
                    id=sup.id,
                    full_name=sup.full_name,
                    email=sup.email,
                    mobile_number=sup.mobile_number,
                    account_status=AccountStatus(sup.account_status),
                    assigned_executives_count=exec_count,
                    team_customers_count=cust_count,
                    created_at=sup.created_at,
                )
            )
        return summaries, total

    async def list_executives(
        self, *, page: int = 1, page_size: int = 20, search: str | None = None
    ) -> tuple[list[ExecutiveSummary], int]:
        executives, total = await self.user_repo.list_by_role(
            role_name=RoleName.FIELD_SALES_EXECUTIVE,
            page=page,
            page_size=page_size,
            search=search,
        )
        summaries: list[ExecutiveSummary] = []
        for exe in executives:
            active_assignment = await self.assignment_repo.get_active_for_executive(exe.id)
            cust_count = await self.customer_repo.count_by_executive(exe.id)
            summaries.append(
                ExecutiveSummary(
                    id=exe.id,
                    full_name=exe.full_name,
                    email=exe.email,
                    mobile_number=exe.mobile_number,
                    account_status=AccountStatus(exe.account_status),
                    assigned_supervisor_id=(
                        active_assignment.supervisor_id if active_assignment else None
                    ),
                    assigned_supervisor_name=(
                        active_assignment.supervisor.full_name if active_assignment else None
                    ),
                    total_customers_added=cust_count,
                    created_at=exe.created_at,
                )
            )
        return summaries, total

    async def assign_executive_to_supervisor(
        self,
        *,
        executive_id: UUID,
        supervisor_id: UUID,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AssignmentResponse:
        executive = await self.user_repo.get_by_id(executive_id)
        if executive is None:
            raise NotFoundException("Field Sales Executive not found", code="EXECUTIVE_NOT_FOUND")
        if executive.role != RoleName.FIELD_SALES_EXECUTIVE:
            raise AppException(
                "Target user must have FIELD_SALES_EXECUTIVE role", code="INVALID_EXECUTIVE_ROLE"
            )

        supervisor = await self.user_repo.get_by_id(supervisor_id)
        if supervisor is None:
            raise NotFoundException("Sales Supervisor not found", code="SUPERVISOR_NOT_FOUND")
        if supervisor.role != RoleName.SALES_SUPERVISOR:
            raise AppException(
                "Assigned supervisor must have SALES_SUPERVISOR role",
                code="INVALID_SUPERVISOR_ROLE",
            )

        existing = await self.assignment_repo.get_active_for_executive(executive_id)
        if existing is not None and existing.supervisor_id == supervisor_id:
            raise ConflictException(
                "Executive is already actively assigned to this supervisor",
                code="DUPLICATE_ACTIVE_ASSIGNMENT",
            )

        assignment = await self.assignment_repo.assign_executive(
            supervisor_id=supervisor_id,
            executive_id=executive_id,
            assigned_by=actor.id,
        )
        await self.audit.record(
            action="EXECUTIVE_ASSIGNED_TO_SUPERVISOR",
            entity_type="supervisor_executive_assignment",
            entity_id=str(assignment.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"supervisor_id": str(existing.supervisor_id)} if existing else None,
            new_values={
                "executive_id": str(executive_id),
                "supervisor_id": str(supervisor_id),
            },
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()

        return AssignmentResponse(
            id=assignment.id,
            supervisor_id=supervisor.id,
            supervisor_name=supervisor.full_name,
            executive_id=executive.id,
            executive_name=executive.full_name,
            assigned_by=assignment.assigned_by,
            assigned_at=assignment.assigned_at,
            effective_end_at=assignment.effective_end_at,
            assignment_status=AssignmentStatus(assignment.assignment_status),
        )
