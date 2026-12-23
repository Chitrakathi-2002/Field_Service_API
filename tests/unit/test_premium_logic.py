"""Pure premium-feature logic: phone/name matching, geo, money formatting, route analysis,
geofence stay detection, lead scoring, settings validation, periods and quiet hours."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.exceptions import AppException
from app.core.formatting import format_inr
from app.core.geo import haversine_m, valid_coordinates
from app.core.text_match import mask_phone, name_similarity, normalize_mobile, normalize_name
from app.models.lead import LeadStatus
from app.services.calendar_service import period_bounds, previous_period, validate_period_start
from app.services.duplicate_service import SIMILAR_NAME_THRESHOLD
from app.services.lead_scoring_service import ScoreContext, score_lead
from app.services.notification_service import quiet_until
from app.services.route_analysis import (
    Fix,
    Place,
    detect_stays,
    find_gaps,
    find_stops,
    route_distance_m,
    usable,
)
from app.services.settings_service import REGISTRY, Settings, _validate
from app.services.target_service import pace_status

T0 = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)  # 09:30 IST
SHOP = (18.5204, 73.8567)


def _settings(**overrides) -> Settings:
    values = {k: d.default for k, d in REGISTRY.items()}
    values.update(overrides)
    return Settings(values)


def _offset(lat: float, lng: float, north_m: float) -> tuple[float, float]:
    return lat + north_m / 111_320, lng


# ------------------------------------------------------------------ text matching
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("9876543210", "+919876543210"),
        ("09876543210", "+919876543210"),
        ("+91 98765-43210", "+919876543210"),
        ("919876543210", "+919876543210"),
        ("0091 98765 43210", "+919876543210"),
        ("12345", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_mobile(raw, expected) -> None:
    assert normalize_mobile(raw) == expected


def test_name_matching_ignores_legal_form_and_punctuation() -> None:
    assert normalize_name("M/s Sharma Trader's Pvt. Ltd.") == "sharma traders"
    assert name_similarity("Sharma Traders Pvt Ltd", "SHARMA TRADERS") == 1.0
    assert name_similarity("Sharma Traders", "Sharma Tradres") >= SIMILAR_NAME_THRESHOLD
    assert name_similarity("Sharma Traders", "Gupta Textiles") < 0.3


def test_mask_phone_keeps_last_four_digits() -> None:
    assert mask_phone("+919876543210").endswith("3210")
    assert "9876" not in mask_phone("+919876543210")


def test_geo_and_money_helpers() -> None:
    assert haversine_m(*SHOP, *_offset(*SHOP, 100)) == pytest.approx(100, abs=1)
    assert valid_coordinates(18.5, 73.8)
    assert not valid_coordinates(0, 0)
    assert not valid_coordinates(91, 10)
    assert not valid_coordinates(None, 10)
    assert format_inr(1234567.8) == "₹12,34,568"
    assert format_inr(999) == "₹999"
    assert format_inr(120000) == "₹1,20,000"


# ------------------------------------------------------------------ route analysis
def _walk(minutes: int, north_m: float = 0, acc: float = 10, step: int = 1) -> list[Fix]:
    return [
        Fix(T0 + timedelta(minutes=m), *_offset(*SHOP, north_m), accuracy_m=acc)
        for m in range(0, minutes, step)
    ]


def test_usable_drops_inaccurate_fixes_and_gps_jumps() -> None:
    fixes = [
        Fix(T0, *SHOP, accuracy_m=10),
        Fix(T0 + timedelta(minutes=1), *SHOP, accuracy_m=500),  # inaccurate
        Fix(T0 + timedelta(minutes=2), SHOP[0] + 1, SHOP[1], accuracy_m=10),  # 111 km in 2 min
        Fix(T0 + timedelta(minutes=3), *_offset(*SHOP, 50), accuracy_m=10),
    ]
    kept = usable(fixes, max_accuracy_m=100)
    assert [f.at for f in kept] == [T0, T0 + timedelta(minutes=3)]
    assert route_distance_m(kept) == pytest.approx(50, abs=1)


def test_find_stops_and_gaps() -> None:
    fixes = _walk(20) + [Fix(T0 + timedelta(minutes=60), *_offset(*SHOP, 2000), accuracy_m=10)]
    place = Place("c1", "Sunrise Textiles", *SHOP, radius_m=100)
    stops = find_stops(fixes, radius_m=100, min_minutes=5, places=[place])
    assert len(stops) == 1
    assert stops[0]["customer_name"] == "Sunrise Textiles" or "Sunrise" in str(stops[0])
    gaps = find_gaps(
        fixes,
        gap_minutes=10,
        duty_start=T0,
        duty_end=T0 + timedelta(minutes=90),
        consent_withdrawn=[],
    )
    assert any(g["start"] == (T0 + timedelta(minutes=19)).isoformat() for g in gaps)


def test_detect_stays_arrival_needs_two_inside_fixes_and_departure_two_outside() -> None:
    place = Place("c1", "Shop", *SHOP, radius_m=100)
    approach = [Fix(T0, *_offset(*SHOP, 400), accuracy_m=10)]
    inside = [Fix(T0 + timedelta(minutes=m), *SHOP, accuracy_m=8) for m in (1, 2, 10)]
    leave = [Fix(T0 + timedelta(minutes=m), *_offset(*SHOP, 300), accuracy_m=10) for m in (11, 12)]
    open_stays, opened, closed = detect_stays(approach + inside[:1], [place])
    assert not opened  # a single inside fix is not an arrival
    open_stays, opened, closed = detect_stays(
        inside[1:] + leave, [place], open_stays=open_stays, previous_fix=inside[0]
    )
    assert len(opened) == 1 and len(closed) == 1
    stay = closed[0]
    assert stay.entered_at == T0 + timedelta(minutes=1)
    assert stay.exited_at == T0 + timedelta(minutes=11)
    assert not stay.exit_estimated
    assert not open_stays


def test_detect_stays_pass_by_jitter_does_not_close_and_silence_estimates_exit() -> None:
    place = Place("c1", "Shop", *SHOP, radius_m=100)
    fixes = [
        Fix(T0, *SHOP, accuracy_m=8),
        Fix(T0 + timedelta(minutes=1), *SHOP, accuracy_m=8),
        # One fix just past the edge (within hysteresis): still inside the stay.
        Fix(T0 + timedelta(minutes=2), *_offset(*SHOP, 120), accuracy_m=8),
        Fix(T0 + timedelta(minutes=3), *SHOP, accuracy_m=8),
        # Then 40 minutes of silence before the next fix far away.
        Fix(T0 + timedelta(minutes=43), *_offset(*SHOP, 5000), accuracy_m=8),
    ]
    open_stays, opened, closed = detect_stays(fixes, [place])
    assert len(opened) == 1 and len(closed) == 1
    assert closed[0].exit_estimated
    assert closed[0].exited_at == T0 + timedelta(minutes=3)


# ------------------------------------------------------------------ lead scoring
def _lead(**kw):
    base = dict(
        id=uuid4(),
        deal_value=None,
        status=LeadStatus.NEW,
        expected_close_date=None,
        source=None,
        last_activity_at=T0,
        stage_changed_at=T0,
        created_at=T0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _ctx(**kw) -> ScoreContext:
    s = _settings()
    base = dict(
        deal_values=sorted([10_000.0, 50_000.0, 200_000.0]),
        source_rates={},
        due_lead_ids=set(),
        today=date(2026, 12, 21),
        now=T0 + timedelta(hours=1),
        settings=s,
        stage_points=s["lead_score.stage_points"],
    )
    base.update(kw)
    return ScoreContext(**base)


def test_hot_lead_scores_higher_and_explains_itself() -> None:
    hot = _lead(
        deal_value=200_000,
        status=LeadStatus.TRIAL_RUNNING,
        expected_close_date=date(2026, 12, 24),
    )
    cold = _lead(
        deal_value=10_000,
        last_activity_at=T0 - timedelta(days=60),
        stage_changed_at=T0 - timedelta(days=60),
    )
    ctx = _ctx(due_lead_ids={hot.id})
    hot_score, hot_band, factors = score_lead(hot, ctx)
    cold_score, cold_band, cold_factors = score_lead(cold, ctx)
    assert hot_score > cold_score
    assert hot_band == "hot"
    assert cold_band == "cold"
    keys = {f["key"] for f in factors}
    assert {"deal_value", "stage", "close_date", "follow_up_due"} <= keys
    assert all(f["label"] for f in factors)
    assert {"inactivity_penalty", "stuck_penalty"} <= {f["key"] for f in cold_factors}
    assert 0 <= cold_score <= 100


def test_source_conversion_needs_enough_closed_leads() -> None:
    lead = _lead(source="referral")
    few = _ctx(source_rates={"referral": (1.0, 1)})
    many = _ctx(source_rates={"referral": (1.0, 50)})
    assert "source_conversion" not in {f["key"] for f in score_lead(lead, few)[2]}
    assert "source_conversion" in {f["key"] for f in score_lead(lead, many)[2]}


# ------------------------------------------------------------------ settings, periods, pace
def test_settings_validation_rejects_out_of_range_and_wrong_types() -> None:
    radius = REGISTRY["geofence.default_radius_m"]
    assert _validate(radius, 150) == 150
    with pytest.raises(AppException):
        _validate(radius, 5)
    with pytest.raises(AppException):
        _validate(radius, "abc")
    with pytest.raises(AppException):
        _validate(REGISTRY["notifications.quiet_start"], "25:99")


def test_period_helpers() -> None:
    assert period_bounds("week", date(2026, 12, 23)) == (date(2026, 12, 21), date(2026, 12, 27))
    assert period_bounds("month", date(2026, 2, 10)) == (date(2026, 2, 1), date(2026, 2, 28))
    assert previous_period("month", date(2026, 1, 1)) == (date(2025, 12, 1), date(2025, 12, 31))
    with pytest.raises(AppException):
        validate_period_start("month", date(2026, 12, 2))
    with pytest.raises(AppException):
        validate_period_start("week", date(2026, 12, 23))


def test_pace_status() -> None:
    assert pace_status(50, 40, 100, ended=False) == "ahead"
    assert pace_status(40, 40, 100, ended=False) == "on_track"
    assert pace_status(20, 40, 100, ended=False) in {"behind", "at_risk"}
    assert pace_status(100, 40, 100, ended=False) == "achieved"
    assert pace_status(90, 100, 100, ended=True) == "missed"


def test_quiet_hours_wrap_midnight() -> None:
    s = _settings()  # 21:00-08:00 IST
    late = datetime(2026, 12, 21, 17, 0, tzinfo=UTC)  # 22:30 IST
    morning = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)  # 11:30 IST
    until = quiet_until(late, s)
    assert until == datetime(2026, 12, 22, 2, 30, tzinfo=UTC)  # 08:00 IST next day
    assert quiet_until(morning, s) is None
