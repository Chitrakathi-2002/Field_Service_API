"""Draws a report as an Excel workbook: the rows, the summaries, and how it was made.

Text is always written with ``write_string``: a name such as ``=HYPERLINK(...)`` typed by a user
must stay text and never become a formula in the reader's Excel.
"""

import io
from typing import Any

import xlsxwriter
from xlsxwriter.utility import xl_col_to_name

from app.reports.palette import PALETTE
from app.reports.table import Report, Table

MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_FORMATS = {
    "text": "@",
    "int": "0",
    # Indian grouping: 12,34,567.00
    "money": r"[>=10000000]##\,##\,##\,##0.00;[>=100000]##\,##\,##0.00;##,##0.00",
    "date": "dd-mmm-yyyy",
    "time": "hh:mm AM/PM",
    "duration": "[h]:mm",
}
_MAX_CELL = 32_767  # Excel's limit for one cell


def _number(kind: str, value: Any) -> float:
    return value / 1440 if kind == "duration" else float(value)  # Excel counts time in days


class _Book:
    def __init__(self, workbook: xlsxwriter.Workbook) -> None:
        base = {"font_name": "Calibri", "font_size": 11, "valign": "top"}
        total = {**base, "bold": True, "top": 1, "bg_color": PALETTE.total}
        self.head = workbook.add_format(
            {
                **base,
                "bold": True,
                "font_color": PALETTE.heading_text,
                "bg_color": PALETTE.heading,
            }
        )
        self.bold = workbook.add_format({**base, "bold": True})
        self.plain = workbook.add_format({**base, "text_wrap": True})
        self.cell = {k: workbook.add_format({**base, "num_format": f}) for k, f in _FORMATS.items()}
        self.total = {
            k: workbook.add_format({**total, "num_format": f}) for k, f in _FORMATS.items()
        }

    def write_table(self, sheet, table: Table, top: int = 0) -> int:
        """Writes the table from row ``top``; returns the first free row below it."""
        for c, column in enumerate(table.columns):
            sheet.write_string(top, c, column.label, self.head)
        for r, row in enumerate(table.rows, top + 1):
            for c, (column, value) in enumerate(zip(table.columns, row, strict=True)):
                fmt = self.cell[column.kind]
                if value is None:
                    continue
                if column.kind == "text":
                    sheet.write_string(r, c, str(value)[:_MAX_CELL], fmt)
                elif column.kind in ("date", "time"):
                    sheet.write_datetime(r, c, value, fmt)
                else:
                    sheet.write_number(r, c, _number(column.kind, value), fmt)
        end = top + 1 + len(table.rows)
        totals = table.totals()
        if totals is None:
            return end
        for c, (column, value) in enumerate(zip(table.columns, totals, strict=True)):
            if value is None:
                sheet.write_string(end, c, "Total" if c == 0 else "", self.total["text"])
                continue
            # SUBTOTAL(109): the total follows the filter the reader sets.
            name = xl_col_to_name(c)
            sheet.write_formula(
                end,
                c,
                f"=SUBTOTAL(109,{name}{top + 2}:{name}{end})",
                self.total[column.kind],
                _number(column.kind, value),
            )
        return end + 1


def render_xlsx(report: Report) -> bytes:
    out = io.BytesIO()
    with xlsxwriter.Workbook(out, {"in_memory": True}) as workbook:
        workbook.set_properties({"title": report.title, "company": report.company.name})
        book = _Book(workbook)

        table = report.main
        sheet = workbook.add_worksheet(table.title[:31])
        for c, column in enumerate(table.columns):
            sheet.set_column(c, c, column.width)
        book.write_table(sheet, table)
        sheet.freeze_panes(1, 0)
        if table.rows:
            sheet.autofilter(0, 0, len(table.rows), len(table.columns) - 1)
        sheet.set_landscape()
        sheet.set_paper(9)  # A4
        sheet.fit_to_pages(1, 0)
        sheet.repeat_rows(0)

        if report.summaries:
            sheet = workbook.add_worksheet("Summary")
            for c in range(max(len(t.columns) for t in report.summaries)):
                widths = [t.columns[c].width for t in report.summaries if c < len(t.columns)]
                sheet.set_column(c, c, max(widths))
            row = 0
            for summary in report.summaries:
                sheet.write_string(row, 0, summary.title, book.bold)
                row = book.write_table(sheet, summary, row + 1) + 1

        sheet = workbook.add_worksheet("About")
        sheet.set_column(0, 0, 18)
        sheet.set_column(1, 1, 70)
        about = [
            ("Company", report.company.name),
            ("Report", report.title),
            *report.details,
            ("Rows", str(len(table.rows))),
            ("Downloaded", report.stamp),
        ]
        for r, (label, text) in enumerate(about):
            sheet.write_string(r, 0, label, book.bold)
            sheet.write_string(r, 1, text, book.plain)
    return out.getvalue()
