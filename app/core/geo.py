"""Small, dependency-free geodesy helpers (WGS84 sphere approximation, accurate to well under
1% at city scale, which is enough for geofences and route distances)."""

from math import asin, cos, radians, sin, sqrt

EARTH_RADIUS_M = 6_371_000.0


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in metres."""
    p1, p2 = radians(lat1), radians(lat2)
    dlat = p2 - p1
    dlng = radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(p1) * cos(p2) * sin(dlng / 2) ** 2
    return 2 * EARTH_RADIUS_M * asin(min(1.0, sqrt(a)))


def bounding_box(lat: float, lng: float, radius_m: float) -> tuple[float, float, float, float]:
    """(min_lat, max_lat, min_lng, max_lng) of a square containing the circle. Used as a cheap
    SQL prefilter before the exact haversine check."""
    dlat = radius_m / 111_320.0
    dlng = radius_m / max(1.0, 111_320.0 * cos(radians(lat)))
    return lat - dlat, lat + dlat, lng - dlng, lng + dlng


def valid_coordinates(lat: float | None, lng: float | None) -> bool:
    """In range and not (0, 0), which is what a device without a fix often reports."""
    if lat is None or lng is None:
        return False
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return False
    return not (abs(lat) < 1e-6 and abs(lng) < 1e-6)
