from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    Boolean,
    ColumnElement,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Uuid,
    and_,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, UUIDTimestampMixin


class UserRole(StrEnum):
    SALES_ADMINISTRATOR = "sales_administrator"
    SALES_SUPERVISOR = "sales_supervisor"
    FIELD_SALES_EXECUTIVE = "field_sales_executive"


class UserStatus(StrEnum):
    """Account lifecycle. Only ACTIVE accounts can authenticate."""

    PENDING = "pending"  # self-registered, awaiting administrator approval
    ACTIVE = "active"
    REJECTED = "rejected"


class Territory(UUIDTimestampMixin, Base):
    __tablename__ = "territories"

    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    cluster: Mapped[str] = mapped_column(String(100), nullable=False)
    zone: Mapped[str] = mapped_column(String(100), nullable=False)
    region: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Team(UUIDTimestampMixin, Base):
    __tablename__ = "teams"

    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    territory_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("territories.id", ondelete="SET NULL"), nullable=True
    )
    supervisor_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL", use_alter=True, name="fk_teams_supervisor_id"),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    members: Mapped[list["User"]] = relationship(
        "User", back_populates="team", foreign_keys="User.team_id"
    )


class User(UUIDTimestampMixin, Base):
    __tablename__ = "users"

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    email: Mapped[str] = mapped_column(String(150), unique=True, index=True, nullable=False)
    mobile: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=UserRole.FIELD_SALES_EXECUTIVE,
    )
    territory_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("territories.id", ondelete="SET NULL"), nullable=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    region: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[UserStatus] = mapped_column(
        Enum(UserStatus, name="user_status", values_callable=lambda x: [e.value for e in x]),
        default=UserStatus.ACTIVE,
        server_default=UserStatus.ACTIVE.value,
        nullable=False,
        index=True,
    )
    approved_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    failed_login_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    team: Mapped[Team | None] = relationship(
        "Team", back_populates="members", foreign_keys=[team_id]
    )

    @hybrid_property
    def is_enabled(self) -> bool:
        """Approved and not deactivated. Also usable as a filter: ``where(User.is_enabled)``."""
        return self.is_active and self.status == UserStatus.ACTIVE

    @is_enabled.inplace.expression
    @classmethod
    def _is_enabled_expression(cls) -> ColumnElement[bool]:
        return and_(cls.is_active.is_(True), cls.status == UserStatus.ACTIVE)


class TeamAssignmentHistory(UUIDTimestampMixin, Base):
    """Immutable record of every team membership change (for audit and reporting)."""

    __tablename__ = "team_assignment_history"

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True
    )
    to_team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True
    )
    changed_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    records_transferred: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
