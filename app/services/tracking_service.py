"""Attendance, location consent, duty-time tracking, geofencing and location history.

Privacy rules enforced here (not only in the app):
* pings are accepted only between today's check-in and check-out, with a valid consent for
  the current policy version;
* an executive sees only their own history, a supervisor their team's, an administrator all;
* every history and live-map view is audited.
"""

from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, business_day_bounds_utc, business_today, utcnow
from app.core.config import settings as app_settings
from app.core.exceptions import (
    AppException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
)
from app.core.geo import bounding_box, haversine_m, valid_coordinates
from app.core.scope import DataScope, resolve_scope
from app.models.customer import Customer
from app.models.tracking import (
    Attendance,
    AttendanceStatus,
    DailyRoute,
    GeofenceEvent,
    LocationConsent,
    LocationPing,
)
from app.models.user import User, UserRole
from app.models.visit import FollowUp, FollowUpStatus, VerificationStatus, Visit, VisitStatus
from app.services.audit_service import AuditService
from app.services.route_analysis import (
    Fix,
    Place,
    Stay,
    detect_stays,
    downsample,
    find_gaps,
    find_stops,
    route_distance_m,
    usable,
)
from app.services.settings_service import Settings, load_settings

MAX_BATCH = 500
CLOCK_SKEW = timedelta(minutes=2)


def verify_visit(
    *,
    customer: Customer,
    lat: float | None,
    lng: float | None,
    accuracy_m: float | None,
    is_mocked: bool,
    settings: Settings,
) -> tuple[str, float | None]:
    """Visit verification status. GPS is a signal, not proof: anything doubtful is flagged for
    review, never rejected."""
    if lat is None or lng is None:
        return VerificationStatus.NO_LOCATION.value, None
    if customer.latitude is None or customer.longitude is None:
        return VerificationStatus.CUSTOMER_UNLOCATED.value, None
    distance = round(haversine_m(lat, lng, customer.latitude, customer.longitude), 1)
    if is_mocked:
        return VerificationStatus.MOCK_LOCATION_SUSPECTED.value, distance
    if accuracy_m is not None and accuracy_m > settings["geofence.max_accuracy_m"]:
        return VerificationStatus.LOW_ACCURACY.value, distance
    radius = customer.geofence_radius_m or settings["geofence.default_radius_m"]
    if distance > radius:
        return VerificationStatus.OUTSIDE_RADIUS.value, distance
    return VerificationStatus.VERIFIED.value, distance


def _fix(p: LocationPing) -> Fix:
    return Fix(
        at=as_utc(p.recorded_at) or p.recorded_at,
        lat=p.lat,
        lng=p.lng,
        accuracy_m=p.accuracy_m,
        is_mocked=p.is_mocked,
    )


class TrackingService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.audit = AuditService(session)

    # ------------------------------------------------------------------ access helpers
    async def _assert_can_view_user(self, actor: User, user_id: UUID) -> User:
        target = await self.session.get(User, user_id)
        if target is None:
            raise NotFoundException("User not found", code="USER_NOT_FOUND")
        if actor.id == target.id or actor.role == UserRole.SALES_ADMINISTRATOR:
            return target
        if actor.role == UserRole.SALES_SUPERVISOR:
            scope = await resolve_scope(self.session, actor)
            if target.team_id is not None and target.team_id in scope.team_ids:
                return target
            raise ForbiddenException(
                "You can only view your own team's location data", code="TEAM_ISOLATION_DENIED"
            )
        raise ForbiddenException("You can only view your own location data", code="IDOR_DENIED")

    async def _attendance(self, user_id: UUID, day: date) -> Attendance | None:
        res = await self.session.execute(
            select(Attendance).where(Attendance.user_id == user_id, Attendance.work_date == day)
        )
        return res.scalar_one_or_none()

    # ------------------------------------------------------------------ consent
    async def consent_status(self, actor: User) -> dict[str, Any]:
        s = await load_settings(self.session)
        version = s["tracking.policy_version"]
        latest = (
            await self.session.execute(
                select(LocationConsent)
                .where(LocationConsent.user_id == actor.id)
                .order_by(LocationConsent.granted_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        granted = (
            latest is not None and latest.policy_version == version and latest.withdrawn_at is None
        )
        attendance = await self._attendance(actor.id, business_today())
        on_duty = bool(
            attendance and attendance.check_in_at is not None and attendance.check_out_at is None
        )
        return {
            "policy_version": version,
            "consent_granted": granted,
            "consent_required": not granted,
            "on_duty": on_duty,
            "tracking_allowed": granted and on_duty,
            "interval_seconds": s["tracking.interval_seconds"],
            "near_customer_interval_seconds": s["tracking.near_customer_interval_seconds"],
            "distance_filter_m": s["tracking.distance_filter_m"],
            "max_accuracy_m": s["geofence.max_accuracy_m"],
            "attendance": attendance,
        }

    async def set_consent(self, *, actor: User, granted: bool, policy_version: str) -> dict:
        s = await load_settings(self.session)
        if granted and policy_version != s["tracking.policy_version"]:
            raise AppException(
                "The location policy has changed. Read the latest version and try again.",
                code="POLICY_VERSION_MISMATCH",
            )
        now = utcnow()
        if granted:
            self.session.add(
                LocationConsent(user_id=actor.id, policy_version=policy_version, granted_at=now)
            )
        else:
            rows = (
                (
                    await self.session.execute(
                        select(LocationConsent).where(
                            LocationConsent.user_id == actor.id,
                            LocationConsent.withdrawn_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.withdrawn_at = now
        await self.audit.record(
            action="LOCATION_CONSENT_GRANTED" if granted else "LOCATION_CONSENT_WITHDRAWN",
            entity_type="user",
            entity_id=str(actor.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"policy_version": policy_version},
        )
        await self.session.commit()
        return await self.consent_status(actor)

    # ------------------------------------------------------------------ attendance
    async def check_in(
        self, *, actor: User, lat: float | None, lng: float | None, accuracy_m: float | None
    ) -> Attendance:
        s = await load_settings(self.session)
        today = business_today()
        row = await self._attendance(actor.id, today)
        if row is not None and row.status == AttendanceStatus.LEAVE.value:
            raise ConflictException("You are marked on leave today", code="ON_LEAVE")
        if row is not None and row.check_in_at is not None:
            raise ConflictException("You have already checked in today", code="ALREADY_CHECKED_IN")
        now = utcnow()
        local = now.astimezone(app_settings.tz)
        start = datetime.combine(
            today, s.get_time("attendance.shift_start"), tzinfo=app_settings.tz
        )
        minutes_after = int((local - start).total_seconds() // 60)
        late = minutes_after if minutes_after > s["attendance.grace_minutes"] else 0
        if row is None:
            row = Attendance(
                user_id=actor.id, team_id=actor.team_id, work_date=today, status="present"
            )
            self.session.add(row)
        row.status = AttendanceStatus.PRESENT.value
        row.check_in_at = now
        row.check_in_lat, row.check_in_lng, row.check_in_accuracy_m = lat, lng, accuracy_m
        row.late_minutes = late
        await self.session.flush()
        await self.audit.record(
            action="ATTENDANCE_CHECK_IN",
            entity_type="attendance",
            entity_id=str(row.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"late_minutes": late},
        )
        await self.session.commit()
        return row

    async def check_out(self, *, actor: User, lat: float | None, lng: float | None) -> Attendance:
        today = business_today()
        row = await self._attendance(actor.id, today)
        if row is None or row.check_in_at is None:
            raise ConflictException("Check in first", code="NOT_CHECKED_IN")
        if row.check_out_at is not None:
            raise ConflictException(
                "You have already checked out today", code="ALREADY_CHECKED_OUT"
            )
        now = utcnow()
        row.check_out_at = now
        row.check_out_lat, row.check_out_lng = lat, lng
        row.worked_minutes = int((now - (as_utc(row.check_in_at) or now)).total_seconds() // 60)
        await self._close_open_stays(actor.id, estimated=True)
        await self.audit.record(
            action="ATTENDANCE_CHECK_OUT",
            entity_type="attendance",
            entity_id=str(row.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"worked_minutes": row.worked_minutes},
        )
        await self.session.commit()
        await self.build_route(actor.id, today, store=True)
        await self.session.commit()
        return row

    async def mark_leave(
        self, *, actor: User, user_id: UUID, day: date, note: str | None
    ) -> Attendance:
        target = await self._assert_can_view_user(actor, user_id)
        if actor.role == UserRole.FIELD_SALES_EXECUTIVE and day < business_today():
            raise ForbiddenException(
                "Ask your supervisor to record past leave", code="LEAVE_PAST_FORBIDDEN"
            )
        row = await self._attendance(target.id, day)
        if row is not None and row.check_in_at is not None:
            raise ConflictException("This day already has a check-in", code="ALREADY_CHECKED_IN")
        if row is None:
            row = Attendance(
                user_id=target.id, team_id=target.team_id, work_date=day, status="leave"
            )
            self.session.add(row)
        row.status = AttendanceStatus.LEAVE.value
        row.note = note
        row.marked_by = actor.id
        await self.session.flush()
        await self.audit.record(
            action="ATTENDANCE_LEAVE_MARKED",
            entity_type="attendance",
            entity_id=str(row.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"user_id": str(target.id), "date": day.isoformat()},
        )
        await self.session.commit()
        return row

    async def list_attendance(
        self, *, actor: User, user_id: UUID | None, start: date, end: date
    ) -> list[Attendance]:
        query = (
            select(Attendance)
            .where(Attendance.work_date >= start, Attendance.work_date <= end)
            .order_by(Attendance.work_date.desc())
        )
        if user_id is not None:
            await self._assert_can_view_user(actor, user_id)
            query = query.where(Attendance.user_id == user_id)
        else:
            scope = await resolve_scope(self.session, actor)
            query = scope.apply(query, Attendance, owner_field="user_id")
        return list((await self.session.execute(query.limit(500))).scalars().all())

    # ------------------------------------------------------------------ geofences
    async def _default_radius(self) -> int:
        return (await load_settings(self.session))["geofence.default_radius_m"]

    async def device_geofences(self, *, actor: User) -> list[dict[str, Any]]:
        """Customers the phone should watch today: the actor's located customers, those with a
        follow-up or pending visit today first."""
        default_radius = await self._default_radius()
        scope = await resolve_scope(self.session, actor)
        today = business_today()
        query = select(Customer).where(
            Customer.archived_at.is_(None),
            Customer.latitude.is_not(None),
            Customer.longitude.is_not(None),
        )
        query = scope.apply(query, Customer, owner_field="assigned_user_id")
        customers = list((await self.session.execute(query.limit(500))).scalars().all())
        planned = set(
            (
                await self.session.execute(
                    select(FollowUp.customer_id).where(
                        FollowUp.assigned_to_user_id == actor.id,
                        FollowUp.status == FollowUpStatus.SCHEDULED,
                        FollowUp.scheduled_date <= today,
                        FollowUp.customer_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        ) | set(
            (
                await self.session.execute(
                    select(Visit.customer_id).where(
                        Visit.user_id == actor.id,
                        Visit.visit_date == today,
                        Visit.status == VisitStatus.PENDING,
                    )
                )
            )
            .scalars()
            .all()
        )
        customers.sort(key=lambda c: (c.id not in planned, c.company_name.lower()))
        return [
            {
                "customer_id": str(c.id),
                "company_name": c.company_name,
                "latitude": c.latitude,
                "longitude": c.longitude,
                "radius_m": c.geofence_radius_m or default_radius,
                "planned_today": c.id in planned,
            }
            for c in customers[:100]
        ]

    async def _places_near(self, actor: User, fixes: list[Fix], default_radius: int) -> list[Place]:
        if not fixes:
            return []
        lats = [f.lat for f in fixes]
        lngs = [f.lng for f in fixes]
        lo = bounding_box(min(lats), min(lngs), 1500)
        hi = bounding_box(max(lats), max(lngs), 1500)
        scope = await resolve_scope(self.session, actor)
        query = select(Customer).where(
            Customer.archived_at.is_(None),
            Customer.latitude.between(lo[0], hi[1]),
            Customer.longitude.between(lo[2], hi[3]),
        )
        query = scope.apply(query, Customer, owner_field="assigned_user_id")
        rows = (await self.session.execute(query.limit(500))).scalars().all()
        return [
            Place(
                id=c.id,
                name=c.company_name,
                lat=c.latitude,
                lng=c.longitude,
                radius_m=c.geofence_radius_m or default_radius,
            )
            for c in rows
            if c.latitude is not None and c.longitude is not None
        ]

    async def _open_events(self, user_id: UUID) -> dict[UUID, GeofenceEvent]:
        rows = (
            (
                await self.session.execute(
                    select(GeofenceEvent).where(
                        GeofenceEvent.user_id == user_id, GeofenceEvent.exited_at.is_(None)
                    )
                )
            )
            .scalars()
            .all()
        )
        return {e.customer_id: e for e in rows}

    def _finish_event(
        self, event: GeofenceEvent, exited_at: datetime, estimated: bool, s: Settings
    ) -> None:
        event.exited_at = exited_at
        event.exit_estimated = estimated
        entered = as_utc(event.entered_at) or event.entered_at
        event.dwell_seconds = max(0, int((exited_at - entered).total_seconds()))
        event.is_pass_by = event.dwell_seconds < s["geofence.min_dwell_seconds"]

    async def _close_open_stays(self, user_id: UUID, *, estimated: bool) -> None:
        s = await load_settings(self.session)
        for event in (await self._open_events(user_id)).values():
            self._finish_event(
                event, as_utc(event.last_inside_at) or event.last_inside_at, estimated, s
            )

    async def ingest_pings(self, *, actor: User, pings: list[dict[str, Any]]) -> dict[str, Any]:
        if len(pings) > MAX_BATCH:
            raise AppException(
                f"Send at most {MAX_BATCH} locations per batch", code="BATCH_TOO_LARGE"
            )
        status = await self.consent_status(actor)
        if not status["consent_granted"]:
            return {
                "accepted": 0,
                "rejected": len(pings),
                "reason": "no_consent",
                "arrivals": [],
                "departures": [],
            }
        attendance: Attendance | None = status["attendance"]
        if not status["on_duty"] or attendance is None or attendance.check_in_at is None:
            return {
                "accepted": 0,
                "rejected": len(pings),
                "reason": "not_on_duty",
                "arrivals": [],
                "departures": [],
            }
        s = await load_settings(self.session)
        now = utcnow()
        duty_start = (as_utc(attendance.check_in_at) or now) - CLOCK_SKEW
        valid: list[dict[str, Any]] = []
        for p in pings:
            at = as_utc(p["recorded_at"])
            if at is None or not (duty_start <= at <= now + CLOCK_SKEW):
                continue
            if not valid_coordinates(p.get("lat"), p.get("lng")):
                continue
            valid.append({**p, "recorded_at": at})
        if valid:
            times = [v["recorded_at"] for v in valid]
            existing = set(
                as_utc(t)
                for t in (
                    await self.session.execute(
                        select(LocationPing.recorded_at).where(
                            LocationPing.user_id == actor.id,
                            LocationPing.recorded_at >= min(times),
                            LocationPing.recorded_at <= max(times),
                        )
                    )
                )
                .scalars()
                .all()
            )
            seen: set[datetime] = set()
            fresh = []
            for v in sorted(valid, key=lambda x: x["recorded_at"]):
                if v["recorded_at"] in existing or v["recorded_at"] in seen:
                    continue
                seen.add(v["recorded_at"])
                fresh.append(v)
            valid = fresh

        previous = (
            await self.session.execute(
                select(LocationPing)
                .where(
                    LocationPing.user_id == actor.id,
                    LocationPing.recorded_at < (valid[0]["recorded_at"] if valid else now),
                    LocationPing.recorded_at >= duty_start,
                    or_(
                        LocationPing.accuracy_m.is_(None),
                        LocationPing.accuracy_m <= s["geofence.max_accuracy_m"],
                    ),
                )
                .order_by(LocationPing.recorded_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        for v in valid:
            self.session.add(
                LocationPing(
                    user_id=actor.id,
                    team_id=actor.team_id,
                    recorded_at=v["recorded_at"],
                    lat=v["lat"],
                    lng=v["lng"],
                    accuracy_m=v.get("accuracy_m"),
                    speed_mps=v.get("speed_mps"),
                    battery_pct=v.get("battery_pct"),
                    is_mocked=bool(v.get("is_mocked")),
                    source="device",
                )
            )
        await self.session.flush()

        fixes = usable(
            [
                Fix(
                    at=v["recorded_at"],
                    lat=v["lat"],
                    lng=v["lng"],
                    accuracy_m=v.get("accuracy_m"),
                    is_mocked=bool(v.get("is_mocked")),
                )
                for v in valid
            ],
            s["geofence.max_accuracy_m"],
        )
        arrivals, departures = await self._run_geofencing(actor, fixes, previous, s)
        await self.session.commit()
        return {
            "accepted": len(valid),
            "rejected": len(pings) - len(valid),
            "reason": None,
            "arrivals": arrivals,
            "departures": departures,
        }

    async def _run_geofencing(
        self, actor: User, fixes: list[Fix], previous: LocationPing | None, s: Settings
    ) -> tuple[list[dict], list[dict]]:
        if not fixes:
            return [], []
        places = await self._places_near(actor, fixes, s["geofence.default_radius_m"])
        events = await self._open_events(actor.id)
        open_stays = {
            cid: Stay(
                place_id=cid,
                entered_at=as_utc(e.entered_at) or e.entered_at,
                last_inside_at=as_utc(e.last_inside_at) or e.last_inside_at,
                min_distance_m=e.min_distance_m,
                best_accuracy_m=e.best_accuracy_m,
                is_mocked=e.is_mocked,
            )
            for cid, e in events.items()
        }
        # A located customer that is no longer nearby still needs its open stay tracked.
        known = {p.id for p in places}
        for cid in open_stays:
            if cid not in known:
                c = await self.session.get(Customer, cid)
                if c is not None and c.latitude is not None and c.longitude is not None:
                    places.append(
                        Place(
                            cid,
                            c.company_name,
                            c.latitude,
                            c.longitude,
                            c.geofence_radius_m or s["geofence.default_radius_m"],
                        )
                    )
        names = {p.id: p.name for p in places}
        still_open, opened, closed = detect_stays(
            fixes,
            places,
            open_stays=open_stays,
            previous_fix=_fix(previous) if previous is not None else None,
            hysteresis_m=s["geofence.exit_hysteresis_m"],
            exit_timeout=timedelta(minutes=s["geofence.exit_timeout_minutes"]),
        )
        arrivals: list[dict] = []
        departures: list[dict] = []
        for stay in opened:
            event = GeofenceEvent(
                user_id=actor.id,
                team_id=actor.team_id,
                customer_id=stay.place_id,
                entered_at=stay.entered_at,
                last_inside_at=stay.last_inside_at,
                min_distance_m=round(stay.min_distance_m, 1),
                best_accuracy_m=stay.best_accuracy_m,
                is_mocked=stay.is_mocked,
                source="server",
            )
            visit = (
                await self.session.execute(
                    select(Visit)
                    .where(
                        Visit.user_id == actor.id,
                        Visit.customer_id == stay.place_id,
                        Visit.visit_date == business_today(),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if visit is not None:
                event.visit_id = visit.id
            self.session.add(event)
            events[stay.place_id] = event
            arrivals.append(
                {
                    "customer_id": str(stay.place_id),
                    "customer_name": names.get(stay.place_id),
                    "entered_at": stay.entered_at.isoformat(),
                    "has_visit": visit is not None,
                    "is_mocked": stay.is_mocked,
                }
            )
        for cid, stay in still_open.items():
            event = events.get(cid)
            if event is not None:
                event.last_inside_at = stay.last_inside_at
                event.min_distance_m = round(stay.min_distance_m, 1)
                event.best_accuracy_m = stay.best_accuracy_m
                event.is_mocked = stay.is_mocked
        for stay in closed:
            event = events.get(stay.place_id)
            if event is None:
                continue
            event.last_inside_at = stay.last_inside_at
            event.min_distance_m = round(stay.min_distance_m, 1)
            self._finish_event(event, stay.exited_at or stay.last_inside_at, stay.exit_estimated, s)
            departures.append(
                {
                    "customer_id": str(stay.place_id),
                    "customer_name": names.get(stay.place_id),
                    "exited_at": (stay.exited_at or stay.last_inside_at).isoformat(),
                    "dwell_seconds": event.dwell_seconds,
                    "is_pass_by": event.is_pass_by,
                    "exit_estimated": stay.exit_estimated,
                }
            )
        await self.session.flush()
        return arrivals, departures

    # ------------------------------------------------------------------ live map
    async def live_locations(self, *, actor: User) -> list[dict[str, Any]]:
        if actor.role == UserRole.FIELD_SALES_EXECUTIVE:
            raise ForbiddenException(
                "Only supervisors and administrators can view the live map", code="ROLE_FORBIDDEN"
            )
        scope = await resolve_scope(self.session, actor)
        today = business_today()
        query = (
            select(Attendance, User)
            .join(User, User.id == Attendance.user_id)
            .where(
                Attendance.work_date == today,
                Attendance.check_in_at.is_not(None),
                Attendance.check_out_at.is_(None),
            )
        )
        if scope.is_supervisor:
            if not scope.team_ids:
                return []
            query = query.where(User.team_id.in_(scope.team_ids))
        rows = (await self.session.execute(query)).all()
        result = []
        for attendance, user in rows:
            ping = (
                await self.session.execute(
                    select(LocationPing)
                    .where(
                        LocationPing.user_id == user.id,
                        LocationPing.recorded_at >= attendance.check_in_at,
                    )
                    .order_by(LocationPing.recorded_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            result.append(
                {
                    "user_id": str(user.id),
                    "name": user.name,
                    "team_id": str(user.team_id) if user.team_id else None,
                    "checked_in_at": as_utc(attendance.check_in_at).isoformat()
                    if attendance.check_in_at
                    else None,
                    "lat": ping.lat if ping else None,
                    "lng": ping.lng if ping else None,
                    "accuracy_m": ping.accuracy_m if ping else None,
                    "recorded_at": as_utc(ping.recorded_at).isoformat() if ping else None,
                    "battery_pct": ping.battery_pct if ping else None,
                    "status": "located" if ping else "location_unavailable",
                }
            )
        await self.audit.record(
            action="LIVE_MAP_VIEWED",
            entity_type="tracking",
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"users_shown": len(result)},
        )
        await self.session.commit()
        return result

    # ------------------------------------------------------------------ history
    async def build_route(self, user_id: UUID, day: date, *, store: bool) -> dict[str, Any]:
        s = await load_settings(self.session)
        start, end = business_day_bounds_utc(day)
        pings = (
            (
                await self.session.execute(
                    select(LocationPing)
                    .where(
                        LocationPing.user_id == user_id,
                        LocationPing.recorded_at >= start,
                        LocationPing.recorded_at < end,
                    )
                    .order_by(LocationPing.recorded_at)
                )
            )
            .scalars()
            .all()
        )
        attendance = await self._attendance(user_id, day)
        fixes = usable([_fix(p) for p in pings], s["geofence.max_accuracy_m"])
        customer_ids = (
            (
                await self.session.execute(
                    select(GeofenceEvent.customer_id).where(
                        GeofenceEvent.user_id == user_id,
                        GeofenceEvent.entered_at >= start,
                        GeofenceEvent.entered_at < end,
                    )
                )
            )
            .scalars()
            .all()
        )
        visit_customer_ids = (
            (
                await self.session.execute(
                    select(Visit.customer_id).where(
                        Visit.user_id == user_id, Visit.visit_date == day
                    )
                )
            )
            .scalars()
            .all()
        )
        ids = set(customer_ids) | set(visit_customer_ids)
        places = []
        if ids:
            for c in (
                await self.session.execute(select(Customer).where(Customer.id.in_(ids)))
            ).scalars():
                if c.latitude is not None and c.longitude is not None:
                    places.append(
                        Place(
                            c.id,
                            c.company_name,
                            c.latitude,
                            c.longitude,
                            c.geofence_radius_m or s["geofence.default_radius_m"],
                        )
                    )
        duty_start = as_utc(attendance.check_in_at) if attendance else None
        duty_end = as_utc(attendance.check_out_at) if attendance else None
        if duty_start is not None and duty_end is None and day == business_today():
            duty_end = utcnow()
        consents = (
            (
                await self.session.execute(
                    select(LocationConsent).where(LocationConsent.user_id == user_id)
                )
            )
            .scalars()
            .all()
        )
        withdrawn = [(as_utc(c.withdrawn_at), None) for c in consents if c.withdrawn_at is not None]
        route = {
            "points": downsample(fixes),
            "stops": find_stops(
                fixes,
                radius_m=s["tracking.stop_radius_m"],
                min_minutes=s["tracking.stop_min_minutes"],
                places=places,
            ),
            "gaps": find_gaps(
                fixes,
                gap_minutes=s["tracking.gap_minutes"],
                duty_start=duty_start,
                duty_end=duty_end,
                consent_withdrawn=[(a, b) for a, b in withdrawn if a is not None],
            ),
            "distance_m": round(route_distance_m(fixes), 1),
            "ping_count": len(pings),
            "first_fix_at": fixes[0].at if fixes else None,
            "last_fix_at": fixes[-1].at if fixes else None,
        }
        if store:
            row = (
                await self.session.execute(
                    select(DailyRoute).where(
                        DailyRoute.user_id == user_id, DailyRoute.route_date == day
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                row = DailyRoute(user_id=user_id, route_date=day, **route)
                self.session.add(row)
            else:
                for k, v in route.items():
                    setattr(row, k, v)
            await self.session.flush()
        return route

    async def history(self, *, actor: User, user_id: UUID, day: date) -> dict[str, Any]:
        target = await self._assert_can_view_user(actor, user_id)
        today = business_today()
        stored = None
        if day < today:
            stored = (
                await self.session.execute(
                    select(DailyRoute).where(
                        DailyRoute.user_id == target.id, DailyRoute.route_date == day
                    )
                )
            ).scalar_one_or_none()
        if stored is not None:
            route = {
                "points": stored.points,
                "stops": stored.stops,
                "gaps": stored.gaps,
                "distance_m": stored.distance_m,
                "ping_count": stored.ping_count,
                "first_fix_at": stored.first_fix_at,
                "last_fix_at": stored.last_fix_at,
            }
        else:
            route = await self.build_route(target.id, day, store=day < today)

        start, end = business_day_bounds_utc(day)
        visits = (
            await self.session.execute(
                select(Visit, Customer)
                .join(Customer, Customer.id == Visit.customer_id)
                .where(Visit.user_id == target.id, Visit.visit_date == day)
                .order_by(Visit.visit_time)
            )
        ).all()
        events = (
            await self.session.execute(
                select(GeofenceEvent, Customer)
                .join(Customer, Customer.id == GeofenceEvent.customer_id)
                .where(
                    GeofenceEvent.user_id == target.id,
                    GeofenceEvent.entered_at >= start,
                    GeofenceEvent.entered_at < end,
                )
                .order_by(GeofenceEvent.entered_at)
            )
        ).all()
        attendance = await self._attendance(target.id, day)
        await self.audit.record(
            action="LOCATION_HISTORY_VIEWED",
            entity_type="user",
            entity_id=str(target.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"date": day.isoformat()},
        )
        await self.session.commit()

        duty_minutes = (
            attendance.worked_minutes if attendance and attendance.worked_minutes else None
        )
        at_customers = sum((e.dwell_seconds or 0) for e, _ in events if not e.is_pass_by) // 60
        return {
            "user_id": str(target.id),
            "user_name": target.name,
            "date": day.isoformat(),
            "attendance": attendance,
            **route,
            "distance_km": round(route["distance_m"] / 1000, 2),
            "duty_minutes": duty_minutes,
            "minutes_at_customers": at_customers,
            "visits": [
                {
                    "visit_id": str(v.id),
                    "customer_id": str(c.id),
                    "customer_name": c.company_name,
                    "visit_time": v.visit_time.isoformat(timespec="minutes"),
                    "lat": float(v.location_lat) if v.location_lat is not None else c.latitude,
                    "lng": float(v.location_lng) if v.location_lng is not None else c.longitude,
                    "verification_status": v.verification_status,
                    "status": v.status.value,
                }
                for v, c in visits
            ],
            "geofence_events": [
                {
                    "customer_id": str(c.id),
                    "customer_name": c.company_name,
                    "entered_at": as_utc(e.entered_at).isoformat(),
                    "exited_at": as_utc(e.exited_at).isoformat() if e.exited_at else None,
                    "dwell_seconds": e.dwell_seconds,
                    "is_pass_by": e.is_pass_by,
                    "exit_estimated": e.exit_estimated,
                    "is_mocked": e.is_mocked,
                }
                for e, c in events
            ],
        }

    async def recent_events(self, *, actor: User, limit: int = 50) -> list[dict[str, Any]]:
        """Arrivals/departures today for the actor's scope (supervisor feed)."""
        scope: DataScope = await resolve_scope(self.session, actor)
        start, end = business_day_bounds_utc(business_today())
        query = (
            select(GeofenceEvent, Customer, User)
            .join(Customer, Customer.id == GeofenceEvent.customer_id)
            .join(User, User.id == GeofenceEvent.user_id)
            .where(GeofenceEvent.entered_at >= start, GeofenceEvent.entered_at < end)
            .order_by(GeofenceEvent.entered_at.desc())
            .limit(limit)
        )
        query = scope.apply(query, GeofenceEvent, owner_field="user_id")
        rows = (await self.session.execute(query)).all()
        return [
            {
                "user_id": str(u.id),
                "user_name": u.name,
                "customer_id": str(c.id),
                "customer_name": c.company_name,
                "entered_at": as_utc(e.entered_at).isoformat(),
                "exited_at": as_utc(e.exited_at).isoformat() if e.exited_at else None,
                "is_pass_by": e.is_pass_by,
                "is_mocked": e.is_mocked,
            }
            for e, c, u in rows
        ]

    async def active_event_for_visit(
        self, *, user_id: UUID, customer_id: UUID, day: date
    ) -> GeofenceEvent | None:
        start, end = business_day_bounds_utc(day)
        return (
            await self.session.execute(
                select(GeofenceEvent)
                .where(
                    GeofenceEvent.user_id == user_id,
                    GeofenceEvent.customer_id == customer_id,
                    GeofenceEvent.entered_at >= start,
                    GeofenceEvent.entered_at < end,
                    GeofenceEvent.visit_id.is_(None),
                )
                .order_by(GeofenceEvent.entered_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
