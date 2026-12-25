"""Administrator-editable business rules with typed defaults.

Every threshold, weight, radius and switch used by the premium features is declared here once,
with its default and validation. A value is stored in ``app_settings`` only after an
administrator changes it; every change is audited.
"""

import re
from dataclasses import dataclass
from datetime import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.models.settings import AppSetting
from app.models.user import User
from app.services.audit_service import AuditService


@dataclass(frozen=True)
class SettingDef:
    key: str
    default: Any
    kind: str  # int | float | bool | str | text | time | weekdays | dict
    group: str
    label: str
    min: float | None = None  # for text: characters
    max: float | None = None


_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]$")

LEAD_SCORE_WEIGHTS = {
    "deal_value": 25,
    "stage": 20,
    "close_date": 15,
    "follow_up_due": 15,
    "recent_engagement": 10,
    "source_conversion": 10,
    "inactivity_penalty": 20,
    "stuck_penalty": 10,
}

STAGE_POINTS = {"new": 0, "sample_given": 10, "trial_running": 20}
STAGE_PROBABILITY = {"new": 0.1, "sample_given": 0.3, "trial_running": 0.5}

NOTIFICATION_RULES = (
    "followup_reminder",
    "followup_overdue_digest",
    "checkin_reminder",
    "missing_checkout",
    "target_pace",
    "stale_hot_lead",
    "visit_still_open",
    "expense_pending",
    "invoice_overdue",
    "tomorrow_plan",
    "performance_alert",
    "access_request",
    "record_assigned",
    "expense_decided",
    "complaint_update",
    "target_set",
    "team_change",
    "work_report_summary",
    "work_report_review",
)

ALERT_RULES = (
    "low_visits",
    "revenue_decline",
    "overdue_followups",
    "unverified_visits",
    "attendance_late",
    "stalled_pipeline",
)

_DEFS: tuple[SettingDef, ...] = (
    # Company details on invoices and reports (app/reports/table.py: Company)
    SettingDef("company.name", "Your Company Name", "text", "company", "Company name", 2, 120),
    SettingDef("company.address", "", "text", "company", "Address", 0, 300),
    SettingDef("company.phone", "", "text", "company", "Phone", 0, 60),
    SettingDef("company.email", "", "text", "company", "Email", 0, 120),
    SettingDef("company.gstin", "", "text", "company", "GSTIN", 0, 15),
    SettingDef("company.bank_details", "", "text", "company", "Bank details on invoices", 0, 300),
    SettingDef("company.invoice_note", "", "text", "company", "Note on invoices", 0, 500),
    # Geofencing and tracking
    SettingDef(
        "geofence.default_radius_m", 150, "int", "geofence", "Default arrival radius (m)", 50, 1000
    ),
    SettingDef(
        "geofence.max_accuracy_m",
        50,
        "int",
        "geofence",
        "Fixes less accurate than this are ignored (m)",
        10,
        200,
    ),
    SettingDef(
        "geofence.min_dwell_seconds",
        180,
        "int",
        "geofence",
        "Shorter stays count as a pass-by (s)",
        30,
        1800,
    ),
    SettingDef(
        "geofence.exit_hysteresis_m",
        30,
        "int",
        "geofence",
        "Extra distance before a departure counts (m)",
        0,
        200,
    ),
    SettingDef(
        "geofence.exit_timeout_minutes",
        15,
        "int",
        "geofence",
        "No fix for this long after the last inside fix = estimated departure",
        5,
        120,
    ),
    SettingDef(
        "tracking.policy_version",
        "2026-12",
        "str",
        "tracking",
        "Location policy version (changing it asks everyone to consent again)",
    ),
    SettingDef(
        "tracking.interval_seconds",
        300,
        "int",
        "tracking",
        "Location interval while moving (s)",
        30,
        1800,
    ),
    SettingDef(
        "tracking.near_customer_interval_seconds",
        30,
        "int",
        "tracking",
        "Interval near a planned customer (s)",
        10,
        300,
    ),
    SettingDef(
        "tracking.distance_filter_m",
        100,
        "int",
        "tracking",
        "Minimum movement between fixes (m)",
        10,
        1000,
    ),
    SettingDef(
        "tracking.retention_days",
        90,
        "int",
        "tracking",
        "Raw location pings kept for (days)",
        7,
        730,
    ),
    SettingDef(
        "tracking.route_retention_days",
        365,
        "int",
        "tracking",
        "Daily route summaries kept for (days)",
        30,
        1825,
    ),
    SettingDef(
        "tracking.stop_min_minutes",
        5,
        "int",
        "tracking",
        "A stop is a stay of at least (min)",
        2,
        60,
    ),
    SettingDef("tracking.stop_radius_m", 100, "int", "tracking", "Stop radius (m)", 20, 500),
    SettingDef(
        "tracking.gap_minutes",
        10,
        "int",
        "tracking",
        "No fix for this long is shown as a gap (min)",
        5,
        120,
    ),
    # Attendance
    SettingDef("attendance.shift_start", "09:30", "time", "attendance", "Shift start"),
    SettingDef("attendance.shift_end", "18:30", "time", "attendance", "Shift end"),
    SettingDef(
        "attendance.grace_minutes",
        15,
        "int",
        "attendance",
        "Late after (min past shift start)",
        0,
        120,
    ),
    SettingDef(
        "attendance.working_days",
        [0, 1, 2, 3, 4, 5],
        "weekdays",
        "attendance",
        "Working days (0 = Monday)",
    ),
    # Notifications
    SettingDef("notifications.quiet_start", "21:00", "time", "notifications", "Quiet hours start"),
    SettingDef("notifications.quiet_end", "08:00", "time", "notifications", "Quiet hours end"),
    SettingDef(
        "notifications.daily_cap",
        12,
        "int",
        "notifications",
        "Maximum push notifications per user per day",
        1,
        100,
    ),
    SettingDef(
        "notifications.private_lock_screen",
        True,
        "bool",
        "notifications",
        "Hide customer names in push text",
    ),
    *(
        SettingDef(
            f"notifications.rule.{r}", True, "bool", "notifications", f"Rule: {r.replace('_', ' ')}"
        )
        for r in NOTIFICATION_RULES
    ),
    SettingDef(
        "notifications.stale_hot_lead_days",
        5,
        "int",
        "notifications",
        "Hot lead without activity for (days)",
        1,
        60,
    ),
    SettingDef(
        "notifications.visit_open_minutes",
        10,
        "int",
        "notifications",
        "Visit still open after leaving (min)",
        5,
        120,
    ),
    # Lead prioritisation
    SettingDef(
        "lead_score.weights", LEAD_SCORE_WEIGHTS, "dict", "lead_score", "Score weights (points)"
    ),
    SettingDef(
        "lead_score.stage_points",
        STAGE_POINTS,
        "dict",
        "lead_score",
        "Points per stage (scaled by the stage weight)",
    ),
    SettingDef("lead_score.hot_threshold", 70, "int", "lead_score", "Hot from score", 1, 100),
    SettingDef("lead_score.warm_threshold", 40, "int", "lead_score", "Warm from score", 0, 99),
    SettingDef(
        "lead_score.inactivity_after_days",
        7,
        "int",
        "lead_score",
        "Inactivity penalty starts after (days)",
        1,
        60,
    ),
    SettingDef(
        "lead_score.stuck_after_days",
        21,
        "int",
        "lead_score",
        "Stuck-in-stage penalty after (days)",
        3,
        180,
    ),
    SettingDef(
        "lead_score.close_soon_days", 14, "int", "lead_score", "Expected close within (days)", 1, 90
    ),
    SettingDef(
        "lead_score.min_closed_for_source",
        5,
        "int",
        "lead_score",
        "Closed leads needed before a source's rate counts",
        1,
        100,
    ),
    # Performance alerts
    *(
        SettingDef(f"alerts.rule.{r}", True, "bool", "alerts", f"Alert: {r.replace('_', ' ')}")
        for r in ALERT_RULES
    ),
    SettingDef(
        "alerts.low_visits_pct",
        60,
        "int",
        "alerts",
        "Low visits below % of the 4-week average",
        10,
        100,
    ),
    SettingDef(
        "alerts.revenue_drop_pct", 20, "int", "alerts", "Revenue decline of at least (%)", 5, 90
    ),
    SettingDef(
        "alerts.overdue_followups_max",
        5,
        "int",
        "alerts",
        "More than this many overdue follow-ups",
        1,
        100,
    ),
    SettingDef(
        "alerts.overdue_days_max",
        7,
        "int",
        "alerts",
        "Any follow-up overdue by more than (days)",
        1,
        60,
    ),
    SettingDef("alerts.unverified_pct", 30, "int", "alerts", "Unverified visits above (%)", 5, 100),
    SettingDef(
        "alerts.unverified_min_visits",
        5,
        "int",
        "alerts",
        "Only with at least this many visits",
        1,
        50,
    ),
    SettingDef("alerts.late_count_week", 3, "int", "alerts", "Late check-ins in a week", 1, 7),
    SettingDef(
        "alerts.stalled_pipeline_days",
        14,
        "int",
        "alerts",
        "No lead stage change for (days)",
        3,
        90,
    ),
    SettingDef(
        "alerts.new_joiner_days",
        14,
        "int",
        "alerts",
        "No alerts during a new joiner's first (days)",
        0,
        90,
    ),
    SettingDef(
        "alerts.notify_executive", True, "bool", "alerts", "Executives see their own alerts first"
    ),
    # Automatic work reports
    SettingDef(
        "work_reports.refresh_days",
        7,
        "int",
        "work_reports",
        "Late entries still change numbers and reports for (days)",
        1,
        30,
    ),
    SettingDef(
        "work_reports.executive_access",
        True,
        "bool",
        "work_reports",
        "Executives can see their own work reports",
    ),
    SettingDef(
        "work_reports.retention_days",
        1095,
        "int",
        "work_reports",
        "Work reports kept for (days)",
        90,
        3650,
    ),
    # Forecasting
    SettingDef(
        "forecast.min_history_days",
        90,
        "int",
        "forecast",
        "History needed before forecasts show (days)",
        7,
        730,
    ),
    SettingDef(
        "forecast.stage_probability",
        STAGE_PROBABILITY,
        "dict",
        "forecast",
        "Win probability per open stage",
    ),
    # Audit
    SettingDef(
        "audit.retention_days", 1095, "int", "audit", "Audit entries kept for (days)", 365, 3650
    ),
)

REGISTRY: dict[str, SettingDef] = {d.key: d for d in _DEFS}


def _validate(defn: SettingDef, value: Any) -> Any:
    def fail(why: str) -> AppException:
        return AppException(f"{defn.label}: {why}", code="INVALID_SETTING")

    if defn.kind == "bool":
        if not isinstance(value, bool):
            raise fail("must be true or false")
        return value
    if defn.kind in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise fail("must be a number")
        if defn.kind == "int" and int(value) != value:
            raise fail("must be a whole number")
        if defn.min is not None and value < defn.min:
            raise fail(f"must be at least {defn.min:g}")
        if defn.max is not None and value > defn.max:
            raise fail(f"must be at most {defn.max:g}")
        return int(value) if defn.kind == "int" else float(value)
    if defn.kind == "time":
        if not isinstance(value, str) or not _TIME_RE.match(value):
            raise fail("must be a time like 09:30")
        return value
    if defn.kind == "str":
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 20:
            raise fail("must be 1-20 characters")
        return value.strip()
    if defn.kind == "text":
        if not isinstance(value, str):
            raise fail("must be text")
        text = value.strip()
        if len(text) < defn.min:
            raise fail(f"must be at least {defn.min} characters")
        if len(text) > defn.max:
            raise fail(f"must be at most {defn.max} characters")
        if defn.key == "company.gstin":
            text = text.upper()
            if text and not _GSTIN_RE.match(text):
                raise fail("must be a 15-character GST number like 27ABCDE1234F1Z5")
        return text
    if defn.kind == "weekdays":
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6 for d in value)
        ):
            raise fail("must be a non-empty list of days 0-6")
        return sorted(set(value))
    if defn.kind == "dict":
        if not isinstance(value, dict):
            raise fail("must be an object")
        expected = set(defn.default)
        if set(value) != expected:
            raise fail(f"must have exactly the keys {', '.join(sorted(expected))}")
        out = {}
        for k, v in value.items():
            if isinstance(v, bool) or not isinstance(v, int | float) or v < 0 or v > 100:
                raise fail(f"'{k}' must be a number from 0 to 100")
            out[k] = v
        if defn.key == "forecast.stage_probability" and any(v > 1 for v in out.values()):
            raise fail("probabilities must be between 0 and 1")
        return out
    raise fail("unsupported setting")


def parse_time(value: str) -> time:
    hh, mm = value.split(":")
    return time(int(hh), int(mm))


class Settings:
    """A resolved snapshot of all settings (defaults overlaid with stored values)."""

    def __init__(self, values: dict[str, Any]) -> None:
        self._values = values

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def get_time(self, key: str) -> time:
        return parse_time(self._values[key])

    def as_dict(self) -> dict[str, Any]:
        return dict(self._values)


class SettingsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def load(self) -> Settings:
        values = {k: d.default for k, d in REGISTRY.items()}
        rows = (await self.session.execute(select(AppSetting))).scalars().all()
        for row in rows:
            defn = REGISTRY.get(row.key)
            if defn is None:
                continue  # a retired setting; ignored
            try:
                values[row.key] = _validate(defn, row.value)
            except AppException:
                continue  # a stored value that no longer validates falls back to the default
        return Settings(values)

    async def describe(self) -> list[dict[str, Any]]:
        current = await self.load()
        return [
            {
                "key": d.key,
                "group": d.group,
                "label": d.label,
                "kind": d.kind,
                "value": current[d.key],
                "default": d.default,
                "min": d.min,
                "max": d.max,
            }
            for d in _DEFS
        ]

    async def update(self, *, changes: dict[str, Any], actor: User) -> Settings:
        if not changes:
            raise AppException("No settings to update", code="INVALID_SETTING")
        old_values: dict[str, Any] = {}
        new_values: dict[str, Any] = {}
        current = await self.load()
        for key, raw in changes.items():
            defn = REGISTRY.get(key)
            if defn is None:
                raise AppException(f"Unknown setting '{key}'", code="UNKNOWN_SETTING")
            value = _validate(defn, raw)
            if value == current[key]:
                continue
            row = await self.session.get(AppSetting, key)
            if row is None:
                self.session.add(AppSetting(key=key, value=value, updated_by=actor.id))
            else:
                row.value = value
                row.updated_by = actor.id
            old_values[key] = current[key]
            new_values[key] = value
        merged = {**current.as_dict(), **new_values}
        if merged["lead_score.warm_threshold"] >= merged["lead_score.hot_threshold"]:
            raise AppException(
                "The Warm threshold must be below the Hot threshold", code="INVALID_SETTING"
            )
        if new_values:
            await AuditService(self.session).record(
                action="SETTINGS_UPDATED",
                entity_type="settings",
                actor=actor,
                old_values=old_values,
                new_values=new_values,
            )
        await self.session.commit()
        return Settings(merged)


async def load_settings(session: AsyncSession) -> Settings:
    return await SettingsService(session).load()
