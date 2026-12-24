"""Smart lead prioritisation: an explainable 0-100 score per open lead.

The score is a sum of named factors with administrator-editable weights (settings
``lead_score.*``). Every factor is returned with its points and a plain-language label, so the
app can say *why* a lead is Hot. Closed leads (converted / lost) have no score.
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, business_today, utcnow
from app.core.formatting import format_inr
from app.models.lead import CLOSED_LEAD_STATUSES, Lead, LeadStatus
from app.models.visit import FollowUp, FollowUpStatus
from app.services.settings_service import Settings, load_settings


@dataclass
class ScoreContext:
    deal_values: list[float]
    source_rates: dict[str, tuple[float, int]]  # source -> (conversion rate, closed count)
    due_lead_ids: set[UUID]
    today: date
    now: datetime
    settings: Settings
    stage_points: dict[str, float] = field(default_factory=dict)


def band_for(score: int, settings: Settings) -> str:
    if score >= settings["lead_score.hot_threshold"]:
        return "hot"
    if score >= settings["lead_score.warm_threshold"]:
        return "warm"
    return "cold"


def score_lead(lead: Lead, ctx: ScoreContext) -> tuple[int, str, list[dict[str, Any]]]:
    s = ctx.settings
    w = s["lead_score.weights"]
    factors: list[dict[str, Any]] = []

    def add(key: str, points: float, label: str) -> None:
        pts = round(points)
        if pts != 0:
            factors.append({"key": key, "points": pts, "label": label})

    # Deal value: percentile among all open leads with a value.
    if lead.deal_value is not None and ctx.deal_values:
        value = float(lead.deal_value)
        pct = bisect_right(ctx.deal_values, value) / len(ctx.deal_values)
        add(
            "deal_value",
            w["deal_value"] * pct,
            f"Deal value {format_inr(value)} (at or above {round(pct * 100)}% of open leads)",
        )

    # Stage: later stages score higher.
    stage_max = max(ctx.stage_points.values() or [0])
    stage_pts = ctx.stage_points.get(lead.status.value, 0)
    if stage_max > 0:
        stage_label = lead.status.value.replace("_", " ")
        add("stage", w["stage"] * stage_pts / stage_max, f"Stage: {stage_label}")

    # Expected close date soon (or already passed while still open).
    if lead.expected_close_date is not None:
        days = (lead.expected_close_date - ctx.today).days
        if days < 0:
            add("close_date", w["close_date"], f"Expected close date passed {-days} day(s) ago")
        elif days <= s["lead_score.close_soon_days"]:
            add("close_date", w["close_date"], f"Expected to close in {days} day(s)")

    if lead.id in ctx.due_lead_ids:
        add("follow_up_due", w["follow_up_due"], "Follow-up due today or overdue")

    last_activity = as_utc(lead.last_activity_at) or as_utc(lead.created_at) or ctx.now
    idle_days = max(0, (ctx.now - last_activity).days)
    if idle_days <= 7:
        add("recent_engagement", w["recent_engagement"], "Activity in the last 7 days")

    if lead.source:
        rate, closed = ctx.source_rates.get(lead.source.lower(), (0.0, 0))
        if closed >= s["lead_score.min_closed_for_source"]:
            add(
                "source_conversion",
                w["source_conversion"] * rate,
                f"Source '{lead.source}' converts {round(rate * 100)}%",
            )

    after = s["lead_score.inactivity_after_days"]
    if idle_days > after:
        add(
            "inactivity_penalty",
            -min(w["inactivity_penalty"], idle_days - after),
            f"No activity for {idle_days} days",
        )

    stage_since = as_utc(lead.stage_changed_at) or as_utc(lead.created_at) or ctx.now
    stage_days = max(0, (ctx.now - stage_since).days)
    if stage_days > s["lead_score.stuck_after_days"]:
        add("stuck_penalty", -w["stuck_penalty"], f"Same stage for {stage_days} days")

    total = max(0, min(100, sum(f["points"] for f in factors)))
    factors.sort(key=lambda f: -abs(f["points"]))
    return total, band_for(total, s), factors


class LeadScoringService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def context(self) -> ScoreContext:
        settings = await load_settings(self.session)
        values = (
            (
                await self.session.execute(
                    select(Lead.deal_value).where(
                        Lead.status.notin_(CLOSED_LEAD_STATUSES), Lead.deal_value.is_not(None)
                    )
                )
            )
            .scalars()
            .all()
        )
        source_rows = (
            await self.session.execute(
                select(func.lower(Lead.source), Lead.status, func.count(Lead.id))
                .where(Lead.source.is_not(None), Lead.status.in_(CLOSED_LEAD_STATUSES))
                .group_by(func.lower(Lead.source), Lead.status)
            )
        ).all()
        counts: dict[str, dict[LeadStatus, int]] = {}
        for source, status, n in source_rows:
            counts.setdefault(source, {})[LeadStatus(status)] = int(n)
        rates = {}
        for source, by_status in counts.items():
            won = by_status.get(LeadStatus.CONVERTED, 0)
            closed = won + by_status.get(LeadStatus.LOST, 0)
            rates[source] = (won / closed if closed else 0.0, closed)
        today = business_today()
        due = (
            (
                await self.session.execute(
                    select(FollowUp.lead_id).where(
                        FollowUp.lead_id.is_not(None),
                        FollowUp.status == FollowUpStatus.SCHEDULED,
                        FollowUp.scheduled_date <= today,
                    )
                )
            )
            .scalars()
            .all()
        )
        return ScoreContext(
            deal_values=sorted(float(v) for v in values if isinstance(v, Decimal | int | float)),
            source_rates=rates,
            due_lead_ids={d for d in due if d is not None},
            today=today,
            now=utcnow(),
            settings=settings,
            stage_points={k: float(v) for k, v in settings["lead_score.stage_points"].items()},
        )

    def apply(self, lead: Lead, ctx: ScoreContext) -> None:
        if lead.status in CLOSED_LEAD_STATUSES:
            lead.score = lead.score_band = lead.score_factors = None
        else:
            lead.score, lead.score_band, lead.score_factors = score_lead(lead, ctx)
        lead.score_computed_at = ctx.now

    async def recompute(self, lead_ids: list[UUID] | None = None) -> int:
        """Rescore the given leads (or every lead). The caller commits."""
        ctx = await self.context()
        query = select(Lead)
        if lead_ids is not None:
            if not lead_ids:
                return 0
            query = query.where(Lead.id.in_(lead_ids))
        leads = (await self.session.execute(query)).scalars().all()
        for lead in leads:
            self.apply(lead, ctx)
        await self.session.flush()
        return len(leads)
