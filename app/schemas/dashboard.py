from pydantic import BaseModel

from app.schemas.user import SupervisorBrief, UserSummary


class AdminDashboardResponse(BaseModel):
    total_supervisors: int
    total_executives: int
    total_customers: int
    assigned_executives: int
    unassigned_executives: int


class SupervisorDashboardResponse(BaseModel):
    total_assigned_executives: int
    total_team_customers: int
    active_team_members: int
    inactive_or_pending_team_members: int


class ExecutiveDashboardResponse(BaseModel):
    my_total_customers: int
    assigned_supervisor: SupervisorBrief | None = None
    account_info: UserSummary
