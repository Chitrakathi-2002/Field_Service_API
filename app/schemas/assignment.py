from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.models.user import AssignmentStatus


class AssignSupervisorRequest(BaseModel):
    executive_id: UUID
    supervisor_id: UUID


class AssignmentResponse(BaseModel):
    id: UUID
    supervisor_id: UUID
    supervisor_name: str
    executive_id: UUID
    executive_name: str
    assigned_by: UUID
    assigned_at: datetime
    effective_end_at: datetime | None = None
    assignment_status: AssignmentStatus
