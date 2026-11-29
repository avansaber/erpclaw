"""One invoice, credit note or estimate as a document, in text, self-contained html or PDF.

Totals follow Tryton (`invoice.py:866-877`: untaxed is the line sum, total is
untaxed plus tax; 5 at 40 plus 1 at 20 give untaxed 220.00 in
`scenario_invoice.rst:163-168`). Titles follow Odoo
(`report_invoice.xml:7-24`: Invoice, Draft Invoice, Cancelled Invoice, Credit
Note, Draft Credit Note, Cancelled Credit Note). This port uses exact decimal
text throughout and shows one row for each stored tax rate, so the lines plus
the tax equal the total; with no tax there is no tax row and no notice.

Every figure of an invoice or credit note, its tax rows included, is in the
document's own currency at that currency's scale, and the text and the html
name that currency once ("Amounts in EUR."): a foreign document never
reads as books money.

One document model feeds the text, the html and the PDF: the read
builds it from the books, and each renderer takes only it. The PDF layout
fields are ported from ERPNext's "Sales Invoice Classic" and Odoo's
`report_invoice_document`.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import os
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel, Shown
from erpclaw_core.db import metadata
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.plugins import call_service

from . import pdf as pdf_render

ZERO = Decimal("0")

# The sales plugin's no-tax notice, word for word (`NO_TAX_NOTICE` in sales'
# `__init__.py`, read only): a plugin never imports another plugin's package.
NO_TAX_NOTICE = "No tax calculated: no tax template is set. That is not a statement that no tax is owed."

PUBLIC_URL_ENV = "ERPCLAW_BOOKS_PUBLIC_URL"
PUBLIC_URL_DEFAULT = "http://127.0.0.1:8001"


def _table(name: str):
    """A sales table through core's shared metadata: a plugin never imports
    another plugin's package. Looked up late, so the import order of the
    plugins cannot matter."""
    return metadata.tables[name]


class InvoiceDocument(Input):
    invoice: str = Field(description="The invoice or credit note number.", max_length=30)
    format: Literal["text", "html", "pdf"] = Field(
        default="text",
        description="html only if the owner asked for a web page; pdf only if the owner asked for a PDF.")


class EstimateDocument(Input):
    estimate: str = Field(description="The quote number, e.g. EST-2026-00001.", max_length=30)
    format: Literal["text", "html", "pdf"] = Field(
        default="text",
        description="html only if the owner asked for a web page; pdf only if the owner asked for a PDF.")


def _q(currency: str, value) -> Decimal:
    out = quantize(to_decimal(value), currency)
    return quantize(ZERO, currency) if out == 0 else out


def _rate_text(stored: str | None) -> str | None:
    """A stored percent without trailing zeros ("20.00" -> "20", "6.50" -> "6.5"). None stays None."""
    if stored is None:
        return None
    s = stored.strip()
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def pdf_url(number: str) -> str:
    """The page link of a document's PDF: the books server renders it for a
    signed-in person with the read right. The model gets this link, never the
    bytes."""
    base = (os.environ.get(PUBLIC_URL_ENV) or PUBLIC_URL_DEFAULT).rstrip("/")
    return f"{base}/documents/{number}.pdf"


def pdf_name(kind: str, number: str) -> str:
    """The PDF's file name as the card shows it and the mail carries it."""
    word = {"invoice": "Invoice", "credit_note": "Credit-Note", "estimate": "Quote"}[kind]
    return f"{word}-{number}.pdf"


def render_invoice(*, title: str, company_name: str, customer_name: str, number: str,
                   posting_date: dt.date, due_date: dt.date | None,
                   original_invoice: str | None, lines: list[dict], subtotal: Decimal,
                   discount: Decimal | None, taxes: list[dict], tax_currency: str,
                   total: Decimal, paid: Decimal,
                   outstanding: Decimal, currency: str) -> str:
    """The document as text, pure of its stored rows: the same rows always give
    the same bytes. Sections: title, company block, customer block, number and
    dates, the currency every figure is in ("Amounts in {currency}."), lines,
    subtotal, discount when set, one row for each stored tax rate in the
    invoice currency (none when there is no tax), total, paid to date,
    outstanding, footer. An added tax reads "Tax {name} on {base} = {amount}.";
    an included one reads "Includes {name} {rate} % on {base}: {amount}."
    (without a percent for a fixed amount). Notes are omitted: invoices carry none."""
    parts = [f"{title}.", f"{company_name}.", f"Bill to: {customer_name}."]
    if original_invoice is not None:
        parts.append(f"{number} against {original_invoice}, dated {posting_date:%d %b %Y}.")
    elif due_date is not None:
        parts.append(f"{number}, dated {posting_date:%d %b %Y}, due {due_date:%d %b %Y}.")
    else:
        parts.append(f"{number}, dated {posting_date:%d %b %Y}.")
    parts.append(f"Amounts in {currency}.")
    for ln in lines:
        qty = fmt_qty(ln["quantity"])
        rate = fmt_rate(ln["rate"], currency)
        amount = fmt(ln["amount"], currency)
        parts.append(f"{qty} x {ln['item']} @ {rate} = {amount}.")
    parts.append(f"Subtotal {fmt(subtotal, currency)}.")
    if discount is not None:
        parts.append(f"Discount {fmt(discount, currency)}.")
    for item in taxes:
        if item.get("included"):
            shown = _rate_text(item.get("rate"))
            base = fmt(item["base"], tax_currency)
            amount = fmt(item["amount"], tax_currency)
            if shown is None:
                parts.append(f"Includes {item['name']} on {base}: {amount}.")
            else:
                parts.append(f"Includes {item['name']} {shown} % on {base}: {amount}.")
        else:
            parts.append(f"Tax {item['name']} on {fmt(item['base'], tax_currency)} = "
                         f"{fmt(item['amount'], tax_currency)}.")
    parts.append(f"Total {fmt(total, currency)}.")
    parts.append(f"Paid {fmt(paid, currency)}.")
    parts.append(f"Outstanding {fmt(outstanding, currency)}.")
    parts.append(f"Thank you, {company_name}.")
    return " ".join(parts)


def render_invoice_html(*, title: str, company_name: str, customer_name: str, number: str,
                        posting_date: dt.date, due_date: dt.date | None,
                        original_invoice: str | None, lines: list[dict], subtotal: Decimal,
                        discount: Decimal | None, taxes: list[dict], tax_currency: str,
                        total: Decimal, paid: Decimal,
                        outstanding: Decimal, currency: str) -> str:
    """The document as one self-contained html string, pure of its stored rows:
    the same rows always give the same bytes. No external file, no logo, no
    template choice. The currency every figure is in, named once ("Amounts in
    {currency}."). One row for each stored tax rate, none when there is no
    tax: an added tax as "Tax {name} on {base} = {amount}.", an included one
    as "Includes {name} {rate} % on {base}: {amount}." (without a percent for
    a fixed amount), one <p> per row."""
    esc = html.escape

    def _tax_row(item: dict) -> str:
        if item.get("included"):
            shown = _rate_text(item.get("rate"))
            base = esc(fmt(item["base"], tax_currency))
            amount = esc(fmt(item["amount"], tax_currency))
            name = esc(item["name"])
            if shown is None:
                return f"<p>Includes {name} on {base}: {amount}.</p>"
            return f"<p>Includes {name} {esc(shown)} % on {base}: {amount}.</p>"
        return (f"<p>Tax {esc(item['name'])} on {esc(fmt(item['base'], tax_currency))} = "
                f"{esc(fmt(item['amount'], tax_currency))}.</p>")

    if original_invoice is not None:
        ref = f"{esc(number)} against {esc(original_invoice)}, dated {posting_date:%d %b %Y}."
    elif due_date is not None:
        ref = f"{esc(number)}, dated {posting_date:%d %b %Y}, due {due_date:%d %b %Y}."
    else:
        ref = f"{esc(number)}, dated {posting_date:%d %b %Y}."
    rows = []
    for ln in lines:
        rows.append(f"<tr><td>{esc(fmt_qty(ln['quantity']))}</td><td>{esc(ln['item'])}</td>"
                    f"<td class=\"n\">{esc(fmt_rate(ln['rate'], currency))}</td>"
                    f"<td class=\"n\">{esc(fmt(ln['amount'], currency))}</td></tr>")
    body_rows = "".join(rows)
    discount_row = (f"<p>Discount {esc(fmt(discount, currency))}.</p>"
                    if discount is not None else "")
    tax_rows = "".join(_tax_row(item) for item in taxes)
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<title>{esc(title)} {esc(number)}</title>"
        "<style>body{font-family:sans-serif;max-width:40em;margin:2em}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.25em .5em}"
        "td.n,th.n{text-align:right}</style></head><body>"
        f"<h1>{esc(title)}</h1><p>{esc(company_name)}</p><p>Bill to: {esc(customer_name)}</p>"
        f"<p>{ref}</p><p>Amounts in {esc(currency)}.</p>"
        "<table><tr><th>Qty</th><th>Item</th><th class=\"n\">Rate</th>"
        "<th class=\"n\">Amount</th></tr>"
        f"{body_rows}</table>"
        f"<p>Subtotal {esc(fmt(subtotal, currency))}.</p>{discount_row}{tax_rows}"
        f"<p>Total {esc(fmt(total, currency))}.</p>"
        f"<p>Paid {esc(fmt(paid, currency))}.</p>"
        f"<p>Outstanding {esc(fmt(outstanding, currency))}.</p>"
        f"<p>Thank you, {esc(company_name)}.</p></body></html>"
    )


def render_estimate(*, title: str, company_name: str, customer_name: str, number: str,
                    posting_date: dt.date, valid_till: dt.date,
                    lines: list[dict], subtotal: Decimal,
                    total: Decimal, currency: str) -> str:
    """A quote as text, pure of its stored rows: the same rows always give the
    same bytes. Sections: title, company block, customer block, number with
    its date and last valid date, lines, subtotal, total, footer. A quote
    carries no tax and no payments, so it shows neither."""
    parts = [f"{title}.", f"{company_name}.", f"Bill to: {customer_name}.",
             f"{number}, dated {posting_date:%d %b %Y}, valid until {valid_till:%d %b %Y}."]
    for ln in lines:
        qty = fmt_qty(ln["quantity"])
        rate = fmt_rate(ln["rate"], currency)
        amount = fmt(ln["amount"], currency)
        parts.append(f"{qty} x {ln['item']} @ {rate} = {amount}.")
    parts.append(f"Subtotal {fmt(subtotal, currency)}.")
    parts.append(f"Total {fmt(total, currency)}.")
    parts.append(f"Thank you, {company_name}.")
    return " ".join(parts)


def render_estimate_html(*, title: str, company_name: str, customer_name: str, number: str,
                         posting_date: dt.date, valid_till: dt.date,
                         lines: list[dict], subtotal: Decimal,
                         total: Decimal, currency: str) -> str:
    """A quote as one self-contained html string, pure of its stored rows:
    the same rows always give the same bytes. No external file, no logo, no
    template choice."""
    esc = html.escape
    rows = []
    for ln in lines:
        rows.append(f"<tr><td>{esc(fmt_qty(ln['quantity']))}</td><td>{esc(ln['item'])}</td>"
                    f"<td class=\"n\">{esc(fmt_rate(ln['rate'], currency))}</td>"
                    f"<td class=\"n\">{esc(fmt(ln['amount'], currency))}</td></tr>")
    body_rows = "".join(rows)
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<title>{esc(title)} {esc(number)}</title>"
        "<style>body{font-family:sans-serif;max-width:40em;margin:2em}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.25em .5em}"
        "td.n,th.n{text-align:right}</style></head><body>"
        f"<h1>{esc(title)}</h1><p>{esc(company_name)}</p><p>Bill to: {esc(customer_name)}</p>"
        f"<p>{esc(number)}, dated {posting_date:%d %b %Y}, "
        f"valid until {valid_till:%d %b %Y}.</p>"
        "<table><tr><th>Qty</th><th>Item</th><th class=\"n\">Rate</th>"
        "<th class=\"n\">Amount</th></tr>"
        f"{body_rows}</table>"
        f"<p>Subtotal {esc(fmt(subtotal, currency))}.</p>"
        f"<p>Total {esc(fmt(total, currency))}.</p>"
        f"<p>Thank you, {esc(company_name)}.</p></body></html>"
    )


def _invoice_lines(ctx: Ctx, invoice_id: str) -> list[dict]:
    line = _table("sales_invoice_line")
    q = (select(line, m.item.c.name.label("item_name"), m.item.c.unit.label("item_unit"))
         .join(m.item, (m.item.c.company_id == line.c.company_id)
               & (m.item.c.id == line.c.item_id))
         .where(line.c.company_id == ctx.company_id,
                line.c.invoice_id == invoice_id)
         .order_by(line.c.line_no.asc().nulls_last(), line.c.id))
    out = []
    for r in ctx.conn.execute(q).mappings():
        out.append({"quantity": to_decimal(r["quantity"]), "item": r["item_name"],
                    "unit": r["item_unit"] or "unit",
                    "rate": to_decimal(r["rate"]), "amount": to_decimal(r["amount"])})
    return out


def _credit_lines(ctx: Ctx, credit_id: str) -> list[dict]:
    line = _table("sales_credit_note_line")
    q = (select(line, m.item.c.name.label("item_name"), m.item.c.unit.label("item_unit"))
         .join(m.item, (m.item.c.company_id == line.c.company_id)
               & (m.item.c.id == line.c.item_id))
         .where(line.c.company_id == ctx.company_id,
                line.c.credit_note_id == credit_id)
         .order_by(line.c.line_no, line.c.id))
    out = []
    for r in ctx.conn.execute(q).mappings():
        out.append({"quantity": to_decimal(r["quantity"]), "item": r["item_name"],
                    "unit": r["item_unit"] or "unit",
                    "rate": to_decimal(r["rate"]), "amount": to_decimal(r["amount"])})
    return out


def _paid_to_date(ctx: Ctx, invoice_id: str) -> Decimal:
    """Payments applied to the invoice and still standing."""
    alloc, pay = _table("sales_payment_allocation"), _table("sales_payment")
    rows = ctx.conn.execute(select(alloc.c.amount).join(
        pay, (pay.c.company_id == alloc.c.company_id)
        & (pay.c.id == alloc.c.payment_id)).where(
        alloc.c.company_id == ctx.company_id, alloc.c.invoice_id == invoice_id,
        pay.c.status == "submitted")).scalars().all()
    return _q(ctx.currency, sum((to_decimal(x) for x in rows), ZERO))


def _customer_name(ctx: Ctx, customer_id: str) -> str:
    return ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id)).scalar_one()


def _customer_row(ctx: Ctx, customer_id: str) -> dict:
    """The bill-to customer: its name, email and city on file."""
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id)).mappings().one()
    return {"name": row["name"], "email": row["email"], "city": row["city"]}


def company_profile(ctx: Ctx) -> dict:
    """The company's profile for the documents: each field as stored, None
    when the profile was never set (then the document shows the name only)."""
    row = dict(ctx.conn.execute(select(m.company).where(
        m.company.c.id == ctx.company_id)).mappings().one())
    return {column: row.get(column) for column in
            ("address_line1", "address_line2", "city", "postcode", "country", "email", "phone",
             "tax_number")}


def billing_address(ctx: Ctx, customer_id: str) -> dict | None:
    """The customer's billing address, None when none is set."""
    table = metadata.tables.get("sales_customer_address")
    if table is None:
        return None
    row = ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.customer_id == customer_id)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    return {column: row[column] for column in
            ("address_line1", "address_line2", "city", "postcode", "country")}


def _stored_taxes(ctx: Ctx, voucher_type: str, voucher_id: str) -> tuple[list[dict], str]:
    """One row per stored tax rate through `sales.invoice_tax`, in the invoice
    currency and ordered by name: a plugin never imports another plugin's
    package. Each row keeps whether the tax is included and its percent rate
    (null for a fixed amount). No rows means no taxes."""
    out = call_service(ctx, "sales_documents", "sales.invoice_tax",
                       {"voucher_type": voucher_type, "voucher_id": voucher_id})
    taxes = [{"name": item["name"], "base": to_decimal(item["base"]),
              "amount": to_decimal(item["amount"]),
              "included": bool(item.get("included", False)),
              "rate": item.get("rate")} for item in out["taxes"]]
    return taxes, out["currency"]


def get_invoice_model(ctx: Ctx, said: str) -> dict:
    """One invoice's or credit note's document model: every value the text,
    the html and the PDF render, figures exact, dates as dates. An unknown
    number refuses `invoice_unknown`."""
    number = said.strip().upper()
    inv_t, note_t = _table("sales_invoice"), _table("sales_credit_note")
    inv = ctx.conn.execute(select(inv_t).where(
        inv_t.c.company_id == ctx.company_id)).mappings().all()
    inv = next((dict(r) for r in inv if r["number"].upper() == number), None)
    note = None
    if inv is None:
        rows = ctx.conn.execute(select(note_t).where(
            note_t.c.company_id == ctx.company_id)).mappings().all()
        note = next((dict(r) for r in rows if r["number"].upper() == number), None)
    if inv is None and note is None:
        raise Refusal(f"I can't find invoice '{said.strip()}'.", "invoice_unknown")
    if inv is not None:
        currency = inv["currency"]
        lines = _invoice_lines(ctx, inv["id"])
        for line in lines:
            line["amount"] = _q(currency, line["amount"])
        subtotal = _q(currency, sum((ln["amount"] for ln in lines), ZERO))
        discount = (_q(currency, inv["discount_amount"])
                    if inv["discount_amount"] is not None else None)
        total = _q(currency, inv["total"])
        outstanding = _q(currency, inv["outstanding"])
        alloc, pay = _table("sales_payment_allocation"), _table("sales_payment")
        payments = ctx.conn.execute(select(alloc.c.amount).join(
            pay, (pay.c.company_id == alloc.c.company_id)
            & (pay.c.id == alloc.c.payment_id)).where(
            alloc.c.company_id == ctx.company_id, alloc.c.invoice_id == inv["id"],
            pay.c.status == "submitted")).scalars().all()
        paid = _q(currency, sum((to_decimal(x) for x in payments), ZERO))
        taxes, tax_currency = _stored_taxes(ctx, "sales_invoice", inv["id"])
        if inv["status"] == "draft":
            title = "Draft Invoice"
        elif inv["status"] == "cancelled":
            title = "Cancelled Invoice"
        else:
            title = "Invoice"
        return {"kind": "invoice", "title": title, "company_name": ctx.company_name,
                "profile": company_profile(ctx), "customer": _customer_row(ctx, inv["customer_id"]),
                "customer_name": _customer_name(ctx, inv["customer_id"]),
                "billing": billing_address(ctx, inv["customer_id"]),
                "number": inv["number"], "posting_date": inv["posting_date"],
                "due_date": inv["due_date"], "valid_till": None, "original_invoice": None,
                "lines": lines, "subtotal": subtotal, "discount": discount, "taxes": taxes,
                "tax_currency": tax_currency, "total": total, "paid": paid,
                "outstanding": outstanding, "currency": currency}
    assert note is not None
    currency = note["currency"]
    lines = _credit_lines(ctx, note["id"])
    for line in lines:
        line["amount"] = _q(currency, line["amount"])
    subtotal = _q(currency, sum((ln["amount"] for ln in lines), ZERO))
    total = _q(currency, note["total"])
    outstanding = _q(currency, ZERO)
    paid = total
    taxes, tax_currency = _stored_taxes(ctx, "sales_credit_note", note["id"])
    original = ctx.conn.execute(select(inv_t.c.number).where(
        inv_t.c.id == note["invoice_id"])).scalar_one()
    return {"kind": "credit_note", "title": "Credit Note", "company_name": ctx.company_name,
            "profile": company_profile(ctx), "customer": _customer_row(ctx, note["customer_id"]),
            "customer_name": _customer_name(ctx, note["customer_id"]),
            "billing": billing_address(ctx, note["customer_id"]),
            "number": note["number"], "posting_date": note["posting_date"],
            "due_date": None, "valid_till": None, "original_invoice": original,
            "lines": lines, "subtotal": subtotal, "discount": None, "taxes": taxes,
            "tax_currency": tax_currency, "total": total,
            "paid": paid, "outstanding": outstanding, "currency": currency}


def get_estimate_model(ctx: Ctx, said: str) -> dict:
    """One quote's document model through the `sales_quotes.get_estimate`
    read service. An unknown number refuses `estimate_unknown`, with the
    numbers as choices."""
    out = call_service(ctx, "sales_documents", "sales_quotes.get_estimate", {"estimate_id": said})
    currency = out["currency"]
    units = {r["id"]: r["unit"] for r in ctx.conn.execute(select(
        m.item.c.id, m.item.c.unit).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_([ln["item_id"] for ln in out["lines"]]))).mappings()}
    lines = [{"quantity": to_decimal(ln["quantity"]), "item": ln["item"],
              "unit": units.get(ln["item_id"]) or "unit",
              "rate": to_decimal(ln["rate"]), "amount": _q(currency, ln["amount"])}
             for ln in out["lines"]]
    subtotal = _q(currency, sum((ln["amount"] for ln in lines), ZERO))
    total = _q(currency, out["total"])
    return {"kind": "estimate", "title": "Quote", "company_name": ctx.company_name,
            "profile": company_profile(ctx), "customer": _customer_row(ctx, out["customer_id"]),
            "customer_name": out["customer"],
            "billing": billing_address(ctx, out["customer_id"]),
            "number": out["number"], "posting_date": dt.date.fromisoformat(out["posting_date"]),
            "due_date": None, "valid_till": dt.date.fromisoformat(out["valid_till"]),
            "original_invoice": None, "lines": lines, "subtotal": subtotal, "discount": None,
            "taxes": [], "tax_currency": ctx.currency, "total": total, "paid": None,
            "outstanding": None, "currency": currency}


def get_document_model(ctx: Ctx, said: str) -> dict:
    """One invoice's, credit note's or estimate's model by its number: the
    page route and the mail render through this. An invoice or credit note
    number refuses `invoice_unknown`; a quote number refuses
    `estimate_unknown`."""
    number = said.strip().upper()
    if number.startswith("EST-"):
        return get_estimate_model(ctx, said)
    try:
        return get_invoice_model(ctx, said)
    except Refusal as refusal:
        if refusal.code != "invoice_unknown":
            raise
        try:
            return get_estimate_model(ctx, said)
        except Refusal as estimate_refusal:
            if estimate_refusal.code != "estimate_unknown":
                raise
        raise refusal from None


_INVOICE_KEYS = ("title", "company_name", "customer_name", "number", "posting_date", "due_date",
                 "original_invoice", "lines", "subtotal", "discount", "taxes", "tax_currency", "total",
                 "paid", "outstanding", "currency")
_ESTIMATE_KEYS = ("title", "company_name", "customer_name", "number", "posting_date", "valid_till",
                  "lines", "subtotal", "total", "currency")


def get_invoice_document(ctx: Ctx, inp: InvoiceDocument) -> Result:
    model = get_invoice_model(ctx, inp.invoice)
    params = {key: model[key] for key in _INVOICE_KEYS}
    sh = Shown(model["currency"])
    if inp.format == "html":
        body = render_invoice_html(**params)
        total_text = sh.amount(params["total"], "total", params["number"])
        outstanding_text = sh.amount(params["outstanding"], "outstanding", params["number"])
        figures = [total_text, outstanding_text]
        text = (f"{params['title']} {params['number']} as HTML. Total {total_text} {sh.currency}, "
                f"outstanding {outstanding_text} {sh.currency}.")
        data = {"number": params["number"], "total": format(params["total"], "f"),
                "outstanding": format(params["outstanding"], "f"), "html": body}
        return Result(text, data, figures, sh.amounts)
    text = render_invoice(**params)
    total_text = sh.amount(params["total"], "total", params["number"])
    outstanding_text = sh.amount(params["outstanding"], "outstanding", params["number"])
    figures = [total_text, outstanding_text]
    data = {"number": params["number"], "total": format(params["total"], "f"),
            "outstanding": format(params["outstanding"], "f")}
    if inp.format == "pdf":
        link = pdf_url(params["number"])
        text = f"{text} PDF: {link}."
        data["pdf_url"] = link
    return Result(text, data, figures, sh.amounts)


def get_estimate_document(ctx: Ctx, inp: EstimateDocument) -> Result:
    model = get_estimate_model(ctx, inp.estimate)
    params = {key: model[key] for key in _ESTIMATE_KEYS}
    sh = Shown(model["currency"])
    if inp.format == "html":
        body = render_estimate_html(**params)
        total_text = sh.amount(params["total"], "total", params["number"])
        figures = [total_text]
        text = (f"{params['title']} {params['number']} as HTML. Total {total_text}, "
                f"valid until {params['valid_till']:%d %b %Y}.")
        data = {"number": params["number"], "total": format(params["total"], "f"),
                "valid_till": params["valid_till"].isoformat(), "html": body}
        return Result(text, data, figures, sh.amounts)
    text = render_estimate(**params)
    total_text = sh.amount(params["total"], "total", params["number"])
    figures = [total_text]
    data = {"number": params["number"], "total": format(params["total"], "f"),
            "valid_till": params["valid_till"].isoformat()}
    if inp.format == "pdf":
        link = pdf_url(params["number"])
        text = f"{text} PDF: {link}."
        data["pdf_url"] = link
    return Result(text, data, figures, sh.amounts)


CONTRACT = Contract(
    "get_invoice_document", "sales_documents", "read",
    "Show one invoice or credit note as a document, in text, self-contained html, or a PDF link.",
    InvoiceDocument, run=get_invoice_document, amounts=("total", "outstanding"))

ESTIMATE_CONTRACT = Contract(
    "get_estimate_document", "sales_documents", "read",
    "Show one quote as a document, in text, self-contained html, or a PDF link.",
    EstimateDocument, run=get_estimate_document, amounts=("total",))


class RenderPdfIn(ServiceModel):
    number: str


class RenderPdfOut(ServiceModel):
    kind: str
    number: str
    name: str
    media_type: str
    size: int
    sha256: str
    pdf: str
    template: str
    fpdf2: str
    font: str
    document: str


def render_pdf_fn(ctx: Ctx, inp: RenderPdfIn) -> dict:
    """One document's PDF by its number, for the mail that attaches it: the
    bytes as base64 text (only plain data crosses a service), with the name,
    size and sha256 the card shows and the render inputs the store keeps. An
    fpdf2 error refuses `pdf_render_failed`, with no owner text in it."""
    model = get_document_model(ctx, inp.number)
    if model["kind"] == "estimate":
        out, inputs = pdf_render.render_estimate_pdf(model)
    else:
        out, inputs = pdf_render.render_invoice_pdf(model)
    name = pdf_name(model["kind"], model["number"])
    return {"kind": model["kind"], "number": model["number"], "name": name,
            "media_type": "application/pdf", "size": len(out),
            "sha256": hashlib.sha256(out).hexdigest(), "pdf": base64.b64encode(out).decode("ascii"),
            "template": inputs["template"], "fpdf2": inputs["fpdf2"], "font": inputs["font"],
            "document": inputs["document"]}


RENDER_PDF = Service("render_pdf", "read", RenderPdfIn, RenderPdfOut, render_pdf_fn)
SERVICES = [RENDER_PDF]
