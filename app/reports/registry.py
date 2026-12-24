"""Every downloadable report: who may have it, which filters it takes, where its rows come from.

To add one: write its query in queries.py and list it here. The Reports screen, the access check,
the formats and the audit entry follow from this list.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.models.user import UserRole
from app.reports import queries
from app.reports.queries import ReportContext
from app.reports.table import Table

EVERYONE = frozenset(UserRole)


@dataclass(frozen=True)
class ReportDef:
    key: str
    title: str
    description: str
    build: Callable[[ReportContext], Awaitable[tuple[Table, list[Table]]]]
    roles: frozenset[UserRole] = EVERYONE
    # False: the report shows the position today.
    period: bool = True
    search: bool = True
    statuses: tuple[tuple[str, str], ...] = ()


REPORTS: dict[str, ReportDef] = {
    r.key: r
    for r in (
        ReportDef(
            "invoices",
            "Invoice Register",
            "Every invoice of the period: billed, received and balance.",
            queries.invoices,
        ),
        ReportDef(
            "outstanding",
            "Outstanding Payments",
            "Money still to collect as of today, by customer and days late.",
            queries.outstanding,
            period=False,
            statuses=(("overdue", "Overdue"), ("pending", "Not paid"), ("partial", "Part paid")),
        ),
        ReportDef(
            "expenses",
            "Expense Report",
            "Expense claims with their approval, by status and category.",
            queries.expenses,
            statuses=(("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected")),
        ),
        ReportDef(
            "attendance",
            "Attendance Report",
            "Check-in, check-out, hours, late days and leave for each person.",
            queries.attendance,
            search=False,
        ),
    )
}
