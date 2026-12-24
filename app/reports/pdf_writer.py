"""Draws a report as an A4 landscape PDF, and holds the look shared with the invoice."""

import io
from datetime import date, time
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Flowable, Image, LongTable, Paragraph, SimpleDocTemplate, Spacer
from reportlab.platypus import Table as PdfTable

from app.reports.palette import PALETTE
from app.reports.table import NUMERIC, Column, Company, Report, Table
from app.reports.words import inr

MIME = "application/pdf"
ASSETS = Path(__file__).parent / "assets"

# Inter has the rupee sign; the fonts built into every PDF reader do not.
pdfmetrics.registerFont(TTFont("Inter", str(ASSETS / "Inter-Regular.ttf")))
pdfmetrics.registerFont(TTFont("Inter-Bold", str(ASSETS / "Inter-Bold.ttf")))

HEADING = colors.HexColor(PALETTE.heading)
HEADING_TEXT = colors.HexColor(PALETTE.heading_text)
MUTED = colors.HexColor(PALETTE.muted)
LINE = colors.HexColor(PALETTE.line)
BAND = colors.HexColor(PALETTE.band)
TOTAL = colors.HexColor(PALETTE.total)

MARGIN = 12 * mm
# A longer text (a visit note, a description) is cut in the PDF: one row must fit on a page.
MAX_TEXT = 300


def style(size: float = 8, *, bold: bool = False, right: bool = False, color=colors.black):
    return ParagraphStyle(
        "style",
        fontName="Inter-Bold" if bold else "Inter",
        fontSize=size,
        leading=size * 1.3,
        textColor=color,
        alignment=TA_RIGHT if right else 0,
        splitLongWords=1,
    )


BODY = style()
BOLD = style(bold=True)
BOLD_RIGHT = style(bold=True, right=True)
HEAD = style(bold=True, color=HEADING_TEXT)
HEAD_RIGHT = style(bold=True, color=HEADING_TEXT, right=True)
SMALL = style(7.5, color=MUTED)
SMALL_RIGHT = style(7.5, color=MUTED, right=True)
TITLE_RIGHT = style(15, bold=True, color=HEADING, right=True)
COMPANY = style(12, bold=True, color=HEADING)
SECTION = style(9.5, bold=True, color=HEADING)


def para(text: Any, look: ParagraphStyle = BODY) -> Paragraph:
    """User text as a paragraph: markup characters are shown, never interpreted."""
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), look)


def show_date(value: date) -> str:
    return f"{value:%d %b %Y}"


def show(kind: str, value: Any) -> str:
    if value is None:
        return ""
    if kind == "money":
        return inr(value, symbol="")
    if kind == "duration":
        return f"{value // 60}:{value % 60:02d}"
    if kind == "date":
        return show_date(value)
    if isinstance(value, time):
        return f"{value:%I:%M %p}"
    text = str(value)
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1].rstrip() + "…"


class NumberedCanvas(Canvas):
    """Adds the footer with "Page 2 of 5" once the number of pages is known."""

    footer = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._done: list[dict[str, Any]] = []

    def showPage(self) -> None:  # noqa: N802 (reportlab's name)
        self._done.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        for number, page in enumerate(self._done, 1):
            self.__dict__.update(page)
            self.setFont("Inter", 7)
            self.setFillColor(MUTED)
            self.drawString(MARGIN, 7 * mm, self.footer)
            self.drawRightString(
                self._pagesize[0] - MARGIN, 7 * mm, f"Page {number} of {len(self._done)}"
            )
            super().showPage()
        super().save()


def build(
    story: list[Flowable], *, title: str, company: Company, footer: str, pagesize: tuple
) -> bytes:
    out = io.BytesIO()
    SimpleDocTemplate(
        out,
        pagesize=pagesize,
        # reportlab pads its frame by 6 points: with that, everything starts at MARGIN.
        leftMargin=MARGIN - 6,
        rightMargin=MARGIN - 6,
        topMargin=MARGIN,
        bottomMargin=14 * mm,
        title=title,
        author=company.name,
    ).build(story, canvasmaker=type("Numbered", (NumberedCanvas,), {"footer": footer}))
    return out.getvalue()


def letterhead(company: Company, right: list[Paragraph], width: float) -> PdfTable:
    """Logo and company on the left, the document's name and facts on the right."""
    logo = Image(str(ASSETS / "logo.png"), height=15 * mm, width=12.5 * mm)
    lines = [para(company.name, COMPANY), *(para(x, SMALL) for x in company.contact_lines())]
    side = 16 * mm
    return PdfTable(
        [[logo, lines, right]],
        colWidths=[side, width * 0.55 - side, width * 0.45],
        style=[
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ("LINEBELOW", (0, 0), (-1, -1), 1, HEADING),
        ],
    )


def draw_table(table: Table, width: float) -> LongTable:
    """The heading is repeated on every page."""
    kept = [i for i, c in enumerate(table.columns) if c.pdf]
    columns = [table.columns[i] for i in kept]
    share = width / sum(c.width for c in columns)
    widths = [c.width * share for c in columns]

    def cell(column: Column, room: float, value: Any) -> str | Paragraph:
        """A Paragraph (which wraps) only for text that needs it: one in every cell would make a
        long report several times slower."""
        text = show(column.kind, value)
        if column.kind != "text" or (
            "\n" not in text and pdfmetrics.stringWidth(text, "Inter", 8) <= room - 8
        ):
            return text
        return para(text)

    cells = [[para(c.label, HEAD_RIGHT if c.kind in NUMERIC else HEAD) for c in columns]]
    for row in table.rows:
        cells.append(
            [cell(c, room, row[i]) for i, c, room in zip(kept, columns, widths, strict=True)]
        )
    look: list[tuple] = [
        ("FONT", (0, 1), (-1, -1), "Inter", 8, 10.4),
        ("BACKGROUND", (0, 0), (-1, 0), HEADING),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, BAND]),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        *(("ALIGN", (n, 1), (n, -1), "RIGHT") for n, c in enumerate(columns) if c.kind in NUMERIC),
    ]
    totals = table.totals()
    if totals is not None:
        line = [
            para(show(c.kind, totals[i]), BOLD_RIGHT if c.kind in NUMERIC else BOLD)
            for i, c in zip(kept, columns, strict=True)
        ]
        if totals[kept[0]] is None:
            line[0] = para("Total", BOLD)
        cells.append(line)
        look.append(("BACKGROUND", (0, -1), (-1, -1), TOTAL))
    return LongTable(cells, colWidths=widths, repeatRows=1, hAlign="LEFT", style=look)


def render_pdf(report: Report) -> bytes:
    pagesize = landscape(A4)
    width = pagesize[0] - 2 * MARGIN
    facts = [para(f"{label}: {text}", SMALL_RIGHT) for label, text in report.details]
    story: list[Flowable] = [
        letterhead(report.company, [para(report.title, TITLE_RIGHT), *facts], width),
        Spacer(1, 5 * mm),
    ]
    if report.main.rows:
        for table in [*report.summaries, report.main]:
            # A summary has few columns: do not stretch it over the whole page.
            chars = sum(c.width for c in table.columns if c.pdf)
            size = width if table is report.main else min(width, chars * 1.9 * mm)
            heading = para(table.title, SECTION)
            heading.keepWithNext = True
            story += [heading, Spacer(1, 1.5 * mm), draw_table(table, size), Spacer(1, 6 * mm)]
    else:
        story.append(para("There are no records for this period and these filters."))
    return build(
        story,
        title=report.title,
        company=report.company,
        footer=f"{report.company.name} | {report.title} | {report.stamp}",
        pagesize=pagesize,
    )
