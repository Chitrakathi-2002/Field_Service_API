from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import AssignmentStatus, SupervisorExecutiveAssignment


class AssignmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_active_for_executive(
        self, executive_id: UUID
    ) -> SupervisorExecutiveAssignment | None:
        result = await self.session.execute(
            select(SupervisorExecutiveAssignment).where(
                SupervisorExecutiveAssignment.executive_id == executive_id,
                SupervisorExecutiveAssignment.assignment_status == AssignmentStatus.ACTIVE.value,
            )
        )
        return result.scalar_one_or_none()

    async def list_active_for_supervisor(
        self, supervisor_id: UUID
    ) -> list[SupervisorExecutiveAssignment]:
        result = await self.session.execute(
            select(SupervisorExecutiveAssignment)
            .where(
                SupervisorExecutiveAssignment.supervisor_id == supervisor_id,
                SupervisorExecutiveAssignment.assignment_status == AssignmentStatus.ACTIVE.value,
            )
            .order_by(SupervisorExecutiveAssignment.assigned_at.desc())
        )
        return list(result.scalars().all())

    async def list_all_active(self) -> list[SupervisorExecutiveAssignment]:
        result = await self.session.execute(
            select(SupervisorExecutiveAssignment).where(
                SupervisorExecutiveAssignment.assignment_status == AssignmentStatus.ACTIVE.value
            )
        )
        return list(result.scalars().all())

    async def list_history_for_executive(
        self, executive_id: UUID
    ) -> list[SupervisorExecutiveAssignment]:
        result = await self.session.execute(
            select(SupervisorExecutiveAssignment)
            .where(SupervisorExecutiveAssignment.executive_id == executive_id)
            .order_by(SupervisorExecutiveAssignment.assigned_at.desc())
        )
        return list(result.scalars().all())

    async def count_active_assignments(self) -> int:
        result = await self.session.execute(
            select(func.count(SupervisorExecutiveAssignment.id)).where(
                SupervisorExecutiveAssignment.assignment_status == AssignmentStatus.ACTIVE.value
            )
        )
        return int(result.scalar_one())

    async def count_for_supervisor(self, supervisor_id: UUID) -> int:
        result = await self.session.execute(
            select(func.count(SupervisorExecutiveAssignment.id)).where(
                SupervisorExecutiveAssignment.supervisor_id == supervisor_id,
                SupervisorExecutiveAssignment.assignment_status == AssignmentStatus.ACTIVE.value,
            )
        )
        return int(result.scalar_one())

    async def assign_executive(
        self,
        *,
        supervisor_id: UUID,
        executive_id: UUID,
        assigned_by: UUID,
    ) -> SupervisorExecutiveAssignment:
        """Close any existing active assignment and create a new active assignment."""
        now = datetime.now(UTC)
        existing = await self.get_active_for_executive(executive_id)
        if existing is not None:
            existing.assignment_status = AssignmentStatus.ENDED.value
            existing.effective_end_at = now
            await self.session.flush()

        new_assignment = SupervisorExecutiveAssignment(
            supervisor_id=supervisor_id,
            executive_id=executive_id,
            assigned_by=assigned_by,
            assigned_at=now,
            assignment_status=AssignmentStatus.ACTIVE.value,
        )
        self.session.add(new_assignment)
        await self.session.flush()
        await self.session.refresh(new_assignment)
        return new_assignment
