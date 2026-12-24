"""Request/response schemas for the premium features (tracking, targets, analytics,
notifications, alerts, forecasting, audit, settings, duplicates)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.field_ops import CustomerSummary


# ---------------------------------------------------------------- settings / holidays
class SettingsUpdate(BaseModel):
    values: dict[str, Any] = Field(min_length=1)


class HolidayCreate(BaseModel):
    holiday_date: date
    name: str = Field(min_length=2, max_length=120)


class HolidaySummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    holiday_date: date
    name: str


# ---------------------------------------------------------------- tracking
class ConsentRequest(BaseModel):
    granted: bool
    policy_version: str = Field(min_length=1, max_length=20)


class PositionIn(BaseModel):
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0)


class LeaveRequest(BaseModel):
    user_id: UUID | None = None
    work_date: date
    note: str | None = Field(default=None, max_length=500)


class AttendanceSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    team_id: UUID | None = None
    work_date: date
    status: str
    check_in_at: datetime | None = None
    check_out_at: datetime | None = None
    check_in_lat: float | None = None
    check_in_lng: float | None = None
    late_minutes: int
    worked_minutes: int | None = None
    note: str | None = None


class TrackingStatus(BaseModel):
    policy_version: str
    consent_granted: bool
    consent_required: bool
    on_duty: bool
    tracking_allowed: bool
    interval_seconds: int
    near_customer_interval_seconds: int
    distance_filter_m: int
    max_accuracy_m: int
    attendance: AttendanceSummary | None = None


class PingIn(BaseModel):
    recorded_at: datetime
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0)
    speed_mps: float | None = Field(default=None, ge=0)
    battery_pct: int | None = Field(default=None, ge=0, le=100)
    is_mocked: bool = False


class PingBatch(BaseModel):
    pings: list[PingIn] = Field(min_length=1, max_length=500)


# ---------------------------------------------------------------- duplicates
class DuplicateGroup(BaseModel):
    reason: str
    customers: list[CustomerSummary]


# ---------------------------------------------------------------- targets
class TargetCreate(BaseModel):
    period_type: Literal["week", "month"]
    period_start: date
    metric: Literal[
        "revenue", "collections", "visits", "verified_visits", "new_customers", "conversions"
    ]
    target_value: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    user_id: UUID | None = None
    team_id: UUID | None = None


class TargetRevise(BaseModel):
    target_value: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    reason: str | None = Field(default=None, max_length=500)


class TargetSplit(BaseModel):
    method: Literal["equal", "last_period", "manual"]
    allocations: dict[UUID, Decimal] | None = None


class TargetCopy(BaseModel):
    period_type: Literal["week", "month"]
    period_start: date


class TargetRevisionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    old_value: Decimal
    new_value: Decimal
    reason: str
    changed_by: UUID | None = None
    created_at: datetime


# ---------------------------------------------------------------- notifications
class NotificationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    category: str
    rule_key: str
    priority: str
    title: str
    body: str
    entity_type: str | None = None
    entity_id: str | None = None
    route: str | None = None
    created_at: datetime
    read_at: datetime | None = None


class NotificationPage(BaseModel):
    data: list[NotificationSummary]
    unread_count: int
    total: int
    page: int
    page_size: int


class PreferencesUpdate(BaseModel):
    muted: dict[str, bool]


class DeviceRegister(BaseModel):
    token: str = Field(min_length=10, max_length=4096)
    platform: Literal["android", "ios", "web"]


# ---------------------------------------------------------------- alerts
class AlertAcknowledge(BaseModel):
    note: str | None = Field(default=None, max_length=1000)
