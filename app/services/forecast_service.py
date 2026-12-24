"""Sales forecasting: labelled projections with ranges, never presented as fact.

Methods (each returned with how it was calculated):
* pipeline_weighted - revenue invoiced so far + sum(open lead value x stage win probability) for
  leads expected to close this period. Range from the binomial variance of the open leads.
* run_rate - revenue so far + average per working day (last 28 days) x remaining working days.
  Range from the day-to-day variation.
* seasonal - Holt-Winters on 12+ months of history. Not available yet: needs a year of data
  and the statsmodels package (to be approved when the data exists).

Forecasts are hidden until ``forecast.min_history_days`` of invoicing history exist. Snapshots
taken on the 1st of each month are compared with the actual result (MAPE per method).
"""

from datetime import date, timedelta
from decimal import Decimal
from math import sqrt
from statistics import pstdev
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today
from app.core.exceptions import ForbiddenException
from app.core.scope import DataScope, resolve_scope
from app.models.billing import Invoice
from app.models.lead import Lead, LeadStatus
from app.models.performance import ForecastSnapshot, SalesTarget
from app.models.user import Team, User
from app.services.calendar_service import load_calendar, period_bounds
from app.services.metrics_service import Audience, MetricsService, aggregate, audience_for
from app.services.settings_service import load_settings

Z_80 = 1.2816  # P10-P90


class ForecastService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _audience(
        self, actor: User | None, team_id: UUID | None, user_id: UUID | None
    ) -> tuple[Audience, str, UUID | None]:
        if actor is None:  # system snapshot
            if team_id is not None:
                return Audience(None), f"team:{team_id}", team_id
            return Audience(None), "org", None
        scope: DataScope = await resolve_scope(self.session, actor)
        audience = await audience_for(self.session, scope)
        if user_id is not None:
            if audience.user_ids is not None and user_id not in audience.user_ids:
                raise ForbiddenException("Access denied", code="IDOR_DENIED")
            return Audience(frozenset({user_id})), f"user:{user_id}", None
        if team_id is not None:
            if not scope.is_admin and team_id not in scope.team_ids:
                raise ForbiddenException(
                    "Access denied for another team", code="TEAM_ISOLATION_DENIED"
                )
            return audience, f"team:{team_id}", team_id
        if scope.is_executive:
            return audience, f"user:{actor.id}", None
        if scope.is_supervisor and len(scope.team_ids) == 1:
            (only,) = scope.team_ids
            return audience, f"team:{only}", only
        return audience, "org", None

    async def _history_days(self, audience: Audience) -> int:
        q = select(func.min(Invoice.invoice_date))
        if audience.user_ids is not None:
            q = q.where(Invoice.user_id.in_(audience.user_ids))
        first = (await self.session.execute(q)).scalar_one_or_none()
        return (business_today() - first).days if first else 0

    async def forecast(
        self,
        *,
        actor: User | None,
        team_id: UUID | None = None,
        user_id: UUID | None = None,
        today: date | None = None,
    ) -> dict[str, Any]:
        today = today or business_today()
        s = await load_settings(self.session)
        audience, scope_key, team = await self._audience(actor, team_id, user_id)
        start, end = period_bounds("month", today)
        history_days = await self._history_days(audience)
        min_days = s["forecast.min_history_days"]
        base: dict[str, Any] = {
            "scope": scope_key,
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "history_days": history_days,
            "min_history_days": min_days,
        }
        target = await self._target(scope_key, start)
        metrics = MetricsService(self.session)
        rows = await metrics.rows(audience=audience, start=start, end=today, team_id=team)
        actual = aggregate(rows)["revenue_invoiced"]
        base.update(actual_to_date=round(actual, 2), target=target)
        if history_days < min_days:
            base.update(
                available=False,
                reason=f"Forecasts appear after {min_days} days of invoicing history "
                f"({history_days} so far).",
                methods=[],
                accuracy={},
            )
            return base

        cal = await load_calendar(self.session, start - timedelta(days=40), end)
        remaining_days = [d for d in cal.working_days(today + timedelta(days=1), end)]

        methods = [
            await self._pipeline_weighted(audience, team, start, end, actual, s),
            await self._run_rate(audience, team, today, cal, remaining_days, actual),
            {
                "key": "seasonal",
                "available": False,
                "label": "Seasonal model",
                "explanation": "Needs at least 12 months of history.",
            },
        ]
        base.update(
            available=True, reason=None, methods=methods, accuracy=await self._accuracy(scope_key)
        )
        return base

    async def _target(self, scope_key: str, start: date) -> float | None:
        if scope_key == "org":
            total = (
                await self.session.execute(
                    select(func.sum(SalesTarget.target_value)).where(
                        SalesTarget.team_id.is_not(None),
                        SalesTarget.period_type == "month",
                        SalesTarget.period_start == start,
                        SalesTarget.metric == "revenue",
                    )
                )
            ).scalar_one_or_none()
            return float(total) if total is not None else None
        value = (
            await self.session.execute(
                select(SalesTarget.target_value).where(
                    SalesTarget.owner_key == scope_key,
                    SalesTarget.period_type == "month",
                    SalesTarget.period_start == start,
                    SalesTarget.metric == "revenue",
                )
            )
        ).scalar_one_or_none()
        return float(value) if value is not None else None

    async def _pipeline_weighted(
        self, audience: Audience, team: UUID | None, start: date, end: date, actual: float, s
    ) -> dict[str, Any]:
        probs: dict[str, float] = s["forecast.stage_probability"]
        q = select(Lead).where(
            Lead.status.notin_([LeadStatus.CONVERTED, LeadStatus.LOST]),
            Lead.expected_close_date >= start,
            Lead.expected_close_date <= end,
            Lead.deal_value.is_not(None),
        )
        if audience.user_ids is not None:
            q = q.where(Lead.user_id.in_(audience.user_ids))
        if team is not None:
            q = q.where(Lead.team_id == team)
        leads = (await self.session.execute(q)).scalars().all()
        expected = variance = 0.0
        for lead in leads:
            p = float(probs.get(lead.status.value, 0.0))
            v = float(lead.deal_value or Decimal(0))
            expected += v * p
            variance += v * v * p * (1 - p)
        sigma = sqrt(variance)
        value = actual + expected
        return {
            "key": "pipeline_weighted",
            "available": True,
            "label": "Pipeline-weighted",
            "value": round(value, 2),
            "low": round(max(actual, value - Z_80 * sigma), 2),
            "high": round(value + Z_80 * sigma, 2),
            "explanation": (
                f"Invoiced so far plus {len(leads)} open lead(s) expected to close this month, "
                "each weighted by its stage's win probability."
            ),
            "inputs": {"open_leads": len(leads), "weighted_pipeline": round(expected, 2)},
        }

    async def _run_rate(
        self,
        audience: Audience,
        team: UUID | None,
        today: date,
        cal,
        remaining: list[date],
        actual: float,
    ) -> dict[str, Any]:
        window_start = today - timedelta(days=28)
        rows = await MetricsService(self.session).rows(
            audience=audience, start=window_start, end=today - timedelta(days=1), team_id=team
        )
        work_days = cal.working_days(window_start, today - timedelta(days=1))
        per_day: dict[date, float] = {d: 0.0 for d in work_days}
        for r in rows:
            if r["day"] in per_day:
                per_day[r["day"]] += float(r["revenue_invoiced"])
        values = list(per_day.values())
        avg = sum(values) / len(values) if values else 0.0
        sd = pstdev(values) if len(values) > 1 else 0.0
        n = len(remaining)
        value = actual + avg * n
        spread = Z_80 * sd * sqrt(n) if n else 0.0
        return {
            "key": "run_rate",
            "available": True,
            "label": "Run-rate",
            "value": round(value, 2),
            "low": round(max(actual, value - spread), 2),
            "high": round(value + spread, 2),
            "explanation": (
                f"Invoiced so far plus the average of the last 4 weeks ({len(values)} "
                f"working days) "
                f"for each of the {n} remaining working day(s)."
            ),
            "inputs": {"daily_average": round(avg, 2), "remaining_working_days": n},
        }

    async def _accuracy(self, scope_key: str) -> dict[str, Any]:
        rows = (
            (
                await self.session.execute(
                    select(ForecastSnapshot).where(
                        ForecastSnapshot.scope_key == scope_key,
                        ForecastSnapshot.actual.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        errors: dict[str, list[float]] = {}
        for r in rows:
            if r.actual and float(r.actual) > 0:
                errors.setdefault(r.method, []).append(
                    abs(float(r.predicted) - float(r.actual)) / float(r.actual)
                )
        return {
            m: {"mape_pct": round(100 * sum(e) / len(e), 1), "periods": len(e)}
            for m, e in errors.items()
        }

    # ------------------------------------------------------------------ snapshots (worker)
    async def snapshot(self, *, today: date | None = None) -> dict[str, int]:
        """Record start-of-month predictions (on the 1st) and fill in actuals of ended months."""
        today = today or business_today()
        filled = taken = 0
        open_rows = (
            (
                await self.session.execute(
                    select(ForecastSnapshot).where(
                        ForecastSnapshot.actual.is_(None), ForecastSnapshot.period_end < today
                    )
                )
            )
            .scalars()
            .all()
        )
        for r in open_rows:
            q = select(func.sum(Invoice.total_amount)).where(
                Invoice.invoice_date >= r.period_start, Invoice.invoice_date <= r.period_end
            )
            if r.scope_key.startswith("team:"):
                q = q.where(Invoice.team_id == UUID(r.scope_key.split(":", 1)[1]))
            r.actual = Decimal((await self.session.execute(q)).scalar_one_or_none() or 0)
            filled += 1
        start, end = period_bounds("month", today)
        if today == start:
            scopes: list[tuple[str, UUID | None]] = [("org", None)]
            scopes += [
                (f"team:{t}", t) for t in (await self.session.execute(select(Team.id))).scalars()
            ]
            for key, team in scopes:
                exists = (
                    await self.session.execute(
                        select(ForecastSnapshot.id).where(
                            ForecastSnapshot.scope_key == key,
                            ForecastSnapshot.period_start == start,
                        )
                    )
                ).first()
                if exists:
                    continue
                result = await self.forecast(actor=None, team_id=team, today=today)
                for m in result.get("methods", []):
                    if m.get("available"):
                        self.session.add(
                            ForecastSnapshot(
                                scope_key=key,
                                period_start=start,
                                period_end=end,
                                method=m["key"],
                                predicted=Decimal(str(m["value"])),
                            )
                        )
                        taken += 1
        await self.session.commit()
        return {"filled": filled, "taken": taken}
