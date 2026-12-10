from datetime import date
from uuid import UUID

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer, CustomerSegment, Product
from app.models.lead import Lead, LeadStatus, SampleTrial
from app.models.user import User, UserRole
from app.models.visit import FollowUp, Visit
from app.repositories.base import paginate_query


def _apply_role_scope(
    query: Select,
    model: type,
    actor: User,
    *,
    owner_field: str = "user_id",
) -> Select:
    """Enforce mandatory server-side RBAC + team/owner data isolation."""
    if actor.role == UserRole.SALES_ADMINISTRATOR:
        return query
    if actor.role == UserRole.SALES_SUPERVISOR:
        return query.where(model.team_id == actor.team_id)
    return query.where(getattr(model, owner_field) == actor.id)


class FieldOpsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_products(self) -> list[Product]:
        res = await self.session.execute(
            select(Product).where(Product.is_active.is_(True)).order_by(Product.name)
        )
        return list(res.scalars().all())

    async def get_product_by_sku(self, sku: str) -> Product | None:
        res = await self.session.execute(select(Product).where(Product.sku == sku))
        return res.scalar_one_or_none()

    async def list_customers(
        self,
        *,
        actor: User,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        segment: CustomerSegment | None = None,
        status: str | None = None,
    ) -> tuple[list[Customer], int]:
        query = select(Customer).order_by(Customer.created_at.desc())
        query = _apply_role_scope(query, Customer, actor, owner_field="assigned_user_id")
        if segment is not None:
            query = query.where(Customer.segment == segment)
        if status:
            query = query.where(Customer.status == status.lower().strip())
        if search:
            term = f"%{search.strip()}%"
            query = query.where(
                or_(
                    Customer.company_name.ilike(term),
                    Customer.contact_person.ilike(term),
                    Customer.city.ilike(term),
                    Customer.mobile.ilike(term),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_customer(self, customer_id: UUID) -> Customer | None:
        res = await self.session.execute(select(Customer).where(Customer.id == customer_id))
        return res.scalar_one_or_none()

    async def count_customers(self, *, actor: User) -> int:
        query = select(func.count(Customer.id))
        query = _apply_role_scope(query, Customer, actor, owner_field="assigned_user_id")
        return int((await self.session.execute(query)).scalar_one())

    async def list_visits(
        self,
        *,
        actor: User,
        visit_date: date | None = None,
        customer_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Visit], int]:
        query = select(Visit).order_by(Visit.visit_date.desc(), Visit.visit_time.desc())
        query = _apply_role_scope(query, Visit, actor, owner_field="user_id")
        if visit_date is not None:
            query = query.where(Visit.visit_date == visit_date)
        if customer_id is not None:
            query = query.where(Visit.customer_id == customer_id)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_visit(self, visit_id: UUID) -> Visit | None:
        res = await self.session.execute(select(Visit).where(Visit.id == visit_id))
        return res.scalar_one_or_none()

    async def count_visits_for_date(self, *, actor: User, target_date: date) -> int:
        query = select(func.count(Visit.id)).where(Visit.visit_date == target_date)
        query = _apply_role_scope(query, Visit, actor, owner_field="user_id")
        return int((await self.session.execute(query)).scalar_one())

    async def list_follow_ups(
        self,
        *,
        actor: User,
        customer_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[FollowUp], int]:
        query = select(FollowUp).order_by(
            FollowUp.scheduled_date.asc(), FollowUp.scheduled_time.asc()
        )
        query = _apply_role_scope(query, FollowUp, actor, owner_field="user_id")
        if customer_id is not None:
            query = query.where(FollowUp.customer_id == customer_id)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def list_leads(
        self,
        *,
        actor: User,
        status: LeadStatus | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Lead], int]:
        query = select(Lead).order_by(Lead.created_at.desc())
        query = _apply_role_scope(query, Lead, actor, owner_field="user_id")
        if status is not None:
            query = query.where(Lead.status == status)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_lead(self, lead_id: UUID) -> Lead | None:
        res = await self.session.execute(select(Lead).where(Lead.id == lead_id))
        return res.scalar_one_or_none()

    async def count_active_leads(self, *, actor: User) -> int:
        query = select(func.count(Lead.id)).where(
            Lead.status.notin_([LeadStatus.CONVERTED, LeadStatus.LOST])
        )
        query = _apply_role_scope(query, Lead, actor, owner_field="user_id")
        return int((await self.session.execute(query)).scalar_one())

    async def list_sample_trials(
        self,
        *,
        actor: User,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[SampleTrial], int]:
        query = select(SampleTrial).order_by(SampleTrial.created_at.desc())
        query = _apply_role_scope(query, SampleTrial, actor, owner_field="user_id")
        return await paginate_query(self.session, query, page=page, page_size=page_size)
