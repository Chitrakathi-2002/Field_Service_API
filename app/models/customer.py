from uuid import UUID

from sqlalchemy import ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, UUIDTimestampMixin
from app.models.user import User


class Customer(UUIDTimestampMixin, Base):
    """Phase 01 Customer record created by a Field Sales Executive."""

    __tablename__ = "customers"

    customer_name: Mapped[str] = mapped_column(String(150), nullable=False)
    mobile_number: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    email: Mapped[str | None] = mapped_column(String(150), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by_executive_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    supervisor_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    created_by_executive: Mapped[User] = relationship(
        "User", foreign_keys=[created_by_executive_id], lazy="joined"
    )
    supervisor: Mapped[User | None] = relationship(
        "User", foreign_keys=[supervisor_id], lazy="joined"
    )
