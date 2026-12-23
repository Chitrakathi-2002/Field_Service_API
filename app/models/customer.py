from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, Integer, Numeric, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDTimestampMixin


class ProductCategory(StrEnum):
    POLYESTER = "polyester"
    COTTON = "cotton"
    NYLON = "nylon"
    EMBROIDERY = "embroidery"
    OTHER = "other"


class CustomerSegment(StrEnum):
    GARMENT = "garment"
    EXPORTER = "exporter"
    DEALER = "dealer"
    D2C = "d2c"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Product(UUIDTimestampMixin, Base):
    __tablename__ = "products"

    sku: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[ProductCategory] = mapped_column(
        Enum(
            ProductCategory, name="product_category", values_callable=lambda x: [e.value for e in x]
        ),
        nullable=False,
    )
    unit: Mapped[str] = mapped_column(String(20), default="cone", nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Customer(UUIDTimestampMixin, Base):
    __tablename__ = "customers"

    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_person: Mapped[str] = mapped_column(String(150), nullable=False)
    mobile: Mapped[str] = mapped_column(String(20), nullable=False)
    whatsapp: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email: Mapped[str | None] = mapped_column(String(150), nullable=True)
    segment: Mapped[CustomerSegment] = mapped_column(
        Enum(
            CustomerSegment, name="customer_segment", values_callable=lambda x: [e.value for e in x]
        ),
        nullable=False,
    )
    location: Mapped[str] = mapped_column(String(255), nullable=False)
    city: Mapped[str] = mapped_column(String(100), nullable=False)
    territory_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("territories.id", ondelete="SET NULL"), nullable=True
    )
    team_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assigned_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    risk_category: Mapped[RiskLevel] = mapped_column(
        Enum(RiskLevel, name="risk_level", values_callable=lambda x: [e.value for e in x]),
        default=RiskLevel.LOW,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(50), default="clear", nullable=False)
    estimated_monthly_consumption: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    consumption_unit: Mapped[str | None] = mapped_column(String(30), nullable=True)
    product_interest: Mapped[str | None] = mapped_column(String(100), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    # Geofence: coordinates of the premises and the arrival radius (metres).
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    geofence_radius_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Duplicate detection: the mobile number in E.164 form (+91XXXXXXXXXX).
    normalized_mobile: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    # Set when an administrator merges this record into another (this one is then archived).
    merged_into_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
