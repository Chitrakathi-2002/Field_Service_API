"""One invoice as an A4 PDF to send to the customer.

It is titled "Invoice", not "Tax Invoice": the system holds no HSN codes, GST rates or customer
GSTINs (see docs/DOWNLOAD_REPORTS_PLAN.md, phase 4).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Spacer
from reportlab.platypus import Table as PdfTable

from app.models.billing import Invoice
from app.models.customer import Customer
from app.reports.pdf_writer import (
    BODY,
    BOLD,
    BOLD_RIGHT,
    COMPANY,
    MARGIN,
    SECTION,
    SMALL,
    SMALL_RIGHT,
    TITLE_RIGHT,
    TOTAL,
    build,
    draw_table,
    letterhead,
    para,
    show_date,
)
from app.reports.table import Column, Company, Table
from app.reports.words import inr, rupees_in_words


@dataclass(frozen=True)
class InvoiceDocument:
    invoice: Invoice  # with its items loaded
    customer: Customer
    executive: str
    received: Decimal
    due_date: date | None
    terms: str | None
    company: Company


def _lines(*texts: str | None) -> list[str]:
    return [t for t in texts if t]


def render_invoice(doc: InvoiceDocument) -> bytes:
    invoice, customer, company = doc.invoice, doc.customer, doc.company
    width = A4[0] - 2 * MARGIN

    facts = _lines(
        f"Invoice no: {invoice.invoice_number}",
        f"Date: {show_date(invoice.invoice_date)}",
        f"Due date: {show_date(doc.due_date)}" if doc.due_date else None,
        f"Terms: {doc.terms}" if doc.terms else None,
    )
    place = customer.location
    if customer.city.lower() not in place.lower():
        place = f"{place}, {customer.city}"
    bill_to = [
        para("Bill to", SMALL),
        para(customer.company_name, COMPANY),
        *(para(x) for x in _lines(customer.contact_person, place, f"Phone: {customer.mobile}")),
    ]

    items = Table(
        "Items",
        [
            Column("#", "int", 4),
            Column("Product", width=38),
            Column("SKU", width=16),
            Column("Qty", "int", 8),
            Column("Rate (₹)", "money", 14),
            Column("Amount (₹)", "money", 17),
        ],
        [
            (n, i.product_name, i.product_sku, i.quantity, i.rate, i.amount)
            for n, i in enumerate(invoice.items, 1)
        ],
    )

    balance = max(invoice.total_amount - doc.received, Decimal(0))
    sums = PdfTable(
        [
            [para("Total", BOLD), para(inr(invoice.total_amount), BOLD_RIGHT)],
            [para("Received"), para(inr(doc.received), BOLD_RIGHT)],
            [para("Balance due", BOLD), para(inr(balance), BOLD_RIGHT)],
        ],
        colWidths=[width * 0.18, width * 0.22],
        hAlign="RIGHT",
        style=[("BACKGROUND", (0, 2), (-1, 2), TOTAL)],
    )

    story = [
        letterhead(
            company, [para("INVOICE", TITLE_RIGHT), *(para(f, SMALL_RIGHT) for f in facts)], width
        ),
        Spacer(1, 5 * mm),
        *bill_to,
        Spacer(1, 6 * mm),
        draw_table(items, width),
        Spacer(1, 3 * mm),
        KeepTogether(
            [
                sums,
                Spacer(1, 4 * mm),
                para("Total in words", SMALL),
                para(rupees_in_words(invoice.total_amount), BOLD),
            ]
        ),
    ]
    for heading, text in (("Bank details", company.bank_details), ("Note", company.invoice_note)):
        if text:
            story += [Spacer(1, 5 * mm), KeepTogether([para(heading, SECTION), para(text, BODY)])]
    story += [
        Spacer(1, 7 * mm),
        para(f"Prepared by {doc.executive}. This is a computer-generated invoice.", SMALL),
    ]
    return build(
        story,
        title=f"Invoice {invoice.invoice_number}",
        company=company,
        footer=f"{company.name} | {invoice.invoice_number}",
        pagesize=A4,
    )
