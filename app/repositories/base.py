from typing import TypeVar

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")


def contains(search: str, *columns: ColumnElement[str]) -> ColumnElement[bool]:
    """True where any column contains ``search`` (any case). ``%`` and ``_`` are plain text."""
    term = search.strip()
    return or_(*(c.icontains(term, autoescape=True) for c in columns))


async def paginate_query(
    session: AsyncSession,
    query: Select[tuple[T]],
    *,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[T], int]:
    """Execute a paginated SQLAlchemy select and return (items, total_count)."""
    count_query = select(func.count()).select_from(query.subquery())
    total = int((await session.execute(count_query)).scalar_one())
    offset = (page - 1) * page_size
    rows = (await session.execute(query.offset(offset).limit(page_size))).scalars().all()
    return list(rows), total
