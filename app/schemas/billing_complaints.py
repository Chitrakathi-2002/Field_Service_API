from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.billing import ExpenseCategory, ExpenseStatus, PaymentStatus
from app.models.complaint import ComplaintStatus, ComplaintType


class InvoiceItemCreate(BaseModel):
    product_sku: str = Field(min_length=2, max_length=50)
    quantity: int = Field(gt=0)


class InvoiceItemSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_name: str
    product_sku: str
    quantity: int
    rate: Decimal
    amount: Decimal


class InvoiceCreate(BaseModel):
    customer_id: UUID
    invoice_date: date
    items: list[InvoiceItemCreate] = Field(min_length=1)


class InvoiceSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    invoice_number: str
    customer_id: UUID
    customer_name: str | None = None
    user_id: UUID
    user_name: str | None = None
    invoice_date: date
    total_amount: Decimal
    items: list[InvoiceItemSummary] = []


class PaymentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    customer_name: str | None = None
    invoice_id: UUID
    invoice_number: str | None = None
    due_amount: Decimal
    payment_terms: str
    due_date: date
    status: PaymentStatus
    collected_amount: Decimal
    collected_date: datetime | None = None


class PaymentCollectRequest(BaseModel):
    collected_amount: Decimal = Field(gt=0)


class ExpenseClaimCreate(BaseModel):
    category: ExpenseCategory
    amount: Decimal = Field(gt=0)
    description: str = Field(min_length=3)
    receipt_url: str | None = None


class ExpenseDecisionRequest(BaseModel):
    approved: bool
    rejection_reason: str | None = None


class ExpenseClaimSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    user_name: str | None = None
    team_id: UUID | None = None
    category: ExpenseCategory
    amount: Decimal
    description: str
    receipt_url: str | None = None
    status: ExpenseStatus
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    rejection_reason: str | None = None
    created_at: datetime


class ComplaintCreate(BaseModel):
    customer_id: UUID
    invoice_id: UUID | None = None
    product_sku: str = Field(min_length=2, max_length=50)
    batch_number: str = Field(min_length=2, max_length=50)
    complaint_type: ComplaintType
    description: str = Field(min_length=5)


class ComplaintStatusUpdate(BaseModel):
    status: ComplaintStatus
    resolution_notes: str | None = None
    is_escalated: bool | None = None


class ComplaintCommentCreate(BaseModel):
    comment: str = Field(min_length=1, max_length=1000)


class ComplaintCommentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    user_name: str | None = None
    comment: str
    created_at: datetime


class ComplaintSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    complaint_number: str
    customer_id: UUID
    customer_name: str | None = None
    user_id: UUID
    user_name: str | None = None
    product_sku: str
    batch_number: str
    complaint_type: ComplaintType
    description: str
    status: ComplaintStatus
    is_escalated: bool
    resolution_notes: str | None = None
    created_at: datetime
    comments: list[ComplaintCommentSummary] = []
