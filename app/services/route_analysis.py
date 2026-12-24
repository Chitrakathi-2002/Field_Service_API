"""Pure functions over location fixes: route distance, stops, gaps and geofence stays.

No database access here, so the algorithms are tested directly against recorded traces
(tests/unit/test_route_analysis.py).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.core.geo import haversine_m

MAX_SPEED_MPS = 150 / 3.6  # faster than 150 km/h between two fixes = a GPS jump, dropped


@dataclass(frozen=True)
class Fix:
    at: datetime
    lat: float
    lng: float
    accuracy_m: float | None = None
    is_mocked: bool = False


@dataclass
class Place:
    """A customer geofence."""

    id: Any
    name: str
    lat: float
    lng: float
    radius_m: float


def usable(fixes: Iterable[Fix], max_accuracy_m: float) -> list[Fix]:
    """Sorted fixes that are accurate enough, with GPS jumps (impossible speed) removed."""
    out: list[Fix] = []
    for f in sorted(fixes, key=lambda x: x.at):
        if f.accuracy_m is not None and f.accuracy_m > max_accuracy_m:
            continue
        if out:
            prev = out[-1]
            seconds = (f.at - prev.at).total_seconds()
            if seconds <= 0:
                continue
            if haversine_m(prev.lat, prev.lng, f.lat, f.lng) / seconds > MAX_SPEED_MPS:
                continue
        out.append(f)
    return out


def route_distance_m(fixes: Sequence[Fix]) -> float:
    return sum(
        haversine_m(a.lat, a.lng, b.lat, b.lng) for a, b in zip(fixes, fixes[1:], strict=False)
    )


def find_stops(
    fixes: Sequence[Fix],
    *,
    radius_m: float,
    min_minutes: float,
    places: Sequence[Place] = (),
) -> list[dict[str, Any]]:
    """Stays of at least ``min_minutes`` within ``radius_m`` of where they started."""
    stops: list[dict[str, Any]] = []
    i = 0
    n = len(fixes)
    while i < n:
        anchor = fixes[i]
        j = i
        while (
            j + 1 < n
            and haversine_m(anchor.lat, anchor.lng, fixes[j + 1].lat, fixes[j + 1].lng) <= radius_m
        ):
            j += 1
        duration = (fixes[j].at - anchor.at).total_seconds() / 60
        if j > i and duration >= min_minutes:
            cluster = fixes[i : j + 1]
            lat = sum(f.lat for f in cluster) / len(cluster)
            lng = sum(f.lng for f in cluster) / len(cluster)
            stop: dict[str, Any] = {
                "lat": round(lat, 6),
                "lng": round(lng, 6),
                "start": anchor.at.isoformat(),
                "end": fixes[j].at.isoformat(),
                "minutes": round(duration),
                "customer_id": None,
                "customer_name": None,
            }
            best = None
            for p in places:
                d = haversine_m(lat, lng, p.lat, p.lng)
                if d <= p.radius_m and (best is None or d < best[0]):
                    best = (d, p)
            if best is not None:
                stop["customer_id"] = str(best[1].id)
                stop["customer_name"] = best[1].name
            stops.append(stop)
            i = j + 1
        else:
            i += 1
    return stops


def find_gaps(
    fixes: Sequence[Fix],
    *,
    gap_minutes: float,
    duty_start: datetime | None = None,
    duty_end: datetime | None = None,
    consent_withdrawn: Sequence[tuple[datetime, datetime | None]] = (),
) -> list[dict[str, Any]]:
    """Periods inside duty time with no fix, each with the most likely reason."""
    edges: list[datetime] = []
    if duty_start is not None:
        edges.append(duty_start)
    edges.extend(f.at for f in fixes)
    if duty_end is not None:
        edges.append(duty_end)
    gaps: list[dict[str, Any]] = []
    for a, b in zip(edges, edges[1:], strict=False):
        if (b - a) < timedelta(minutes=gap_minutes):
            continue
        reason = "No location received (GPS off, no network, or phone switched off)"
        for start, end in consent_withdrawn:
            if start <= b and (end is None or end >= a):
                reason = "Location sharing consent withdrawn"
                break
        gaps.append(
            {
                "start": a.isoformat(),
                "end": b.isoformat(),
                "minutes": round((b - a).total_seconds() / 60),
                "reason": reason,
            }
        )
    return gaps


def downsample(fixes: Sequence[Fix], max_points: int = 1500) -> list[list[Any]]:
    """[[lat, lng, iso_time], ...] for the map, at most ``max_points`` evenly spaced."""
    if not fixes:
        return []
    step = max(1, len(fixes) // max_points + (1 if len(fixes) % max_points else 0))
    picked = list(fixes[::step])
    if picked[-1] is not fixes[-1]:
        picked.append(fixes[-1])
    return [[round(f.lat, 6), round(f.lng, 6), f.at.isoformat()] for f in picked]


@dataclass
class Stay:
    """A detected geofence stay (the persisted form is GeofenceEvent)."""

    place_id: Any
    entered_at: datetime
    last_inside_at: datetime
    min_distance_m: float
    best_accuracy_m: float | None
    is_mocked: bool = False
    exited_at: datetime | None = None
    exit_estimated: bool = False
    pending_outside: int = 0
    first_outside_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def detect_stays(
    fixes: Sequence[Fix],
    places: Sequence[Place],
    *,
    open_stays: dict[Any, Stay] | None = None,
    previous_fix: Fix | None = None,
    hysteresis_m: float = 30,
    exit_timeout: timedelta = timedelta(minutes=15),
) -> tuple[dict[Any, Stay], list[Stay], list[Stay]]:
    """Run arrival/departure detection over new fixes.

    * Arrival: two consecutive fixes inside the radius.
    * Departure: two consecutive fixes beyond radius + hysteresis (exit time = the first of
      them), or no fix for ``exit_timeout`` after the last inside fix (estimated exit).

    Returns (still-open stays by place, newly opened stays, newly closed stays). ``fixes`` must
    already be filtered with :func:`usable`.
    """
    open_stays = dict(open_stays or {})
    opened: list[Stay] = []
    closed: list[Stay] = []
    prev = previous_fix
    for f in fixes:
        # Timeout: a long silence after the last inside fix ends the stay at that fix.
        for pid, stay in list(open_stays.items()):
            if f.at - stay.last_inside_at > exit_timeout:
                stay.exited_at = stay.last_inside_at
                stay.exit_estimated = True
                closed.append(open_stays.pop(pid))
        for p in places:
            d = haversine_m(f.lat, f.lng, p.lat, p.lng)
            stay = open_stays.get(p.id)
            if stay is not None:
                if d <= p.radius_m:
                    stay.last_inside_at = f.at
                    stay.pending_outside = 0
                    stay.first_outside_at = None
                    stay.min_distance_m = min(stay.min_distance_m, d)
                    if f.accuracy_m is not None:
                        stay.best_accuracy_m = min(
                            stay.best_accuracy_m or f.accuracy_m, f.accuracy_m
                        )
                    stay.is_mocked = stay.is_mocked or f.is_mocked
                elif d > p.radius_m + hysteresis_m:
                    stay.pending_outside += 1
                    if stay.first_outside_at is None:
                        stay.first_outside_at = f.at
                    if stay.pending_outside >= 2:
                        stay.exited_at = stay.first_outside_at
                        closed.append(open_stays.pop(p.id))
                continue
            if d <= p.radius_m and prev is not None:
                dp = haversine_m(prev.lat, prev.lng, p.lat, p.lng)
                if dp <= p.radius_m and f.at - prev.at <= exit_timeout:
                    accs = [a for a in (prev.accuracy_m, f.accuracy_m) if a is not None]
                    new = Stay(
                        place_id=p.id,
                        entered_at=prev.at,
                        last_inside_at=f.at,
                        min_distance_m=min(d, dp),
                        best_accuracy_m=min(accs) if accs else None,
                        is_mocked=prev.is_mocked or f.is_mocked,
                    )
                    open_stays[p.id] = new
                    opened.append(new)
        prev = f
    return open_stays, opened, closed
