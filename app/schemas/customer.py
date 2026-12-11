from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class CustomerCreate(BaseModel):
    customer_name: str = Field(min_length=2, max_length=150)
    mobile_number: str = Field(min_length=10, max_length=20)
    email: EmailStr | None = None
    address: str | None = Field(default=None, max_length=255)


class CustomerSummary(BaseModel):
    id: UUID
    customer_name: str
    mobile_number: str
    email: EmailStr | None = None
    address: str | None = None
    created_by_executive_id: UUID
    created_by_executive_name: str
    supervisor_id: UUID | None = None
    supervisor_name: str | None = None
    created_at: datetime
