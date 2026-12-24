"""The format-neutral shape of a report. Queries fill it; the Excel and PDF writers draw it."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

# duration: minutes, shown as 8:45.
Kind = Literal["text", "int", "money", "date", "time", "duration"]
NUMERIC: tuple[Kind, ...] = ("int", "money", "duration")


@dataclass(frozen=True)
class Column:
    label: str
    kind: Kind = "text"
    # Characters in Excel; the share of the page in the PDF.
    width: int = 14
    total: bool = False
    # False: only in Excel, where there is room for it.
    pdf: bool = True


@dataclass
class Table:
    title: str
    columns: Sequence[Column]
    rows: list[Sequence[Any]]

    def totals(self) -> list[Any] | None:
        """One value per column (None where there is no total), or None without totals."""
        if not self.rows or not any(c.total for c in self.columns):
            return None
        return [
            sum(row[i] for row in self.rows if row[i] is not None) if c.total else None
            for i, c in enumerate(self.columns)
        ]


@dataclass(frozen=True)
class Company:
    """The seller's details (System Settings > Company). Empty details are left out."""

    name: str
    address: str = ""
    phone: str = ""
    email: str = ""
    gstin: str = ""
    bank_details: str = ""
    invoice_note: str = ""

    def contact_lines(self) -> list[str]:
        lines = [line.strip() for line in self.address.splitlines() if line.strip()]
        contact = " | ".join(x for x in (self.phone, self.email) if x)
        if contact:
            lines.append(contact)
        if self.gstin:
            lines.append(f"GSTIN: {self.gstin}")
        return lines


@dataclass
class Report:
    title: str
    # What the report covers: ("Period", "01 Dec 2026 to 24 Dec 2026"), ("Team", "Alpha")...
    details: list[tuple[str, str]]
    main: Table
    company: Company
    generated_by: str
    generated_at: datetime  # business time
    # Small tables that sum up the main one; the PDF shows them first.
    summaries: list[Table] = field(default_factory=list)

    @property
    def stamp(self) -> str:
        return f"{self.generated_at:%d %b %Y, %I:%M %p} by {self.generated_by}"
