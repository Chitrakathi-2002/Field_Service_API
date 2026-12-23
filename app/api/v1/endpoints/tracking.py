"""Attendance, location consent, duty-time tracking, geofences, live map and history."""

from datetime import date, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.premium import (
    AttendanceSummary,
    ConsentRequest,
    LeaveRequest,
    PingBatch,
    PositionIn,
    TrackingStatus,
)
from app.services.tracking_service import TrackingService

router = APIRouter(tags=["Attendance & Tracking"])


def _status(data: dict) -> TrackingStatus:
    attendance = data.pop("attendance", None)
    return TrackingStatus(
        **data,
        attendance=AttendanceSummary.model_validate(attendance) if attendance is not None else None,
    )


@router.get("/tracking/status", response_model=ApiResponse[TrackingStatus])
async def tracking_status(
    actor: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> ApiResponse[TrackingStatus]:
    """Consent, duty state and the tracking intervals the app should use."""
    return ApiResponse(data=_status(await TrackingService(db).consent_status(actor)))


@router.post("/tracking/consent", response_model=ApiResponse[TrackingStatus])
async def set_consent(
    payload: ConsentRequest,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TrackingStatus]:
    data = await TrackingService(db).set_consent(
        actor=actor, granted=payload.granted, policy_version=payload.policy_version
    )
    return ApiResponse(data=_status(data))


@router.get("/tracking/geofences", response_model=ApiResponse[list[dict]])
async def device_geofences(
    actor: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> ApiResponse[list[dict]]:
    """Located customers the phone should watch today (planned ones first)."""
    return ApiResponse(data=await TrackingService(db).device_geofences(actor=actor))


@router.get("/tracking/events", response_model=ApiResponse[list[dict]])
async def geofence_events(
    actor: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> ApiResponse[list[dict]]:
    """Today's arrivals and departures in your scope."""
    return ApiResponse(data=await TrackingService(db).recent_events(actor=actor))


@router.post("/locations/batch", response_model=ApiResponse[dict])
async def upload_locations(
    payload: PingBatch,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """Duty-time location fixes. Accepted only after check-in and with consent; returns any
    geofence arrivals and departures they caused."""
    return ApiResponse(
        data=await TrackingService(db).ingest_pings(
            actor=actor, pings=[p.model_dump() for p in payload.pings]
        )
    )


@router.get("/locations/live", response_model=ApiResponse[list[dict]])
async def live_locations(
    actor: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> ApiResponse[list[dict]]:
    """Supervisors: your team members who are on duty now, with their latest position."""
    return ApiResponse(data=await TrackingService(db).live_locations(actor=actor))


@router.get("/locations/history", response_model=ApiResponse[dict])
async def location_history(
    user_id: UUID | None = None,
    day: date | None = Query(None, alias="date"),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """One day's duty-time route, stops, gaps, visits and geofence stays. Audited."""
    data = await TrackingService(db).history(
        actor=actor, user_id=user_id or actor.id, day=day or business_today()
    )
    attendance = data.get("attendance")
    data["attendance"] = (
        AttendanceSummary.model_validate(attendance).model_dump(mode="json") if attendance else None
    )
    return ApiResponse(data=data)


@router.post("/attendance/check-in", response_model=ApiResponse[AttendanceSummary])
async def check_in(
    payload: PositionIn,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[AttendanceSummary]:
    row = await TrackingService(db).check_in(
        actor=actor, lat=payload.lat, lng=payload.lng, accuracy_m=payload.accuracy_m
    )
    return ApiResponse(data=AttendanceSummary.model_validate(row))


@router.post("/attendance/check-out", response_model=ApiResponse[AttendanceSummary])
async def check_out(
    payload: PositionIn,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[AttendanceSummary]:
    row = await TrackingService(db).check_out(actor=actor, lat=payload.lat, lng=payload.lng)
    return ApiResponse(data=AttendanceSummary.model_validate(row))


@router.post("/attendance/leave", response_model=ApiResponse[AttendanceSummary])
async def mark_leave(
    payload: LeaveRequest,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[AttendanceSummary]:
    row = await TrackingService(db).mark_leave(
        actor=actor, user_id=payload.user_id or actor.id, day=payload.work_date, note=payload.note
    )
    return ApiResponse(data=AttendanceSummary.model_validate(row))


@router.get("/attendance", response_model=ApiResponse[list[AttendanceSummary]])
async def list_attendance(
    user_id: UUID | None = None,
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[AttendanceSummary]]:
    end = to_date or business_today()
    start = from_date or end - timedelta(days=30)
    rows = await TrackingService(db).list_attendance(
        actor=actor, user_id=user_id, start=start, end=end
    )
    return ApiResponse(data=[AttendanceSummary.model_validate(r) for r in rows])
