"""One invoice, credit note or estimate as a document, in text, self-contained html or PDF.

Totals: untaxed is the line sum and the total is untaxed plus tax (5 at 40
plus 1 at 20 give untaxed 220.00). Titles by kind and state: Invoice, Draft
Invoice, Cancelled Invoice, Credit Note, Draft Credit Note, Cancelled Credit
Note. The document uses exact decimal
text throughout and shows one row for each stored tax rate, so the lines plus
the tax equal the total; with no tax there is no tax row and no notice.

Every figure of an invoice or credit note, its tax rows included, is in the
document's own currency at that currency's scale, and the text and the html
name that currency once ("Amounts in EUR."): a foreign document never
reads as books money.

A credit note that was undone carries one line under its title, "Undone on
05 Nov 2026.", the date of its reversal posting; its figures stay as they
were. A credit note that stands carries none.

One document model feeds the text, the html and the PDF: the read builds
it from the books, maps it to the documents hub's model, and the hub renders
each form with the company's branding. The PDF layout shows the company and
customer blocks, the lines, the tax rows and the totals.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel, Shown
from erpclaw_core.documents import (Address, DocumentModel, Link, MoneyBlock, Party, PricedLine, TaxRow,
                                    branding, branding_from_dict, party_data, pdf_url)
from erpclaw_core.documents import render_html as hub_render_html
from erpclaw_core.documents import render_pdf as hub_render_pdf
from erpclaw_core.documents import render_text as hub_render_text
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.payment_link import link_for
from erpclaw_core.plugins import call_service

from . import pdf as pdf_render
from .document_models import CREDIT_NOTE_MODEL, ESTIMATE_MODEL, INVOICE_MODEL

ZERO = Decimal("0")

# The sales plugin's no-tax notice, word for word (`NO_TAX_NOTICE` in sales'
# `__init__.py`, read only): a plugin never imports another plugin's package.
NO_TAX_NOTICE = "No tax calculated: no tax template is set. That is not a statement that no tax is owed."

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


_PROVIDER_TITLES = {"stripe": "Stripe", "paypal": "PayPal"}


def _pay_link(ctx: Ctx, invoice_id: str | None) -> dict | None:
    """The invoice's confirmed pay link through the core slot, None when the
    invoice has none or the payments plugin fills nothing."""
    if invoice_id is None:
        return None
    return link_for(ctx, invoice_id)


def _confirmed_link(ctx: Ctx, stored: dict) -> dict | None:
    """The stored invoice's confirmed pay link, None for any other kind or
    when the slot gives none."""
    if stored.get("kind") != "invoice":
        return None
    return _pay_link(ctx, stored.get("id"))


def _model_link(ctx: Ctx, stored: dict) -> Link | None:
    """The hub model's link line for the stored invoice, None without a
    confirmed link. A credit note and a quote get none."""
    found = _confirmed_link(ctx, stored)
    if found is None or len(found["url"]) > 500:
        return None
    title = _PROVIDER_TITLES.get(found["provider"], found["provider"])
    return Link(label=f"Pay online ({title})", url=found["url"])


def _add_pay_link(ctx: Ctx, stored: dict, data: dict) -> None:
    """The read's `pay_link` (`provider` and `url`) when the slot gives the
    invoice a confirmed link. A credit note gets none, and an invoice with no
    link keeps today's data."""
    found = _confirmed_link(ctx, stored)
    if found is not None:
        data["pay_link"] = {"provider": found["provider"], "url": found["url"]}


PAY_LINK_NOTE = "payments.pay_link_note"


def _pay_link_note(ctx: Ctx, stored: dict) -> str:
    """The payments plugin's words for the invoice's paid pay link whose posting the owner undid, for the owner
    beside the document, never in it; empty for any other kind, with no such link, or with payments off."""
    if stored.get("kind") != "invoice":
        return ""
    try:
        out = call_service(ctx, "sales_documents", PAY_LINK_NOTE, {"invoice": stored["number"]})
    except Refusal as refusal:
        if refusal.code != "plugin_not_enabled":
            raise
        return ""
    return out.get("words") or ""


def _with_note(ctx: Ctx, stored: dict, text: str, data: dict) -> str:
    """The read's text and data with the pay link's words, when the invoice has them."""
    note = _pay_link_note(ctx, stored)
    if not note:
        return text
    data["pay_link_note"] = note
    return f"{text} {note}"


# The word each kind's PDF file name starts with.
_FILE_WORDS = {"invoice": "Invoice", "credit_note": "Credit-Note", "estimate": "Quote"}


def pdf_name(kind: str, number: str) -> str:
    """The PDF's file name as the card shows it and the mail carries it."""
    return f"{_FILE_WORDS[kind]}-{number}.pdf"


def _hub_lines(lines: list[dict]) -> list[PricedLine]:
    out = []
    for ln in lines:
        out.append(PricedLine(item=ln["item"], quantity=format(to_decimal(ln["quantity"]), "f"),
                              unit=ln.get("unit") or "unit", rate=format(to_decimal(ln["rate"]), "f"),
                              amount=format(to_decimal(ln["amount"]), "f")))
    return out


def _hub_taxes(taxes: list[dict]) -> list[TaxRow]:
    return [TaxRow(name=item["name"], base=format(to_decimal(item["base"]), "f"),
                   amount=format(to_decimal(item["amount"]), "f"),
                   included=bool(item.get("included")), rate=item.get("rate"))
            for item in taxes]


def _set(value: str | None) -> str | None:
    """A stored text as the hub takes it: an empty one is not set."""
    return value or None


def _invoice_reference(number: str, posting_date: dt.date, due_date: dt.date | None,
                       original_invoice: str | None) -> str:
    if original_invoice is not None:
        return f"{number} against {original_invoice}, dated {posting_date:%d %b %Y}."
    if due_date is not None:
        return f"{number}, dated {posting_date:%d %b %Y}, due {due_date:%d %b %Y}."
    return f"{number}, dated {posting_date:%d %b %Y}."


def terms_line(posting_date: dt.date, due_date: dt.date | None, opening: bool = False) -> str | None:
    """An invoice's payment terms from its own dates: the days are the due
    date less the posting date. Zero days are due on the invoice date; one
    day reads in the singular. An opening invoice carries no terms line (its
    due date may be before its date), nor does an invoice with no due date
    or a due date before its date."""
    if opening or due_date is None:
        return None
    days = (due_date - posting_date).days
    if days < 0:
        return None
    if days == 0:
        return "Payment due on the invoice date."
    if days == 1:
        return "Payment terms: 1 day from the invoice date."
    return f"Payment terms: {days} days from the invoice date."


def _keyword_model(kind: str, customer_name: str, **fields) -> DocumentModel:
    """The hub model of the renderers' keyword arguments: the customer by name
    only, with no billing address."""
    return to_document_model({"kind": kind, "customer": {"name": customer_name}, "billing": None,
                              **fields})


def render_invoice(*, title: str, company_name: str, customer_name: str, number: str,
                   posting_date: dt.date, due_date: dt.date | None,
                   original_invoice: str | None, lines: list[dict], subtotal: Decimal,
                   discount: Decimal | None, taxes: list[dict], tax_currency: str,
                   total: Decimal, paid: Decimal,
                   outstanding: Decimal, currency: str, given_back: Decimal | None = None) -> str:
    """The invoice or credit note as text through the hub: the same rows
    always give the same bytes."""
    model = _keyword_model("invoice" if original_invoice is None else "credit_note", customer_name,
                           title=title, number=number, posting_date=posting_date, due_date=due_date,
                           original_invoice=original_invoice, lines=lines, subtotal=subtotal,
                           discount=discount, taxes=taxes, tax_currency=tax_currency, total=total,
                           paid=paid, given_back=given_back, outstanding=outstanding, currency=currency)
    return hub_render_text(model, branding_from_dict(company_name, {}))


def render_invoice_html(*, title: str, company_name: str, customer_name: str, number: str,
                        posting_date: dt.date, due_date: dt.date | None,
                        original_invoice: str | None, lines: list[dict], subtotal: Decimal,
                        discount: Decimal | None, taxes: list[dict], tax_currency: str,
                        total: Decimal, paid: Decimal,
                        outstanding: Decimal, currency: str, given_back: Decimal | None = None) -> str:
    """The invoice or credit note as one self-contained page through the hub."""
    model = _keyword_model("invoice" if original_invoice is None else "credit_note", customer_name,
                           title=title, number=number, posting_date=posting_date, due_date=due_date,
                           original_invoice=original_invoice, lines=lines, subtotal=subtotal,
                           discount=discount, taxes=taxes, tax_currency=tax_currency, total=total,
                           paid=paid, given_back=given_back, outstanding=outstanding, currency=currency)
    return hub_render_html(model, branding_from_dict(company_name, {}))


def render_estimate(*, title: str, company_name: str, customer_name: str, number: str,
                    posting_date: dt.date, valid_till: dt.date,
                    lines: list[dict], subtotal: Decimal,
                    total: Decimal, currency: str) -> str:
    """A quote as text through the hub."""
    model = _keyword_model("estimate", customer_name, title=title, number=number,
                           posting_date=posting_date, valid_till=valid_till, lines=lines,
                           subtotal=subtotal, tax_currency=currency, total=total, currency=currency)
    return hub_render_text(model, branding_from_dict(company_name, {}))


def render_estimate_html(*, title: str, company_name: str, customer_name: str, number: str,
                         posting_date: dt.date, valid_till: dt.date,
                         lines: list[dict], subtotal: Decimal,
                         total: Decimal, currency: str) -> str:
    """A quote as one self-contained page through the hub."""
    model = _keyword_model("estimate", customer_name, title=title, number=number,
                           posting_date=posting_date, valid_till=valid_till, lines=lines,
                           subtotal=subtotal, tax_currency=currency, total=total, currency=currency)
    return hub_render_html(model, branding_from_dict(company_name, {}))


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


def _address_dict(billing: dict | None) -> dict | None:
    return dict(billing) if billing is not None else None


def billing_address(ctx: Ctx, customer_id: str) -> dict | None:
    """The customer's billing address through the sales read, None when none is set."""
    out = call_service(ctx, "sales_documents", "sales.estimate_billing", {"customer_id": customer_id})
    return _address_dict(out["billing"])


def _lines_from(payload: dict) -> list[dict]:
    return [{"quantity": to_decimal(ln["quantity"]), "item": ln["item"], "unit": ln["unit"],
             "rate": to_decimal(ln["rate"]), "amount": to_decimal(ln["amount"])}
            for ln in payload["lines"]]


def get_invoice_model(ctx: Ctx, said: str) -> dict:
    """One invoice's or credit note's document model: every value the text,
    the html and the PDF render, figures exact, dates as dates. An unknown
    number refuses `invoice_unknown` with the fitting documents as choices,
    or the ten newest by date then number, each labelled as an invoice or a
    credit note with its number, customer and total."""
    invoice = call_service(ctx, "sales_documents", "sales.invoice_document", {"number": said})
    note = None
    if not invoice["found"]:
        note = call_service(ctx, "sales_documents", "sales.credit_note_document", {"number": said})
    if not invoice["found"] and not note["found"]:
        documents = ([{**row, "_kind": "invoice"} for row in invoice["choices"]]
                     + [{**row, "_kind": "credit_note"} for row in note["choices"]])
        tail = [row for row in documents
                if row["number"] in (invoice["tail_numbers"] if row["_kind"] == "invoice"
                                     else note["tail_numbers"])]
        if len(tail) == 1:
            found = tail[0]
            if found["_kind"] == "invoice":
                invoice = call_service(ctx, "sales_documents", "sales.invoice_document",
                                       {"number": found["number"]})
            else:
                note = call_service(ctx, "sales_documents", "sales.credit_note_document",
                                    {"number": found["number"]})
        else:
            if not documents:
                raise Refusal(f"I can't find invoice '{said.strip()}'. "
                              "The books have no invoices or credit notes.",
                              "invoice_unknown", field="invoice")
            if tail:
                chosen = sorted(tail, key=lambda row: (row["posting_date"], row["number"]), reverse=True)
            else:
                chosen = sorted(documents, key=lambda row: (row["posting_date"], row["number"]),
                                reverse=True)[:10]
            names = {r["id"]: r["name"] for r in ctx.conn.execute(select(
                m.party.c.id, m.party.c.name).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.id.in_([row["customer_id"] for row in chosen]))).mappings()}
            choices = []
            for row in chosen:
                word = "Credit note" if row["_kind"] == "credit_note" else "Invoice"
                label = (f"{word} {row['number']} ({names.get(row['customer_id'], '')}, "
                         f"{fmt(to_decimal(row['total']), row['currency'])} {row['currency']})")
                choices.append({"label": label, "ref": {"invoice": row["number"]}})
            raise Refusal(f"I can't find invoice '{said.strip()}'.", "invoice_unknown",
                          options=[row["number"] for row in chosen], field="invoice", choices=choices)
    if invoice["found"]:
        currency = invoice["currency"]
        lines = _lines_from(invoice)
        for line in lines:
            line["amount"] = _q(currency, line["amount"])
        subtotal = _q(currency, sum((ln["amount"] for ln in lines), ZERO))
        discount = (_q(currency, invoice["discount_amount"])
                    if invoice["discount_amount"] is not None else None)
        taxes, tax_currency = _stored_taxes(ctx, "sales_invoice", invoice["id"])
        if invoice["status"] == "draft":
            title = "Draft Invoice"
        elif invoice["status"] == "cancelled":
            title = "Cancelled Invoice"
        else:
            title = "Invoice"
        return {"kind": "invoice", "title": title, "company_name": ctx.company_name,
                "profile": company_profile(ctx), "customer": _customer_row(ctx, invoice["customer_id"]),
                "customer_name": _customer_name(ctx, invoice["customer_id"]),
                "billing": _address_dict(invoice["billing"]), "id": invoice["id"],
                "number": invoice["number"],
                "posting_date": dt.date.fromisoformat(invoice["posting_date"]),
                "due_date": dt.date.fromisoformat(invoice["due_date"]) if invoice["due_date"] else None,
                "issued": dt.date.fromisoformat(invoice["issued"]) if invoice.get("issued") else None,
                "valid_till": None, "original_invoice": None, "order": invoice["order"],
                "opening": invoice["opening"], "lines": lines, "subtotal": subtotal,
                "discount": discount, "taxes": taxes, "tax_currency": tax_currency,
                "total": _q(currency, invoice["total"]), "paid": _q(currency, invoice["paid"]),
                "given_back": (_q(currency, invoice["given_back"])
                               if to_decimal(invoice["given_back"] or "0") != 0 else None),
                "outstanding": _q(currency, invoice["outstanding"]), "currency": currency}
    assert note is not None
    currency = note["currency"]
    lines = _lines_from(note)
    for line in lines:
        line["amount"] = _q(currency, line["amount"])
    subtotal = _q(currency, sum((ln["amount"] for ln in lines), ZERO))
    total = _q(currency, note["total"])
    taxes, tax_currency = _stored_taxes(ctx, "sales_credit_note", note["id"])
    return {"kind": "credit_note", "title": "Credit Note", "company_name": ctx.company_name,
            "profile": company_profile(ctx), "customer": _customer_row(ctx, note["customer_id"]),
            "customer_name": _customer_name(ctx, note["customer_id"]),
            "billing": _address_dict(note["billing"]), "id": note["id"],
            "number": note["number"], "posting_date": dt.date.fromisoformat(note["posting_date"]),
            "due_date": None, "valid_till": None, "original_invoice": note["original_invoice"],
            "undone_on": dt.date.fromisoformat(note["undone_on"]) if note["undone_on"] else None,
            "lines": lines, "subtotal": subtotal, "discount": None, "taxes": taxes,
            "tax_currency": tax_currency, "total": total, "paid": total, "given_back": None,
            "outstanding": _q(currency, ZERO), "currency": currency}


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
    words = call_service(ctx, "sales_documents", "sales.tax_words", {
        "customer_id": out["customer_id"],
        "lines": [{"item_id": ln["item_id"], "rate": ln["rate"], "listed": ln.get("listed")}
                  for ln in out["lines"]]})["words"]
    return {"kind": "estimate", "title": "Quote", "company_name": ctx.company_name, "tax_words": words,
            "profile": company_profile(ctx), "customer": _customer_row(ctx, out["customer_id"]),
            "customer_name": out["customer"],
            "billing": _address_dict(call_service(ctx, "sales_documents", "sales.estimate_billing",
                                               {"customer_id": out["customer_id"]})["billing"]),
            "number": out["number"], "posting_date": dt.date.fromisoformat(out["posting_date"]),
            "due_date": None, "valid_till": dt.date.fromisoformat(out["valid_till"]),
            "original_invoice": None, "lines": lines, "subtotal": subtotal, "discount": None,
            "taxes": [], "tax_currency": ctx.currency, "total": total, "paid": None,
            "outstanding": None, "currency": currency}


def to_document_model(data: dict, link: Link | None = None) -> DocumentModel:
    """The stored dict as the hub model: its kind, title, number, date, parties,
    references, lines and money, and an undone credit note's line under the
    title. The company stays out; the branding carries it.
    The caller gives the pay-link line, if the invoice has one shown."""
    kind = data["kind"]
    template = pdf_render.ESTIMATE_TEMPLATE if kind == "estimate" else pdf_render.INVOICE_TEMPLATE
    customer = data["customer"]
    billing = data.get("billing")
    if billing is None:
        address = None
    else:
        address = Address(line1=_set(billing.get("address_line1")),
                          line2=_set(billing.get("address_line2")), city=_set(billing.get("city")),
                          postcode=_set(billing.get("postcode")), country=_set(billing.get("country")))
    party = Party(label="Bill to", name=customer["name"], email=_set(customer.get("email")),
                  city=_set(customer.get("city")), address=address)
    if kind == "estimate":
        references = [f"{data['number']}, dated {data['posting_date']:%d %b %Y}, "
                      f"valid until {data['valid_till']:%d %b %Y}.", *data.get("tax_words", [])]
    else:
        references = [_invoice_reference(data["number"], data["posting_date"], data["due_date"],
                                         data["original_invoice"])]
        if data.get("issued") is not None:
            references.append(f"Issued {data['issued']:%d %b %Y}.")
        if data.get("order") is not None:
            references.append(f"Order {data['order']}.")
    terms = (terms_line(data["posting_date"], data["due_date"], bool(data.get("opening", False)))
             if kind == "invoice" else None)
    undone_on = data.get("undone_on")
    mark = f"Undone on {undone_on:%d %b %Y}." if undone_on is not None else None
    lines = _hub_lines(data["lines"])
    if kind == "estimate":
        money = MoneyBlock(subtotal=format(to_decimal(data["subtotal"]), "f"), taxes=[],
                           tax_currency=data["tax_currency"], total=format(to_decimal(data["total"]), "f"))
    else:
        money = MoneyBlock(subtotal=format(to_decimal(data["subtotal"]), "f"),
                           discount=(format(to_decimal(data["discount"]), "f")
                                     if data["discount"] is not None else None),
                           taxes=_hub_taxes(data["taxes"]), tax_currency=data["tax_currency"],
                           total=format(to_decimal(data["total"]), "f"),
                           paid=format(to_decimal(data["paid"]), "f"),
                           given_back=(format(to_decimal(data["given_back"]), "f")
                                       if data.get("given_back") is not None else None),
                           due=format(to_decimal(data["outstanding"]), "f"))
    return DocumentModel(kind=kind, template=template, title=data["title"], number=data["number"],
                         date=data["posting_date"], currency=data["currency"], file_word=_FILE_WORDS[kind],
                         mark=mark, parties=[party], references=references, terms=terms,
                         currency_line=kind in ("invoice", "credit_note"), lines=lines,
                         money=money, link=link, closing=True)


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
                 "paid", "given_back", "outstanding", "currency")
_ESTIMATE_KEYS = ("title", "company_name", "customer_name", "number", "posting_date", "valid_till",
                  "lines", "subtotal", "total", "currency")


def _invoice_figures(sh: Shown, stored: dict) -> tuple[list[str], str]:
    """The figures of an invoice's answer, recorded in the order of the text: total, paid (an invoice
    only), given back (only when the page shows the row), outstanding. The second value is the words
    the html summary adds between total and outstanding."""
    number = stored["number"]
    figures = [sh.amount(stored["total"], "total", number)]
    words = ""
    if stored.get("paid") is not None:
        paid_text = sh.amount(stored["paid"], "paid", number)
        figures.append(paid_text)
        words += f"paid {paid_text} {sh.currency}, "
    if stored.get("given_back") is not None:
        back_text = sh.amount(stored["given_back"], "given_back", number)
        figures.append(back_text)
        words += f"given back {back_text} {sh.currency}, "
    figures.append(sh.amount(stored["outstanding"], "outstanding", number))
    return figures, words


def get_invoice_document(ctx: Ctx, inp: InvoiceDocument) -> Result:
    stored = get_invoice_model(ctx, inp.invoice)
    model = to_document_model(stored, link=_model_link(ctx, stored))
    brand = branding(ctx)
    sh = Shown(stored["currency"])
    parties = party_data(model)
    due_date = stored["due_date"].isoformat() if stored["due_date"] is not None else None
    if inp.format == "html":
        body = hub_render_html(model, brand)
        figures, paid_words = _invoice_figures(sh, stored)
        total_text, outstanding_text = figures[0], figures[-1]
        text = (f"{stored['title']} {stored['number']} as HTML. Total {total_text} {sh.currency}, "
                f"{paid_words}outstanding {outstanding_text} {sh.currency}.")
        data = {"number": stored["number"], "total": format(stored["total"], "f"),
                "outstanding": format(stored["outstanding"], "f"), "due_date": due_date,
                "parties": parties, "html": body}
        _add_pay_link(ctx, stored, data)
        return Result(_with_note(ctx, stored, text, data), data, figures, sh.amounts)
    text = hub_render_text(model, brand)
    figures, _ = _invoice_figures(sh, stored)
    data = {"number": stored["number"], "total": format(stored["total"], "f"),
            "outstanding": format(stored["outstanding"], "f"), "due_date": due_date, "parties": parties}
    _add_pay_link(ctx, stored, data)
    if inp.format == "pdf":
        link = pdf_url(stored["number"])
        text = f"{text} PDF: {link}."
        data["pdf_url"] = link
    return Result(_with_note(ctx, stored, text, data), data, figures, sh.amounts)


def get_estimate_document(ctx: Ctx, inp: EstimateDocument) -> Result:
    stored = get_estimate_model(ctx, inp.estimate)
    model = to_document_model(stored)
    brand = branding(ctx)
    sh = Shown(stored["currency"])
    parties = party_data(model)
    if inp.format == "html":
        body = hub_render_html(model, brand)
        total_text = sh.amount(stored["total"], "total", stored["number"])
        figures = [total_text]
        text = (f"{stored['title']} {stored['number']} as HTML. Total {total_text}, "
                f"valid until {stored['valid_till']:%d %b %Y}.")
        data = {"number": stored["number"], "total": format(stored["total"], "f"),
                "valid_till": stored["valid_till"].isoformat(), "parties": parties, "html": body}
        if stored["tax_words"]:
            data["tax_words"] = stored["tax_words"]
        return Result(text, data, figures, sh.amounts)
    text = hub_render_text(model, brand)
    total_text = sh.amount(stored["total"], "total", stored["number"])
    figures = [total_text]
    data = {"number": stored["number"], "total": format(stored["total"], "f"),
            "valid_till": stored["valid_till"].isoformat(), "parties": parties}
    if stored["tax_words"]:
        data["tax_words"] = stored["tax_words"]
    if inp.format == "pdf":
        link = pdf_url(stored["number"])
        text = f"{text} PDF: {link}."
        data["pdf_url"] = link
    return Result(text, data, figures, sh.amounts)


CONTRACT = Contract(
    "get_invoice_document", "sales_documents", "read",
    "Show one invoice or credit note as a document, in text, self-contained html, or a PDF link.",
    InvoiceDocument, run=get_invoice_document, amounts=("total", "paid", "given_back", "outstanding"))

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
    stored = get_document_model(ctx, inp.number)
    model = to_document_model(stored, link=_model_link(ctx, stored))
    out, inputs = hub_render_pdf(model, branding(ctx))
    name = pdf_name(model.kind, model.number)
    return {"kind": model.kind, "number": model.number, "name": name,
            "media_type": "application/pdf", "size": len(out),
            "sha256": hashlib.sha256(out).hexdigest(), "pdf": base64.b64encode(out).decode("ascii"),
            "template": inputs["template"], "fpdf2": inputs["fpdf2"], "font": inputs["font"],
            "document": inputs["document"]}


RENDER_PDF = Service("render_pdf", "read", RenderPdfIn, RenderPdfOut, render_pdf_fn)
SERVICES = [RENDER_PDF, INVOICE_MODEL, CREDIT_NOTE_MODEL, ESTIMATE_MODEL]
