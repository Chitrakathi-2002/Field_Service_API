"""CRM premium endpoints: duplicate detection, merge, record history, audit trail, settings
and holidays. Mounted before the customers router so ``/customers/duplicates`` is not read as
a customer id."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.scope import resolve_scope
from app.models.user import User, UserRole
from app.schemas.common import ApiResponse, MessageResponse, PaginatedResponse, PaginationMeta
from app.schemas.field_ops import CustomerSummary
from app.schemas.premium import DuplicateGroup, HolidayCreate, HolidaySummary, SettingsUpdate
from app.services.audit_query_service import AuditQueryService
from app.services.calendar_service import HolidayService
from app.services.duplicate_service import DuplicateService
from app.services.settings_service import SettingsService

router = APIRouter(tags=["CRM premium: duplicates, audit, settings"])
admin_only = require_roles(UserRole.SALES_ADMINISTRATOR)


@router.get("/customers/duplicates", response_model=ApiResponse[list[dict]])
async def find_duplicates(
    mobile: str | None = None,
    name: str | None = None,
    city: str | None = None,
    lat: float | None = Query(None, ge=-90, le=90),
    lng: float | None = Query(None, ge=-180, le=180),
    exclude_id: UUID | None = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    """Check-as-you-type: possible duplicates of the customer being entered. Exact mobile
    matches are ``blocking``; records outside your scope reveal no details."""
    scope = await resolve_scope(db, actor)
    return ApiResponse(
        data=await DuplicateService(db).find(
            scope=scope,
            mobile=mobile,
            name=name,
            city=city,
            lat=lat,
            lng=lng,
            exclude_id=exclude_id,
        )
    )


@router.get("/customers/duplicate-groups", response_model=PaginatedResponse[DuplicateGroup])
async def duplicate_groups(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    _: User = Depends(admin_only),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[DuplicateGroup]:
    groups = await DuplicateService(db).groups()
    start = (page - 1) * page_size
    return PaginatedResponse(
        data=[
            DuplicateGroup(
                reason=g["reason"],
                customers=[CustomerSummary.model_validate(c) for c in g["customers"]],
            )
            for g in groups[start : start + page_size]
        ],
        meta=PaginationMeta(page=page, page_size=page_size, total=len(groups)),
    )


@router.post(
    "/customers/{customer_id}/merge-into/{target_id}",
    response_model=ApiResponse[CustomerSummary],
)
async def merge_customer(
    customer_id: UUID,
    target_id: UUID,
    actor: User = Depends(admin_only),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CustomerSummary]:
    """Move every visit, follow-up, invoice, payment and complaint to ``target_id`` and archive
    this customer (administrators)."""
    target = await DuplicateService(db).merge(
        source_id=customer_id, target_id=target_id, actor=actor
    )
    return ApiResponse(data=CustomerSummary.model_validate(target))


# ---------------------------------------------------------------------- audit trail
@router.get("/audit", response_model=PaginatedResponse[dict])
async def search_audit(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    actor_user_id: UUID | None = None,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    team_id: UUID | None = None,
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    _: User = Depends(admin_only),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[dict]:
    items, total = await AuditQueryService(db).search(
        page=page,
        page_size=page_size,
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        team_id=team_id,
        start=from_date,
        end=to_date,
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.get("/audit/actions", response_model=ApiResponse[list[str]])
async def audit_actions(
    _: User = Depends(admin_only), db: AsyncSession = Depends(get_db)
) -> ApiResponse[list[str]]:
    return ApiResponse(data=await AuditQueryService(db).actions())


@router.get("/audit/export")
async def export_audit(
    actor_user_id: UUID | None = None,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    team_id: UUID | None = None,
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    actor: User = Depends(admin_only),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """CSV export (at most 50,000 rows). The export itself is audited."""
    body, rows = await AuditQueryService(db).export_csv(
        actor=actor,
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        team_id=team_id,
        start=from_date,
        end=to_date,
    )
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="audit-log.csv"',
            "X-Row-Count": str(rows),
        },
    )


@router.get("/audit/entity/{entity_type}/{entity_id}", response_model=ApiResponse[list[dict]])
async def entity_history(
    entity_type: str,
    entity_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    """A record's change history, for anyone who may see the record."""
    return ApiResponse(
        data=await AuditQueryService(db).entity_history(
            actor=actor, entity_type=entity_type, entity_id=entity_id
        )
    )


# ---------------------------------------------------------------------- settings & holidays
@router.get("/settings", response_model=ApiResponse[list[dict]])
async def list_settings(
    _: User = Depends(admin_only), db: AsyncSession = Depends(get_db)
) -> ApiResponse[list[dict]]:
    return ApiResponse(data=await SettingsService(db).describe())


@router.put("/settings", response_model=ApiResponse[list[dict]])
async def update_settings(
    payload: SettingsUpdate,
    actor: User = Depends(admin_only),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    service = SettingsService(db)
    await service.update(changes=payload.values, actor=actor)
    return ApiResponse(data=await service.describe())


@router.get("/holidays", response_model=ApiResponse[list[HolidaySummary]])
async def list_holidays(
    year: int | None = Query(None, ge=2000, le=2100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[HolidaySummary]]:
    rows = await HolidayService(db).list(year)
    return ApiResponse(data=[HolidaySummary.model_validate(r) for r in rows])


@router.post(
    "/holidays", response_model=ApiResponse[HolidaySummary], status_code=status.HTTP_201_CREATED
)
async def create_holiday(
    payload: HolidayCreate,
    actor: User = Depends(admin_only),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[HolidaySummary]:
    row = await HolidayService(db).create(
        holiday_date=payload.holiday_date, name=payload.name, actor=actor
    )
    return ApiResponse(data=HolidaySummary.model_validate(row))


@router.delete("/holidays/{holiday_id}", response_model=ApiResponse[MessageResponse])
async def delete_holiday(
    holiday_id: UUID,
    actor: User = Depends(admin_only),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    await HolidayService(db).delete(holiday_id=holiday_id, actor=actor)
    return ApiResponse(data=MessageResponse(message="Holiday deleted"))
