"""Targets, role-based analytics, forecasting and performance alerts."""

from datetime import date, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse, MessageResponse, PaginatedResponse, PaginationMeta
from app.schemas.premium import (
    AlertAcknowledge,
    TargetCopy,
    TargetCreate,
    TargetRevise,
    TargetRevisionSummary,
    TargetSplit,
)
from app.services.alert_service import AlertService
from app.services.analytics_service import AnalyticsService
from app.services.calendar_service import period_bounds
from app.services.forecast_service import ForecastService
from app.services.target_service import TargetService

router = APIRouter(tags=["Targets, Analytics, Forecast & Alerts"])


def _range(start: date | None, end: date | None) -> tuple[date, date]:
    today = business_today()
    if start is None and end is None:
        return period_bounds("month", today)[0], today
    end = end or today
    return start or end - timedelta(days=29), end


# ---------------------------------------------------------------------- targets
@router.get("/targets", response_model=PaginatedResponse[dict])
async def list_targets(
    period_type: str = Query("month", pattern="^(week|month)$"),
    period_start: date | None = None,
    kind: str | None = Query(None, pattern="^(team|individual)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[dict]:
    """Targets for one period with progress and pace (defaults to the current period)."""
    start = period_start or period_bounds(period_type, business_today())[0]
    items, total = await TargetService(db).list(
        actor=actor,
        period_type=period_type,
        period_start=start,
        kind=kind,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post("/targets", response_model=ApiResponse[dict], status_code=status.HTTP_201_CREATED)
async def create_target(
    payload: TargetCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    service = TargetService(db)
    target = await service.create(
        actor=actor,
        period_type=payload.period_type,
        period_start=payload.period_start,
        metric=payload.metric,
        target_value=payload.target_value,
        user_id=payload.user_id,
        team_id=payload.team_id,
    )
    rows = await service._with_progress([target])
    return ApiResponse(data=rows[0])


@router.patch("/targets/{target_id}", response_model=ApiResponse[dict])
async def revise_target(
    target_id: UUID,
    payload: TargetRevise,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """Change a target. After the period has started a reason is required and kept."""
    service = TargetService(db)
    target = await service.revise(
        actor=actor, target_id=target_id, target_value=payload.target_value, reason=payload.reason
    )
    return ApiResponse(data=(await service._with_progress([target]))[0])


@router.delete("/targets/{target_id}", response_model=ApiResponse[MessageResponse])
async def delete_target(
    target_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    await TargetService(db).delete(actor=actor, target_id=target_id)
    return ApiResponse(data=MessageResponse(message="Target deleted"))


@router.get(
    "/targets/{target_id}/revisions", response_model=ApiResponse[list[TargetRevisionSummary]]
)
async def target_revisions(
    target_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[TargetRevisionSummary]]:
    rows = await TargetService(db).revisions(actor=actor, target_id=target_id)
    return ApiResponse(data=[TargetRevisionSummary.model_validate(r) for r in rows])


@router.post("/targets/{target_id}/split", response_model=ApiResponse[list[dict]])
async def split_target(
    target_id: UUID,
    payload: TargetSplit,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    """Split a team target across its executives: equal, by last period's share, or manual
    (the amounts must add up to the team target)."""
    return ApiResponse(
        data=await TargetService(db).split(
            actor=actor, target_id=target_id, method=payload.method, allocations=payload.allocations
        )
    )


@router.post("/targets/copy-previous", response_model=ApiResponse[dict])
async def copy_previous_targets(
    payload: TargetCopy,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    created = await TargetService(db).copy_previous(
        actor=actor, period_type=payload.period_type, period_start=payload.period_start
    )
    return ApiResponse(data={"created": created})


# ---------------------------------------------------------------------- analytics
@router.get("/analytics/kpis", response_model=ApiResponse[dict])
async def analytics_kpis(
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    team_id: UUID | None = None,
    user_id: UUID | None = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    start, end = _range(from_date, to_date)
    return ApiResponse(
        data=await AnalyticsService(db).kpis(
            actor=actor, start=start, end=end, team_id=team_id, user_id=user_id
        )
    )


@router.get("/analytics/leaderboard", response_model=ApiResponse[dict])
async def analytics_leaderboard(
    metric: str = "revenue_invoiced",
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    team_id: UUID | None = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    start, end = _range(from_date, to_date)
    return ApiResponse(
        data=await AnalyticsService(db).leaderboard(
            actor=actor, metric=metric, start=start, end=end, team_id=team_id
        )
    )


@router.get("/analytics/teams", response_model=ApiResponse[list[dict]])
async def analytics_teams(
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    start, end = _range(from_date, to_date)
    return ApiResponse(
        data=await AnalyticsService(db).team_comparison(actor=actor, start=start, end=end)
    )


@router.get("/analytics/members", response_model=ApiResponse[list[dict]])
async def analytics_members(
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    team_id: UUID | None = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    start, end = _range(from_date, to_date)
    return ApiResponse(
        data=await AnalyticsService(db).member_activity(
            actor=actor, start=start, end=end, team_id=team_id
        )
    )


@router.get("/analytics/funnel", response_model=ApiResponse[dict])
async def analytics_funnel(
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    today = business_today()
    start = from_date or today - timedelta(days=89)
    return ApiResponse(
        data=await AnalyticsService(db).funnel(actor=actor, start=start, end=to_date or today)
    )


@router.get("/analytics/trend", response_model=ApiResponse[dict])
async def analytics_trend(
    metric: str = "revenue_invoiced",
    grain: str = "month",
    periods: int = Query(6, ge=1, le=12),
    team_id: UUID | None = None,
    user_id: UUID | None = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    return ApiResponse(
        data=await AnalyticsService(db).trend(
            actor=actor,
            metric=metric,
            grain=grain,
            periods=periods,
            team_id=team_id,
            user_id=user_id,
        )
    )


@router.get("/analytics/ageing", response_model=ApiResponse[dict])
async def analytics_ageing(
    actor: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> ApiResponse[dict]:
    return ApiResponse(data=await AnalyticsService(db).ageing(actor=actor))


@router.get("/analytics/cities", response_model=ApiResponse[list[dict]])
async def analytics_cities(
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    start, end = _range(from_date, to_date)
    return ApiResponse(data=await AnalyticsService(db).cities(actor=actor, start=start, end=end))


# ---------------------------------------------------------------------- forecast
@router.get("/forecast", response_model=ApiResponse[dict])
async def forecast(
    team_id: UUID | None = None,
    user_id: UUID | None = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """This month's revenue projection by method, with a P10-P90 range and each method's past
    accuracy. Hidden until enough history exists."""
    return ApiResponse(
        data=await ForecastService(db).forecast(actor=actor, team_id=team_id, user_id=user_id)
    )


# ---------------------------------------------------------------------- alerts
@router.get("/alerts", response_model=PaginatedResponse[dict])
async def list_alerts(
    status_filter: str | None = Query("active", alias="status"),
    user_id: UUID | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[dict]:
    items, total = await AlertService(db).list(
        actor=actor,
        status=None if status_filter == "all" else status_filter,
        user_id=user_id,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post("/alerts/{alert_id}/acknowledge", response_model=ApiResponse[dict])
async def acknowledge_alert(
    alert_id: UUID,
    payload: AlertAcknowledge,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    return ApiResponse(
        data=await AlertService(db).acknowledge(actor=actor, alert_id=alert_id, note=payload.note)
    )
