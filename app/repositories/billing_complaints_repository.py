from datetime import date
from uuid import UUID

from sqlalchemy import case, or_, select
from sqlalchemy.orm import selectinload

from app.core.clock import business_today
from app.core.scope import DataScope
from app.models.billing import ExpenseClaim, ExpenseStatus, Invoice, Payment, PaymentStatus
from app.models.complaint import Complaint, ComplaintStatus
from app.repositories.base import (
    BaseRepository,
    contains,
    customer_named,
    paginate_query,
    user_named,
)


class BillingComplaintsRepository(BaseRepository):
    async def list_invoices(
        self,
        *,
        scope: DataScope,
        search: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Invoice], int]:
        query = (
            select(Invoice)
            .options(selectinload(Invoice.items))
            .order_by(Invoice.invoice_date.desc(), Invoice.id)
        )
        query = scope.apply_to_customer_records(query, Invoice)
        if from_date is not None:
            query = query.where(Invoice.invoice_date >= from_date)
        if to_date is not None:
            query = query.where(Invoice.invoice_date <= to_date)
        if search and search.strip():
            query = query.where(
                or_(
                    contains(search, Invoice.invoice_number),
                    customer_named(search, Invoice.customer_id),
                    user_named(search, Invoice.user_id),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_invoice(self, invoice_id: UUID) -> Invoice | None:
        return await self._one(
            select(Invoice).options(selectinload(Invoice.items)).where(Invoice.id == invoice_id)
        )

    async def list_payments(
        self,
        *,
        scope: DataScope,
        status: PaymentStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Payment], int]:
        # Money still to collect first (longest overdue on top), then the latest collected.
        collected = Payment.status == PaymentStatus.COLLECTED
        query = select(Payment).order_by(
            case((collected, 1), else_=0),
            case((collected, None), else_=Payment.due_date).asc(),
            Payment.due_date.desc(),
            Payment.id,
        )
        query = scope.apply_to_customer_records(query, Payment)
        if status == PaymentStatus.OVERDUE:
            # Overdue is a matter of dates: rows keep "pending" or "partial" past the due date.
            query = query.where(
                Payment.status != PaymentStatus.COLLECTED, Payment.due_date < business_today()
            )
        elif status is not None:
            query = query.where(Payment.status == status)
        if search and search.strip():
            query = query.where(
                or_(
                    customer_named(search, Payment.customer_id),
                    Payment.invoice_id.in_(
                        select(Invoice.id).where(contains(search, Invoice.invoice_number))
                    ),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_payment(self, payment_id: UUID, *, lock: bool = False) -> Payment | None:
        query = select(Payment).where(Payment.id == payment_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self._one(query)

    async def list_expenses(
        self,
        *,
        scope: DataScope,
        status: ExpenseStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[ExpenseClaim], int]:
        query = select(ExpenseClaim).order_by(ExpenseClaim.created_at.desc(), ExpenseClaim.id)
        query = scope.apply(query, ExpenseClaim, owner_field="user_id")
        if status is not None:
            query = query.where(ExpenseClaim.status == status)
        if search and search.strip():
            query = query.where(
                or_(
                    contains(search, ExpenseClaim.description),
                    user_named(search, ExpenseClaim.user_id),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_expense(self, expense_id: UUID) -> ExpenseClaim | None:
        return await self._one(select(ExpenseClaim).where(ExpenseClaim.id == expense_id))

    async def list_complaints(
        self,
        *,
        scope: DataScope,
        status: ComplaintStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Complaint], int]:
        query = (
            select(Complaint)
            .options(selectinload(Complaint.comments))
            .order_by(Complaint.created_at.desc(), Complaint.id)
        )
        query = scope.apply_to_customer_records(query, Complaint)
        if status is not None:
            query = query.where(Complaint.status == status)
        if search and search.strip():
            query = query.where(
                or_(
                    contains(
                        search,
                        Complaint.complaint_number,
                        Complaint.product_sku,
                        Complaint.batch_number,
                        Complaint.description,
                    ),
                    customer_named(search, Complaint.customer_id),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_complaint(self, complaint_id: UUID) -> Complaint | None:
        return await self._one(
            select(Complaint)
            .options(selectinload(Complaint.comments))
            .where(Complaint.id == complaint_id)
        )
