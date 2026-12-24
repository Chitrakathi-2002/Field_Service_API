from typing import Any, TypeVar

from sqlalchemy import ColumnElement, Result, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer
from app.models.user import User

T = TypeVar("T")


class BaseRepository:
    """The session plus the few steps every repository repeats. Queries stay in the feature
    repositories, so filters, eager loading and row locks remain visible where they are used."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _one(self, query: Select[tuple[T]]) -> T | None:
        return (await self.session.execute(query)).scalar_one_or_none()

    async def _all(self, query: Select[tuple[T]]) -> list[T]:
        return list((await self.session.execute(query)).scalars().all())

    async def _count(self, query: Select[tuple[int]]) -> int:
        return int((await self.session.execute(query)).scalar_one())

    async def _add(self, record: T) -> T:
        self.session.add(record)
        await self.session.flush()
        return record


def contains(search: str, *columns: ColumnElement[str]) -> ColumnElement[bool]:
    """True where any column contains ``search`` (any case). ``%`` and ``_`` are plain text."""
    term = search.strip()
    return or_(*(c.icontains(term, autoescape=True) for c in columns))


def customer_named(search: str, column: ColumnElement) -> ColumnElement[bool]:
    """True where ``column`` is the id of a customer whose company name contains ``search``."""
    return column.in_(select(Customer.id).where(contains(search, Customer.company_name)))


def user_named(search: str, column: ColumnElement) -> ColumnElement[bool]:
    """True where ``column`` is the id of a user whose name contains ``search``."""
    return column.in_(select(User.id).where(contains(search, User.name)))


async def paginate_rows(
    session: AsyncSession,
    query: Select[Any],
    *,
    order_by: tuple[Any, ...] = (),
    page: int = 1,
    page_size: int = 20,
) -> tuple[Result[Any], int]:
    """Run one page of a select and return (result, total_count). Use this for joined rows;
    ``order_by`` is applied after counting."""
    count_query = select(func.count()).select_from(query.subquery())
    total = int((await session.execute(count_query)).scalar_one())
    if order_by:
        query = query.order_by(*order_by)
    return await session.execute(query.offset((page - 1) * page_size).limit(page_size)), total


async def paginate_query(
    session: AsyncSession,
    query: Select[tuple[T]],
    *,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[T], int]:
    """Execute a paginated SQLAlchemy select and return (items, total_count)."""
    result, total = await paginate_rows(session, query, page=page, page_size=page_size)
    return list(result.scalars().all()), total
