"""A sales order and a delivery as documents, in text, self-contained html or PDF.

The order confirmation shows one revision of the order: the live one from
the order row, an older one from the header its change saved and the lines
of that revision. An order carries no tax line, so its money block is the
net, the discount when the order has one, and the total. The delivery note
shows the goods and their quantities against the order, with no money
(the products, the quantities and the source document).

Both read through the sales plugin's declared document reads and render
through the documents hub. Each is a declared document with its own model
service, so the hub serves its PDF by number and does not change.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Service, Shown
from erpclaw_core.documents import (Address, DocumentModel, MoneyBlock, Party, Table, TableColumn, branding,
                                    party_data, pdf_url, render_html, render_text)
from erpclaw_core.money import fmt_qty, fmt_rate, to_decimal

from .document_models import DocumentNumber
from erpclaw_core.plugins import call_service

from .documents import _customer_row, _hub_lines, _q, _set

ZERO = Decimal("0")
ORDER_TEMPLATE = "sales-order-pdf/1"
DELIVERY_TEMPLATE = "delivery-note-pdf/1"
_ADDRESS = ("address_line1", "address_line2", "city", "postcode", "country")


def address_text(row: dict | None) -> str | None:
    """An address as one text: line 1, line 2 when set, city, postcode,
    country, joined by ', '. None for no address."""
    if row is None:
        return None
    return ", ".join(row[column] for column in _ADDRESS if row.get(column)) or None


def _hub_address(row: dict | None) -> Address | None:
    if row is None:
        return None
    return Address(line1=_set(row["address_line1"]), line2=_set(row["address_line2"]),
                   city=_set(row["city"]), postcode=_set(row["postcode"]), country=_set(row["country"]))


def order_data(ctx: Ctx, payload: dict) -> dict:
    """One revision of an order as stored, from the sales read: every value its document shows,
    figures exact, dates as dates."""
    return {"number": payload["number"], "status": payload["status"], "revision": payload["revision"],
            "posting_date": dt.date.fromisoformat(payload["posting_date"]),
            "delivery_date": dt.date.fromisoformat(payload["delivery_date"]),
            "currency": payload["currency"], "customer": _customer_row(ctx, payload["customer_id"]),
            "billing": payload["billing"], "ship_to": payload["ship_to"],
            "lines": [{"line": ln["line"], "item": ln["item"], "unit": ln["unit"],
                       "quantity": to_decimal(ln["quantity"]), "rate": to_decimal(ln["rate"]),
                       "amount": to_decimal(ln["amount"])} for ln in payload["lines"]],
            "tax_words": list(payload.get("tax_words") or []),
            "net": to_decimal(payload["net"]),
            "discount": to_decimal(payload["discount"]) if payload["discount"] is not None else None,
            "total": to_decimal(payload["total"])}


def _ship_party(customer: dict, ship_to: dict | None) -> list[Party]:
    """The "Ship to" party when the order names a ship-to row, else none."""
    if ship_to is None:
        return []
    return [Party(label="Ship to", name=customer["name"], address=_hub_address(ship_to))]


def order_document_model(data: dict) -> DocumentModel:
    """The order's stored dict as the hub model: a cancelled order is marked,
    the money block has no taxes, no paid and no due."""
    customer = data["customer"]
    bill = Party(label="Bill to", name=customer["name"], email=_set(customer["email"]),
                 city=_set(customer["city"]), address=_hub_address(data["billing"]))
    discount = data["discount"]
    money = MoneyBlock(subtotal=format(data["net"], "f"),
                       discount=format(discount, "f") if discount is not None else None,
                       taxes=[], tax_currency=data["currency"], total=format(data["total"], "f"))
    references = [f"{data['number']}, dated {data['posting_date']:%d %b %Y}, revision {data['revision']}.",
                  f"Deliver by {data['delivery_date']:%d %b %Y}.", *data.get("tax_words", [])]
    return DocumentModel(kind="sales_order", template=ORDER_TEMPLATE, title="Sales Order",
                         number=data["number"], date=data["posting_date"], currency=data["currency"],
                         file_word="Sales-Order", mark="Cancelled" if data["status"] == "cancelled" else None,
                         parties=[bill, *_ship_party(customer, data["ship_to"])], references=references,
                         currency_line=True, lines=_hub_lines(data["lines"]), money=money)


def delivery_data(ctx: Ctx, payload: dict) -> dict:
    """One delivery as stored, from the sales read: its order, its customer and the order's
    ship-to row, and one line for each delivery line in the order's line order."""
    lines = []
    for ln in payload["lines"]:
        line = {"line": ln["line"], "item": ln["item"], "quantity": ln["quantity"]}
        if ln["returned"] is not None:
            line["returned"] = ln["returned"]
        lines.append(line)
    return {"number": payload["number"],
            "posting_date": dt.date.fromisoformat(payload["posting_date"]),
            "order": payload["order"], "currency": payload["currency"],
            "customer": _customer_row(ctx, payload["customer_id"]),
            "billing": payload["billing"], "ship_to": payload["ship_to"], "lines": lines}


def delivery_document_model(data: dict) -> DocumentModel:
    """The delivery's stored dict as the hub model: a table of item and
    quantity, with a returned column when any line was taken back, no money."""
    customer = data["customer"]
    party = Party(label="Customer", name=customer["name"], address=_hub_address(data["billing"]))
    columns = [TableColumn(key="item", title="Item", width=7),
               TableColumn(key="quantity", title="Quantity", width=2, align="right")]
    if any("returned" in ln for ln in data["lines"]):
        columns.append(TableColumn(key="returned", title="Returned", width=2, align="right"))
    rows = []
    for ln in data["lines"]:
        row = {"item": ln["item"], "quantity": ln["quantity"]}
        if "returned" in ln:
            row["returned"] = ln["returned"]
        elif len(columns) > 2:
            row["returned"] = "0"
        rows.append(row)
    table = Table(columns=columns, rows=rows)
    reference = f"{data['number']}, dated {data['posting_date']:%d %b %Y}, for order {data['order']}."
    return DocumentModel(kind="delivery_note", template=DELIVERY_TEMPLATE, title="Delivery Note",
                         number=data["number"], date=data["posting_date"], currency=data["currency"],
                         file_word="Delivery-Note", parties=[party, *_ship_party(customer, data["ship_to"])],
                         references=[reference], currency_line=False, table=table)


class SalesOrderDocument(Input):
    order: str = Field(description="The sales order number, e.g. SO-2026-00001.", max_length=30)
    revision: int | None = Field(
        default=None, description="Only if the owner asked for an older revision; otherwise the live one.")
    format: Literal["text", "html", "pdf"] = Field(
        default="text",
        description="html only if the owner asked for a web page; pdf only if the owner asked for a PDF.")


class DeliveryNoteDocument(Input):
    delivery: str = Field(description="The delivery note number, e.g. DN-2026-00001.", max_length=30)
    format: Literal["text", "html", "pdf"] = Field(
        default="text",
        description="html only if the owner asked for a web page; pdf only if the owner asked for a PDF.")


def checked_revision(order: dict, revisions: list[int], asked: int, form: str) -> int:
    """The revision asked, checked against the order's revisions. One the
    order never had refuses `revision_unknown`; a PDF of an older one
    refuses `revision_pdf` (the page serves the order as it is now)."""
    live = order["revision"]
    if asked not in revisions:
        word = "revision" if len(revisions) == 1 else "revisions"
        held = ", ".join(str(n) for n in revisions)
        raise Refusal(f"Sales order {order['number']} has {word} {held}; it has no revision {asked}.",
                      "revision_unknown")
    if form == "pdf" and asked != live:
        raise Refusal(f"The PDF shows {order['number']} as it is now, revision {live}. "
                      f"Ask for text or html for revision {asked}.", "revision_pdf")
    return asked


def get_sales_order_document(ctx: Ctx, inp: SalesOrderDocument) -> Result:
    payload = call_service(ctx, "sales_documents", "sales.order_document", {"number": inp.order})
    if inp.revision is not None:
        revision = checked_revision({"number": payload["number"], "revision": payload["revision"]},
                                     payload["revisions"], inp.revision, inp.format)
        if revision != payload["revision"]:
            payload = call_service(ctx, "sales_documents", "sales.order_document",
                                   {"number": inp.order, "revision": revision})
    data = order_data(ctx, payload)
    model = order_document_model(data)
    number, currency = data["number"], data["currency"]
    discount = data["discount"] if data["discount"] is not None else _q(currency, ZERO)
    sh = Shown(currency)
    net_text = sh.amount(data["net"], "net", number)
    discount_text = sh.amount(discount, "discount", number)
    total_text = sh.amount(data["total"], "total", number)
    figures = [net_text, discount_text, total_text]
    lines = [{"line": ln["line"], "item": ln["item"], "quantity": fmt_qty(ln["quantity"]),
              "rate": fmt_rate(ln["rate"], currency).replace(",", ""), "amount": format(ln["amount"], "f")}
             for ln in data["lines"]]
    out = {"number": number, "customer": data["customer"]["name"], "status": data["status"],
           "revision": data["revision"], "date": data["posting_date"].isoformat(),
           "delivery_date": data["delivery_date"].isoformat(), "net": format(data["net"], "f"),
           "discount": format(discount, "f"), "total": format(data["total"], "f"),
           "bill_to": address_text(data["billing"]), "ship_to": address_text(data["ship_to"]),
           "lines": lines, "parties": party_data(model)}
    if data.get("tax_words"):
        out["tax_words"] = data["tax_words"]
    figures_text = f"net {net_text}, discount {discount_text}, total {total_text} {currency}."
    if inp.format == "html":
        out["html"] = render_html(model, branding(ctx))
        return Result(f"Sales order {number}, revision {data['revision']}, as HTML: {figures_text}",
                      out, figures, sh.amounts)
    text = f"Sales order {number}, revision {data['revision']}: {figures_text} {render_text(model, branding(ctx))}"
    if inp.format == "pdf":
        out["pdf_url"] = pdf_url(number)
        text = f"{text} PDF: {out['pdf_url']}."
    return Result(text, out, figures, sh.amounts)


def get_delivery_note_document(ctx: Ctx, inp: DeliveryNoteDocument) -> Result:
    data = delivery_data(ctx, call_service(ctx, "sales_documents", "sales.delivery_document",
                                           {"number": inp.delivery}))
    model = delivery_document_model(data)
    number = data["number"]
    sh = Shown(data["currency"])
    figures = []
    for ln in data["lines"]:
        # Line by line, as the text reads: the quantity of a line, then what was taken back from it.
        figures.append(sh.quantity(ln["quantity"], "quantity", f"line {ln['line']}"))
        if "returned" in ln:
            sh.quantity(ln["returned"], "returned", f"line {ln['line']}")
    shown = ", ".join(
        f"line {ln['line']} {ln['item']} {qty}" + (f" ({ln['returned']} returned)" if "returned" in ln else "")
        for ln, qty in zip(data["lines"], figures))
    out = {"number": number, "order": data["order"], "customer": data["customer"]["name"],
           "date": data["posting_date"].isoformat(), "ship_to": address_text(data["ship_to"]),
           "lines": [{k: ln[k] for k in ("line", "item", "quantity", "returned") if k in ln}
                     for ln in data["lines"]],
           "parties": party_data(model)}
    if inp.format == "html":
        out["html"] = render_html(model, branding(ctx))
        return Result(f"Delivery note {number} for {data['order']}, as HTML: {shown}.", out, figures, sh.amounts)
    text = f"Delivery note {number} for {data['order']}: {shown}. {render_text(model, branding(ctx))}"
    if inp.format == "pdf":
        out["pdf_url"] = pdf_url(number)
        text = f"{text} PDF: {out['pdf_url']}."
    return Result(text, out, figures, sh.amounts)


ORDER_CONTRACT = Contract(
    "get_sales_order_document", "sales_documents", "read",
    "Show one sales order as a document, in text, self-contained html, or a PDF link; an older revision in "
    "text or html.",
    SalesOrderDocument, run=get_sales_order_document, amounts=("net", "discount", "total"))

DELIVERY_CONTRACT = Contract(
    "get_delivery_note_document", "sales_documents", "read",
    "Show one delivery note as a document, in text, self-contained html, or a PDF link.",
    DeliveryNoteDocument, run=get_delivery_note_document, amounts=("quantity", "returned"))

CONTRACTS = [ORDER_CONTRACT, DELIVERY_CONTRACT]


def _document_unknown(number: str) -> Refusal:
    return Refusal(f"I can't find document '{number.strip()}'.", "document_unknown")


def sales_order_model_fn(ctx: Ctx, inp: DocumentNumber) -> dict:
    """The live order's hub model by its number, for the page route."""
    try:
        payload = call_service(ctx, "sales_documents", "sales.order_document", {"number": inp.number})
    except Refusal as refusal:
        if refusal.code == "order_unknown":
            raise _document_unknown(inp.number) from None
        raise
    return order_document_model(order_data(ctx, payload)).model_dump(mode="json")


def delivery_note_model_fn(ctx: Ctx, inp: DocumentNumber) -> dict:
    """The delivery's hub model by its number, for the page route."""
    try:
        payload = call_service(ctx, "sales_documents", "sales.delivery_document", {"number": inp.number})
    except Refusal as refusal:
        if refusal.code == "delivery_unknown":
            raise _document_unknown(inp.number) from None
        raise
    return delivery_document_model(delivery_data(ctx, payload)).model_dump(mode="json")


SALES_ORDER_MODEL = Service("sales_order_model", "read", DocumentNumber, DocumentModel, sales_order_model_fn)
DELIVERY_NOTE_MODEL = Service("delivery_note_model", "read", DocumentNumber, DocumentModel,
                              delivery_note_model_fn)
SERVICES = [SALES_ORDER_MODEL, DELIVERY_NOTE_MODEL]
