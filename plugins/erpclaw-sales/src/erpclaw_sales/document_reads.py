"""The sales documents' stored facts, read where they are stored.

The sales documents plugin builds customer documents from these reads: an invoice or credit note by its number
(and what an unknown number offers instead), a quote's billing facts, one revision of a sales order, a delivery
note, and the rows a customer statement runs over. Each read answers plain text figures and ISO dates, so the
documents plugin converts them back to the exact values it shows today. Figures are never recomputed from
anything but the stored rows.
"""
from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import fmt_qty, quantize, to_decimal

from . import tables as t
from .addresses import customer_address as _address_table
from .service import live_refunds
from .tax_words import kept_tax_words

# The audit row of an invoice made on another day than its date: its detail holds the day of making.
ISSUED_ON = "invoice_made_on"
ZERO = Decimal(0)
_ADDRESS = ("address_line1", "address_line2", "city", "postcode", "country")
STATEMENT_INVOICE = ("submitted", "partly_paid", "paid", "credited", "written_off")
OPEN_INVOICE = ("submitted", "partly_paid")


def _q(currency: str, value) -> Decimal:
    return quantize(to_decimal(value), currency)


class AddressOut(ServiceModel):
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    postcode: str | None = None
    country: str | None = None


def _billing_row(ctx: Ctx, customer_id: str) -> dict | None:
    """The customer's billing address row, None when none is set."""
    row = ctx.conn.execute(select(_address_table).where(
        _address_table.c.company_id == ctx.company_id,
        _address_table.c.customer_id == customer_id,
        _address_table.c.kind == "billing")).mappings().first()
    if row is None:
        return None
    return {column: row[column] for column in _ADDRESS}


def _address_row(ctx: Ctx, address_id: str | None) -> dict | None:
    """One stored address by its id (a ship-to row), None when none is set."""
    if address_id is None:
        return None
    row = ctx.conn.execute(select(_address_table).where(
        _address_table.c.company_id == ctx.company_id,
        _address_table.c.id == address_id)).mappings().one()
    return {column: row[column] for column in _ADDRESS}


class DocumentLineOut(ServiceModel):
    quantity: str
    item: str | None = None
    unit: str
    rate: str
    amount: str


class DocumentChoiceOut(ServiceModel):
    number: str
    customer_id: str
    total: str
    currency: str
    posting_date: str


def _dec(value) -> str:
    return format(to_decimal(value), "f")


def _day(value) -> str | None:
    return value.isoformat() if value is not None else None


def _choices(rows, kind: str) -> list[dict]:
    return [{"number": r["number"], "customer_id": r["customer_id"], "total": _dec(r["total"]),
             "currency": r["currency"], "posting_date": r["posting_date"].isoformat()} for r in rows]


def _tail_numbers(numbers: list[str], said: str) -> list[str]:
    stripped = said.strip()
    if not stripped.isdigit():
        return []
    return [n for n in numbers if n.endswith(f"-{int(stripped):05d}")]


def _invoice_lines(ctx: Ctx, invoice_id: str) -> list[dict]:
    line, inv = t.invoice_line, t.invoice
    q = (select(line, m.item.c.name.label("item_name"), m.item.c.unit.label("item_unit"),
                m.account.c.name.label("account_name"))
         .outerjoin(m.item, (m.item.c.company_id == line.c.company_id)
                    & (m.item.c.id == line.c.item_id))
         .outerjoin(m.account, (m.account.c.company_id == line.c.company_id)
                    & (m.account.c.id == line.c.account_id))
         .where(line.c.company_id == ctx.company_id,
                line.c.invoice_id == invoice_id)
         .order_by(line.c.line_no.asc().nulls_last(), line.c.id))
    head = ctx.conn.execute(select(inv).where(
        inv.c.company_id == ctx.company_id, inv.c.id == invoice_id)).mappings().first()
    out = []
    for r in ctx.conn.execute(q).mappings():
        if r["item_id"] is None:
            text = r["note"] or r["account_name"]
            if text is None and head is not None and head["opening"]:
                text = (f"Opening balance, {head['old_number']} of "
                        f"{head['original_date']:%d %b %Y}")
            out.append({"quantity": to_decimal(r["quantity"]), "item": text, "unit": "unit",
                        "rate": to_decimal(r["rate"]), "amount": to_decimal(r["amount"])})
            continue
        out.append({"quantity": to_decimal(r["quantity"]), "item": r["item_name"],
                    "unit": r["item_unit"] or "unit",
                    "rate": to_decimal(r["rate"]), "amount": to_decimal(r["amount"])})
    return out


def _paid_to_date(ctx: Ctx, invoice_id: str, currency: str) -> Decimal:
    """Payments applied to the invoice and still standing (what they paid, before any money given back), at the
    invoice currency's scale."""
    rows = ctx.conn.execute(select(t.allocation.c.amount).join(
        t.payment, (t.payment.c.company_id == t.allocation.c.company_id)
        & (t.payment.c.id == t.allocation.c.payment_id)).where(
        t.allocation.c.company_id == ctx.company_id,
        t.allocation.c.invoice_id == invoice_id,
        t.payment.c.status == "submitted")).scalars().all()
    return _q(currency, sum((to_decimal(x) for x in rows), ZERO))


def _given_back(ctx: Ctx, invoice_id: str, currency: str) -> Decimal:
    """The money given back on the invoice by refunds that stand (an undone refund is history), at the invoice
    currency's scale. It is shown beside what is paid, never taken off it."""
    return _q(currency, sum((to_decimal(r["amount"]) for r in live_refunds(ctx, invoice_id)), ZERO))


def _order_of_invoice(ctx: Ctx, invoice_id: str) -> str | None:
    """The number of the order whose deliveries the invoice's lines bill,
    None for an invoice not made from an order."""
    line, link = t.invoice_line, t.invoice_delivery
    dline, oline, order = t.delivery_line, t.order_line, t.order
    return ctx.conn.execute(
        select(order.c.number)
        .join(oline, (oline.c.company_id == order.c.company_id) & (oline.c.order_id == order.c.id))
        .join(dline, (dline.c.company_id == oline.c.company_id) & (dline.c.order_line_id == oline.c.id))
        .join(link, (link.c.company_id == dline.c.company_id) & (link.c.delivery_line_id == dline.c.id))
        .join(line, (line.c.company_id == link.c.company_id) & (line.c.id == link.c.invoice_line_id))
        .where(order.c.company_id == ctx.company_id, line.c.invoice_id == invoice_id)
        .order_by(order.c.number).limit(1)).scalar()


class InvoiceDocumentIn(ServiceModel):
    number: str


class InvoiceDocumentOut(ServiceModel):
    found: bool = False
    id: str | None = None
    number: str | None = None
    currency: str | None = None
    status: str | None = None
    posting_date: str | None = None
    due_date: str | None = None
    issued: str | None = None
    discount_amount: str | None = None
    total: str | None = None
    outstanding: str | None = None
    opening: bool = False
    customer_id: str | None = None
    lines: list[DocumentLineOut] = Field(default_factory=list)
    paid: str | None = None
    given_back: str | None = None
    order: str | None = None
    billing: AddressOut | None = None
    choices: list[DocumentChoiceOut] = Field(default_factory=list)
    tail_numbers: list[str] = Field(default_factory=list)


def _issued(ctx: Ctx, invoice: dict) -> str | None:
    """The company day the invoice was made, when that is not the invoice date. The card that made it recorded
    that day; an invoice made on its own date has none."""
    detail = ctx.conn.execute(select(m.audit_log.c.detail).where(
        m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.action == ISSUED_ON,
        m.audit_log.c.document_type == "sales_invoice", m.audit_log.c.document_id == invoice["id"]
    ).order_by(m.audit_log.c.at.desc()).limit(1)).scalar_one_or_none()
    if not detail:
        return None
    return json.loads(detail)["issued"]


def invoice_document_fn(ctx: Ctx, inp: InvoiceDocumentIn) -> dict:
    """One invoice by its number as said, and what an unknown number offers: every invoice's number,
    customer, total, currency and posting date, and the numbers ending in the said digits."""
    rows = [dict(r) for r in ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id).order_by(t.invoice.c.number.desc())).mappings()]
    wanted = inp.number.strip().upper()
    row = next((r for r in rows if r["number"].upper() == wanted), None)
    if row is None:
        return {"found": False, "choices": _choices(rows, "invoice"),
                "tail_numbers": _tail_numbers([r["number"] for r in rows], inp.number)}
    return {"found": True, "id": row["id"], "number": row["number"], "currency": row["currency"],
            "status": row["status"], "posting_date": _day(row["posting_date"]),
            "due_date": _day(row["due_date"]), "issued": _issued(ctx, row),
            "discount_amount": _dec(row["discount_amount"]) if row["discount_amount"] is not None else None,
            "total": _dec(row["total"]), "outstanding": _dec(row["outstanding"]),
            "opening": bool(row["opening"]), "customer_id": row["customer_id"],
            "lines": [{"quantity": _dec(ln["quantity"]), "item": ln["item"], "unit": ln["unit"],
                       "rate": _dec(ln["rate"]), "amount": _dec(ln["amount"])}
                      for ln in _invoice_lines(ctx, row["id"])],
            "paid": _dec(_paid_to_date(ctx, row["id"], row["currency"])),
            "given_back": _dec(_given_back(ctx, row["id"], row["currency"])),
            "order": _order_of_invoice(ctx, row["id"]),
            "billing": _billing_row(ctx, row["customer_id"])}


def _credit_lines(ctx: Ctx, credit_id: str) -> list[dict]:
    line = t.credit_note_line
    q = (select(line, m.item.c.name.label("item_name"), m.item.c.unit.label("item_unit"),
                m.account.c.name.label("account_name"))
         .outerjoin(m.item, (m.item.c.company_id == line.c.company_id)
                    & (m.item.c.id == line.c.item_id))
         .outerjoin(m.account, (m.account.c.company_id == line.c.company_id)
                    & (m.account.c.id == line.c.account_id))
         .where(line.c.company_id == ctx.company_id,
                line.c.credit_note_id == credit_id)
         .order_by(line.c.line_no, line.c.id))
    out = []
    for r in ctx.conn.execute(q).mappings():
        out.append({"quantity": to_decimal(r["quantity"]),
                    "item": r["item_name"] if r["item_id"] is not None else (r["note"] or r["account_name"]),
                    "unit": r["item_unit"] or "unit",
                    "rate": to_decimal(r["rate"]), "amount": to_decimal(r["amount"])})
    return out


def _undone_on(ctx: Ctx, note_id: str) -> dt.date | None:
    """The date of the credit note's undo (its reversal posting), None while
    the note stands."""
    original, reversal = m.posting.alias("original"), m.posting.alias("reversal")
    return ctx.conn.execute(select(reversal.c.posting_date).join(
        original, (original.c.company_id == reversal.c.company_id)
        & (original.c.id == reversal.c.reverses_posting_id)).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == "sales_credit_note",
        original.c.voucher_id == note_id)).scalar()


class CreditNoteDocumentOut(ServiceModel):
    found: bool = False
    id: str | None = None
    number: str | None = None
    currency: str | None = None
    posting_date: str | None = None
    total: str | None = None
    customer_id: str | None = None
    lines: list[DocumentLineOut] = Field(default_factory=list)
    original_invoice: str | None = None
    undone_on: str | None = None
    billing: AddressOut | None = None
    choices: list[DocumentChoiceOut] = Field(default_factory=list)
    tail_numbers: list[str] = Field(default_factory=list)


def credit_note_document_fn(ctx: Ctx, inp: InvoiceDocumentIn) -> dict:
    """One credit note by its number as said, and what an unknown number offers, as `invoice_document`."""
    rows = [dict(r) for r in ctx.conn.execute(select(t.credit_note).where(
        t.credit_note.c.company_id == ctx.company_id)).mappings()]
    wanted = inp.number.strip().upper()
    row = next((r for r in rows if r["number"].upper() == wanted), None)
    if row is None:
        return {"found": False, "choices": _choices(rows, "credit_note"),
                "tail_numbers": _tail_numbers([r["number"] for r in rows], inp.number)}
    original = ctx.conn.execute(select(t.invoice.c.number).where(
        t.invoice.c.id == row["invoice_id"])).scalar_one()
    return {"found": True, "id": row["id"], "number": row["number"], "currency": row["currency"],
            "posting_date": _day(row["posting_date"]), "total": _dec(row["total"]),
            "customer_id": row["customer_id"],
            "lines": [{"quantity": _dec(ln["quantity"]), "item": ln["item"], "unit": ln["unit"],
                       "rate": _dec(ln["rate"]), "amount": _dec(ln["amount"])}
                      for ln in _credit_lines(ctx, row["id"])],
            "original_invoice": original, "undone_on": _day(_undone_on(ctx, row["id"])),
            "billing": _billing_row(ctx, row["customer_id"])}


class EstimateBillingIn(ServiceModel):
    customer_id: str


class EstimateBillingOut(ServiceModel):
    billing: AddressOut | None = None


def estimate_billing_fn(ctx: Ctx, inp: EstimateBillingIn) -> dict:
    """A quote customer's billing facts: its billing address, None when none is set."""
    return {"billing": _billing_row(ctx, inp.customer_id)}


def _by_number(ctx: Ctx, table, said: str) -> dict | None:
    """The row whose number is the one said, or the only one ending in its
    digits; None when no row fits."""
    wanted = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id)).mappings()]
    exact = [r for r in rows if r["number"].upper() == wanted]
    if exact:
        return exact[0]
    tail = [r for r in rows if wanted.isdigit() and r["number"].endswith(f"-{int(wanted):05d}")]
    return tail[0] if len(tail) == 1 else None


class OrderDocumentIn(ServiceModel):
    number: str
    revision: int | None = None


class OrderLineOut(ServiceModel):
    line: int
    item: str
    unit: str
    quantity: str
    rate: str
    amount: str


class OrderDocumentOut(ServiceModel):
    number: str
    status: str
    revision: int
    posting_date: str
    delivery_date: str
    currency: str
    customer_id: str
    billing: AddressOut | None = None
    ship_to: AddressOut | None = None
    lines: list[OrderLineOut] = Field(default_factory=list)
    net: str
    discount: str | None = None
    total: str
    revisions: list[int] = Field(default_factory=list)
    tax_words: list[str] = Field(default_factory=list)  # where the tax comes when the order is invoiced


def order_document_fn(ctx: Ctx, inp: OrderDocumentIn) -> dict:
    """One revision of the sales order said, as stored. The revision asked for (the live one when none is
    asked) decides which header and lines answer; every revision the order has rides along."""
    order = _by_number(ctx, t.order, inp.number)
    if order is None:
        raise Refusal(f"I can't find sales order '{inp.number}'.", "order_unknown")
    revision = inp.revision if inp.revision is not None else order["revision"]
    if revision == order["revision"]:
        header = order
    else:
        header = ctx.conn.execute(select(t.order_revision).where(
            t.order_revision.c.company_id == ctx.company_id,
            t.order_revision.c.order_id == order["id"],
            t.order_revision.c.revision == revision)).mappings().one()
    currency = order["currency"]
    rows = ctx.conn.execute(
        select(t.order_line, m.item.c.name.label("item_name"), m.item.c.unit.label("item_unit"))
        .join(m.item, (m.item.c.company_id == t.order_line.c.company_id)
              & (m.item.c.id == t.order_line.c.item_id))
        .where(t.order_line.c.company_id == ctx.company_id, t.order_line.c.order_id == order["id"],
               t.order_line.c.revision == revision)
        .order_by(t.order_line.c.line_no)).mappings().all()
    lines = [{"line": r["line_no"], "item": r["item_name"], "unit": r["item_unit"] or "unit",
              "quantity": _dec(r["quantity"]), "rate": _dec(r["rate"]),
              "amount": _dec(_q(currency, r["amount"]))} for r in rows]
    words = kept_tax_words(ctx, order["customer_id"], [{"item_id": r["item_id"], "rate": _dec(r["rate"]),
                                                        "listed": r["listed"]} for r in rows])
    old = ctx.conn.execute(select(t.order_revision.c.revision).where(
        t.order_revision.c.company_id == ctx.company_id,
        t.order_revision.c.order_id == order["id"])).scalars().all()
    stored = header["discount_amount"]
    return {"number": order["number"], "status": order["status"], "revision": revision,
            "posting_date": _day(order["posting_date"]), "delivery_date": _day(header["delivery_date"]),
            "currency": currency, "customer_id": order["customer_id"],
            "billing": _billing_row(ctx, order["customer_id"]),
            "ship_to": _address_row(ctx, header["ship_to_address_id"]),
            "lines": lines,
            "net": _dec(_q(currency, sum((_q(currency, ln["amount"]) for ln in lines), ZERO))),
            "discount": _dec(_q(currency, stored)) if stored is not None else None,
            "total": _dec(_q(currency, header["total"])),
            "revisions": sorted({*old, order["revision"]}), "tax_words": words}


class DeliveryLineOut(ServiceModel):
    line: int
    item: str
    quantity: str
    returned: str | None = None


class DeliveryDocumentOut(ServiceModel):
    number: str
    posting_date: str
    order: str
    currency: str
    customer_id: str
    billing: AddressOut | None = None
    ship_to: AddressOut | None = None
    lines: list[DeliveryLineOut] = Field(default_factory=list)


class DeliveryDocumentIn(ServiceModel):
    number: str


def delivery_document_fn(ctx: Ctx, inp: DeliveryDocumentIn) -> dict:
    """One delivery as stored: its order, its customer and the order's
    ship-to row, and one line for each delivery line in the order's line order."""
    delivery = _by_number(ctx, t.delivery, inp.number)
    if delivery is None:
        raise Refusal(f"No delivery note {inp.number.strip()} in these books.", "delivery_unknown")
    order = ctx.conn.execute(select(t.order).where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == delivery["order_id"])).mappings().one()
    rows = ctx.conn.execute(
        select(t.delivery_line.c.id, t.delivery_line.c.quantity, m.item.c.name.label("item_name"))
        .join(t.order_line, (t.order_line.c.company_id == t.delivery_line.c.company_id)
              & (t.order_line.c.id == t.delivery_line.c.order_line_id))
        .join(m.item, (m.item.c.company_id == t.order_line.c.company_id)
              & (m.item.c.id == t.order_line.c.item_id))
        .where(t.delivery_line.c.company_id == ctx.company_id,
               t.delivery_line.c.delivery_id == delivery["id"])
        .order_by(t.order_line.c.line_no, t.delivery_line.c.id)).mappings()
    rows = list(rows)
    returned = _returned_quantities(ctx, [str(r["id"]) for r in rows])
    lines = [{"line": n, "item": r["item_name"], "quantity": fmt_qty(to_decimal(r["quantity"])),
              "returned": fmt_qty(returned[str(r["id"])]) if returned.get(str(r["id"]), ZERO) > 0 else None}
             for n, r in enumerate(rows, 1)]
    return {"number": delivery["number"], "posting_date": _day(delivery["posting_date"]),
            "order": order["number"], "currency": order["currency"],
            "customer_id": order["customer_id"],
            "billing": _billing_row(ctx, order["customer_id"]),
            "ship_to": _address_row(ctx, order["ship_to_address_id"]),
            "lines": lines}


def _returned_quantities(ctx: Ctx, line_ids: list[str]) -> dict[str, Decimal]:
    """Each delivery line's quantity taken back through a sales return."""
    back: dict[str, Decimal] = {}
    if not line_ids:
        return back
    for r in ctx.conn.execute(select(t.return_line.c.delivery_line_id, t.return_line.c.qty).where(
            t.return_line.c.company_id == ctx.company_id,
            t.return_line.c.delivery_line_id.in_(line_ids))).all():
        back[str(r.delivery_line_id)] = back.get(str(r.delivery_line_id), ZERO) + to_decimal(r.qty)
    return back


# ---------------------------------------------------------------- the statement rows

def _undone_map(ctx: Ctx, voucher_type: str) -> dict[str, dt.date]:
    """Each document of the type whose posting a reversal undid, with the reversal's date."""
    original, reversal = m.posting.alias("original"), m.posting.alias("reversal")
    return dict(ctx.conn.execute(select(original.c.voucher_id, reversal.c.posting_date).join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id)).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == voucher_type)).all())


def _dated(rows, undone: dict[str, dt.date]) -> list[dict]:
    """The rows, each with the day its undo was posted (`undone_on`, None while it stands)."""
    out = []
    for r in rows:
        row = dict(r)
        row["undone_on"] = undone.get(row["id"])
        out.append(row)
    return out


def _statement_invoices(ctx: Ctx, customer_id: str) -> list[dict]:
    undone = _undone_map(ctx, "sales_invoice")
    rows = ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.customer_id == customer_id,
        t.invoice.c.status.in_((*STATEMENT_INVOICE, "cancelled")))).mappings()
    return _dated([r for r in rows if r["status"] != "cancelled" or r["id"] in undone], undone)


def _statement_payments(ctx: Ctx, customer_id: str) -> list[dict]:
    """The payments received; a reversed one counts until the day of its reversal."""
    undone = _undone_map(ctx, "sales_payment")
    rows = ctx.conn.execute(select(t.payment).where(
        t.payment.c.company_id == ctx.company_id, t.payment.c.customer_id == customer_id,
        t.payment.c.status.in_(("submitted", "cancelled")))).mappings()
    return _dated([r for r in rows if r["status"] == "submitted" or r["id"] in undone], undone)


def _statement_notes(ctx: Ctx, customer_id: str) -> list[dict]:
    return _dated(ctx.conn.execute(select(t.credit_note).where(
        t.credit_note.c.company_id == ctx.company_id,
        t.credit_note.c.customer_id == customer_id)).mappings(), _undone_map(ctx, "sales_credit_note"))


def _statement_refunds(ctx: Ctx, customer_id: str) -> list[dict]:
    return _dated(ctx.conn.execute(select(t.refund).where(
        t.refund.c.company_id == ctx.company_id, t.refund.c.customer_id == customer_id,
        t.refund.c.status == "submitted")).mappings(), _undone_map(ctx, "sales_refund"))


def _statement_writeoffs(ctx: Ctx, customer_id: str) -> list[dict]:
    """Write-offs for the customer's invoices, each with its invoice's number."""
    rows = ctx.conn.execute(select(
        t.writeoff.c.id, t.writeoff.c.posting_date, t.writeoff.c.amount, t.writeoff.c.currency,
        t.invoice.c.number.label("number"))
        .join(t.invoice, t.invoice.c.id == t.writeoff.c.invoice_id)
        .where(t.writeoff.c.company_id == ctx.company_id,
               t.invoice.c.customer_id == customer_id)).mappings().all()
    return _dated(rows, _undone_map(ctx, "sales_write_off"))


def _statement_discounts(ctx: Ctx, customer_id: str) -> list[dict]:
    """Discounts granted after submit on the customer's invoices, each with its invoice's number; an undone
    discount counts until the day of its undo."""
    rows = ctx.conn.execute(select(
        t.discount.c.id, t.discount.c.posting_date, t.discount.c.amount, t.discount.c.currency,
        t.invoice.c.number.label("number"))
        .join(t.invoice, t.invoice.c.id == t.discount.c.invoice_id)
        .where(t.discount.c.company_id == ctx.company_id,
               t.invoice.c.customer_id == customer_id)).mappings().all()
    return _dated(rows, _undone_map(ctx, "sales_discount"))


def _statement_openings(ctx: Ctx, customer_id: str) -> list[dict]:
    """The hand opening items of the customer: each counts at its full amount,
    never its open rest, since the payments that settled it are rows of their own."""
    rows = ctx.conn.execute(select(m.customer_opening_receivable).where(
        m.customer_opening_receivable.c.company_id == ctx.company_id,
        m.customer_opening_receivable.c.customer_id == customer_id)).mappings().all()
    out = []
    for r in rows:
        row = dict(r)
        row["number"] = row["old_reference"] or row["source_number"]
        out.append(row)
    return out


_STATEMENT_READERS = {"invoices": _statement_invoices, "payments": _statement_payments,
                      "notes": _statement_notes, "refunds": _statement_refunds,
                      "writeoffs": _statement_writeoffs, "discounts": _statement_discounts,
                      "openings": _statement_openings}
_STATEMENT_COLUMN = {"invoices": "total", "payments": "amount", "notes": "total", "refunds": "amount",
                     "writeoffs": "amount", "discounts": "amount", "openings": "amount"}


def _statement_default_from(ctx: Ctx, customer_id: str, to_eff: dt.date, include_paid: bool,
                            docs: dict[str, list[dict]]) -> dt.date:
    """The first date covered when none was sent: the first open item's date,
    or, when paid items were asked for too, the first item's date."""
    if not include_paid:
        dates = [r["posting_date"] for r in ctx.conn.execute(select(t.invoice.c.posting_date).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.customer_id == customer_id,
            t.invoice.c.status.in_(OPEN_INVOICE))).mappings().all()]
        dates += [r["posting_date"] for r in ctx.conn.execute(
            select(m.customer_opening_receivable.c.posting_date).where(
                m.customer_opening_receivable.c.company_id == ctx.company_id,
                m.customer_opening_receivable.c.customer_id == customer_id,
                m.customer_opening_receivable.c.status == "open")).mappings().all()]
        if dates:
            first = min(dates)
            return first if first <= to_eff else to_eff
        return to_eff
    dates = [r["posting_date"] for rows in docs.values() for r in rows]
    if not dates:
        return to_eff
    first = min(dates)
    return first if first <= to_eff else to_eff


class StatementRowOut(ServiceModel):
    number: str
    currency: str
    amount: str
    posting_date: str
    undone_on: str | None = None


class StatementRowsIn(ServiceModel):
    customer_id: str
    from_date: str | None = None
    to_date: str
    include_paid: bool = False


class StatementRowsOut(ServiceModel):
    from_date: str
    invoices: list[StatementRowOut] = Field(default_factory=list)
    payments: list[StatementRowOut] = Field(default_factory=list)
    notes: list[StatementRowOut] = Field(default_factory=list)
    refunds: list[StatementRowOut] = Field(default_factory=list)
    writeoffs: list[StatementRowOut] = Field(default_factory=list)
    discounts: list[StatementRowOut] = Field(default_factory=list)
    openings: list[StatementRowOut] = Field(default_factory=list)


def statement_rows_fn(ctx: Ctx, inp: StatementRowsIn) -> dict:
    """One customer's statement rows by kind, with the first date covered when none was sent: each row's
    number, currency, money figure, posting date and undo day."""
    docs = {kind: read(ctx, inp.customer_id) for kind, read in _STATEMENT_READERS.items()}
    to_eff = dt.date.fromisoformat(inp.to_date)
    if inp.from_date is not None:
        from_eff = dt.date.fromisoformat(inp.from_date)
    else:
        from_eff = _statement_default_from(ctx, inp.customer_id, to_eff, inp.include_paid, docs)
    out: dict[str, object] = {"from_date": from_eff.isoformat()}
    for kind, rows in docs.items():
        column = _STATEMENT_COLUMN[kind]
        out[kind] = [{"number": r["number"], "currency": r["currency"], "amount": _dec(r[column]),
                      "posting_date": _day(r["posting_date"]),
                      "undone_on": _day(r.get("undone_on"))} for r in rows]
    return out


SERVICES = [
    Service("invoice_document", "read", InvoiceDocumentIn, InvoiceDocumentOut, invoice_document_fn),
    Service("credit_note_document", "read", InvoiceDocumentIn, CreditNoteDocumentOut,
            credit_note_document_fn),
    Service("estimate_billing", "read", EstimateBillingIn, EstimateBillingOut, estimate_billing_fn),
    Service("order_document", "read", OrderDocumentIn, OrderDocumentOut, order_document_fn),
    Service("delivery_document", "read", DeliveryDocumentIn, DeliveryDocumentOut, delivery_document_fn),
    Service("statement_rows", "read", StatementRowsIn, StatementRowsOut, statement_rows_fn),
]

