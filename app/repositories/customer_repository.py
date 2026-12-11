from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer
from app.repositories.base import paginate_query


class CustomerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_customer(self, customer: Customer) -> Customer:
        self.session.add(customer)
        await self.session.flush()
        await self.session.refresh(customer)
        return customer

    async def list_by_executive(
        self,
        *,
        executive_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Customer], int]:
        query = (
            select(Customer)
            .where(Customer.created_by_executive_id == executive_id)
            .order_by(Customer.created_at.desc())
        )
        return await paginate_query(self.session, query, page=page, page_size=page_size)

    async def count_all(self) -> int:
        result = await self.session.execute(select(func.count(Customer.id)))
        return int(result.scalar_one())

    async def count_by_executive(self, executive_id: UUID) -> int:
        result = await self.session.execute(
            select(func.count(Customer.id)).where(
                Customer.created_by_executive_id == executive_id
            )
        )
        return int(result.scalar_one())

    async def count_by_supervisor(self, supervisor_id: UUID) -> int:
        result = await self.session.execute(
            select(func.count(Customer.id)).where(Customer.supervisor_id == supervisor_id)
        )
        return int(result.scalar_one())
