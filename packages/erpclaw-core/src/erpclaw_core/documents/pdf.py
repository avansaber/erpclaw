"""One document as a PDF.

The page set-up, metadata, font and footer match the sales document
renderer this hub replaces: with no logo set, the same inputs give the
same bytes. A logo, when the branding carries one, sits at the top right
of the first page and nothing else moves.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
from decimal import Decimal
from pathlib import Path

import fpdf as _fpdf
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.fonts import FontFace

from ..common import Refusal
from ..money import fmt, fmt_qty, fmt_rate, to_decimal
from .branding import Branding
from .model import DOCUMENT_MODEL, DocumentModel

FONT_PATH = Path(__file__).with_name("DejaVuSans.ttf")
FONT_FAMILY = "DejaVu"

RENDER_FAILED = "pdf_render_failed"

LOGO_MAX_W = 32.0
LOGO_MAX_H = 12.0

_FONT_SHA: str | None = None


def font_sha256() -> str:
    """The bundled font file's sha256, read once."""
    global _FONT_SHA
    if _FONT_SHA is None:
        _FONT_SHA = hashlib.sha256(FONT_PATH.read_bytes()).hexdigest()
    return _FONT_SHA


def _rate_text(stored: str | None) -> str | None:
    """A stored percent without trailing zeros ("20.00" -> "20"). None stays None."""
    if stored is None:
        return None
    text = stored.strip()
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def logo_size(px_w: int, px_h: int) -> tuple[float, float]:
    """The logo's size on the page in mm: scaled to fit 32 by 12 with its
    proportions kept."""
    if px_w <= 0 or px_h <= 0:
        raise ValueError("a logo has a positive width and height")
    box = LOGO_MAX_W / LOGO_MAX_H
    if px_w / px_h > box:
        width = LOGO_MAX_W
        return (width, width * px_h / px_w)
    height = LOGO_MAX_H
    return (height * px_w / px_h, height)


class _Document(FPDF):
    """One document: the footer counts pages ("Page 1 of 2")."""

    def footer(self) -> None:
        self.set_y(-15)
        self.set_font(FONT_FAMILY, "", 9)
        self.cell(w=0, h=10, text=f"Page {self.page_no()} of {{nb}}", align="C")


def _profile_lines(branding: Branding) -> list[str]:
    """The company block: the name always, then each profile field that is set."""
    profile = branding.profile
    lines = [branding.company_name]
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


def _party_lines(party) -> list[str]:
    """One party block: the label and name, then email, city and address."""
    lines = [f"{party.label}: {party.name}"]
    if party.email:
        lines.append(party.email)
    if party.city:
        lines.append(party.city)
    address = party.address
    if address is not None:
        if address.line1:
            lines.append(address.line1)
        if address.line2:
            lines.append(address.line2)
        city = ", ".join(part for part in (address.city, address.postcode) if part)
        if city:
            lines.append(city)
        if address.country:
            lines.append(address.country)
    return lines


def _reference_lines(model: DocumentModel) -> list[str]:
    """The reference lines and, after them, the terms line when one is set."""
    lines = list(model.references)
    if model.terms is not None:
        lines.append(model.terms)
    return lines


def _totals_lines(model: DocumentModel) -> list[str]:
    """Subtotal, discount, one row per tax, total, paid, given back and amount due."""
    money = model.money
    assert money is not None
    currency = model.currency
    tax_currency = money.tax_currency
    lines = [f"Subtotal: {fmt(to_decimal(money.subtotal), currency)} {currency}"]
    if money.discount is not None:
        lines.append(f"Discount: {fmt(to_decimal(money.discount), currency)} {currency}")
    for tax in money.taxes:
        base = fmt(to_decimal(tax.base), tax_currency)
        amount = fmt(to_decimal(tax.amount), tax_currency)
        if tax.included:
            shown = _rate_text(tax.rate)
            if shown is None:
                lines.append(f"Includes {tax.name} on {base}: {amount} {tax_currency}")
            else:
                lines.append(f"Includes {tax.name} {shown} % on {base}: {amount} {tax_currency}")
        else:
            lines.append(f"Tax {tax.name} on {base}: {amount} {tax_currency}")
    lines.append(f"Total: {fmt(to_decimal(money.total), currency)} {currency}")
    if money.paid is not None:
        lines.append(f"Paid: {fmt(to_decimal(money.paid), currency)} {currency}")
    if money.given_back is not None:
        lines.append(f"Given back: {fmt(to_decimal(money.given_back), currency)} {currency}")
    if money.due is not None:
        lines.append(f"Amount due: {fmt(to_decimal(money.due), currency)} {currency}")
    return lines


def _block(pdf: _Document, lines: list[str], size: int = 10) -> None:
    pdf.set_font(FONT_FAMILY, "", size)
    for line in lines:
        pdf.multi_cell(w=0, h=5, text=line, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)


def _lines_table(pdf: _Document, model: DocumentModel) -> None:
    """No, item, quantity, unit, rate, amount: long names wrap, headings repeat."""
    assert model.lines is not None
    currency = model.currency
    pdf.set_font(FONT_FAMILY, "", 9)
    width = pdf.w - pdf.l_margin - pdf.r_margin
    with pdf.table(
        col_widths=(1, 7, 2, 2, 3, 3),
        width=width,
        text_align="LEFT",
        headings_style=FontFace(emphasis=""),
    ) as table:
        head = table.row()
        for title in ("No", "Item", "Qty", "Unit", "Rate", "Amount"):
            head.cell(title)
        for number, item in enumerate(model.lines, start=1):
            row = table.row()
            row.cell(str(number))
            row.cell(item.item)
            row.cell(fmt_qty(to_decimal(item.quantity)), align="R")
            row.cell(item.unit)
            row.cell(fmt_rate(to_decimal(item.rate), currency), align="R")
            row.cell(fmt(to_decimal(item.amount), currency), align="R")
    pdf.ln(2)


def _named_table(pdf: _Document, model: DocumentModel) -> None:
    """A "No" column, then the declared columns; headings repeat on each page."""
    assert model.table is not None
    table = model.table
    pdf.set_font(FONT_FAMILY, "", 9)
    width = pdf.w - pdf.l_margin - pdf.r_margin
    col_widths = (1, *[column.width for column in table.columns])
    with pdf.table(
        col_widths=col_widths,
        width=width,
        text_align="LEFT",
        headings_style=FontFace(emphasis=""),
    ) as grid:
        head = grid.row()
        head.cell("No")
        for column in table.columns:
            head.cell(column.title)
        for number, row in enumerate(table.rows, start=1):
            cells = grid.row()
            cells.cell(str(number))
            for column in table.columns:
                value = row.get(column.key, "")
                if column.align == "right":
                    cells.cell(value, align="R")
                else:
                    cells.cell(value)
    pdf.ln(2)


def _draw_logo(pdf: _Document, branding: Branding) -> None:
    """The logo at the top right of the first page, inside the margins."""
    assert branding.logo is not None
    from PIL import Image

    with Image.open(io.BytesIO(branding.logo)) as picture:
        px_w, px_h = picture.size
    width, height = logo_size(px_w, px_h)
    pos_x = pdf.get_x()
    pos_y = pdf.get_y()
    try:
        pdf.image(
            io.BytesIO(branding.logo),
            x=pdf.w - pdf.r_margin - width,
            y=pdf.t_margin,
            w=width,
            h=height,
        )
    finally:
        pdf.set_xy(pos_x, pos_y)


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


def model_text(model: DocumentModel, branding: Branding) -> str:
    """The model as canonical JSON text with the model version, the company
    block and the logo's sha256, or "none": the same inputs always give the
    same text."""
    doc = {
        "version": DOCUMENT_MODEL,
        "model": model.model_dump(mode="python"),
        "company": {"name": branding.company_name, "profile": branding.profile},
        "logo": branding.logo_sha256 or "none",
    }
    return json.dumps(_jsonable(doc), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def pdf_name(model: DocumentModel) -> str:
    """The PDF's file name as the card shows it and the mail carries it."""
    return f"{model.file_word}-{model.number}.pdf"


def render_pdf(model: DocumentModel, branding: Branding) -> tuple[bytes, dict]:
    """The model's PDF bytes and its render inputs. Pure: the same model and
    branding give the same bytes, on every machine. An fpdf2 or image error
    becomes a render refusal (RENDER_FAILED), with no owner text in it."""
    try:
        pdf = _Document(
            orientation="P",
            unit="mm",
            format="Letter" if branding.paper == "Letter" else "A4",
        )
        pdf.set_margins(15, 15, 15)
        pdf.set_auto_page_break(True, margin=15)
        pdf.set_compression(True)
        pdf.set_creation_date(
            dt.datetime.combine(model.date, dt.time.min, tzinfo=dt.timezone.utc)
        )
        pdf.set_title(f"{model.title} {model.number}")
        pdf.set_author(branding.company_name)
        pdf.alias_nb_pages("{nb}")
        pdf.add_font(FONT_FAMILY, "", str(FONT_PATH))
        pdf.add_page()
        if branding.logo is not None:
            _draw_logo(pdf, branding)
        pdf.set_font(FONT_FAMILY, "", 16)
        pdf.cell(w=0, h=10, text=model.title, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(2)
        if model.mark is not None:
            pdf.set_font(FONT_FAMILY, "", 12)
            pdf.cell(w=0, h=8, text=model.mark, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(2)
        _block(pdf, _profile_lines(branding))
        for party in model.parties:
            _block(pdf, _party_lines(party))
        _block(pdf, _reference_lines(model))
        if model.lines:
            _lines_table(pdf, model)
        if model.table is not None:
            _named_table(pdf, model)
        if model.money is not None:
            _block(pdf, _totals_lines(model))
        if model.link is not None:
            pdf.set_font(FONT_FAMILY, "", 10)
            pdf.multi_cell(
                w=0,
                h=5,
                text=f"{model.link.label}: {model.link.url}.",
                link=model.link.url,
                new_x=XPos.LMARGIN,
                new_y=YPos.NEXT,
            )
            pdf.ln(2)
        if model.closing:
            _block(pdf, [f"Thank you, {branding.company_name}."])
        out = bytes(pdf.output())
    except Refusal:
        raise
    except Exception as exc:
        raise Refusal(
            "The PDF could not be rendered; nothing was changed.", RENDER_FAILED
        ) from exc
    inputs = {
        "template": model.template,
        "fpdf2": _fpdf.__version__,
        "font": font_sha256(),
        "document": model_text(model, branding),
    }
    return out, inputs
