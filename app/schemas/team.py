from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.user import UserRole
from app.schemas.user import UserSummary


class TerritorySummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    cluster: str
    zone: str
    region: str
    is_active: bool


class TeamCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    territory_id: UUID | None = None
    supervisor_id: UUID | None = None


class TeamUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    territory_id: UUID | None = None
    supervisor_id: UUID | None = None
    is_active: bool | None = None


class TeamMemberAssignRequest(BaseModel):
    user_id: UUID
    # Move the executive's active customers, open leads and scheduled follow-ups with them.
    transfer_records: bool = True


class TeamSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    territory_id: UUID | None = None
    supervisor_id: UUID | None = None
    is_active: bool
    member_count: int = 0


class TeamPerson(BaseModel):
    """Someone work can be assigned to."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    role: UserRole
    team_id: UUID | None = None


class TeamDetail(TeamSummary):
    members: list[UserSummary] = []
