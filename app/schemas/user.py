from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.user import UserRole


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    email: EmailStr
    mobile: str
    role: UserRole
    territory_id: UUID | None = None
    team_id: UUID | None = None
    region: str | None = None
    is_active: bool
    last_login_at: datetime | None = None


class UserProfileUpdate(BaseModel):
    """Self-service profile update: intentionally excludes role, team_id, and is_active."""

    name: str = Field(min_length=2, max_length=150)
    mobile: str = Field(min_length=10, max_length=15)
    region: str | None = Field(default=None, max_length=100)


class AdminUserCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    mobile: str = Field(min_length=10, max_length=15)
    password: str = Field(min_length=8, max_length=128)
    role: UserRole
    territory_id: UUID | None = None
    team_id: UUID | None = None
    region: str | None = Field(default=None, max_length=100)


class AdminUserUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=150)
    mobile: str | None = Field(default=None, min_length=10, max_length=15)
    role: UserRole | None = None
    territory_id: UUID | None = None
    team_id: UUID | None = None
    region: str | None = Field(default=None, max_length=100)
    is_active: bool | None = None
