from pydantic import BaseModel

from app.models.user import UserRole


class DashboardMetric(BaseModel):
    key: str
    label: str
    value: str


class DashboardResponse(BaseModel):
    role: UserRole
    scope_label: str
    metrics: list[DashboardMetric]
