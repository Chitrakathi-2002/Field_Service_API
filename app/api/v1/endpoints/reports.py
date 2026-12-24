"""Files to download and share: reports as Excel or PDF, and the invoice PDF."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.params import FromDate, SearchText, ToDate
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.report_service import DownloadFile, ReportFormat, ReportService

router = APIRouter(tags=["Reports & Downloads"])


def _send(file: DownloadFile) -> Response:
    return Response(
        content=file.content,
        media_type=file.mime,
        headers={
            "Content-Disposition": f'attachment; filename="{file.name}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/reports", response_model=ApiResponse[list[dict]])
async def list_reports(actor: User = Depends(get_current_user)) -> ApiResponse[list[dict]]:
    """The reports your role may download, with the filters each one takes."""
    return ApiResponse(data=ReportService.catalogue(actor))


@router.get("/reports/{key}", response_class=Response)
async def download_report(
    key: str,
    fmt: ReportFormat = Query("xlsx", alias="format"),
    from_date: FromDate = None,
    to_date: ToDate = None,
    team_id: UUID | None = None,
    user_id: UUID | None = None,
    status_filter: str | None = Query(None, alias="status", max_length=30),
    search: SearchText = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """One report as a file, limited to what you may see. Defaults to this month. Audited."""
    return _send(
        await ReportService(db).export(
            actor=actor,
            key=key,
            fmt=fmt,
            start=from_date,
            end=to_date,
            team_id=team_id,
            user_id=user_id,
            status=status_filter,
            search=search,
        )
    )


@router.get("/invoices/{invoice_id}/pdf", response_class=Response)
async def download_invoice(
    invoice_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The invoice as a PDF for the customer. Audited."""
    return _send(await ReportService(db).invoice(actor=actor, invoice_id=invoice_id))
