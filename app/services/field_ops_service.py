from datetime import date
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ForbiddenException, NotFoundException
from app.models.customer import Customer, CustomerSegment
from app.models.lead import Lead, LeadStatus, SampleTrial
from app.models.user import User, UserRole
from app.models.visit import FollowUp, Visit
from app.repositories.field_ops_repository import FieldOpsRepository
from app.repositories.user_repository import UserRepository
from app.schemas.field_ops import (
    CustomerCreate,
    CustomerSummary,
    CustomerUpdate,
    FollowUpCreate,
    FollowUpSummary,
    LeadCreate,
    LeadSummary,
    ProductSummary,
    SampleTrialCreate,
    SampleTrialSummary,
    VisitCreate,
    VisitStatusUpdate,
    VisitSummary,
)
from app.services.audit_service import AuditService


class FieldOpsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = FieldOpsRepository(session)
        self.user_repo = UserRepository(session)
        self.audit = AuditService(session)

    def _assert_record_access(
        self, *, actor: User, owner_id: UUID | None, team_id: UUID | None
    ) -> None:
        if actor.role == UserRole.SALES_ADMINISTRATOR:
            return
        if actor.role == UserRole.SALES_SUPERVISOR:
            if actor.team_id is None or team_id != actor.team_id:
                raise ForbiddenException(
                    "Access denied for another team's record", code="TEAM_ISOLATION_DENIED"
                )
            return
        if owner_id != actor.id:
            raise ForbiddenException(
                "Access denied for another executive's record", code="IDOR_DENIED"
            )

    async def list_products(self) -> list[ProductSummary]:
        return [ProductSummary.model_validate(p) for p in await self.repo.list_products()]

    async def list_customers(
        self,
        *,
        actor: User,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        segment: CustomerSegment | None = None,
        status: str | None = None,
    ) -> tuple[list[CustomerSummary], int]:
        items, total = await self.repo.list_customers(
            actor=actor,
            page=page,
            page_size=page_size,
            search=search,
            segment=segment,
            status=status,
        )
        return [CustomerSummary.model_validate(c) for c in items], total

    async def get_customer(self, *, customer_id: UUID, actor: User) -> CustomerSummary:
        customer = await self.repo.get_customer(customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        self._assert_record_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )
        return CustomerSummary.model_validate(customer)

    async def create_customer(self, *, payload: CustomerCreate, actor: User) -> CustomerSummary:
        assigned_id = actor.id
        team_id = actor.team_id
        if actor.role == UserRole.SALES_ADMINISTRATOR and payload.assigned_user_id is not None:
            assignee = await self.user_repo.get_by_id(payload.assigned_user_id)
            if assignee is None:
                raise NotFoundException("Assigned user not found", code="USER_NOT_FOUND")
            assigned_id = assignee.id
            team_id = assignee.team_id

        customer = Customer(
            company_name=payload.company_name.strip(),
            contact_person=payload.contact_person.strip(),
            mobile=payload.mobile.strip(),
            whatsapp=payload.whatsapp,
            email=str(payload.email) if payload.email else None,
            segment=payload.segment,
            location=payload.location.strip(),
            city=payload.city.strip(),
            territory_id=payload.territory_id or actor.territory_id,
            team_id=team_id,
            assigned_user_id=assigned_id,
            risk_category=payload.risk_category,
            estimated_monthly_consumption=payload.estimated_monthly_consumption,
            consumption_unit=payload.consumption_unit,
            product_interest=payload.product_interest,
        )
        self.session.add(customer)
        await self.session.flush()
        await self.audit.record(
            action="CUSTOMER_CREATED",
            entity_type="customer",
            entity_id=str(customer.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"company_name": customer.company_name},
        )
        await self.session.commit()
        return CustomerSummary.model_validate(customer)

    async def update_customer(
        self, *, customer_id: UUID, payload: CustomerUpdate, actor: User
    ) -> CustomerSummary:
        customer = await self.repo.get_customer(customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        self._assert_record_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )

        for field, value in payload.model_dump(exclude_unset=True).items():
            if field == "assigned_user_id" and actor.role != UserRole.SALES_ADMINISTRATOR:
                continue
            setattr(
                customer, field, str(value) if field == "email" and value is not None else value
            )

        await self.session.commit()
        return CustomerSummary.model_validate(customer)

    async def delete_customer(self, *, customer_id: UUID, actor: User) -> None:
        customer = await self.repo.get_customer(customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        self._assert_record_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )
        await self.session.delete(customer)
        await self.session.commit()

    async def list_visits(
        self,
        *,
        actor: User,
        visit_date: date | None = None,
        customer_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[VisitSummary], int]:
        items, total = await self.repo.list_visits(
            actor=actor,
            visit_date=visit_date,
            customer_id=customer_id,
            page=page,
            page_size=page_size,
        )
        return [VisitSummary.model_validate(v) for v in items], total

    async def create_visit(self, *, payload: VisitCreate, actor: User) -> VisitSummary:
        customer = await self.repo.get_customer(payload.customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        self._assert_record_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )

        visit = Visit(
            customer_id=customer.id,
            user_id=actor.id,
            team_id=actor.team_id or customer.team_id,
            visit_date=payload.visit_date,
            visit_time=payload.visit_time,
            location_lat=payload.location_lat,
            location_lng=payload.location_lng,
            visit_purpose=payload.visit_purpose.strip(),
            meeting_person=payload.meeting_person,
            discussion_summary=payload.discussion_summary,
            order_expected=payload.order_expected,
            issues_raised=payload.issues_raised,
            issue_description=payload.issue_description,
            status=payload.status,
        )
        self.session.add(visit)
        await self.session.commit()
        return VisitSummary.model_validate(visit)

    async def update_visit_status(
        self, *, visit_id: UUID, payload: VisitStatusUpdate, actor: User
    ) -> VisitSummary:
        visit = await self.repo.get_visit(visit_id)
        if visit is None:
            raise NotFoundException("Visit not found", code="VISIT_NOT_FOUND")
        self._assert_record_access(actor=actor, owner_id=visit.user_id, team_id=visit.team_id)
        visit.status = payload.status
        if payload.discussion_summary is not None:
            visit.discussion_summary = payload.discussion_summary
        await self.session.commit()
        return VisitSummary.model_validate(visit)

    async def list_follow_ups(
        self, *, actor: User, customer_id: UUID | None = None
    ) -> list[FollowUpSummary]:
        items, _ = await self.repo.list_follow_ups(actor=actor, customer_id=customer_id)
        return [FollowUpSummary.model_validate(f) for f in items]

    async def create_follow_up(self, *, payload: FollowUpCreate, actor: User) -> FollowUpSummary:
        customer = await self.repo.get_customer(payload.customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        self._assert_record_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )
        follow_up = FollowUp(
            customer_id=customer.id,
            user_id=actor.id,
            assigned_to_user_id=payload.assigned_to_user_id or actor.id,
            team_id=actor.team_id or customer.team_id,
            follow_up_type=payload.follow_up_type,
            scheduled_date=payload.scheduled_date,
            scheduled_time=payload.scheduled_time,
            reminder_enabled=payload.reminder_enabled,
            reminder_offset_minutes=payload.reminder_offset_minutes,
            notify_via=",".join(payload.notify_via),
            objective=payload.objective.strip(),
            key_points=payload.key_points,
        )
        self.session.add(follow_up)
        await self.session.commit()
        return FollowUpSummary.model_validate(follow_up)

    async def list_leads(
        self, *, actor: User, status: LeadStatus | None = None
    ) -> list[LeadSummary]:
        items, _ = await self.repo.list_leads(actor=actor, status=status)
        return [LeadSummary.model_validate(item) for item in items]

    async def create_lead(self, *, payload: LeadCreate, actor: User) -> LeadSummary:
        lead = Lead(
            company_name=payload.company_name.strip(),
            contact_person=payload.contact_person.strip(),
            phone=payload.phone.strip(),
            segment=payload.segment,
            territory_id=payload.territory_id or actor.territory_id,
            team_id=actor.team_id,
            user_id=actor.id,
            estimated_monthly_consumption=payload.estimated_monthly_consumption,
            consumption_unit=payload.consumption_unit,
            deal_value=payload.deal_value,
            notes=payload.notes,
            status=payload.status,
        )
        self.session.add(lead)
        await self.session.commit()
        return LeadSummary.model_validate(lead)

    async def update_lead_status(
        self, *, lead_id: UUID, status: LeadStatus, actor: User
    ) -> LeadSummary:
        lead = await self.repo.get_lead(lead_id)
        if lead is None:
            raise NotFoundException("Lead not found", code="LEAD_NOT_FOUND")
        self._assert_record_access(actor=actor, owner_id=lead.user_id, team_id=lead.team_id)
        old_status = lead.status.value
        lead.status = status
        await self.audit.record(
            action="LEAD_STATUS_UPDATED",
            entity_type="lead",
            entity_id=str(lead.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"status": old_status},
            new_values={"status": status.value},
        )
        await self.session.commit()
        return LeadSummary.model_validate(lead)

    async def list_sample_trials(self, *, actor: User) -> list[SampleTrialSummary]:
        items, _ = await self.repo.list_sample_trials(actor=actor)
        return [SampleTrialSummary.model_validate(t) for t in items]

    async def create_sample_trial(
        self, *, payload: SampleTrialCreate, actor: User
    ) -> SampleTrialSummary:
        if (payload.lead_id is None and payload.customer_id is None) or (
            payload.lead_id is not None and payload.customer_id is not None
        ):
            raise AppException(
                "Provide exactly one of lead_id or customer_id", code="INVALID_TARGET"
            )

        if await self.repo.get_product_by_sku(payload.product_sku) is None:
            raise NotFoundException("Product SKU not found", code="PRODUCT_NOT_FOUND")

        if payload.lead_id is not None:
            lead = await self.repo.get_lead(payload.lead_id)
            if lead is None:
                raise NotFoundException("Lead not found", code="LEAD_NOT_FOUND")
            self._assert_record_access(actor=actor, owner_id=lead.user_id, team_id=lead.team_id)

        if payload.customer_id is not None:
            cust = await self.repo.get_customer(payload.customer_id)
            if cust is None:
                raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
            self._assert_record_access(
                actor=actor, owner_id=cust.assigned_user_id, team_id=cust.team_id
            )

        trial = SampleTrial(
            lead_id=payload.lead_id,
            customer_id=payload.customer_id,
            user_id=actor.id,
            team_id=actor.team_id,
            product_sku=payload.product_sku,
            quantity=payload.quantity,
            machine_rpm=payload.machine_rpm,
            thread_tension=payload.thread_tension,
            status=payload.status,
            feedback_notes=payload.feedback_notes,
        )
        self.session.add(trial)
        await self.session.commit()
        return SampleTrialSummary.model_validate(trial)
