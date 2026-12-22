from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, UUIDTimestampMixin


class ComplaintType(StrEnum):
    THREAD_BREAKAGE = "thread_breakage"
    COLOUR_VARIATION = "colour_variation"
    OIL_LEAKAGE = "oil_leakage"
    LABEL_MISMATCH = "label_mismatch"


class ComplaintStatus(StrEnum):
    LOGGED = "logged"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    CLOSED = "closed"


class MediaType(StrEnum):
    PHOTO = "photo"
    VIDEO = "video"


class Complaint(UUIDTimestampMixin, Base):
    __tablename__ = "complaints"

    complaint_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    customer_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    invoice_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True
    )
    product_sku: Mapped[str] = mapped_column(String(50), ForeignKey("products.sku"), nullable=False)
    batch_number: Mapped[str] = mapped_column(String(50), nullable=False)
    complaint_type: Mapped[ComplaintType] = mapped_column(
        Enum(ComplaintType, name="complaint_type", values_callable=lambda x: [e.value for e in x]),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[ComplaintStatus] = mapped_column(
        Enum(
            ComplaintStatus, name="complaint_status", values_callable=lambda x: [e.value for e in x]
        ),
        default=ComplaintStatus.LOGGED,
        nullable=False,
    )
    is_escalated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    comments: Mapped[list["ComplaintComment"]] = relationship(
        "ComplaintComment", back_populates="complaint", cascade="all, delete-orphan"
    )


class ComplaintMedia(UUIDTimestampMixin, Base):
    __tablename__ = "complaint_media"

    complaint_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False
    )
    file_url: Mapped[str] = mapped_column(Text, nullable=False)
    file_type: Mapped[MediaType] = mapped_column(
        Enum(MediaType, name="media_type", values_callable=lambda x: [e.value for e in x]),
        default=MediaType.PHOTO,
        nullable=False,
    )


class ComplaintComment(UUIDTimestampMixin, Base):
    __tablename__ = "complaint_comments"

    complaint_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    comment: Mapped[str] = mapped_column(Text, nullable=False)

    complaint: Mapped[Complaint] = relationship("Complaint", back_populates="comments")
