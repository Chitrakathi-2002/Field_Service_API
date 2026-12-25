"""Automatic work reports: what one executive did in one period, saved after it ended."""

from datetime import date, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDTimestampMixin


class ReportPeriod(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


class DayStatus(StrEnum):
    ON_DUTY = "on_duty"  # today only, so never saved
    PRESENT = "present"
    NO_CHECKOUT = "no_checkout"
    LEAVE = "leave"
    NO_RECORD = "no_record"


class Rating(StrEnum):
    GOOD = "good"
    OK = "ok"
    NEEDS_ATTENTION = "needs_attention"


class WorkReport(UUIDTimestampMixin, Base):
    """Rebuilt for a few days while late entries come in, then left alone."""

    __tablename__ = "work_reports"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "period_type", "period_start", name="uq_work_reports_user_period"
        ),
        Index("ix_work_reports_period_team", "period_type", "period_start", "team_id"),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # The team at the time. It decides which supervisor may see the report.
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True
    )
    period_type: Mapped[str] = mapped_column(String(10), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    day_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    rating: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    # 1 when first built; one more each time late entries changed it.
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reviewed_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
