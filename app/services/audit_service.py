from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import request_id_var
from app.models.user import User
from app.repositories.audit_repository import AuditRepository


class AuditService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = AuditRepository(session)

    async def record(
        self,
        *,
        action: str,
        entity_type: str,
        entity_id: str | None = None,
        actor: User | None = None,
        actor_user_id: UUID | None = None,
        actor_role: str | None = None,
        old_values: dict[str, Any] | None = None,
        new_values: dict[str, Any] | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> None:
        """Add one audit entry to the caller's transaction.

        Pass ``actor`` for the signed-in user. ``actor_user_id`` alone is for entries that
        deliberately carry no role (password resets, a replayed refresh token).
        """
        if actor is not None:
            actor_user_id, actor_role = actor.id, actor.role.value
        await self.repo.create_log(
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            old_values=old_values,
            new_values=new_values,
            ip_address=ip_address,
            # Ties the entry to the request's log lines (X-Request-ID / correlation id).
            request_id=request_id or request_id_var.get(),
        )
