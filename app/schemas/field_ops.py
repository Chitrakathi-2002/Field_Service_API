from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.customer import CustomerSegment, ProductCategory, RiskLevel
from app.models.lead import LeadStatus, TrialStatus
from app.models.visit import FollowUpStatus, FollowUpType, VisitStatus


class ProductSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sku: str
    name: str
    category: ProductCategory
    unit: str
    rate: Decimal
    is_active: bool


class CustomerCreate(BaseModel):
    company_name: str = Field(min_length=2, max_length=200)
    contact_person: str = Field(min_length=2, max_length=150)
    mobile: str = Field(min_length=10, max_length=20)
    whatsapp: str | None = Field(default=None, max_length=20)
    email: EmailStr | None = None
    segment: CustomerSegment
    location: str = Field(min_length=2, max_length=255)
    city: str = Field(min_length=2, max_length=100)
    territory_id: UUID | None = None
    assigned_user_id: UUID | None = None
    risk_category: RiskLevel = RiskLevel.LOW
    estimated_monthly_consumption: Decimal | None = None
    consumption_unit: str | None = Field(default=None, max_length=30)
    product_interest: str | None = Field(default=None, max_length=100)


class CustomerUpdate(BaseModel):
    company_name: str | None = Field(default=None, min_length=2, max_length=200)
    contact_person: str | None = Field(default=None, min_length=2, max_length=150)
    mobile: str | None = Field(default=None, min_length=10, max_length=20)
    whatsapp: str | None = Field(default=None, max_length=20)
    email: EmailStr | None = None
    segment: CustomerSegment | None = None
    location: str | None = Field(default=None, min_length=2, max_length=255)
    city: str | None = Field(default=None, min_length=2, max_length=100)
    territory_id: UUID | None = None
    assigned_user_id: UUID | None = None
    risk_category: RiskLevel | None = None
    status: str | None = Field(default=None, max_length=50)
    estimated_monthly_consumption: Decimal | None = None
    consumption_unit: str | None = Field(default=None, max_length=30)
    product_interest: str | None = Field(default=None, max_length=100)


class CustomerSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_name: str
    contact_person: str
    mobile: str
    whatsapp: str | None = None
    email: str | None = None
    segment: CustomerSegment
    location: str
    city: str
    territory_id: UUID | None = None
    team_id: UUID | None = None
    assigned_user_id: UUID | None = None
    risk_category: RiskLevel
    status: str
    estimated_monthly_consumption: Decimal | None = None
    consumption_unit: str | None = None
    product_interest: str | None = None
    archived_at: datetime | None = None
    created_at: datetime


class VisitCreate(BaseModel):
    customer_id: UUID
    visit_date: date
    visit_time: time
    location_lat: Decimal | None = None
    location_lng: Decimal | None = None
    visit_purpose: str = Field(min_length=2, max_length=255)
    meeting_person: str | None = Field(default=None, max_length=150)
    discussion_summary: str | None = None
    order_expected: bool = False
    issues_raised: bool = False
    issue_description: str | None = None
    status: VisitStatus = VisitStatus.PENDING


class VisitStatusUpdate(BaseModel):
    status: VisitStatus
    discussion_summary: str | None = None


class VisitSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    user_id: UUID
    team_id: UUID | None = None
    visit_date: date
    visit_time: time
    location_lat: Decimal | None = None
    location_lng: Decimal | None = None
    visit_purpose: str
    meeting_person: str | None = None
    discussion_summary: str | None = None
    order_expected: bool
    issues_raised: bool
    issue_description: str | None = None
    status: VisitStatus
    created_at: datetime


class FollowUpCreate(BaseModel):
    customer_id: UUID
    assigned_to_user_id: UUID | None = None
    follow_up_type: FollowUpType
    scheduled_date: date
    scheduled_time: time
    reminder_enabled: bool = True
    reminder_offset_minutes: int = Field(default=60, ge=5, le=10080)
    notify_via: list[str] = ["App Notification"]
    objective: str = Field(min_length=2, max_length=255)
    key_points: str | None = None


class FollowUpSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    user_id: UUID
    assigned_to_user_id: UUID
    follow_up_type: FollowUpType
    scheduled_date: date
    scheduled_time: time
    reminder_enabled: bool
    reminder_offset_minutes: int
    notify_via: str
    objective: str
    key_points: str | None = None
    status: FollowUpStatus


class LeadCreate(BaseModel):
    company_name: str = Field(min_length=2, max_length=200)
    contact_person: str = Field(min_length=2, max_length=150)
    phone: str = Field(min_length=10, max_length=20)
    segment: CustomerSegment
    territory_id: UUID | None = None
    estimated_monthly_consumption: Decimal | None = None
    consumption_unit: str | None = Field(default=None, max_length=30)
    deal_value: Decimal | None = None
    notes: str | None = None
    status: LeadStatus = LeadStatus.NEW


class LeadStatusUpdate(BaseModel):
    status: LeadStatus


class LeadSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_name: str
    contact_person: str
    phone: str
    segment: CustomerSegment
    territory_id: UUID | None = None
    team_id: UUID | None = None
    user_id: UUID
    estimated_monthly_consumption: Decimal | None = None
    consumption_unit: str | None = None
    deal_value: Decimal | None = None
    notes: str | None = None
    status: LeadStatus
    created_at: datetime


class SampleTrialCreate(BaseModel):
    lead_id: UUID | None = None
    customer_id: UUID | None = None
    product_sku: str = Field(min_length=2, max_length=50)
    quantity: int = Field(gt=0)
    machine_rpm: int | None = None
    thread_tension: str | None = Field(default=None, max_length=100)
    status: TrialStatus = TrialStatus.RUNNING
    feedback_notes: str | None = None


class SampleTrialSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    lead_id: UUID | None = None
    customer_id: UUID | None = None
    user_id: UUID
    product_sku: str
    quantity: int
    machine_rpm: int | None = None
    thread_tension: str | None = None
    status: TrialStatus
    feedback_notes: str | None = None
    created_at: datetime
