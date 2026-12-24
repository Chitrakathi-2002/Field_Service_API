from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AppException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
)
from app.core.scope import DataScope, resolve_scope
from app.models.billing import (
    ExpenseClaim,
    ExpenseStatus,
    Invoice,
    InvoiceItem,
    Payment,
    PaymentStatus,
)
from app.models.complaint import Complaint, ComplaintComment, ComplaintStatus
from app.models.customer import Customer
from app.models.user import User, UserRole
from app.repositories.billing_complaints_repository import BillingComplaintsRepository
from app.repositories.field_ops_repository import FieldOpsRepository
from app.schemas.billing_complaints import (
    ComplaintCommentCreate,
    ComplaintCommentSummary,
    ComplaintCreate,
    ComplaintStatusUpdate,
    ComplaintSummary,
    ExpenseClaimCreate,
    ExpenseClaimSummary,
    ExpenseDecisionRequest,
    InvoiceCreate,
    InvoiceSummary,
    PaymentSummary,
)
from app.services.audit_service import AuditService
from app.services.name_lookup import attach_names
from app.services.notices import Notices


class BillingComplaintsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = BillingComplaintsRepository(session)
        self.ops_repo = FieldOpsRepository(session)
        self.audit = AuditService(session)

    async def _assert_access(
        self, *, actor: User, owner_id: UUID | None, team_id: UUID | None
    ) -> DataScope:
        scope = await resolve_scope(self.session, actor)
        scope.assert_access(owner_id=owner_id, team_id=team_id)
        return scope

    async def _customer_of(self, record: Payment | Complaint, actor: User) -> Customer:
        """The record's customer, once the actor is known to have access: they recorded it, look
        after the customer, or manage the team."""
        customer = await self.ops_repo.get_customer(record.customer_id)
        assert customer is not None  # foreign key
        scope = await resolve_scope(self.session, actor)
        scope.assert_access(
            owner_id=record.user_id,
            team_id=record.team_id,
            extra_owner_ids=(customer.assigned_user_id,),
        )
        return customer

    async def list_invoices(
        self,
        *,
        actor: User,
        search: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[InvoiceSummary], int]:
        items, total = await self.repo.list_invoices(
            scope=await resolve_scope(self.session, actor),
            search=search,
            from_date=from_date,
            to_date=to_date,
            page=page,
            page_size=page_size,
        )
        summaries = [InvoiceSummary.model_validate(x) for x in items]
        return await attach_names(self.session, summaries), total

    async def create_invoice(self, *, payload: InvoiceCreate, actor: User) -> InvoiceSummary:
        customer = await self.ops_repo.get_customer(payload.customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        if customer.archived_at is not None:
            raise ConflictException(
                "This customer is archived. Restore it first.", code="CUSTOMER_ARCHIVED"
            )
        await self._assert_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )

        total = Decimal("0.00")
        line_items: list[InvoiceItem] = []
        for item in payload.items:
            product = await self.ops_repo.get_product_by_sku(item.product_sku)
            if product is None:
                raise NotFoundException(
                    f"Product {item.product_sku} not found", code="PRODUCT_NOT_FOUND"
                )
            amount = product.rate * item.quantity
            total += amount
            line_items.append(
                InvoiceItem(
                    product_name=product.name,
                    product_sku=product.sku,
                    quantity=item.quantity,
                    rate=product.rate,
                    amount=amount,
                )
            )

        invoice = Invoice(
            invoice_number=f"INV-{uuid4().hex[:8].upper()}",
            customer_id=customer.id,
            user_id=actor.id,
            team_id=actor.team_id or customer.team_id,
            invoice_date=payload.invoice_date,
            total_amount=total,
            items=line_items,
        )
        self.session.add(invoice)
        await self.session.flush()

        # Auto-create Net 30 pending payment in the same transaction
        payment = Payment(
            customer_id=customer.id,
            invoice_id=invoice.id,
            user_id=actor.id,
            team_id=invoice.team_id,
            due_amount=total,
            payment_terms="Net 30",
            due_date=payload.invoice_date + timedelta(days=30),
            status=PaymentStatus.PENDING,
        )
        self.session.add(payment)
        await self.audit.record(
            action="INVOICE_CREATED",
            entity_type="invoice",
            entity_id=str(invoice.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"invoice_number": invoice.invoice_number, "total_amount": str(total)},
        )
        await self.session.commit()
        refreshed = await self.repo.get_invoice(invoice.id)
        return InvoiceSummary.model_validate(refreshed)

    async def list_payments(
        self,
        *,
        actor: User,
        status: PaymentStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[PaymentSummary], int]:
        items, total = await self.repo.list_payments(
            scope=await resolve_scope(self.session, actor),
            status=status,
            search=search,
            page=page,
            page_size=page_size,
        )
        summaries = [PaymentSummary.model_validate(x) for x in items]
        return await attach_names(self.session, summaries), total

    async def collect_payment(
        self, *, payment_id: UUID, collected_amount: Decimal, actor: User
    ) -> PaymentSummary:
        payment = await self.repo.get_payment(payment_id)
        if payment is None:
            raise NotFoundException("Payment not found", code="PAYMENT_NOT_FOUND")
        await self._customer_of(payment, actor)

        if payment.status == PaymentStatus.COLLECTED:
            raise ConflictException("This payment is already fully collected", code="ALREADY_PAID")
        outstanding = payment.due_amount - payment.collected_amount
        if collected_amount > outstanding:
            raise AppException(
                f"Amount exceeds the outstanding balance of {outstanding}",
                code="AMOUNT_EXCEEDS_DUE",
            )
        payment.collected_amount = payment.collected_amount + collected_amount
        payment.collected_date = datetime.now(UTC)
        payment.status = (
            PaymentStatus.COLLECTED
            if payment.collected_amount >= payment.due_amount
            else PaymentStatus.PARTIAL
        )
        await self.audit.record(
            action="PAYMENT_COLLECTED",
            entity_type="payment",
            entity_id=str(payment.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "amount": str(collected_amount),
                "total_collected": str(payment.collected_amount),
                "status": payment.status.value,
            },
        )
        await self.session.commit()
        return PaymentSummary.model_validate(payment)

    async def list_expenses(
        self,
        *,
        actor: User,
        status: ExpenseStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[ExpenseClaimSummary], int]:
        items, total = await self.repo.list_expenses(
            scope=await resolve_scope(self.session, actor),
            status=status,
            search=search,
            page=page,
            page_size=page_size,
        )
        summaries = [ExpenseClaimSummary.model_validate(x) for x in items]
        return await attach_names(self.session, summaries), total

    async def create_expense(
        self, *, payload: ExpenseClaimCreate, actor: User
    ) -> ExpenseClaimSummary:
        claim = ExpenseClaim(
            user_id=actor.id,
            team_id=actor.team_id,
            category=payload.category,
            amount=payload.amount,
            description=payload.description.strip(),
            receipt_url=payload.receipt_url,
        )
        self.session.add(claim)
        await self.session.flush()
        await self.audit.record(
            action="EXPENSE_CREATED",
            entity_type="expense",
            entity_id=str(claim.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"amount": str(claim.amount), "category": claim.category.value},
        )
        from app.services.notification_rules import notify_expense_submitted

        await notify_expense_submitted(self.session, claim)
        await self.session.commit()
        return ExpenseClaimSummary.model_validate(claim)

    async def decide_expense(
        self, *, expense_id: UUID, payload: ExpenseDecisionRequest, actor: User
    ) -> ExpenseClaimSummary:
        if actor.role == UserRole.FIELD_SALES_EXECUTIVE:
            raise ForbiddenException(
                "Executives cannot approve expense claims", code="ROLE_FORBIDDEN"
            )

        claim = await self.repo.get_expense(expense_id)
        if claim is None:
            raise NotFoundException("Expense claim not found", code="EXPENSE_NOT_FOUND")

        if actor.role == UserRole.SALES_SUPERVISOR:
            scope = await resolve_scope(self.session, actor)
            if claim.team_id is None or claim.team_id not in scope.team_ids:
                raise ForbiddenException(
                    "Supervisors can only review claims from their own team",
                    code="TEAM_ISOLATION_DENIED",
                )
            if claim.user_id == actor.id:
                raise AppException(
                    "Supervisors cannot approve their own expense claim",
                    code="SELF_APPROVAL_DENIED",
                )

        if claim.status != ExpenseStatus.PENDING:
            raise ConflictException(
                f"This claim was already {claim.status.value}", code="ALREADY_DECIDED"
            )

        claim.status = ExpenseStatus.APPROVED if payload.approved else ExpenseStatus.REJECTED
        claim.approved_by = actor.id
        claim.approved_at = datetime.now(UTC)
        claim.rejection_reason = None if payload.approved else payload.rejection_reason
        await self.audit.record(
            action="EXPENSE_DECIDED",
            entity_type="expense_claim",
            entity_id=str(claim.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"status": claim.status.value},
        )
        await Notices(self.session).expense_decided(claim, actor)
        await self.session.commit()
        return ExpenseClaimSummary.model_validate(claim)

    async def list_complaints(
        self,
        *,
        actor: User,
        status: ComplaintStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[ComplaintSummary], int]:
        items, total = await self.repo.list_complaints(
            scope=await resolve_scope(self.session, actor),
            status=status,
            search=search,
            page=page,
            page_size=page_size,
        )
        summaries = await attach_names(
            self.session, [ComplaintSummary.model_validate(x) for x in items]
        )
        await attach_names(self.session, [c for s in summaries for c in s.comments])
        return summaries, total

    async def create_complaint(self, *, payload: ComplaintCreate, actor: User) -> ComplaintSummary:
        customer = await self.ops_repo.get_customer(payload.customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        if customer.archived_at is not None:
            raise ConflictException(
                "This customer is archived. Restore it first.", code="CUSTOMER_ARCHIVED"
            )
        await self._assert_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )
        if await self.ops_repo.get_product_by_sku(payload.product_sku) is None:
            raise NotFoundException("Product SKU not found", code="PRODUCT_NOT_FOUND")

        complaint = Complaint(
            complaint_number=f"CMP-{uuid4().hex[:8].upper()}",
            customer_id=customer.id,
            user_id=actor.id,
            team_id=actor.team_id or customer.team_id,
            invoice_id=payload.invoice_id,
            product_sku=payload.product_sku,
            batch_number=payload.batch_number.strip(),
            complaint_type=payload.complaint_type,
            description=payload.description.strip(),
        )
        self.session.add(complaint)
        await self.session.flush()
        await self.audit.record(
            action="COMPLAINT_CREATED",
            entity_type="complaint",
            entity_id=str(complaint.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "complaint_number": complaint.complaint_number,
                "customer_id": str(customer.id),
            },
        )
        await Notices(self.session).complaint_changed(
            complaint, customer, actor, "New complaint", complaint.description
        )
        await self.session.commit()
        refreshed = await self.repo.get_complaint(complaint.id)
        return ComplaintSummary.model_validate(refreshed)

    async def update_complaint_status(
        self, *, complaint_id: UUID, payload: ComplaintStatusUpdate, actor: User
    ) -> ComplaintSummary:
        complaint = await self.repo.get_complaint(complaint_id)
        if complaint is None:
            raise NotFoundException("Complaint not found", code="COMPLAINT_NOT_FOUND")
        customer = await self._customer_of(complaint, actor)

        old_status = complaint.status.value
        newly_escalated = payload.is_escalated is True and not complaint.is_escalated
        complaint.status = payload.status
        await self.audit.record(
            action="COMPLAINT_UPDATED",
            entity_type="complaint",
            entity_id=str(complaint.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"status": old_status},
            new_values={"status": payload.status.value, "is_escalated": payload.is_escalated},
        )
        if payload.resolution_notes is not None:
            complaint.resolution_notes = payload.resolution_notes
        if payload.is_escalated is not None:
            complaint.is_escalated = payload.is_escalated
            complaint.escalated_at = datetime.now(UTC) if payload.is_escalated else None
        if newly_escalated or payload.status.value != old_status:
            await Notices(self.session).complaint_changed(
                complaint,
                customer,
                actor,
                "Complaint escalated" if newly_escalated else f"Complaint {payload.status.value}",
                payload.resolution_notes or f"Status: {payload.status.value}.",
            )
        await self.session.commit()
        refreshed = await self.repo.get_complaint(complaint.id)
        return ComplaintSummary.model_validate(refreshed)

    async def add_complaint_comment(
        self, *, complaint_id: UUID, payload: ComplaintCommentCreate, actor: User
    ) -> ComplaintCommentSummary:
        complaint = await self.repo.get_complaint(complaint_id)
        if complaint is None:
            raise NotFoundException("Complaint not found", code="COMPLAINT_NOT_FOUND")
        customer = await self._customer_of(complaint, actor)

        comment = ComplaintComment(
            complaint_id=complaint.id,
            user_id=actor.id,
            comment=payload.comment.strip(),
        )
        self.session.add(comment)
        await self.session.flush()
        await self.audit.record(
            action="COMPLAINT_COMMENTED",
            entity_type="complaint",
            entity_id=str(complaint.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
        )
        await Notices(self.session).complaint_changed(
            complaint, customer, actor, "New comment", comment.comment
        )
        await self.session.commit()
        return ComplaintCommentSummary.model_validate(comment)
