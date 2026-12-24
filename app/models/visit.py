from datetime import date, datetime, time
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDTimestampMixin


class VisitStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    SKIPPED = "skipped"


class FollowUpType(StrEnum):
    CALL = "call"
    VISIT = "visit"
    PAYMENT = "payment"
    COMPLAINT = "complaint"
    SAMPLE = "sample"


class VerificationStatus(StrEnum):
    VERIFIED = "verified"
    OUTSIDE_RADIUS = "outside_radius"
    CUSTOMER_UNLOCATED = "customer_unlocated"
    MOCK_LOCATION_SUSPECTED = "mock_location_suspected"
    LOW_ACCURACY = "low_accuracy"
    NO_LOCATION = "no_location"


class FollowUpStatus(StrEnum):
    SCHEDULED = "scheduled"
    DONE = "done"
    CANCELLED = "cancelled"


class Visit(UUIDTimestampMixin, Base):
    __tablename__ = "visits"

    customer_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("customers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    visit_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    visit_time: Mapped[time] = mapped_column(Time, nullable=False)
    location_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    location_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    check_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    geofence_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    visit_purpose: Mapped[str] = mapped_column(String(255), nullable=False)
    meeting_person: Mapped[str | None] = mapped_column(String(150), nullable=True)
    discussion_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_expected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    issues_raised: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    issue_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[VisitStatus] = mapped_column(
        Enum(VisitStatus, name="visit_status", values_callable=lambda x: [e.value for e in x]),
        default=VisitStatus.PENDING,
        nullable=False,
    )
    location_accuracy_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_mocked: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    distance_from_customer_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    verification_status: Mapped[str | None] = mapped_column(String(30), nullable=True)


class FollowUp(UUIDTimestampMixin, Base):
    __tablename__ = "follow_ups"
    __table_args__ = (
        CheckConstraint(
            "(customer_id IS NOT NULL) <> (lead_id IS NOT NULL)", name="ck_follow_ups_one_target"
        ),
        Index("ix_follow_ups_assignee_due", "assigned_to_user_id", "scheduled_date", "status"),
    )

    # Exactly one of customer_id / lead_id is set (enforced by a CHECK constraint).
    customer_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), nullable=True
    )
    lead_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    assigned_to_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    follow_up_type: Mapped[FollowUpType] = mapped_column(
        Enum(FollowUpType, name="follow_up_type", values_callable=lambda x: [e.value for e in x]),
        nullable=False,
    )
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False)
    scheduled_time: Mapped[time] = mapped_column(Time, nullable=False)
    reminder_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    reminder_offset_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    notify_via: Mapped[str] = mapped_column(String(120), default="App Notification", nullable=False)
    objective: Mapped[str] = mapped_column(String(255), nullable=False)
    key_points: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[FollowUpStatus] = mapped_column(
        Enum(
            FollowUpStatus, name="follow_up_status", values_callable=lambda x: [e.value for e in x]
        ),
        default=FollowUpStatus.SCHEDULED,
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
