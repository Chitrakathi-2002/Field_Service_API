"""Builds downloadable files: checks who asks and for what, reads the rows, draws the file and
writes the audit entry. Files are sent straight to the client; nothing is kept on the server."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal, TypeVar
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_now, business_today
from app.core.config import settings
from app.core.exceptions import AppException, ForbiddenException, require_found
from app.core.rate_limit import limiter
from app.core.scope import DataScope, resolve_scope
from app.models.billing import Payment
from app.models.customer import Customer
from app.models.user import Team, User, UserRole
from app.reports import pdf_writer, xlsx_writer
from app.reports.invoice_pdf import InvoiceDocument, render_invoice
from app.reports.queries import ReportContext, ReportFilters
from app.reports.registry import REPORTS, ReportDef
from app.reports.table import Company, Report
from app.repositories.billing_complaints_repository import BillingComplaintsRepository
from app.services.audit_service import AuditService
from app.services.settings_service import load_settings

ReportFormat = Literal["xlsx", "pdf"]
T = TypeVar("T")

# A PDF of 2,000 rows takes a few seconds to draw, and the time grows faster than the rows.
MAX_ROWS: dict[str, int] = {"pdf": 2_000, "xlsx": 50_000}
MAX_DAYS = 366
# Drawing a file is heavy on the processor: at most this many at once in one API process.
_drawing = asyncio.Semaphore(2)


@dataclass(frozen=True)
class DownloadFile:
    name: str
    mime: str
    content: bytes


async def _draw(render: Callable[[T], bytes], document: T) -> bytes:
    """Runs in a thread, so other requests are answered meanwhile."""
    async with _drawing:
        return await asyncio.to_thread(render, document)


class ReportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.audit = AuditService(session)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _limit_rate(actor: User) -> None:
        if settings.rate_limit_enabled:
            limiter.hit(
                f"download:{actor.id}",
                limit=settings.rate_limit_downloads_per_minute,
                window_seconds=60,
            )

    async def _company(self) -> Company:
        values = await load_settings(self.session)
        return Company(**{f: values[f"company.{f}"] for f in Company.__dataclass_fields__})

    async def _check_people(self, scope: DataScope, actor: User, f: ReportFilters) -> list[tuple]:
        """Refuses a team or person outside the actor's scope; returns the lines that say who
        the report covers."""
        lines = []
        if f.team_id is not None:
            if not scope.is_admin and (scope.is_executive or f.team_id not in scope.team_ids):
                raise ForbiddenException(
                    "Access denied for another team", code="TEAM_ISOLATION_DENIED"
                )
            team = require_found(
                await self.session.get(Team, f.team_id), "Team not found", "TEAM_NOT_FOUND"
            )
            lines.append(("Team", team.name))
        elif scope.is_supervisor:
            names = await self.session.execute(
                select(Team.name).where(Team.id.in_(scope.team_ids)).order_by(Team.name)
            )
            lines.append(("Team", ", ".join(names.scalars()) or "None"))
        elif scope.is_admin:
            lines.append(("Team", "All teams"))

        if f.user_id is not None and f.user_id != actor.id:
            person = require_found(
                await self.session.get(User, f.user_id), "User not found", "USER_NOT_FOUND"
            )
            if scope.is_executive:
                raise ForbiddenException(
                    "Access denied for another executive's records", code="IDOR_DENIED"
                )
            if scope.is_supervisor and person.team_id not in scope.team_ids:
                raise ForbiddenException(
                    "Access denied for another team", code="TEAM_ISOLATION_DENIED"
                )
            lines.append(("Person", person.name))
        elif f.user_id is not None or scope.is_executive:
            lines.append(("Person", actor.name))
        return lines

    # ------------------------------------------------------------------ reports
    @staticmethod
    def catalogue(actor: User) -> list[dict[str, Any]]:
        """The reports this person may download, for the Reports screen."""
        manages = actor.role != UserRole.FIELD_SALES_EXECUTIVE
        return [
            {
                "key": r.key,
                "title": r.title,
                "description": r.description,
                "formats": list(MAX_ROWS),
                "period": r.period,
                "people": manages,
                "teams": actor.role == UserRole.SALES_ADMINISTRATOR,
                "statuses": [{"value": v, "label": label} for v, label in r.statuses],
            }
            for r in REPORTS.values()
            if actor.role in r.roles
        ]

    @staticmethod
    def _filters(
        report: ReportDef,
        *,
        start: date | None,
        end: date | None,
        team_id: UUID | None,
        user_id: UUID | None,
        status: str | None,
        search: str | None,
    ) -> ReportFilters:
        today = business_today()
        if not report.period:
            start = end = today
        end = end or today
        start = start or end.replace(day=1)
        if start > end:
            raise AppException("The start date must not be after the end", code="INVALID_RANGE")
        if (end - start).days >= MAX_DAYS:
            raise AppException("Choose a period of at most one year", code="INVALID_RANGE")
        if status is not None and status not in dict(report.statuses):
            raise AppException("Unknown status for this report", code="INVALID_STATUS")
        text = (search or "").strip() if report.search else ""
        return ReportFilters(start, end, team_id, user_id, status, text or None)

    async def export(
        self, *, actor: User, key: str, fmt: ReportFormat, **filters: Any
    ) -> DownloadFile:
        report = require_found(REPORTS.get(key), "Report not found", "REPORT_NOT_FOUND")
        if actor.role not in report.roles:
            raise ForbiddenException(
                "You do not have permission to download this report", code="ROLE_FORBIDDEN"
            )
        f = self._filters(report, **filters)
        scope = await resolve_scope(self.session, actor)
        details = await self._check_people(scope, actor, f)
        self._limit_rate(actor)

        day = pdf_writer.show_date
        if report.period:
            details.insert(0, ("Period", f"{day(f.start)} to {day(f.end)}"))
        else:
            details.insert(0, ("As of", day(f.end)))
        if f.status:
            details.append(("Status", dict(report.statuses)[f.status]))
        if f.search:
            details.append(("Search", f.search))

        most = MAX_ROWS[fmt]
        main, summaries = await report.build(
            ReportContext(self.session, actor, scope, f, limit=most + 1)
        )
        if len(main.rows) > most:
            advice = "Choose a shorter period or fewer people"
            if fmt == "pdf":
                advice += ", or download it as Excel"
            raise AppException(
                f"This report has more than {most:,} rows. {advice}.", code="REPORT_TOO_LARGE"
            )
        document = Report(
            title=report.title,
            details=details,
            main=main,
            summaries=summaries,
            company=await self._company(),
            generated_by=actor.name,
            generated_at=business_now(),
        )
        writer = pdf_writer if fmt == "pdf" else xlsx_writer
        render = pdf_writer.render_pdf if fmt == "pdf" else xlsx_writer.render_xlsx
        content = await _draw(render, document)

        await self.audit.record(
            action="REPORT_EXPORTED",
            entity_type="report",
            entity_id=key,
            actor=actor,
            new_values={
                "format": fmt,
                "from": f.start.isoformat(),
                "to": f.end.isoformat(),
                "team_id": str(f.team_id) if f.team_id else None,
                "user_id": str(f.user_id) if f.user_id else None,
                "status": f.status,
                "search": f.search,
                "rows": len(main.rows),
            },
        )
        await self.session.commit()
        span = f"{f.start}_to_{f.end}" if report.period else f"{f.end}"
        return DownloadFile(f"{key}_{span}.{fmt}", writer.MIME, content)

    # ------------------------------------------------------------------ documents
    async def invoice(self, *, actor: User, invoice_id: UUID) -> DownloadFile:
        invoice = require_found(
            await BillingComplaintsRepository(self.session).get_invoice(invoice_id),
            "Invoice not found",
            "INVOICE_NOT_FOUND",
        )
        customer = await self.session.get(Customer, invoice.customer_id)
        assert customer is not None  # foreign key
        scope = await resolve_scope(self.session, actor)
        scope.assert_access(
            owner_id=invoice.user_id,
            team_id=invoice.team_id,
            extra_owner_ids=(customer.assigned_user_id,),
        )
        self._limit_rate(actor)

        payments = (
            (await self.session.execute(select(Payment).where(Payment.invoice_id == invoice.id)))
            .scalars()
            .all()
        )
        executive = await self.session.get(User, invoice.user_id)
        first = min(payments, key=lambda p: p.due_date, default=None)
        content = await _draw(
            render_invoice,
            InvoiceDocument(
                invoice=invoice,
                customer=customer,
                executive=executive.name if executive else "",
                received=sum((p.collected_amount for p in payments), Decimal("0.00")),
                due_date=first.due_date if first else None,
                terms=first.payment_terms if first else None,
                company=await self._company(),
            ),
        )
        await self.audit.record(
            action="INVOICE_DOWNLOADED",
            entity_type="invoice",
            entity_id=str(invoice.id),
            actor=actor,
            new_values={"invoice_number": invoice.invoice_number},
        )
        name = f"{invoice.invoice_number}.pdf"
        await self.session.commit()
        return DownloadFile(name, pdf_writer.MIME, content)
