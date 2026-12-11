from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.user import AccountStatus, RoleName


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    full_name: str
    email: EmailStr
    mobile_number: str
    role: RoleName
    account_status: AccountStatus
    last_login_at: datetime | None = None
    created_at: datetime


class UserProfileUpdate(BaseModel):
    """Self-service profile update: excludes role and account_status."""

    full_name: str = Field(min_length=2, max_length=150)
    mobile_number: str = Field(min_length=10, max_length=20)


class SupervisorBrief(BaseModel):
    id: UUID
    full_name: str
    email: EmailStr
    mobile_number: str


class SupervisorSummary(BaseModel):
    id: UUID
    full_name: str
    email: EmailStr
    mobile_number: str
    account_status: AccountStatus
    assigned_executives_count: int
    team_customers_count: int
    created_at: datetime


class ExecutiveSummary(BaseModel):
    id: UUID
    full_name: str
    email: EmailStr
    mobile_number: str
    account_status: AccountStatus
    assigned_supervisor_id: UUID | None = None
    assigned_supervisor_name: str | None = None
    total_customers_added: int
    created_at: datetime
