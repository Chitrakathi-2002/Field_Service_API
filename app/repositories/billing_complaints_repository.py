from datetime import date
from uuid import UUID

from sqlalchemy import ColumnElement, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.clock import business_today
from app.core.scope import DataScope
from app.models.billing import ExpenseClaim, ExpenseStatus, Invoice, Payment, PaymentStatus
from app.models.complaint import Complaint, ComplaintStatus
from app.models.customer import Customer
from app.models.user import User
from app.repositories.base import contains, paginate_query


def _customer_named(search: str, column: ColumnElement) -> ColumnElement[bool]:
    return column.in_(select(Customer.id).where(contains(search, Customer.company_name)))


def _user_named(search: str, column: ColumnElement) -> ColumnElement[bool]:
    return column.in_(select(User.id).where(contains(search, User.name)))


class BillingComplaintsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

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
                    _customer_named(search, Invoice.customer_id),
                    _user_named(search, Invoice.user_id),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_invoice(self, invoice_id: UUID) -> Invoice | None:
        res = await self.session.execute(
            select(Invoice).options(selectinload(Invoice.items)).where(Invoice.id == invoice_id)
        )
        return res.scalar_one_or_none()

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
                    _customer_named(search, Payment.customer_id),
                    Payment.invoice_id.in_(
                        select(Invoice.id).where(contains(search, Invoice.invoice_number))
                    ),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_payment(self, payment_id: UUID) -> Payment | None:
        res = await self.session.execute(select(Payment).where(Payment.id == payment_id))
        return res.scalar_one_or_none()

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
                    _user_named(search, ExpenseClaim.user_id),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_expense(self, expense_id: UUID) -> ExpenseClaim | None:
        res = await self.session.execute(select(ExpenseClaim).where(ExpenseClaim.id == expense_id))
        return res.scalar_one_or_none()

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
                    _customer_named(search, Complaint.customer_id),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_complaint(self, complaint_id: UUID) -> Complaint | None:
        res = await self.session.execute(
            select(Complaint)
            .options(selectinload(Complaint.comments))
            .where(Complaint.id == complaint_id)
        )
        return res.scalar_one_or_none()
