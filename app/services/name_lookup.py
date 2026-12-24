"""Fill display names on list responses, so clients never have to show raw IDs."""

from collections.abc import Sequence
from typing import TypeVar
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.billing import Invoice
from app.models.customer import Customer
from app.models.user import User

T = TypeVar("T", bound=BaseModel)

# id field on the summary -> (name field to fill, column that holds the name)
_LOOKUPS = {
    "customer_id": ("customer_name", Customer.id, Customer.company_name),
    "user_id": ("user_name", User.id, User.name),
    "assigned_user_id": ("assigned_user_name", User.id, User.name),
    "invoice_id": ("invoice_number", Invoice.id, Invoice.invoice_number),
}


async def attach_names(session: AsyncSession, items: Sequence[T]) -> list[T]:
    """Set ``customer_name``, ``user_name`` and the like where the summary has them.

    One query per kind of name, whatever the page size. The rows were already scope-checked;
    this only labels them.
    """
    if not items:
        return list(items)
    fields = type(items[0]).model_fields
    for id_field, (name_field, id_col, name_col) in _LOOKUPS.items():
        if id_field not in fields or name_field not in fields:
            continue
        ids: set[UUID] = {v for i in items if (v := getattr(i, id_field)) is not None}
        if not ids:
            continue
        rows = await session.execute(select(id_col, name_col).where(id_col.in_(ids)))
        names = {row[0]: row[1] for row in rows}
        for item in items:
            setattr(item, name_field, names.get(getattr(item, id_field)))
    return list(items)
