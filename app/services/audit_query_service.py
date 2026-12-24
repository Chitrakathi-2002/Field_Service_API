"""Reading the audit trail: administrator search and export, and per-record history for anyone
who may see the record. Phone numbers are masked for non-administrators."""

import csv
import io
import json
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, business_day_bounds_utc
from app.core.exceptions import AppException, ForbiddenException, NotFoundException
from app.core.scope import resolve_scope
from app.core.text_match import mask_phone
from app.models.system import AuditLog
from app.models.user import User, UserRole
from app.services.audit_service import AuditService

MAX_EXPORT_ROWS = 50_000
_PHONE_KEYS = ("mobile", "phone", "whatsapp")


def _mask(values: dict[str, Any] | None) -> dict[str, Any] | None:
    if not values:
        return values
    return {
        k: (mask_phone(v) if isinstance(v, str) and any(p in k.lower() for p in _PHONE_KEYS) else v)
        for k, v in values.items()
    }


def _entity_owner(entity_type: str):
    """(model, owner field) for record types whose history can be opened from the app."""
    from app.models.billing import ExpenseClaim, Invoice, Payment
    from app.models.complaint import Complaint
    from app.models.customer import Customer
    from app.models.lead import Lead
    from app.models.visit import FollowUp, Visit

    return {
        "customer": (Customer, "assigned_user_id"),
        "lead": (Lead, "user_id"),
        "visit": (Visit, "user_id"),
        "follow_up": (FollowUp, "assigned_to_user_id"),
        "expense": (ExpenseClaim, "user_id"),
        "invoice": (Invoice, "user_id"),
        "payment": (Payment, "user_id"),
        "complaint": (Complaint, "user_id"),
    }.get(entity_type)


class AuditQueryService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _filtered(
        self,
        *,
        actor_user_id: UUID | None,
        action: str | None,
        entity_type: str | None,
        entity_id: str | None,
        team_id: UUID | None,
        start: date | None,
        end: date | None,
    ) -> Select:
        q = select(AuditLog, User.name).outerjoin(User, User.id == AuditLog.actor_user_id)
        if actor_user_id is not None:
            q = q.where(AuditLog.actor_user_id == actor_user_id)
        if action:
            q = q.where(AuditLog.action == action.strip().upper())
        if entity_type:
            q = q.where(AuditLog.entity_type == entity_type.strip().lower())
        if entity_id:
            q = q.where(AuditLog.entity_id == entity_id.strip())
        if team_id is not None:
            q = q.where(AuditLog.actor_user_id.in_(select(User.id).where(User.team_id == team_id)))
        if start is not None:
            q = q.where(AuditLog.created_at >= business_day_bounds_utc(start)[0])
        if end is not None:
            q = q.where(AuditLog.created_at < business_day_bounds_utc(end)[1])
        return q

    @staticmethod
    def _out(row: AuditLog, actor_name: str | None, *, mask: bool) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "created_at": as_utc(row.created_at).isoformat(),
            "actor_user_id": str(row.actor_user_id) if row.actor_user_id else None,
            "actor_name": actor_name,
            "actor_role": row.actor_role,
            "action": row.action,
            "entity_type": row.entity_type,
            "entity_id": row.entity_id,
            "old_values": _mask(row.old_values) if mask else row.old_values,
            "new_values": _mask(row.new_values) if mask else row.new_values,
            "ip_address": row.ip_address if not mask else None,
            "request_id": row.request_id,
        }

    async def search(self, *, page: int, page_size: int, **filters: Any) -> tuple[list[dict], int]:
        q = self._filtered(**filters)
        total = int(
            (
                await self.session.execute(select(func.count()).select_from(q.subquery()))
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                q.order_by(AuditLog.created_at.desc(), AuditLog.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
        return [self._out(r, name, mask=False) for r, name in rows], total

    async def actions(self) -> list[str]:
        rows = await self.session.execute(
            select(AuditLog.action).distinct().order_by(AuditLog.action)
        )
        return list(rows.scalars().all())

    async def export_csv(self, *, actor: User, **filters: Any) -> tuple[str, int]:
        q = self._filtered(**filters).order_by(AuditLog.created_at.desc()).limit(MAX_EXPORT_ROWS)
        rows = (await self.session.execute(q)).all()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "created_at",
                "actor",
                "role",
                "action",
                "entity_type",
                "entity_id",
                "old_values",
                "new_values",
                "request_id",
            ]
        )
        for r, name in rows:
            writer.writerow(
                [
                    as_utc(r.created_at).isoformat(),
                    name or "",
                    r.actor_role or "",
                    r.action,
                    r.entity_type,
                    r.entity_id or "",
                    json.dumps(r.old_values, ensure_ascii=False) if r.old_values else "",
                    json.dumps(r.new_values, ensure_ascii=False) if r.new_values else "",
                    r.request_id or "",
                ]
            )
        await AuditService(self.session).record(
            action="AUDIT_EXPORTED",
            entity_type="audit",
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"rows": len(rows), "filters": {k: str(v) for k, v in filters.items() if v}},
        )
        await self.session.commit()
        return buf.getvalue(), len(rows)

    async def entity_history(
        self, *, actor: User, entity_type: str, entity_id: UUID, limit: int = 200
    ) -> list[dict]:
        mapping = _entity_owner(entity_type)
        if mapping is None:
            if actor.role != UserRole.SALES_ADMINISTRATOR:
                raise ForbiddenException(
                    "Only administrators can view this history", code="ROLE_FORBIDDEN"
                )
        elif actor.role != UserRole.SALES_ADMINISTRATOR:
            model, owner_field = mapping
            record = await self.session.get(model, entity_id)
            if record is None:
                raise NotFoundException("Record not found", code="NOT_FOUND")
            scope = await resolve_scope(self.session, actor)
            extra = ()
            if entity_type == "follow_up":
                extra = (record.user_id,)
            scope.assert_access(
                owner_id=getattr(record, owner_field),
                team_id=getattr(record, "team_id", None),
                extra_owner_ids=extra,
            )
        if entity_type not in {
            "customer",
            "lead",
            "visit",
            "follow_up",
            "expense",
            "invoice",
            "payment",
            "complaint",
            "target",
            "alert",
            "attendance",
            "user",
            "team",
            "settings",
            "holiday",
        }:
            raise AppException("Unknown record type", code="INVALID_ENTITY_TYPE")
        q = (
            select(AuditLog, User.name)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(AuditLog.entity_type == entity_type, AuditLog.entity_id == str(entity_id))
            .order_by(AuditLog.created_at.desc())
            .limit(limit)
        )
        mask = actor.role != UserRole.SALES_ADMINISTRATOR
        return [self._out(r, name, mask=mask) for r, name in (await self.session.execute(q)).all()]
