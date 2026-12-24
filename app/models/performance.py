"""Targets, the daily metrics rollup, performance alerts and forecast snapshots."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDTimestampMixin


class PeriodType(StrEnum):
    WEEK = "week"
    MONTH = "month"


class TargetMetric(StrEnum):
    REVENUE = "revenue"
    COLLECTIONS = "collections"
    VISITS = "visits"
    VERIFIED_VISITS = "verified_visits"
    NEW_CUSTOMERS = "new_customers"
    CONVERSIONS = "conversions"


class SalesTarget(UUIDTimestampMixin, Base):
    __tablename__ = "sales_targets"
    __table_args__ = (
        UniqueConstraint(
            "period_type", "period_start", "owner_key", "metric", name="uq_sales_targets_owner"
        ),
    )

    period_type: Mapped[str] = mapped_column(String(10), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    # Exactly one owner: an executive (user_id) or a team (team_id). owner_key = "user:<id>" or
    # "team:<id>" makes the uniqueness rule work with NULLs on every database.
    user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), nullable=True, index=True
    )
    owner_key: Mapped[str] = mapped_column(String(60), nullable=False)
    metric: Mapped[str] = mapped_column(String(30), nullable=False)
    target_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    parent_target_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sales_targets.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class TargetRevision(UUIDTimestampMixin, Base):
    __tablename__ = "target_revisions"

    target_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sales_targets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    old_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    new_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    changed_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class DailyUserMetric(Base):
    """One row per user per business day. The single definition of every activity number used
    by analytics, targets, alerts and forecasts (computed by app/services/metrics_service.py)."""

    __tablename__ = "daily_user_metrics"

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    visits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    verified_visits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    new_customers: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    leads_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    leads_won: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    leads_lost: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pipeline_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, nullable=False)
    revenue_invoiced: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, nullable=False)
    collections: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, nullable=False)
    followups_done: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    followups_overdue: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    distance_km: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    duty_minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    late_minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AlertStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"  # the condition cleared
    CLOSED = "closed"  # the period ended while the alert was still open or acknowledged


ACTIVE_ALERT_STATUSES = (AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value)


class PerformanceAlert(UUIDTimestampMixin, Base):
    __tablename__ = "performance_alerts"
    __table_args__ = (
        UniqueConstraint(
            "rule_key", "subject_user_id", "period_start", name="uq_performance_alerts_period"
        ),
    )

    rule_key: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    subject_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    metric_value: Mapped[float] = mapped_column(Float, nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    baseline: Mapped[float | None] = mapped_column(Float, nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ForecastSnapshot(UUIDTimestampMixin, Base):
    """What each forecast method predicted at the start of a period, and what actually happened,
    so the administrator can see each method's accuracy over time."""

    __tablename__ = "forecast_snapshots"
    __table_args__ = (
        UniqueConstraint("scope_key", "period_start", "method", name="uq_forecast_snapshots"),
    )

    scope_key: Mapped[str] = mapped_column(String(60), nullable=False)  # "org" or "team:<id>"
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    predicted: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    actual: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
