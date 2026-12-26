"""A credit note made for another plugin.

Another plugin credits an invoice through two services: `preview_make_credit_note` (a read: every check the
write runs, writing nothing) and `make_credit_note` (a write, inside the approved card's commit). Both run the
owner's own `create_credit_note` plan and commit, so a credit through the services has the same figures, the
same tax taken off, the same stock coming back at the same cost and the same refusals as the tool's. The input
is the tool's, with each item named by its id: the invoice by number, what comes back (item, quantity, and the
line, lot and serial when the caller names them) or everything, an optional date, and the caller's operation
key. A caller can also name the invoice payment to refund for the credit's taxed total: the money goes back on
the invoice of the note, from what that payment paid there, and the payment itself stays as it is.

The key is the caller's, one per credit in the company's books. A credit sent again under a key that already
made a note answers that note and posts nothing more. A caller whose credited lines came from stock declares
`stock.return_in?`, as a caller of `make_invoice` with stock lines declares `stock.issue?`: the goods come back
inside the note, never beside it.
"""
from __future__ import annotations

import datetime as dt
import uuid
import json
from decimal import Decimal

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.makers import card_plugin
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.previews import CardRow, PreviewBase, card_rows_of

from . import credit_notes as cn
from . import make_invoice as mi
from . import payment_services as payments
from . import service as s
from . import stock_sales as ss
from . import tables as t
from .invoices import _invoice_rows, _period

# The stored key of a credit made through these services: one per company and caller key, so two companies
# that send the same key word never meet, and no stored key is ever an approval's own.
_KEYS = uuid.uuid5(uuid.NAMESPACE_URL, "erpclaw:sales:make_credit_note")


class CreditItemIn(ServiceModel):
    """One thing that comes back: the item by its id and how many, and the invoice line, the lot and the serial
    when the caller names them. A line with no item is named by its number (`line`) or its exact `text`, and
    goes back by `amount` as on the invoice line, or all that is left of it when no amount is sent."""
    item_id: str | None = None
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    line: int | None = Field(default=None, ge=1, le=99)
    lot: str | None = Field(default=None, max_length=140)
    serial: str | None = Field(default=None, max_length=140)
    text: str | None = Field(default=None, max_length=300)
    amount: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)

    @model_validator(mode="after")
    def _by_quantity_or_by_amount(self):
        if self.item_id:
            if self.quantity is None:
                raise ValueError("an item that comes back needs a quantity")
            if self.text or self.amount is not None:
                raise ValueError("text and amount are for a line with no item; an item comes back by quantity")
        else:
            if self.line is None and not self.text:
                raise ValueError("a line with no item is named by its number or by its exact text")
            if self.quantity is not None or self.lot or self.serial:
                raise ValueError("a line with no item goes back by amount, with no quantity, lot or serial")
        return self


class RefundPart(ServiceModel):
    payment: str = Field(min_length=1, max_length=40)
    account_id: str
    method: str | None = Field(default=None, max_length=60)
    reference: str | None = Field(default=None, max_length=140)


class MakeCreditNoteIn(ServiceModel):
    invoice: str = Field(min_length=1, max_length=30)  # its number, e.g. INV-2026-00003
    items: list[CreditItemIn] | None = Field(default=None, max_length=20)
    everything: bool = False
    date: dt.date | None = None  # the note's date; today when none
    operation_key: str = Field(min_length=1, max_length=60)

    refund: RefundPart | None = None

    @field_validator("operation_key", mode="before")
    @classmethod
    def _strip_key(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _items_or_everything(self):
        if bool(self.items) == self.everything:
            raise ValueError("a credit note names what comes back, or credits everything, not both")
        return self


class ReturnedLine(ServiceModel):
    """One credited line as the customer reads it: exact decimal text, no cost."""
    item: str
    unit: str
    quantity: str
    rate: str
    amount: str


class MakeCreditNoteOut(PreviewBase):
    returned: list[ReturnedLine] | None = Field(default=None, exclude_if=lambda v: v is None)  # with a refund
    refund_number: str | None = Field(default=None, exclude_if=lambda v: v is None)
    reversed: str | None = Field(default=None, exclude_if=lambda v: v is None)
    new_payment: str | None = Field(default=None, exclude_if=lambda v: v is None)
    credit_note_id: str | None  # none in the preview of a new note
    number: str | None  # none in the preview of a new note
    invoice: str  # the credited invoice's number
    total: str  # what comes off the invoice, its tax included: exact decimal text
    outstanding: str  # what the invoice still owes after the note
    posting_date: dt.date


def _authorize(ctx: Ctx) -> None:
    """The approved card's plugin must be sales or declare this write."""
    from erpclaw_core.plugins import declares_service

    plugin = card_plugin(ctx)
    if plugin is None or (plugin != "sales" and not declares_service(plugin, "sales.make_credit_note")):
        raise Refusal("A credit note is made only inside the commit of an approved card that declares it.",
                      "not_approved")


def _stored_key(ctx: Ctx, inp: MakeCreditNoteIn) -> str:
    return str(uuid.uuid5(_KEYS, f"{ctx.company_id}:{inp.operation_key}"))


def _item_name(ctx: Ctx, n: int, item_id: str) -> str:
    """The item's stored name, which the tool's plan resolves back to exactly this item."""
    name = ctx.conn.execute(select(m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).scalar_one_or_none()
    if name is None:
        raise Refusal(f"{ctx.company_name} has no such item.", "item_unknown", field=f"items.{n}.item_id")
    return name


def _tool_input(ctx: Ctx, inp: MakeCreditNoteIn) -> cn.CreateCreditNote:
    """The tool's own input for the same credit: each item by its stored name."""
    items = None if inp.everything else [
        cn.CreditItem(item=_item_name(ctx, n, li.item_id), quantity=li.quantity, line=li.line, lot=li.lot,
                      serial=li.serial) if li.item_id else
        cn.CreditItem(line=li.line, text=li.text, amount=li.amount)
        for n, li in enumerate(inp.items or [])]
    return cn.CreateCreditNote(invoice=inp.invoice, items=items, everything=inp.everything, date=inp.date)


def _posting(ctx: Ctx, plan) -> list:
    """The note's posting as the tool's commit writes it: a taxed note takes its tax back on each tax's account."""
    if not plan.by_tax:
        return plan.posting_lines(ctx)
    return [*ss.returns_legs(ctx, plan, plan.untaxed), *s.credit_tax_lines(ctx, plan.by_tax),
            ledger.Line(ledger.account_by_number(ctx, s.AR)["id"], credit=plan.total, party_id=plan.customer["id"]),
            *plan.stock_lines]


def _read_set(ctx: Ctx, plan) -> list[list[str]]:
    """The rows the caller's card binds: the tool's read set for the same credit, each row once."""
    rows = [("company", ctx.company_id), _period(ctx, plan.when), *_invoice_rows(ctx, plan.invoice),
            *plan.read_set,
            *[("dimension_value", row["id"]) for tag in plan.tag_rows for row in tag.values()]]
    seen, out = set(), []
    for row in rows:
        if tuple(row) not in seen:
            seen.add(tuple(row))
            out.append([row[0], row[1]])
    return out


def _card_rows(ctx: Ctx, tool: cn.CreateCreditNote) -> list[dict]:
    """The rows of the tool's own card for the same credit, in its words and its order."""
    return card_rows_of(cn.preview_credit_note(ctx, tool).card)


def _stored(ctx: Ctx, key: str) -> dict | None:
    """The note a key already made, answered as it stands: its figures, its posting, and the rows it rests on."""
    said = cn.credit_note_by_key(ctx, key)
    if said is None:
        return None
    note = dict(ctx.conn.execute(select(t.credit_note).where(
        t.credit_note.c.company_id == ctx.company_id, t.credit_note.c.operation_key == key)).mappings().one())
    # A later return can reverse the replacement payment and change the invoice again.
    # Keep the first combined answer, including the card rows and the original repayment documents.
    saved = ctx.conn.scalar(select(m.audit_log.c.detail).where(
        m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.document_id == note["id"],
        m.audit_log.c.action == "credit_with_refund"))
    if saved:
        return json.loads(saved)
    inv = ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == note["invoice_id"])).mappings().one()
    return {"credit_note_id": note["id"], "number": note["number"], "invoice": inv["number"],
            "total": format(to_decimal(note["total"]), "f"), "outstanding": format(to_decimal(inv["outstanding"]), "f"),
            "posting_date": note["posting_date"].isoformat(),
            "lines": mi.output_lines(ctx, mi.posted_lines(ctx, "sales_credit_note", note["id"])),
            "read_set": [["company", ctx.company_id], ["sales_credit_note", note["id"]]],
            "card_rows": [CardRow(label="Credit note", value=said.text).model_dump()]}


def _combined(ctx, inp, tool):
    inv = s.find_invoice(ctx, inp.invoice)
    pay = s.find_payment(ctx, inp.refund.payment)
    allocations = ctx.conn.execute(select(t.allocation).where(
        t.allocation.c.company_id == ctx.company_id,
        (t.allocation.c.payment_id == pay["id"]) | (t.allocation.c.invoice_id == inv["id"]))).mappings().all()
    if not any(row["invoice_id"] == inv["id"] and row["payment_id"] == pay["id"] for row in allocations):
        raise Refusal(f"{pay['number']} did not pay {inv['number']}.", "refund_wrong_invoice")
    # Price the quantities at their original rates and taxes before planning the repayment.
    priced = cn._credit_plan(ctx, tool, refunding=to_decimal(inv["total"]))
    try:
        # the money of a credit note stands on the invoice of the note, never on the payment's money ahead
        refund = payments._refund_plan(ctx, payments.CustomerRefundIn(
            **inp.refund.model_dump(), date=priced.when, amount={"value": str(priced.total), "currency": ctx.currency}),
            note_invoice=inv)
    except Refusal as exc:
        if exc.code == "refund_exceeds_payment":
            available = min(to_decimal(pay["amount"]) - payments._earlier_refunds(ctx, pay["id"]),
                            s.paid_on(ctx, inv["id"], pay["id"]), max(s.paid_on(ctx, inv["id"]), Decimal(0)))
            exc.data.update(amount=str(priced.total), available=str(quantize(available, ctx.currency)))
        raise
    # the refund itself is its effect on the invoice: it owes that money again before the note takes it off
    effect = sum((take for _, _, take in refund.credit.on_invoices), Decimal(0))
    plan = cn._credit_plan(ctx, tool, refunding=effect)
    legs = [*refund.credit.posting_lines(), *_posting(ctx, plan)]
    reads = [*_read_set(ctx, plan), *payments._refund_read_set(ctx, refund),
             *(("sales_payment_allocation", row["id"]) for row in allocations),
             *(("sales_payment", row["payment_id"]) for row in allocations),
             *(("account", ln.account_id) for ln in legs), *(("item", cl.item["id"]) for cl in plan.lines if cl.item)]
    for allocation in ctx.conn.execute(select(t.refund_allocation).where(
            t.refund_allocation.c.company_id == ctx.company_id, t.refund_allocation.c.payment_id == pay["id"])).mappings():
        reads.extend([(t.refund_allocation.name, allocation["id"]), (t.refund.name, allocation["refund_id"])])
    prior_lines = select(t.credit_note.c.id, t.credit_note_line.c.id).join(t.credit_note_line).where(
        t.credit_note.c.company_id == ctx.company_id, t.credit_note.c.invoice_id == inv["id"])
    for note_id, line_id in ctx.conn.execute(prior_lines):
        reads.extend([("sales_credit_note", note_id), ("sales_credit_note_line", line_id)])
    rows = [row for row in card_rows_of(cn.credit_card(ctx, tool, plan, refunding=True).card)
            if "no payment or refund is recorded" not in row["value"]]
    rows.append(CardRow(label="Refund", value=f"{fmt(refund.amount, ctx.currency)} {ctx.currency} from {pay['number']}, on {inv['number']}",
                        figures=[{"text": format(quantize(refund.amount, ctx.currency), "f"), "kind": "amount"}]
                        ).model_dump())
    bound_rows = [[str(name), identifier] for name, identifier in sorted(set(map(tuple, reads)))]
    answer = dict(credit_note_id=None, number=None, invoice=inv["number"], total=str(plan.total),
                  outstanding=str(plan.outstanding), posting_date=plan.when.isoformat(), lines=mi.output_lines(ctx, legs),
                  read_set=bound_rows, card_rows=rows,
                  returned=[dict(item=cl.label, unit=cl.item["unit"] if cl.item else "unit",
                                 quantity=fmt_qty(cl.qty),
                                 rate=fmt_rate(cl.invoice_line["rate"] if cl.item else cl.amount,
                                               ctx.currency).replace(",", ""),
                                 amount=format(quantize(cl.amount, ctx.currency), "f")) for cl in plan.lines])
    return refund, answer


def preview_make_credit_note(ctx: Ctx, inp: MakeCreditNoteIn) -> dict:
    """Every check the write runs, writing nothing: the tool's plan for the same credit, with its figures, its
    posting, its card rows and the rows to bind. A key that already made a note answers that note."""
    repeat = _stored(ctx, _stored_key(ctx, inp))
    if repeat is not None:
        return repeat
    tool = _tool_input(ctx, inp)
    if inp.refund:
        return _combined(ctx, inp, tool)[1]
    plan = cn._credit_plan(ctx, tool)
    clean = ledger.check_post(ctx, plan.when, "sales_credit_note", None, _posting(ctx, plan))
    return {"credit_note_id": None, "number": None, "invoice": plan.invoice["number"],
            "total": format(plan.total, "f"), "outstanding": format(plan.outstanding, "f"),
            "posting_date": plan.when.isoformat(), "lines": mi.output_lines(ctx, clean),
            "read_set": _read_set(ctx, plan), "card_rows": _card_rows(ctx, tool)}


def make_credit_note(ctx: Ctx, inp: MakeCreditNoteIn) -> dict:
    """Make the credit note through the tool's commit, under the chain head every posting of these books takes
    first, so a repeated key is found before anything is planned. A key that already made a note answers that
    note and posts nothing more."""
    _authorize(ctx)
    ledger.lock_chain(ctx)
    key = _stored_key(ctx, inp)
    repeat = _stored(ctx, key)
    if repeat is not None:
        return repeat
    tool = _tool_input(ctx, inp)
    if inp.refund:
        refund, answer = _combined(ctx, inp, tool)
        applied = payments.write_refund_plan(ctx, refund, key)
        fresh = cn._credit_plan(ctx, tool)
        if fresh.total != refund.amount or fresh.outstanding != Decimal(answer["outstanding"]):
            raise Refusal("The invoice changed. Review the return again.", "conflict")
        cn.write_credit_plan(ctx, fresh, key)
        note = ctx.conn.execute(select(t.credit_note.c.id, t.credit_note.c.number).where(
            t.credit_note.c.company_id == ctx.company_id, t.credit_note.c.operation_key == key)).one()
        answer.update(credit_note_id=note.id, number=note.number)
        answer.update(refund_number=applied["refund_number"])
        audit(ctx, "credit_with_refund", "sales_credit_note", note.id, detail=answer)
        return answer
    plan = cn._credit_plan(ctx, tool)
    rows = _read_set(ctx, plan)
    card_rows = _card_rows(ctx, tool)
    cn.commit_credit_note(ctx, tool, key)
    note = dict(ctx.conn.execute(select(t.credit_note).where(
        t.credit_note.c.company_id == ctx.company_id, t.credit_note.c.operation_key == key)).mappings().one())
    inv = ctx.conn.execute(select(t.invoice.c.outstanding).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == note["invoice_id"])).scalar_one()
    return {"credit_note_id": note["id"], "number": note["number"], "invoice": plan.invoice["number"],
            "total": format(to_decimal(note["total"]), "f"), "outstanding": format(to_decimal(inv), "f"),
            "posting_date": note["posting_date"].isoformat(),
            "lines": mi.output_lines(ctx, mi.posted_lines(ctx, "sales_credit_note", note["id"])),
            "read_set": rows, "card_rows": card_rows}


PREVIEW_MAKE_CREDIT_NOTE = Service("preview_make_credit_note", "read", MakeCreditNoteIn, MakeCreditNoteOut,
                                   preview_make_credit_note)
MAKE_CREDIT_NOTE = Service("make_credit_note", "write", MakeCreditNoteIn, MakeCreditNoteOut, make_credit_note)

SERVICES = [PREVIEW_MAKE_CREDIT_NOTE, MAKE_CREDIT_NOTE]

DECLARES: dict = {}
