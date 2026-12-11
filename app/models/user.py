from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, UUIDTimestampMixin


class RoleName(StrEnum):
    SALES_ADMINISTRATOR = "SALES_ADMINISTRATOR"
    SALES_SUPERVISOR = "SALES_SUPERVISOR"
    FIELD_SALES_EXECUTIVE = "FIELD_SALES_EXECUTIVE"


class AccountStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    PENDING = "PENDING"


class AssignmentStatus(StrEnum):
    ACTIVE = "ACTIVE"
    ENDED = "ENDED"


class Role(Base):
    """Normalized role catalog."""

    __tablename__ = "roles"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    role_name: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class User(UUIDTimestampMixin, Base):
    """Application user linked to a normalized Role."""

    __tablename__ = "users"

    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    email: Mapped[str] = mapped_column(String(150), unique=True, index=True, nullable=False)
    mobile_number: Mapped[str] = mapped_column(String(20), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("roles.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    account_status: Mapped[str] = mapped_column(
        String(20), default=AccountStatus.ACTIVE.value, nullable=False
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    role_obj: Mapped[Role] = relationship("Role", lazy="joined")

    @property
    def role(self) -> RoleName:
        return RoleName(self.role_obj.role_name)

    @property
    def is_active(self) -> bool:
        return self.account_status == AccountStatus.ACTIVE.value


class SupervisorExecutiveAssignment(UUIDTimestampMixin, Base):
    """Tracks executive-to-supervisor assignments with full history."""

    __tablename__ = "supervisor_executive_assignments"

    supervisor_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    executive_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    assigned_by: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    effective_end_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    assignment_status: Mapped[str] = mapped_column(
        String(20), default=AssignmentStatus.ACTIVE.value, nullable=False
    )

    supervisor: Mapped[User] = relationship("User", foreign_keys=[supervisor_id], lazy="joined")
    executive: Mapped[User] = relationship("User", foreign_keys=[executive_id], lazy="joined")

    __table_args__ = (
        Index(
            "uq_active_executive_assignment",
            "executive_id",
            unique=True,
            postgresql_where=text("assignment_status = 'ACTIVE'"),
            sqlite_where=text("assignment_status = 'ACTIVE'"),
        ),
    )


class UserSession(Base):
    """Revocable refresh token session store."""

    __tablename__ = "user_sessions"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    refresh_token_jti: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
