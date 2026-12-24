"""Notification inbox, preferences, push devices, and administrator automation controls."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.exceptions import NotFoundException
from app.models.user import User, UserRole
from app.schemas.common import ApiResponse, MessageResponse
from app.schemas.premium import (
    DeviceRegister,
    NotificationPage,
    NotificationSummary,
    PreferencesUpdate,
)
from app.services import automation
from app.services.audit_service import AuditService
from app.services.notification_service import NotificationService

router = APIRouter(tags=["Notifications & Automation"])


@router.get("/notifications", response_model=NotificationPage)
async def inbox(
    unread_only: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NotificationPage:
    rows, total, unread = await NotificationService(db).inbox(
        user=actor, unread_only=unread_only, page=page, page_size=page_size
    )
    return NotificationPage(
        data=[NotificationSummary.model_validate(r) for r in rows],
        unread_count=unread,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/notifications/{notification_id}/read", response_model=ApiResponse[NotificationSummary]
)
async def mark_read(
    notification_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[NotificationSummary]:
    row = await NotificationService(db).mark_read(user=actor, notification_id=notification_id)
    return ApiResponse(data=NotificationSummary.model_validate(row))


@router.post("/notifications/read-all", response_model=ApiResponse[dict])
async def mark_all_read(
    actor: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> ApiResponse[dict]:
    return ApiResponse(data={"updated": await NotificationService(db).mark_all_read(user=actor)})


@router.get("/notifications/preferences", response_model=ApiResponse[list[dict]])
async def get_preferences(
    actor: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> ApiResponse[list[dict]]:
    return ApiResponse(data=await NotificationService(db).preferences(user=actor))


@router.put("/notifications/preferences", response_model=ApiResponse[list[dict]])
async def set_preferences(
    payload: PreferencesUpdate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    """Mute or unmute push for categories. Muted items still appear in the inbox."""
    return ApiResponse(
        data=await NotificationService(db).set_preferences(user=actor, changes=payload.muted)
    )


@router.post("/devices", response_model=ApiResponse[MessageResponse])
async def register_device(
    payload: DeviceRegister,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    await NotificationService(db).register_device(
        user=actor, token=payload.token, platform=payload.platform
    )
    return ApiResponse(data=MessageResponse(message="Device registered"))


@router.delete("/devices/{token}", response_model=ApiResponse[MessageResponse])
async def unregister_device(
    token: str,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    await NotificationService(db).unregister_device(user=actor, token=token)
    return ApiResponse(data=MessageResponse(message="Device removed"))


@router.get("/automation/tasks", response_model=ApiResponse[list[dict]])
async def automation_tasks(
    _: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
) -> ApiResponse[list[dict]]:
    """The scheduled tasks an administrator can run immediately (useful when testing)."""
    return ApiResponse(data=automation.describe())


@router.post("/automation/run/{task}", response_model=ApiResponse[dict])
async def run_task(
    task: str,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """Run a scheduled task now instead of waiting for its slot. Audited."""
    if task not in automation.TASKS:
        raise NotFoundException("Unknown task", code="UNKNOWN_TASK")
    result: dict[str, Any] = await automation.run(db, task, force=True)
    await AuditService(db).record(
        action="AUTOMATION_RUN",
        entity_type="automation",
        entity_id=task,
        actor_user_id=actor.id,
        actor_role=actor.role.value,
        new_values={"result": {k: str(v) for k, v in result.items()}},
    )
    await db.commit()
    return ApiResponse(data={"task": task, "result": result})
