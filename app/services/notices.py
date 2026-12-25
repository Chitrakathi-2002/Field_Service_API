"""Notices sent the moment one person's action concerns someone else.

The scheduled reminders live in ``notification_rules``. A notice joins the caller's transaction,
is never sent to the person who acted, and can be switched off in settings like any other rule.
"""

from collections.abc import Iterable
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.formatting import format_inr
from app.models.billing import ExpenseClaim, ExpenseStatus
from app.models.complaint import Complaint
from app.models.customer import Customer
from app.models.lead import Lead
from app.models.notification import NotificationCategory as Cat
from app.models.performance import SalesTarget
from app.models.user import Team, User, UserRole
from app.models.work_report import WorkReport
from app.repositories.team_repository import TeamRepository
from app.services.notification_service import NotificationService


class Notices:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.svc = NotificationService(session)

    async def _tell(
        self,
        people: Iterable[UUID | None],
        *,
        actor_id: UUID | None,
        rule: str,
        category: Cat,
        title: str,
        body: str,
        route: str,
        entity: tuple[str, UUID],
    ) -> None:
        event = uuid4().hex  # one action, one notice each; the same action again is news again
        for user_id in {p for p in people if p is not None and p != actor_id}:
            await self.svc.notify(
                user_id=user_id,
                category=category.value,
                rule_key=rule,
                title=title[:200],
                body=body,
                dedupe_key=f"{rule}:{event}:{user_id}",
                entity_type=entity[0],
                entity_id=str(entity[1]),
                route=route,
            )

    async def _supervisor(self, team_id: UUID | None) -> UUID | None:
        if team_id is None:
            return None
        return await TeamRepository(self.session).supervisor_id_of(team_id)

    async def access_requested(self, user: User) -> None:
        admins = await self.session.execute(
            select(User.id).where(
                User.role == UserRole.SALES_ADMINISTRATOR,
                User.is_enabled,
            )
        )
        await self._tell(
            admins.scalars().all(),
            actor_id=user.id,
            rule="access_request",
            category=Cat.SYSTEM,
            title=f"Access request: {user.name}",
            body=f"{user.email} asked for an account. Approve or reject it under Pending requests.",
            route="/users",
            entity=("user", user.id),
        )

    async def customer_assigned(self, customer: Customer, actor: User) -> None:
        await self._tell(
            [customer.assigned_user_id],
            actor_id=actor.id,
            rule="record_assigned",
            category=Cat.SYSTEM,
            title=f"New customer: {customer.company_name}",
            body=f"{actor.name} assigned this customer to you.",
            route=f"/customers/{customer.id}",
            entity=("customer", customer.id),
        )

    async def lead_assigned(self, lead: Lead, actor: User) -> None:
        await self._tell(
            [lead.user_id],
            actor_id=actor.id,
            rule="record_assigned",
            category=Cat.LEADS,
            title=f"New lead: {lead.company_name}",
            body=f"{actor.name} assigned this lead to you.",
            route="/leads",
            entity=("lead", lead.id),
        )

    async def expense_decided(self, claim: ExpenseClaim, actor: User) -> None:
        body = f"{format_inr(claim.amount)}, {claim.description}. Decided by {actor.name}."
        if claim.status == ExpenseStatus.REJECTED and claim.rejection_reason:
            body = f"{body} Reason: {claim.rejection_reason}"
        await self._tell(
            [claim.user_id],
            actor_id=actor.id,
            rule="expense_decided",
            category=Cat.EXPENSES,
            title=f"Expense claim {claim.status.value}",
            body=body,
            route="/expenses",
            entity=("expense", claim.id),
        )

    async def complaint_changed(
        self, complaint: Complaint, customer: Customer, actor: User, what: str, detail: str
    ) -> None:
        """Tells whoever logged it, whoever looks after the customer, and the supervisor."""
        await self._tell(
            [
                complaint.user_id,
                customer.assigned_user_id,
                await self._supervisor(complaint.team_id),
            ],
            actor_id=actor.id,
            rule="complaint_update",
            category=Cat.SYSTEM,
            title=f"{what}: {customer.company_name}",
            body=f"{complaint.complaint_number} by {actor.name}. {detail}",
            route="/complaints",
            entity=("complaint", complaint.id),
        )

    async def target_set(self, target: SalesTarget, actor: User, *, changed: bool = False) -> None:
        metric = target.metric.replace("_", " ")
        await self._tell(
            [target.user_id or await self._supervisor(target.team_id)],
            actor_id=actor.id,
            rule="target_set",
            category=Cat.TARGETS,
            title=f"{'Target changed' if changed else 'New target'}: {metric}",
            body=(
                f"{target.target_value:,.0f} for {'your team, ' if target.team_id else ''}"
                f"{target.period_start:%d %b} to {target.period_end:%d %b %Y}. Set by {actor.name}."
            ),
            route="/targets",
            entity=("target", target.id),
        )

    async def work_report_reviewed(self, report: WorkReport, actor: User) -> None:
        day = report.period_start
        await self._tell(
            [report.user_id],
            actor_id=actor.id,
            rule="work_report_review",
            category=Cat.WORK_REPORTS,
            title=f"Remark on your work report of {day.day} {day:%b}",
            body=f"{actor.name}: {report.review_note}",
            route=f"/work-reports/{report.user_id}/{report.period_type}/{day.isoformat()}",
            entity=("work_report", report.id),
        )

    async def team_changed(self, user: User, team: Team | None, actor: User) -> None:
        entity = ("user", user.id)
        await self._tell(
            [user.id],
            actor_id=actor.id,
            rule="team_change",
            category=Cat.SYSTEM,
            title=f"You are now in team {team.name}" if team else "You were removed from your team",
            body=f"Changed by {actor.name}.",
            route="/my-team",
            entity=entity,
        )
        if team is not None:
            await self._tell(
                [team.supervisor_id],
                actor_id=actor.id,
                rule="team_change",
                category=Cat.SYSTEM,
                title=f"{user.name} joined {team.name}",
                body="Their customers, open leads and follow-ups are now in your lists.",
                route="/my-team",
                entity=entity,
            )
