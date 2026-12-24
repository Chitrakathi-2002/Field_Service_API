from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Date, DateTime, Enum, ForeignKey, Integer, Numeric, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDTimestampMixin
from app.models.customer import CustomerSegment


class LeadStatus(StrEnum):
    NEW = "new"
    SAMPLE_GIVEN = "sample_given"
    TRIAL_RUNNING = "trial_running"
    CONVERTED = "converted"
    LOST = "lost"


CLOSED_LEAD_STATUSES = (LeadStatus.CONVERTED, LeadStatus.LOST)


class TrialStatus(StrEnum):
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"


class Lead(UUIDTimestampMixin, Base):
    __tablename__ = "leads"

    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_person: Mapped[str] = mapped_column(String(150), nullable=False)
    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    segment: Mapped[CustomerSegment] = mapped_column(
        Enum(
            CustomerSegment, name="customer_segment", values_callable=lambda x: [e.value for e in x]
        ),
        nullable=False,
    )
    territory_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("territories.id", ondelete="SET NULL"), nullable=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    estimated_monthly_consumption: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    consumption_unit: Mapped[str | None] = mapped_column(String(30), nullable=True)
    deal_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[LeadStatus] = mapped_column(
        Enum(LeadStatus, name="lead_status", values_callable=lambda x: [e.value for e in x]),
        default=LeadStatus.NEW,
        nullable=False,
    )
    source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    expected_close_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    stage_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_activity_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Smart prioritisation: explainable 0-100 score (null once the lead is closed).
    score: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    score_band: Mapped[str | None] = mapped_column(String(10), nullable=True)
    score_factors: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    score_computed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SampleTrial(UUIDTimestampMixin, Base):
    __tablename__ = "sample_trials"

    lead_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=True
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), nullable=True
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_sku: Mapped[str] = mapped_column(String(50), ForeignKey("products.sku"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    machine_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thread_tension: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[TrialStatus] = mapped_column(
        Enum(TrialStatus, name="trial_status", values_callable=lambda x: [e.value for e in x]),
        default=TrialStatus.RUNNING,
        nullable=False,
    )
    feedback_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
