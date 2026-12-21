"""One purchase order as a document on the shared hub, in text, html or PDF.

The order's model service answers the hub's registry under the `PO`
series, so the page route serves a `PO-` number's PDF with no hub change;
the read renders the same model in the asked form. An order mailed before
carries the mark "Copy" on every later render; the first mail's PDF is
rendered before the send, so it carries no mark.

The document shows a title by state, the priced lines and the payment
terms line; the money block shows subtotal and total, with no
paid, no due and no tax rows (the order's lines keep their taxes, and no
per-rate figures are stored). The hub's branding gives the company block.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel, Shown
from erpclaw_core.declarations import DocumentDecl, ToolPlace
from erpclaw_core.documents import (
    DocumentModel, branding, party_data, pdf_url, render_html, render_text)
from erpclaw_core.money import canonical, fmt_qty, fmt_rate, to_decimal

from . import progress as pg

KIND = "purchase_order"
TEMPLATE = "purchase-order-pdf/1"
FILE_WORD = "Purchase-Order"


def _plain_percent(stored: str) -> str:
    """A stored percent without trailing zeros ("5.00" -> "5")."""
    s = stored.strip()
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _supplier(ctx: Ctx, supplier_id: str) -> dict:
    """The order's supplier: its name, email and city on file."""
    return dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id)).mappings().one())


def _terms_line(payment_days: int | None) -> str | None:
    """The order's payment terms from its payment days: no line when the
    order has none, else "Payment terms: N days." (one day: "1 day")."""
    if payment_days is None:
        return None
    if payment_days == 1:
        return "Payment terms: 1 day."
    return f"Payment terms: {payment_days} days."


def priced_lines(ctx: Ctx, order: dict) -> list[dict]:
    """Each order line in line order with its item's name and unit, for the
    document model, the read and the mail."""
    rows = sorted(pg.order_lines(ctx, order["id"]), key=lambda row: row["line_no"])
    items = {row["id"]: dict(row) for row in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_([row["item_id"] for row in rows]))).mappings()} if rows else {}
    return [{"line": row["line_no"], "item": items[row["item_id"]]["name"],
             "unit": items[row["item_id"]].get("unit") or "unit",
             "quantity": to_decimal(row["quantity"]), "rate": to_decimal(row["rate"]),
             "amount": to_decimal(row["amount"]), "discount": row["discount_percent"]}
            for row in rows]


def order_model(ctx: Ctx, order: dict) -> dict:
    """The hub's document model of one purchase order, as plain data: the
    priced lines with a discount shown in the item text, the money block,
    and the mark "Copy" when the order was mailed before this render."""
    currency = order["currency"]
    supplier = _supplier(ctx, order["supplier_id"])
    lines = []
    for priced in priced_lines(ctx, order):
        text = priced["item"]
        discount = priced["discount"]
        if discount not in (None, "") and to_decimal(discount) != 0:
            text = f"{text} ({_plain_percent(str(discount))}% discount)"
        lines.append({"item": text, "quantity": fmt_qty(priced["quantity"]), "unit": priced["unit"],
                      "rate": format(priced["rate"], "f"),
                      "amount": canonical(priced["amount"], currency)})
    references = [f"{order['number']}, dated {order['order_date']:%d %b %Y}, "
                  f"delivery by {order['delivery_date']:%d %b %Y}."]
    if order["supplier_ref"]:
        references.append(f"Your reference: {order['supplier_ref']}.")
    if (order["revision"] or 1) > 1:
        references.append(f"Revision {order['revision']}.")
    model = {
        "kind": KIND, "template": TEMPLATE,
        "title": "Cancelled purchase order" if order["status"] == "cancelled" else "Purchase order",
        "number": order["number"], "date": order["order_date"], "currency": currency,
        "file_word": FILE_WORD,
        "parties": [{"label": "Supplier", "name": supplier["name"],
                     "email": supplier["email"], "city": supplier["city"]}],
        "references": references, "currency_line": False, "lines": lines,
        "money": {"subtotal": canonical(order["untaxed"], currency),
                  # The lines keep their taxes, but no per-rate figures are stored, so no tax rows show.
                  "taxes": [],
                  "tax_currency": currency, "total": canonical(order["total"], currency)},
        "closing": True,
    }
    if order["sent_at"] is not None:
        model["mark"] = "Copy"
    terms = _terms_line(order["payment_days"])
    if terms is not None:
        model["terms"] = terms
    return model


class PurchaseOrderModelIn(ServiceModel):
    number: str


def purchase_order_model_fn(ctx: Ctx, inp: PurchaseOrderModelIn) -> dict:
    """The hub's model of the numbered purchase order, as JSON-shaped data:
    an unknown number, or one of another kind, refuses `document_unknown`."""
    try:
        order = pg.find_order(ctx, inp.number)
    except Refusal as err:
        if err.code != "order_unknown":
            raise
        raise Refusal(f"I can't find purchase order '{inp.number}'.", "document_unknown") from None
    return DocumentModel.model_validate(order_model(ctx, order)).model_dump(mode="json")


MODEL_SERVICE = Service("purchase_order_model", "read", PurchaseOrderModelIn, DocumentModel,
                        purchase_order_model_fn)


class PurchaseOrderDocument(Input):
    order: str = Field(description="The purchase order number, e.g. PO-2026-00001.", max_length=30)
    format: Literal["text", "html", "pdf"] = Field(
        default="text",
        description="html only if the owner asked for a web page; pdf only if the owner asked for a PDF.")


def get_purchase_order_document(ctx: Ctx, inp: PurchaseOrderDocument) -> Result:
    order = pg.find_order(ctx, inp.order)
    currency = order["currency"]
    built = order_model(ctx, order)
    model = DocumentModel.model_validate(built)
    brand = branding(ctx)
    priced = priced_lines(ctx, order)
    sh = Shown(currency)
    data = {"number": order["number"], "status": order["status"],
            "total": canonical(order["total"], currency),
            "copy": order["sent_at"] is not None,
            "lines": [{"line": row["line"], "item": row["item"],
                       "quantity": fmt_qty(row["quantity"]),
                       "rate": fmt_rate(row["rate"], currency),
                       "amount": canonical(row["amount"], currency)} for row in priced],
            "parties": party_data(model)}
    if inp.format == "html":
        body = render_html(model, brand)
        bits = [f"{built['title']} {order['number']} as HTML."]
        figures = []
        for row in priced:
            shown = sh.amount(row["amount"], "line_total", str(row["line"]))
            figures.append(shown)
            bits.append(f"Line {row['line']}: {shown}.")
        total_shown = sh.amount(to_decimal(order["total"]), "total")
        figures.append(total_shown)
        bits.append(f"Total {total_shown} {currency}.")
        data["html"] = body
        return Result(" ".join(bits), data, figures, sh.amounts)
    text = render_text(model, brand)
    figures = [sh.amount(row["amount"], "line_total", str(row["line"])) for row in priced]
    figures.append(sh.amount(to_decimal(order["total"]), "total"))
    if inp.format == "pdf":
        link = pdf_url(order["number"])
        text = f"{text} PDF: {link}."
        data["pdf_url"] = link
    return Result(text, data, figures, sh.amounts)


CONTRACT = Contract(
    "get_purchase_order_document", "purchases", "read",
    "Show one purchase order as a document, in text, self-contained html, or a PDF link.",
    PurchaseOrderDocument, run=get_purchase_order_document, amounts=("total", "line_total"))

DECLARES = {
    "documents": [DocumentDecl(kind="purchase_order", series="PO", model="purchase_order_model")],
    "tool_areas": {"get_purchase_order_document": ToolPlace(area="purchase_orders", place=100)},
}
CONTRACTS = [CONTRACT]
SERVICES = [MODEL_SERVICE]
