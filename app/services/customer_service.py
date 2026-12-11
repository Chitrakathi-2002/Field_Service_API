from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer
from app.models.user import User
from app.repositories.assignment_repository import AssignmentRepository
from app.repositories.customer_repository import CustomerRepository
from app.schemas.customer import CustomerCreate, CustomerSummary
from app.services.audit_service import AuditService


class CustomerService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.customer_repo = CustomerRepository(session)
        self.assignment_repo = AssignmentRepository(session)
        self.audit = AuditService(session)

    def _to_summary(self, customer: Customer) -> CustomerSummary:
        return CustomerSummary(
            id=customer.id,
            customer_name=customer.customer_name,
            mobile_number=customer.mobile_number,
            email=customer.email,
            address=customer.address,
            created_by_executive_id=customer.created_by_executive_id,
            created_by_executive_name=customer.created_by_executive.full_name,
            supervisor_id=customer.supervisor_id,
            supervisor_name=customer.supervisor.full_name if customer.supervisor else None,
            created_at=customer.created_at,
        )

    async def create_customer(
        self,
        *,
        payload: CustomerCreate,
        actor: User,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> CustomerSummary:
        active_assignment = await self.assignment_repo.get_active_for_executive(actor.id)
        supervisor_id = active_assignment.supervisor_id if active_assignment else None

        customer = Customer(
            customer_name=payload.customer_name.strip(),
            mobile_number=payload.mobile_number.strip(),
            email=payload.email.lower().strip() if payload.email else None,
            address=payload.address.strip() if payload.address else None,
            created_by_executive_id=actor.id,
            supervisor_id=supervisor_id,
        )
        created = await self.customer_repo.create_customer(customer)
        await self.audit.record(
            action="CUSTOMER_CREATED",
            entity_type="customer",
            entity_id=str(created.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "customer_name": created.customer_name,
                "created_by_executive_id": str(actor.id),
                "supervisor_id": str(supervisor_id) if supervisor_id else None,
            },
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        return self._to_summary(created)

    async def list_my_customers(
        self,
        *,
        actor: User,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[CustomerSummary], int]:
        customers, total = await self.customer_repo.list_by_executive(
            executive_id=actor.id,
            page=page,
            page_size=page_size,
        )
        return [self._to_summary(c) for c in customers], total
