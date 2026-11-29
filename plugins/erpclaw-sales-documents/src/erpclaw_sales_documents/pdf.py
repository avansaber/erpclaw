"""The invoice and the estimate as a PDF.

Ported layout fields from ERPNext's "Sales Invoice Classic" and Odoo's
`report_invoice_document`: title,
company block, bill-to block, number and dates, payment terms, the lines
table, subtotal, discount, one row for each tax, total, paid, amount due,
page numbers. Logo, bank details and non-Latin scripts come later.

One document model (documents.py) feeds the text, the html and this
renderer. Rendering is pure: the same model always gives the same bytes,
on every machine. That matters because the email card binds the
attachment's sha256: the preview renders the PDF to show it, and the
commit renders it again and must get the same bytes. So the creation date
is the document's date (never the clock), the one bundled Unicode font is
embedded, and fpdf2 is pinned (`fpdf2==2.9.0`).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal
from pathlib import Path

import fpdf as _fpdf
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.fonts import FontFace

from erpclaw_core.common import Refusal
from erpclaw_core.money import fmt, fmt_qty, fmt_rate

FONT_PATH = Path(__file__).with_name("DejaVuSans.ttf")
FONT_FAMILY = "DejaVu"
INVOICE_TEMPLATE = "invoice-pdf/1"
ESTIMATE_TEMPLATE = "estimate-pdf/1"

_FONT_SHA: str | None = None


def font_sha256() -> str:
    """The bundled font file's sha256, read once: the render inputs name it,
    so a later check knows which font made a stored file."""
    global _FONT_SHA
    if _FONT_SHA is None:
        _FONT_SHA = hashlib.sha256(FONT_PATH.read_bytes()).hexdigest()
    return _FONT_SHA


def _rate_text(stored: str | None) -> str | None:
    """A stored percent without trailing zeros ("20.00" -> "20"). None stays None."""
    if stored is None:
        return None
    s = stored.strip()
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


class _Document(FPDF):
    """One sales document: the footer counts pages ("Page 1 of 2")."""

    def footer(self) -> None:
        self.set_y(-15)
        self.set_font(FONT_FAMILY, "", 9)
        self.cell(w=0, h=10, text=f"Page {self.page_no()} of {{nb}}", align="C")


def _profile_lines(model: dict) -> list[str]:
    """The company block: the name always, then each profile field that is set."""
    profile = model["profile"]
    lines = [model["company_name"]]
    for key in ("address_line1", "address_line2"):
        if profile.get(key):
            lines.append(profile[key])
    city = ", ".join(part for part in (profile.get("city"), profile.get("postcode")) if part)
    if city:
        lines.append(city)
    if profile.get("country"):
        lines.append(profile["country"])
    if profile.get("email"):
        lines.append(profile["email"])
    if profile.get("phone"):
        lines.append(profile["phone"])
    if profile.get("tax_number"):
        lines.append(f"Tax number: {profile['tax_number']}")
    return lines


def _bill_to_lines(model: dict) -> list[str]:
    """The bill-to block: the name always, then the email and city on file,
    then the billing address when one is set."""
    customer = model["customer"]
    lines = [f"Bill to: {customer['name']}"]
    if customer.get("email"):
        lines.append(customer["email"])
    if customer.get("city"):
        lines.append(customer["city"])
    billing = model.get("billing") or {}
    for key in ("address_line1", "address_line2"):
        if billing.get(key):
            lines.append(billing[key])
    city = ", ".join(part for part in (billing.get("city"), billing.get("postcode")) if part)
    if city:
        lines.append(city)
    if billing.get("country"):
        lines.append(billing["country"])
    return lines


def _reference_lines(model: dict) -> list[str]:
    """Number, dates, and (for an invoice) the payment terms."""
    if model["kind"] == "estimate":
        return [f"{model['number']}, dated {model['posting_date']:%d %b %Y}, "
                f"valid until {model['valid_till']:%d %b %Y}."]
    if model.get("original_invoice") is not None:
        return [f"{model['number']} against {model['original_invoice']}, "
                f"dated {model['posting_date']:%d %b %Y}."]
    lines = [f"{model['number']}, dated {model['posting_date']:%d %b %Y}, "
             f"due {model['due_date']:%d %b %Y}."]
    lines.append("Payment terms: 30 days from the invoice date.")
    return lines


def _totals_lines(model: dict) -> list[str]:
    """Subtotal, discount, one row for each tax, total, and (for an invoice)
    paid and amount due. Each row carries its currency code, so a
    foreign-currency document reads in its own money."""
    currency = model["currency"]
    tax_currency = model["tax_currency"]
    lines = [f"Subtotal: {fmt(model['subtotal'], currency)} {currency}"]
    if model["discount"] is not None:
        lines.append(f"Discount: {fmt(model['discount'], currency)} {currency}")
    for item in model["taxes"]:
        base = fmt(item["base"], tax_currency)
        amount = fmt(item["amount"], tax_currency)
        if item.get("included"):
            shown = _rate_text(item.get("rate"))
            if shown is None:
                lines.append(f"Includes {item['name']} on {base}: {amount} {tax_currency}")
            else:
                lines.append(f"Includes {item['name']} {shown} % on {base}: {amount} {tax_currency}")
        else:
            lines.append(f"Tax {item['name']} on {base}: {amount} {tax_currency}")
    lines.append(f"Total: {fmt(model['total'], currency)} {currency}")
    if model["kind"] != "estimate":
        lines.append(f"Paid: {fmt(model['paid'], currency)} {currency}")
        lines.append(f"Amount due: {fmt(model['outstanding'], currency)} {currency}")
    return lines


def _block(pdf: _Document, lines: list[str], size: int = 10) -> None:
    pdf.set_font(FONT_FAMILY, "", size)
    for line in lines:
        pdf.multi_cell(w=0, h=5, text=line, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)


def _lines_table(pdf: _Document, model: dict) -> None:
    """No, item, quantity, unit, rate, amount: long names wrap in their cell,
    and a table past one page repeats its headings on each page."""
    currency = model["currency"]
    pdf.set_font(FONT_FAMILY, "", 9)
    width = pdf.w - pdf.l_margin - pdf.r_margin
    with pdf.table(col_widths=(1, 7, 2, 2, 3, 3), width=width, text_align="LEFT",
                   headings_style=FontFace(emphasis="")) as table:
        head = table.row()
        for title in ("No", "Item", "Qty", "Unit", "Rate", "Amount"):
            head.cell(title)
        for no, ln in enumerate(model["lines"], start=1):
            row = table.row()
            row.cell(str(no))
            row.cell(ln["item"])
            row.cell(fmt_qty(ln["quantity"]), align="R")
            row.cell(ln["unit"])
            row.cell(fmt_rate(ln["rate"], currency), align="R")
            row.cell(fmt(ln["amount"], currency), align="R")
    pdf.ln(2)


def _render(model: dict, template: str) -> tuple[bytes, dict]:
    """The model's PDF bytes and its render inputs. Pure: the same model
    gives the same bytes. An fpdf2 error becomes `pdf_render_failed`, with no
    owner text in it."""
    letter = (model["profile"].get("country") or "").strip().upper() == "US"
    try:
        pdf = _Document(orientation="P", unit="mm", format="Letter" if letter else "A4")
        pdf.set_margins(15, 15, 15)
        pdf.set_auto_page_break(True, margin=15)
        pdf.set_compression(True)
        pdf.set_creation_date(dt.datetime.combine(
            model["posting_date"], dt.time.min, tzinfo=dt.timezone.utc))
        pdf.set_title(f"{model['title']} {model['number']}")
        pdf.set_author(model["company_name"])
        pdf.alias_nb_pages("{nb}")
        pdf.add_font(FONT_FAMILY, "", str(FONT_PATH))
        pdf.add_page()
        pdf.set_font(FONT_FAMILY, "", 16)
        pdf.cell(w=0, h=10, text=model["title"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(2)
        _block(pdf, _profile_lines(model))
        _block(pdf, _bill_to_lines(model))
        _block(pdf, _reference_lines(model))
        _lines_table(pdf, model)
        _block(pdf, _totals_lines(model))
        _block(pdf, [f"Thank you, {model['company_name']}."])
        out = bytes(pdf.output())
    except Refusal:
        raise
    except Exception as exc:
        raise Refusal("The PDF could not be rendered; nothing was changed.",
                      "pdf_render_failed") from exc
    inputs = {"template": template, "fpdf2": _fpdf.__version__, "font": font_sha256(),
              "document": model_text(model)}
    return out, inputs


def _jsonable(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(val) for key, val in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(val) for val in value]
    return value


def model_text(model: dict) -> str:
    """The model as canonical JSON text: every figure exact, every date ISO,
    keys sorted, so the same model always gives the same text."""
    return json.dumps(_jsonable(model), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def render_invoice_pdf(model: dict) -> tuple[bytes, dict]:
    """An invoice's or credit note's PDF bytes and render inputs, pure of the
    books: the same model gives the same bytes."""
    return _render(model, INVOICE_TEMPLATE)


def render_estimate_pdf(model: dict) -> tuple[bytes, dict]:
    """A quote's PDF bytes and render inputs, pure of the books."""
    return _render(model, ESTIMATE_TEMPLATE)
