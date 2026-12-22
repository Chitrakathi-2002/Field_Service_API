from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.scope import DataScope
from app.models.billing import ExpenseClaim, ExpenseStatus, Invoice, Payment, PaymentStatus
from app.models.complaint import Complaint, ComplaintStatus
from app.repositories.base import paginate_query


class BillingComplaintsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_invoices(
        self, *, scope: DataScope, page: int = 1, page_size: int = 50
    ) -> tuple[list[Invoice], int]:
        query = (
            select(Invoice)
            .options(selectinload(Invoice.items))
            .order_by(Invoice.invoice_date.desc())
        )
        query = scope.apply(query, Invoice, owner_field="user_id")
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
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Payment], int]:
        query = select(Payment).order_by(Payment.due_date.asc())
        query = scope.apply(query, Payment, owner_field="user_id")
        if status is not None:
            query = query.where(Payment.status == status)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_payment(self, payment_id: UUID) -> Payment | None:
        res = await self.session.execute(select(Payment).where(Payment.id == payment_id))
        return res.scalar_one_or_none()

    async def list_expenses(
        self,
        *,
        scope: DataScope,
        status: ExpenseStatus | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[ExpenseClaim], int]:
        query = select(ExpenseClaim).order_by(ExpenseClaim.created_at.desc())
        query = scope.apply(query, ExpenseClaim, owner_field="user_id")
        if status is not None:
            query = query.where(ExpenseClaim.status == status)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_expense(self, expense_id: UUID) -> ExpenseClaim | None:
        res = await self.session.execute(select(ExpenseClaim).where(ExpenseClaim.id == expense_id))
        return res.scalar_one_or_none()

    async def list_complaints(
        self,
        *,
        scope: DataScope,
        status: ComplaintStatus | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Complaint], int]:
        query = (
            select(Complaint)
            .options(selectinload(Complaint.comments))
            .order_by(Complaint.created_at.desc())
        )
        query = scope.apply(query, Complaint, owner_field="user_id")
        if status is not None:
            query = query.where(Complaint.status == status)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_complaint(self, complaint_id: UUID) -> Complaint | None:
        res = await self.session.execute(
            select(Complaint)
            .options(selectinload(Complaint.comments))
            .where(Complaint.id == complaint_id)
        )
        return res.scalar_one_or_none()
