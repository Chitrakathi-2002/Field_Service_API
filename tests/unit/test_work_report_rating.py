"""The rating of a day: every rule on its own, and what must not be held against someone."""

import pytest

from app.models.work_report import DayStatus
from app.services.work_reports.rating import Limits, rate_day, summarize_day

LIMITS = Limits(low_visits_pct=60, unverified_pct=40)
GOOD_DAY = {
    "working_day": True,
    "visits": 6,
    "completed_visits": 6,
    "verified_visits": 6,
    "expected_visits": 6,
    "gps_checked": 6,
    "gps_failed": 0,
    "mock_visits": 0,
    "late_minutes": 0,
    "followups_due": 2,
    "followups_due_done": 2,
    "leads_created": 0,
    "leads_won": 0,
    "revenue_invoiced": 0.0,
    "collections": 0.0,
}


def _rate(status: DayStatus = DayStatus.PRESENT, **changes) -> tuple[str | None, list[str]]:
    rating, reasons = rate_day(status, {**GOOD_DAY, **changes}, LIMITS)
    return rating, [("!" if r["serious"] else "") + r["code"] for r in reasons]


NOTHING = {"visits": 0, "completed_visits": 0, "verified_visits": 0, "gps_checked": 0}


@pytest.mark.parametrize(
    ("status", "changes", "rating", "reasons"),
    [
        ("present", {}, "good", []),
        ("present", {"visits": 9, "completed_visits": 9}, "good", []),
        # serious
        ("no_record", NOTHING, "needs_attention", ["!no_check_in"]),
        ("no_checkout", {}, "needs_attention", ["!no_check_out"]),
        ("present", NOTHING, "needs_attention", ["!no_visits"]),
        ("present", {"visits": 3, "completed_visits": 3}, "needs_attention", ["!few_visits"]),
        ("present", {"mock_visits": 1}, "needs_attention", ["!mock_gps"]),
        ("present", {"gps_failed": 3}, "needs_attention", ["!away_from_customer"]),
        # minor
        ("present", {"visits": 5, "completed_visits": 5}, "ok", ["few_visits"]),
        ("present", {"visits": 4, "completed_visits": 4}, "ok", ["few_visits"]),
        ("present", {"gps_checked": 2, "gps_failed": 1}, "ok", ["away_from_customer"]),
        ("present", {"late_minutes": 25}, "ok", ["late"]),
        ("present", {"followups_due_done": 1}, "ok", ["follow_ups"]),
        ("present", {"completed_visits": 5}, "ok", ["open_visits"]),
        # both: the serious one first
        ("no_checkout", {"late_minutes": 25}, "needs_attention", ["!no_check_out", "late"]),
        # not held against them
        ("leave", NOTHING, None, []),
        ("present", {"gps_failed": 2}, "good", []),  # a third is below the limit
        ("present", {"gps_checked": 0, "verified_visits": 0}, "good", []),  # GPS off
        ("present", {"expected_visits": None, "visits": 1, "completed_visits": 1}, "good", []),
        ("present", {**NOTHING, "working_day": False}, "good", []),  # came in on a holiday
        ("no_record", {**NOTHING, "working_day": False}, "ok", ["no_check_in"]),
    ],
)
def test_every_rule(status, changes, rating, reasons) -> None:
    assert _rate(DayStatus(status), **changes) == (rating, reasons)


def test_reasons_carry_the_numbers() -> None:
    _, reasons = rate_day(
        DayStatus.PRESENT,
        {**GOOD_DAY, "visits": 1, "completed_visits": 0, "late_minutes": 25},
        LIMITS,
    )
    assert [r["text"] for r in reasons] == [
        "1 visit, about 6 expected",
        "Checked in 25 min late",
        "1 visit not marked completed",
    ]


def test_the_day_in_one_line() -> None:
    day = {**GOOD_DAY, "leads_created": 1, "collections": 125000.0, "followups_due_done": 1}
    assert summarize_day(DayStatus.PRESENT, day) == (
        "6 visits (6 GPS verified), 1 new lead, ₹1,25,000 collected. 1 follow-up not done."
    )
    assert summarize_day(DayStatus.LEAVE, {**day, **NOTHING, "collections": 0.0}) == (
        "On leave. 1 new lead."
    )
    nothing = {**GOOD_DAY, **NOTHING, "followups_due_done": 0}
    assert summarize_day(DayStatus.NO_RECORD, nothing) == "No check-in. 2 follow-ups not done."
    assert summarize_day(DayStatus.NO_RECORD, nothing, live=True) == (
        "Not checked in yet. 2 follow-ups left."
    )
