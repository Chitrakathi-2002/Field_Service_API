"""Loading the customer that a new visit, follow-up, invoice or complaint is for."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException, require_found
from app.core.scope import DataScope, resolve_scope
from app.models.customer import Customer
from app.models.user import User
from app.repositories.field_ops_repository import FieldOpsRepository


async def customer_for_new_record(
    session: AsyncSession, *, customer_id: UUID, actor: User
) -> tuple[Customer, DataScope]:
    """The customer and the actor's scope. Checked in this order, which decides the error the
    client sees: the customer exists, is not archived, and is one the actor may work with."""
    customer = require_found(
        await FieldOpsRepository(session).get_customer(customer_id),
        "Customer not found",
        "CUSTOMER_NOT_FOUND",
    )
    if customer.archived_at is not None:
        raise ConflictException(
            "This customer is archived. Restore it first.", code="CUSTOMER_ARCHIVED"
        )
    scope = await resolve_scope(session, actor)
    scope.assert_access(owner_id=customer.assigned_user_id, team_id=customer.team_id)
    return customer, scope
