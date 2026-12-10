from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.billing import ExpenseClaim, ExpenseStatus, Invoice, Payment, PaymentStatus
from app.models.complaint import Complaint, ComplaintStatus
from app.models.user import User
from app.repositories.base import paginate_query
from app.repositories.field_ops_repository import _apply_role_scope


class BillingComplaintsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_invoices(
        self, *, actor: User, page: int = 1, page_size: int = 50
    ) -> tuple[list[Invoice], int]:
        query = (
            select(Invoice)
            .options(selectinload(Invoice.items))
            .order_by(Invoice.invoice_date.desc())
        )
        query = _apply_role_scope(query, Invoice, actor, owner_field="user_id")
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_invoice(self, invoice_id: UUID) -> Invoice | None:
        res = await self.session.execute(
            select(Invoice).options(selectinload(Invoice.items)).where(Invoice.id == invoice_id)
        )
        return res.scalar_one_or_none()

    async def list_payments(
        self,
        *,
        actor: User,
        status: PaymentStatus | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Payment], int]:
        query = select(Payment).order_by(Payment.due_date.asc())
        query = _apply_role_scope(query, Payment, actor, owner_field="user_id")
        if status is not None:
            query = query.where(Payment.status == status)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_payment(self, payment_id: UUID) -> Payment | None:
        res = await self.session.execute(select(Payment).where(Payment.id == payment_id))
        return res.scalar_one_or_none()

    async def list_expenses(
        self,
        *,
        actor: User,
        status: ExpenseStatus | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[ExpenseClaim], int]:
        query = select(ExpenseClaim).order_by(ExpenseClaim.created_at.desc())
        query = _apply_role_scope(query, ExpenseClaim, actor, owner_field="user_id")
        if status is not None:
            query = query.where(ExpenseClaim.status == status)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_expense(self, expense_id: UUID) -> ExpenseClaim | None:
        res = await self.session.execute(select(ExpenseClaim).where(ExpenseClaim.id == expense_id))
        return res.scalar_one_or_none()

    async def list_complaints(
        self,
        *,
        actor: User,
        status: ComplaintStatus | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Complaint], int]:
        query = (
            select(Complaint)
            .options(selectinload(Complaint.comments))
            .order_by(Complaint.created_at.desc())
        )
        query = _apply_role_scope(query, Complaint, actor, owner_field="user_id")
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
