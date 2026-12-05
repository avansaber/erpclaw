"""A sales order and a delivery as documents, in text, self-contained html or PDF.

The order confirmation shows one revision of the order: the live one from
the order row, an older one from the header its change saved and the lines
of that revision. An order carries no tax line, so its money block is the
net, the discount when the order has one, and the total. The delivery note
shows the goods and their quantities against the order, with no money
(Odoo's delivery slip: products, quantities and the source document).

Both read the sales tables through core's shared metadata and render
through the documents hub. Each is a declared document with its own model
service, so the hub serves its PDF by number and does not change.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Service, Shown
from erpclaw_core.documents import (Address, DocumentModel, MoneyBlock, Party, Table, TableColumn, branding,
                                    party_data, pdf_url, render_html, render_text)
from erpclaw_core.money import fmt_qty, fmt_rate, to_decimal

from .document_models import DocumentNumber
from .documents import _customer_row, _hub_lines, _q, _set, _table, billing_address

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


def _address_row(ctx: Ctx, address_id: str | None) -> dict | None:
    """One stored address by its id (a ship-to row), None when none is set."""
    if address_id is None:
        return None
    table = _table("sales_customer_address")
    row = ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.id == address_id)).mappings().one()
    return {column: row[column] for column in _ADDRESS}


def _hub_address(row: dict | None) -> Address | None:
    if row is None:
        return None
    return Address(line1=_set(row["address_line1"]), line2=_set(row["address_line2"]),
                   city=_set(row["city"]), postcode=_set(row["postcode"]), country=_set(row["country"]))


def _by_number(ctx: Ctx, table_name: str, said: str) -> dict | None:
    """The row whose number is the one said, or the only one ending in its
    digits; None when no row fits."""
    wanted = said.strip().upper()
    table = _table(table_name)
    rows = [dict(r) for r in ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id)).mappings()]
    exact = [r for r in rows if r["number"].upper() == wanted]
    if exact:
        return exact[0]
    tail = [r for r in rows if wanted.isdigit() and r["number"].endswith(f"-{int(wanted):05d}")]
    return tail[0] if len(tail) == 1 else None


def find_order(ctx: Ctx, said: str) -> dict:
    """The sales order by its number; an unknown one refuses `order_unknown`."""
    order = _by_number(ctx, "sales_order", said)
    if order is None:
        raise Refusal(f"I can't find sales order '{said}'.", "order_unknown")
    return order


def find_delivery(ctx: Ctx, said: str) -> dict:
    """The delivery by its number; an unknown one refuses `delivery_unknown`."""
    delivery = _by_number(ctx, "sales_delivery", said)
    if delivery is None:
        raise Refusal(f"No delivery note {said.strip()} in these books.", "delivery_unknown")
    return delivery


def order_revisions(ctx: Ctx, order: dict) -> list[int]:
    """The order's revisions: each one a change replaced, and the live one."""
    rev = _table("sales_order_revision")
    old = ctx.conn.execute(select(rev.c.revision).where(
        rev.c.company_id == ctx.company_id, rev.c.order_id == order["id"])).scalars().all()
    return sorted({*old, order["revision"]})


def _header(ctx: Ctx, order: dict, revision: int) -> dict:
    """The live revision's header is the order row; an older one's is the
    header its change saved."""
    if revision == order["revision"]:
        row = order
    else:
        rev = _table("sales_order_revision")
        row = ctx.conn.execute(select(rev).where(
            rev.c.company_id == ctx.company_id, rev.c.order_id == order["id"],
            rev.c.revision == revision)).mappings().one()
    return {column: row[column] for column in ("delivery_date", "discount_amount", "total", "ship_to_address_id")}


def _order_lines(ctx: Ctx, order_id: str, revision: int) -> list[dict]:
    line = _table("sales_order_line")
    rows = ctx.conn.execute(
        select(line, m.item.c.name.label("item_name"), m.item.c.unit.label("item_unit"))
        .join(m.item, (m.item.c.company_id == line.c.company_id) & (m.item.c.id == line.c.item_id))
        .where(line.c.company_id == ctx.company_id, line.c.order_id == order_id, line.c.revision == revision)
        .order_by(line.c.line_no)).mappings()
    return [{"line": r["line_no"], "item": r["item_name"], "unit": r["item_unit"] or "unit",
             "quantity": to_decimal(r["quantity"]), "rate": to_decimal(r["rate"]),
             "amount": to_decimal(r["amount"])} for r in rows]


def order_data(ctx: Ctx, order: dict, revision: int) -> dict:
    """One revision of an order as stored: every value its document shows,
    figures exact, dates as dates. The revision is one the order has."""
    header = _header(ctx, order, revision)
    currency = order["currency"]
    lines = _order_lines(ctx, order["id"], revision)
    for ln in lines:
        ln["amount"] = _q(currency, ln["amount"])
    stored = header["discount_amount"]
    return {"number": order["number"], "status": order["status"], "revision": revision,
            "posting_date": order["posting_date"], "delivery_date": header["delivery_date"],
            "currency": currency, "customer": _customer_row(ctx, order["customer_id"]),
            "billing": billing_address(ctx, order["customer_id"]),
            "ship_to": _address_row(ctx, header["ship_to_address_id"]), "lines": lines,
            "net": _q(currency, sum((ln["amount"] for ln in lines), ZERO)),
            "discount": _q(currency, stored) if stored is not None else None,
            "total": _q(currency, header["total"])}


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
                  f"Deliver by {data['delivery_date']:%d %b %Y}."]
    return DocumentModel(kind="sales_order", template=ORDER_TEMPLATE, title="Sales Order",
                         number=data["number"], date=data["posting_date"], currency=data["currency"],
                         file_word="Sales-Order", mark="Cancelled" if data["status"] == "cancelled" else None,
                         parties=[bill, *_ship_party(customer, data["ship_to"])], references=references,
                         currency_line=True, lines=_hub_lines(data["lines"]), money=money)


def delivery_data(ctx: Ctx, delivery: dict) -> dict:
    """One delivery as stored: its order, its customer and the order's
    ship-to row, and one line for each delivery line in the order's line order. A line taken back in full
    or in part carries its returned quantity; a return prints through the delivery note."""
    order_t, dline, oline = _table("sales_order"), _table("sales_delivery_line"), _table("sales_order_line")
    order = ctx.conn.execute(select(order_t).where(
        order_t.c.company_id == ctx.company_id, order_t.c.id == delivery["order_id"])).mappings().one()
    rows = ctx.conn.execute(
        select(dline.c.id, dline.c.quantity, m.item.c.name.label("item_name"))
        .join(oline, (oline.c.company_id == dline.c.company_id) & (oline.c.id == dline.c.order_line_id))
        .join(m.item, (m.item.c.company_id == oline.c.company_id) & (m.item.c.id == oline.c.item_id))
        .where(dline.c.company_id == ctx.company_id, dline.c.delivery_id == delivery["id"])
        .order_by(oline.c.line_no, dline.c.id)).mappings()
    rows = list(rows)
    back: dict[str, Decimal] = {}
    if rows:
        rline = _table("sales_return_line")
        for r in ctx.conn.execute(select(rline.c.delivery_line_id, rline.c.qty).where(
                rline.c.company_id == ctx.company_id,
                rline.c.delivery_line_id.in_([r["id"] for r in rows]))).all():
            back[r.delivery_line_id] = back.get(r.delivery_line_id, ZERO) + to_decimal(r.qty)
    lines = []
    for n, r in enumerate(rows, start=1):
        line: dict = {"line": n, "item": r["item_name"], "quantity": fmt_qty(to_decimal(r["quantity"]))}
        if back.get(r["id"], ZERO) > 0:
            line["returned"] = fmt_qty(back[r["id"]])
        lines.append(line)
    return {"number": delivery["number"], "posting_date": delivery["posting_date"], "order": order["number"],
            "currency": order["currency"], "customer": _customer_row(ctx, order["customer_id"]),
            "billing": billing_address(ctx, order["customer_id"]),
            "ship_to": _address_row(ctx, order["ship_to_address_id"]), "lines": lines}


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
    order = find_order(ctx, inp.order)
    revision = (order["revision"] if inp.revision is None
                else checked_revision(order, order_revisions(ctx, order), inp.revision, inp.format))
    data = order_data(ctx, order, revision)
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
    data = delivery_data(ctx, find_delivery(ctx, inp.delivery))
    model = delivery_document_model(data)
    number = data["number"]
    sh = Shown(data["currency"])
    figures = [sh.quantity(ln["quantity"], "quantity", f"line {ln['line']}") for ln in data["lines"]]
    for ln in data["lines"]:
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
        order = find_order(ctx, inp.number)
    except Refusal as refusal:
        if refusal.code == "order_unknown":
            raise _document_unknown(inp.number) from None
        raise
    return order_document_model(order_data(ctx, order, order["revision"])).model_dump(mode="json")


def delivery_note_model_fn(ctx: Ctx, inp: DocumentNumber) -> dict:
    """The delivery's hub model by its number, for the page route."""
    try:
        delivery = find_delivery(ctx, inp.number)
    except Refusal as refusal:
        if refusal.code == "delivery_unknown":
            raise _document_unknown(inp.number) from None
        raise
    return delivery_document_model(delivery_data(ctx, delivery)).model_dump(mode="json")


SALES_ORDER_MODEL = Service("sales_order_model", "read", DocumentNumber, DocumentModel, sales_order_model_fn)
DELIVERY_NOTE_MODEL = Service("delivery_note_model", "read", DocumentNumber, DocumentModel,
                              delivery_note_model_fn)
SERVICES = [SALES_ORDER_MODEL, DELIVERY_NOTE_MODEL]
