"""The rating of a day and its reasons. Plain rules without a database, so each can be tested.

Never held against the executive: a customer without a saved location, or a phone that does not
share its location. Such visits are left out of the GPS comparison.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.formatting import format_inr
from app.models.work_report import DayStatus, Rating
from app.services.settings_service import Settings

# With fewer visits a high share says too little to be serious.
MIN_GPS_VISITS = 3


@dataclass(frozen=True)
class Limits:
    """The same limits as the performance alerts, so they are changed in one place."""

    low_visits_pct: int
    unverified_pct: int

    @classmethod
    def of(cls, settings: Settings) -> "Limits":
        return cls(settings["alerts.low_visits_pct"], settings["alerts.unverified_pct"])


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def rate_day(
    status: str, m: Mapping[str, Any], limits: Limits
) -> tuple[Rating | None, list[dict[str, Any]]]:
    """The rating of a finished day, with the reasons (the serious ones first)."""
    if status == DayStatus.LEAVE:
        return None, []
    serious: list[tuple[str, str]] = []
    minor: list[tuple[str, str]] = []
    visits, expected, working = m["visits"], m["expected_visits"], m["working_day"]

    if status == DayStatus.NO_RECORD:
        logged = f", although {plural(visits, 'visit')} logged" if visits else ""
        (serious if working else minor).append(
            ("no_check_in", f"No check-in and no leave recorded{logged}")
        )
    if status == DayStatus.NO_CHECKOUT:
        serious.append(("no_check_out", "Did not check out"))
    if working and visits == 0 and status != DayStatus.NO_RECORD:
        serious.append(("no_visits", "On duty, but no visit logged"))
    if m["mock_visits"]:
        serious.append(
            ("mock_gps", f"{plural(m['mock_visits'], 'visit')} with a suspected fake location")
        )
    if working and visits and expected and visits < expected:
        low = visits < expected * limits.low_visits_pct / 100
        (serious if low else minor).append(
            ("few_visits", f"{plural(visits, 'visit')}, about {expected} expected")
        )
    checked, away = m["gps_checked"], m["gps_failed"]
    if away and 100 * away / checked > limits.unverified_pct:
        (serious if checked >= MIN_GPS_VISITS else minor).append(
            ("away_from_customer", f"{away} of {plural(checked, 'visit')} not at the customer")
        )
    if m["late_minutes"]:
        minor.append(("late", f"Checked in {m['late_minutes']} min late"))
    missed = m["followups_due"] - m["followups_due_done"]
    if missed:
        minor.append(
            ("follow_ups", f"{missed} of {plural(m['followups_due'], 'follow-up')} not done")
        )
    still_open = visits - m["completed_visits"]
    if still_open:
        minor.append(("open_visits", f"{plural(still_open, 'visit')} not marked completed"))

    rating = Rating.NEEDS_ATTENTION if serious else Rating.OK if minor else Rating.GOOD
    return rating, [
        {"code": code, "text": text, "serious": group is serious}
        for group in (serious, minor)
        for code, text in group
    ]


def summarize_day(status: str, m: Mapping[str, Any], *, live: bool = False) -> str:
    """The day in one line. ``live``: the day is not over, so nothing is missed yet."""
    did = []
    if m["visits"] or status in (DayStatus.PRESENT, DayStatus.NO_CHECKOUT, DayStatus.ON_DUTY):
        verified = f" ({m['verified_visits']} GPS verified)" if m["visits"] else ""
        did.append(plural(m["visits"], "visit") + verified)
    if m["leads_created"]:
        did.append(plural(m["leads_created"], "new lead"))
    if m["leads_won"]:
        did.append(f"{plural(m['leads_won'], 'lead')} won")
    if m["revenue_invoiced"]:
        did.append(f"{format_inr(m['revenue_invoiced'])} invoiced")
    if m["collections"]:
        did.append(f"{format_inr(m['collections'])} collected")
    lines = []
    if status == DayStatus.LEAVE:
        lines.append("On leave.")
    elif status == DayStatus.NO_RECORD:
        lines.append("Not checked in yet." if live else "No check-in.")
    if did:
        lines.append(", ".join(did) + ".")
    missed = m["followups_due"] - m["followups_due_done"]
    if missed and status != DayStatus.LEAVE:
        lines.append(f"{plural(missed, 'follow-up')} {'left' if live else 'not done'}.")
    return " ".join(lines)
