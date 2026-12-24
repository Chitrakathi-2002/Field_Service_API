from datetime import date
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.scope import DataScope
from app.models.customer import Customer, CustomerSegment, Product
from app.models.lead import Lead, LeadStatus, SampleTrial
from app.models.user import User
from app.models.visit import FollowUp, FollowUpStatus, Visit, VisitStatus
from app.repositories.base import contains, paginate_query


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
        scope: DataScope,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        segment: CustomerSegment | None = None,
        status: str | None = None,
        include_archived: bool = False,
        archived: bool = False,
    ) -> tuple[list[Customer], int]:
        query = select(Customer).order_by(Customer.created_at.desc(), Customer.id)
        query = scope.apply(query, Customer, owner_field="assigned_user_id")
        if archived:
            query = query.where(
                Customer.archived_at.is_not(None), Customer.merged_into_id.is_(None)
            )
        elif not include_archived:
            query = query.where(Customer.archived_at.is_(None))
        if segment is not None:
            query = query.where(Customer.segment == segment)
        if status:
            query = query.where(Customer.status == status.lower().strip())
        if search and search.strip():
            query = query.where(
                contains(
                    search,
                    Customer.company_name,
                    Customer.contact_person,
                    Customer.city,
                    Customer.mobile,
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_customer(self, customer_id: UUID) -> Customer | None:
        res = await self.session.execute(select(Customer).where(Customer.id == customer_id))
        return res.scalar_one_or_none()

    async def count_customers(self, *, scope: DataScope) -> int:
        query = select(func.count(Customer.id)).where(Customer.archived_at.is_(None))
        query = scope.apply(query, Customer, owner_field="assigned_user_id")
        return int((await self.session.execute(query)).scalar_one())

    async def list_visits(
        self,
        *,
        scope: DataScope,
        visit_date: date | None = None,
        customer_id: UUID | None = None,
        status: VisitStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Visit], int]:
        query = select(Visit).order_by(Visit.visit_date.desc(), Visit.visit_time.desc(), Visit.id)
        query = scope.apply(query, Visit, owner_field="user_id")
        if visit_date is not None:
            query = query.where(Visit.visit_date == visit_date)
        if customer_id is not None:
            query = query.where(Visit.customer_id == customer_id)
        if status is not None:
            query = query.where(Visit.status == status)
        if search and search.strip():
            query = query.where(
                or_(
                    contains(search, Visit.visit_purpose),
                    Visit.customer_id.in_(
                        select(Customer.id).where(contains(search, Customer.company_name))
                    ),
                    Visit.user_id.in_(select(User.id).where(contains(search, User.name))),
                )
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_visit(self, visit_id: UUID) -> Visit | None:
        res = await self.session.execute(select(Visit).where(Visit.id == visit_id))
        return res.scalar_one_or_none()

    async def count_visits_for_date(self, *, scope: DataScope, target_date: date) -> int:
        query = select(func.count(Visit.id)).where(Visit.visit_date == target_date)
        query = scope.apply(query, Visit, owner_field="user_id")
        return int((await self.session.execute(query)).scalar_one())

    async def list_follow_ups(
        self,
        *,
        scope: DataScope,
        customer_id: UUID | None = None,
        lead_id: UUID | None = None,
        due: str | None = None,
        today: date | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[FollowUp], int]:
        query = select(FollowUp).order_by(
            FollowUp.scheduled_date.asc(), FollowUp.scheduled_time.asc(), FollowUp.id
        )
        # Visible to whoever created it and whoever it is assigned to.
        query = scope.apply(
            query, FollowUp, owner_field="user_id", extra_owner_fields=("assigned_to_user_id",)
        )
        if customer_id is not None:
            query = query.where(FollowUp.customer_id == customer_id)
        if lead_id is not None:
            query = query.where(FollowUp.lead_id == lead_id)
        if due and today is not None:
            open_ = FollowUp.status == FollowUpStatus.SCHEDULED
            if due == "overdue":
                query = query.where(open_, FollowUp.scheduled_date < today)
            elif due == "today":
                query = query.where(open_, FollowUp.scheduled_date == today)
            elif due == "upcoming":
                query = query.where(open_, FollowUp.scheduled_date > today)
            elif due == "done":
                query = query.where(FollowUp.status == FollowUpStatus.DONE)
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def list_leads(
        self,
        *,
        scope: DataScope,
        status: LeadStatus | None = None,
        band: str | None = None,
        search: str | None = None,
        sort: str = "created",
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Lead], int]:
        if sort == "score":
            # Highest score first; closed leads (no score) last.
            query = select(Lead).order_by(
                Lead.score.is_(None), Lead.score.desc(), Lead.created_at.desc(), Lead.id
            )
        else:
            query = select(Lead).order_by(Lead.created_at.desc(), Lead.id)
        query = scope.apply(query, Lead, owner_field="user_id")
        if status is not None:
            query = query.where(Lead.status == status)
        if band:
            query = query.where(Lead.score_band == band)
        if search and search.strip():
            query = query.where(
                contains(search, Lead.company_name, Lead.contact_person, Lead.phone)
            )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def get_lead(self, lead_id: UUID) -> Lead | None:
        res = await self.session.execute(select(Lead).where(Lead.id == lead_id))
        return res.scalar_one_or_none()

    async def count_active_leads(self, *, scope: DataScope) -> int:
        query = select(func.count(Lead.id)).where(
            Lead.status.notin_([LeadStatus.CONVERTED, LeadStatus.LOST])
        )
        query = scope.apply(query, Lead, owner_field="user_id")
        return int((await self.session.execute(query)).scalar_one())

    async def list_sample_trials(
        self,
        *,
        scope: DataScope,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[SampleTrial], int]:
        query = select(SampleTrial).order_by(SampleTrial.created_at.desc(), SampleTrial.id)
        query = scope.apply(query, SampleTrial, owner_field="user_id")
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def customer_has_financial_records(self, customer_id: UUID) -> bool:
        from app.models.billing import Invoice, Payment
        from app.models.complaint import Complaint

        for model in (Invoice, Payment, Complaint):
            res = await self.session.execute(
                select(model.id).where(model.customer_id == customer_id).limit(1)
            )
            if res.first() is not None:
                return True
        return False
