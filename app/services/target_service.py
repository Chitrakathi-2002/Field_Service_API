"""Weekly / monthly targets for executives and teams, with team splits, revisions and pace."""

from datetime import date
from decimal import ROUND_DOWN, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.core.exceptions import (
    AppException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
)
from app.core.scope import DataScope, resolve_scope
from app.models.performance import SalesTarget, TargetMetric, TargetRevision
from app.models.user import Team, User, UserRole
from app.repositories.base import paginate_query
from app.services.audit_service import AuditService
from app.services.calendar_service import (
    leave_days,
    load_calendar,
    period_bounds,
    previous_period,
    validate_period_start,
)
from app.services.metrics_service import Audience, MetricsService, aggregate, metric_value
from app.services.notices import Notices

CENT = Decimal("0.01")


def pace_status(actual: float, expected: float, target: float, ended: bool) -> str:
    if ended:
        return "achieved" if actual >= target else "missed"
    if actual >= target:
        return "achieved"
    if expected <= 0:
        return "on_track"
    ratio = actual / expected
    if ratio >= 1.1:
        return "ahead"
    if ratio >= 0.9:
        return "on_track"
    return "behind"


class TargetService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.audit = AuditService(session)

    # ------------------------------------------------------------------ permissions
    async def _assert_can_manage(
        self, actor: User, *, user_id: UUID | None, team_id: UUID | None
    ) -> DataScope:
        scope = await resolve_scope(self.session, actor)
        if scope.is_admin:
            return scope
        if scope.is_supervisor:
            if team_id is not None and team_id in scope.team_ids:
                return scope
            if user_id is not None:
                member = await self.session.get(User, user_id)
                if member is not None and member.team_id in scope.team_ids:
                    return scope
            raise ForbiddenException(
                "You can only set targets for your own team", code="TEAM_ISOLATION_DENIED"
            )
        raise ForbiddenException(
            "Only supervisors and administrators can set targets", code="ROLE_FORBIDDEN"
        )

    def _visible_query(self, scope: DataScope, actor: User):
        q = select(SalesTarget)
        if scope.is_admin:
            return q
        if scope.is_supervisor:
            if not scope.team_ids:
                return q.where(SalesTarget.user_id == actor.id)
            member_ids = select(User.id).where(User.team_id.in_(scope.team_ids))
            return q.where(
                or_(SalesTarget.team_id.in_(scope.team_ids), SalesTarget.user_id.in_(member_ids))
            )
        conds = [SalesTarget.user_id == actor.id]
        if actor.team_id is not None:
            conds.append(SalesTarget.team_id == actor.team_id)
        return q.where(or_(*conds))

    async def _load(self, target_id: UUID, actor: User) -> SalesTarget:
        target = await self.session.get(SalesTarget, target_id)
        if target is None:
            raise NotFoundException("Target not found", code="TARGET_NOT_FOUND")
        await self._assert_can_manage(actor, user_id=target.user_id, team_id=target.team_id)
        return target

    # ------------------------------------------------------------------ queries
    async def _period_query(
        self, *, actor: User, period_type: str, period_start: date, kind: str | None = None
    ):
        """A period's targets this user may see: teams first, then people, each by name."""
        validate_period_start(period_type, period_start)
        scope = await resolve_scope(self.session, actor)
        q = self._visible_query(scope, actor).where(
            SalesTarget.period_type == period_type, SalesTarget.period_start == period_start
        )
        if kind == "team":
            q = q.where(SalesTarget.team_id.is_not(None))
        elif kind == "individual":
            q = q.where(SalesTarget.user_id.is_not(None))
        return (
            q.outerjoin(Team, Team.id == SalesTarget.team_id)
            .outerjoin(User, User.id == SalesTarget.user_id)
            .order_by(
                case((SalesTarget.team_id.is_not(None), 0), else_=1),
                Team.name,
                User.name,
                SalesTarget.metric,
                SalesTarget.id,
            )
        )

    async def list(
        self,
        *,
        actor: User,
        period_type: str,
        period_start: date,
        kind: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        """One page of a period's targets. Progress is worked out for that page only."""
        q = await self._period_query(
            actor=actor, period_type=period_type, period_start=period_start, kind=kind
        )
        targets, total = await paginate_query(self.session, q, page=page, page_size=page_size)
        return await self._with_progress(targets), total

    async def _names(self, targets: list[SalesTarget]) -> tuple[dict, dict]:
        uids = {t.user_id for t in targets if t.user_id}
        tids = {t.team_id for t in targets if t.team_id}
        users = (
            dict(
                (
                    await self.session.execute(select(User.id, User.name).where(User.id.in_(uids)))
                ).all()
            )
            if uids
            else {}
        )
        teams = (
            dict(
                (
                    await self.session.execute(select(Team.id, Team.name).where(Team.id.in_(tids)))
                ).all()
            )
            if tids
            else {}
        )
        return users, teams

    async def _with_progress(self, targets: list[SalesTarget]) -> list[dict[str, Any]]:
        if not targets:
            return []
        today = business_today()
        users, teams = await self._names(targets)
        metrics = MetricsService(self.session)
        out: list[dict[str, Any]] = []
        # Group by period so each period's rows are read once.
        periods: dict[tuple[date, date], list[SalesTarget]] = {}
        for t in targets:
            periods.setdefault((t.period_start, t.period_end), []).append(t)
        for (start, end), group in periods.items():
            upto = min(end, today)
            rows = (
                await metrics.rows(audience=Audience(None), start=start, end=upto)
                if start <= today
                else []
            )
            cal = await load_calendar(self.session, start, end)
            user_ids = {t.user_id for t in group if t.user_id}
            leaves = await leave_days(self.session, user_ids, start, end)
            for t in group:
                if t.user_id is not None:
                    own = [r for r in rows if r["user_id"] == t.user_id]
                    off = leaves.get(t.user_id, set())
                else:
                    own = [r for r in rows if r["team_id"] == t.team_id]
                    off = set()
                totals = aggregate(own)
                actual = metric_value(totals, t.metric)
                all_days = [d for d in cal.working_days(start, end) if d not in off]
                elapsed = [d for d in all_days if d <= upto] if start <= today else []
                target_value = float(t.target_value)
                expected = target_value * len(elapsed) / len(all_days) if all_days else target_value
                ended = end < today
                out.append(
                    {
                        "id": str(t.id),
                        "period_type": t.period_type,
                        "period_start": t.period_start.isoformat(),
                        "period_end": t.period_end.isoformat(),
                        "metric": t.metric,
                        "owner_type": "user" if t.user_id else "team",
                        "user_id": str(t.user_id) if t.user_id else None,
                        "team_id": str(t.team_id) if t.team_id else None,
                        "owner_name": users.get(t.user_id) if t.user_id else teams.get(t.team_id),
                        "parent_target_id": str(t.parent_target_id) if t.parent_target_id else None,
                        "target_value": target_value,
                        "actual": round(actual, 2),
                        "progress_pct": round(100 * actual / target_value, 1)
                        if target_value
                        else 0.0,
                        "expected_to_date": round(expected, 2),
                        "working_days_total": len(all_days),
                        "working_days_elapsed": len(elapsed),
                        "status": pace_status(actual, expected, target_value, ended),
                        "locked": ended,
                    }
                )
        return out

    # ------------------------------------------------------------------ commands
    async def create(
        self,
        *,
        actor: User,
        period_type: str,
        period_start: date,
        metric: str,
        target_value: Decimal,
        user_id: UUID | None,
        team_id: UUID | None,
        parent_target_id: UUID | None = None,
        commit: bool = True,
    ) -> SalesTarget:
        if (user_id is None) == (team_id is None):
            raise AppException(
                "Set a target for either one executive or one team", code="INVALID_TARGET_OWNER"
            )
        if metric not in {m.value for m in TargetMetric}:
            raise AppException("Unknown target metric", code="INVALID_METRIC")
        if target_value <= 0:
            raise AppException("A target must be greater than zero", code="INVALID_TARGET_VALUE")
        validate_period_start(period_type, period_start)
        _, period_end = period_bounds(period_type, period_start)
        if period_end < business_today():
            raise ConflictException("That period has ended and is locked", code="PERIOD_LOCKED")
        await self._assert_can_manage(actor, user_id=user_id, team_id=team_id)
        if user_id is not None:
            owner = await self.session.get(User, user_id)
            if owner is None or owner.role == UserRole.SALES_ADMINISTRATOR:
                raise AppException(
                    "Targets are for executives and supervisors", code="INVALID_TARGET_OWNER"
                )
        elif await self.session.get(Team, team_id) is None:
            raise NotFoundException("Team not found", code="TEAM_NOT_FOUND")
        owner_key = f"user:{user_id}" if user_id else f"team:{team_id}"
        exists = (
            await self.session.execute(
                select(SalesTarget).where(
                    SalesTarget.period_type == period_type,
                    SalesTarget.period_start == period_start,
                    SalesTarget.owner_key == owner_key,
                    SalesTarget.metric == metric,
                )
            )
        ).scalar_one_or_none()
        if exists is not None:
            raise ConflictException(
                "This target already exists; edit it instead", code="TARGET_EXISTS"
            )
        target = SalesTarget(
            period_type=period_type,
            period_start=period_start,
            period_end=period_end,
            user_id=user_id,
            team_id=team_id,
            owner_key=owner_key,
            metric=metric,
            target_value=target_value.quantize(CENT),
            parent_target_id=parent_target_id,
            created_by=actor.id,
        )
        self.session.add(target)
        await self.session.flush()
        await self.audit.record(
            action="TARGET_CREATED",
            entity_type="target",
            entity_id=str(target.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "owner": owner_key,
                "metric": metric,
                "value": str(target.target_value),
                "period": f"{period_type}:{period_start.isoformat()}",
            },
        )
        await Notices(self.session).target_set(target, actor)
        if commit:
            await self.session.commit()
        return target

    async def revise(
        self, *, actor: User, target_id: UUID, target_value: Decimal, reason: str | None
    ) -> SalesTarget:
        target = await self._load(target_id, actor)
        today = business_today()
        if target.period_end < today:
            raise ConflictException("That period has ended and is locked", code="PERIOD_LOCKED")
        if target_value <= 0:
            raise AppException("A target must be greater than zero", code="INVALID_TARGET_VALUE")
        new_value = target_value.quantize(CENT)
        if new_value == target.target_value:
            return target
        started = target.period_start <= today
        if started and not (reason and reason.strip()):
            raise AppException(
                "Give a reason for changing a target after its period has started",
                code="REASON_REQUIRED",
            )
        self.session.add(
            TargetRevision(
                target_id=target.id,
                old_value=target.target_value,
                new_value=new_value,
                reason=(reason or "Changed before the period started").strip(),
                changed_by=actor.id,
            )
        )
        await self.audit.record(
            action="TARGET_REVISED",
            entity_type="target",
            entity_id=str(target.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"value": str(target.target_value)},
            new_values={"value": str(new_value), "reason": reason},
        )
        target.target_value = new_value
        await Notices(self.session).target_set(target, actor, changed=True)
        await self.session.commit()
        return target

    async def delete(self, *, actor: User, target_id: UUID) -> None:
        target = await self._load(target_id, actor)
        if target.period_start <= business_today():
            raise ConflictException(
                "A target can be deleted only before its period starts; revise it instead",
                code="PERIOD_STARTED",
            )
        await self.audit.record(
            action="TARGET_DELETED",
            entity_type="target",
            entity_id=str(target.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={
                "owner": target.owner_key,
                "metric": target.metric,
                "value": str(target.target_value),
            },
        )
        await self.session.delete(target)
        await self.session.commit()

    async def revisions(self, *, actor: User, target_id: UUID) -> list[TargetRevision]:
        target = await self.session.get(SalesTarget, target_id)
        if target is None:
            raise NotFoundException("Target not found", code="TARGET_NOT_FOUND")
        scope = await resolve_scope(self.session, actor)
        visible = (
            await self.session.execute(
                self._visible_query(scope, actor).where(SalesTarget.id == target_id)
            )
        ).scalar_one_or_none()
        if visible is None:
            raise ForbiddenException("Access denied", code="TARGET_FORBIDDEN")
        rows = await self.session.execute(
            select(TargetRevision)
            .where(TargetRevision.target_id == target_id)
            .order_by(TargetRevision.created_at)
        )
        return list(rows.scalars().all())

    async def split(
        self,
        *,
        actor: User,
        target_id: UUID,
        method: str,
        allocations: dict[UUID, Decimal] | None = None,
    ) -> list[dict[str, Any]]:
        team_target = await self._load(target_id, actor)
        if team_target.team_id is None:
            raise AppException("Only a team target can be split", code="NOT_A_TEAM_TARGET")
        if team_target.period_end < business_today():
            raise ConflictException("That period has ended and is locked", code="PERIOD_LOCKED")
        members = list(
            (
                await self.session.execute(
                    select(User)
                    .where(
                        User.team_id == team_target.team_id,
                        User.role == UserRole.FIELD_SALES_EXECUTIVE,
                        User.is_active.is_(True),
                    )
                    .order_by(User.name)
                )
            )
            .scalars()
            .all()
        )
        if not members:
            raise AppException("This team has no active executives", code="TEAM_HAS_NO_MEMBERS")
        total = team_target.target_value
        shares: dict[UUID, Decimal] = {}
        if method == "manual":
            if not allocations:
                raise AppException("Give an amount for each executive", code="ALLOCATIONS_REQUIRED")
            member_ids = {m.id for m in members}
            if set(allocations) - member_ids:
                raise AppException(
                    "Allocations must be for this team's executives", code="INVALID_ALLOCATION"
                )
            shares = {
                uid: Decimal(v).quantize(CENT) for uid, v in allocations.items() if Decimal(v) > 0
            }
            if abs(sum(shares.values()) - total) > CENT:
                raise AppException(
                    f"The split adds up to {sum(shares.values())}, not the team target {total}",
                    code="SPLIT_MISMATCH",
                )
        elif method in ("equal", "last_period"):
            weights: dict[UUID, float] = {m.id: 1.0 for m in members}
            if method == "last_period":
                prev_start, prev_end = previous_period(
                    team_target.period_type, team_target.period_start
                )
                rows = await MetricsService(self.session).rows(
                    audience=Audience(frozenset(weights)), start=prev_start, end=prev_end
                )
                per_user = MetricsService.by_user(rows)
                past = {
                    uid: metric_value(per_user.get(uid, {}), team_target.metric) for uid in weights
                }
                if sum(past.values()) > 0:
                    weights = past
            weight_sum = sum(weights.values())
            running = Decimal("0")
            ordered = [m.id for m in members if weights.get(m.id, 0) > 0]
            for i, uid in enumerate(ordered):
                if i == len(ordered) - 1:
                    share = total - running
                else:
                    share = (total * Decimal(str(weights[uid] / weight_sum))).quantize(
                        CENT, rounding=ROUND_DOWN
                    )
                shares[uid] = share
                running += share
        else:
            raise AppException(
                "method must be equal, last_period or manual", code="INVALID_SPLIT_METHOD"
            )

        for uid, share in shares.items():
            owner_key = f"user:{uid}"
            existing = (
                await self.session.execute(
                    select(SalesTarget).where(
                        SalesTarget.period_type == team_target.period_type,
                        SalesTarget.period_start == team_target.period_start,
                        SalesTarget.owner_key == owner_key,
                        SalesTarget.metric == team_target.metric,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                await self.create(
                    actor=actor,
                    period_type=team_target.period_type,
                    period_start=team_target.period_start,
                    metric=team_target.metric,
                    target_value=share,
                    user_id=uid,
                    team_id=None,
                    parent_target_id=team_target.id,
                    commit=False,
                )
            elif existing.target_value != share:
                if existing.period_start <= business_today():
                    self.session.add(
                        TargetRevision(
                            target_id=existing.id,
                            old_value=existing.target_value,
                            new_value=share,
                            reason=f"Team target split ({method})",
                            changed_by=actor.id,
                        )
                    )
                existing.target_value = share
                existing.parent_target_id = team_target.id
        await self.audit.record(
            action="TARGET_SPLIT",
            entity_type="target",
            entity_id=str(team_target.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"method": method, "shares": {str(k): str(v) for k, v in shares.items()}},
        )
        await self.session.commit()
        q = await self._period_query(
            actor=actor, period_type=team_target.period_type, period_start=team_target.period_start
        )
        return await self._with_progress(list((await self.session.execute(q)).scalars().all()))

    async def copy_previous(self, *, actor: User, period_type: str, period_start: date) -> int:
        """Copy every target the actor manages from the previous period (existing ones kept)."""
        validate_period_start(period_type, period_start)
        prev_start, _ = previous_period(period_type, period_start)
        scope = await resolve_scope(self.session, actor)
        if scope.is_executive:
            raise ForbiddenException(
                "Only supervisors and administrators can set targets", code="ROLE_FORBIDDEN"
            )
        source = (
            (
                await self.session.execute(
                    self._visible_query(scope, actor).where(
                        SalesTarget.period_type == period_type,
                        SalesTarget.period_start == prev_start,
                    )
                )
            )
            .scalars()
            .all()
        )
        created = 0
        for t in source:
            try:
                await self.create(
                    actor=actor,
                    period_type=period_type,
                    period_start=period_start,
                    metric=t.metric,
                    target_value=t.target_value,
                    user_id=t.user_id,
                    team_id=t.team_id,
                    commit=False,
                )
                created += 1
            except (ConflictException, ForbiddenException):
                continue
        await self.session.commit()
        return created
