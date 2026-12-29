"""Sales credit notes.

Moved out of `__init__.py`; a move only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, field_validator, model_serializer, model_validator
from sqlalchemy import select

from erpclaw_core import dimensions, ledger, outbox
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import (ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract, inline_refs,
                                    planned_text, state_token)
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.periods import Period
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_card_rows
from erpclaw_core.textkey import text_key

from . import attachments as at
from . import deposits as dp
from . import discounts as d
from . import pay_links as pl
from . import refunds as rf
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import unit_doubts as ud
from . import unit_words as uw

from .invoices import (NO_TAX_NOTICE, Number, _invoice_rows, _label, _money, _period, _stock_books)


# ---------- create_credit_note ----------

class CreditItem(Input):
    item: str | None = Field(
        default=None, max_length=200, exclude_if=ss.not_named,
        description="Item name exactly as the owner said it. Leave it out for a line that has no item, "
                    "such as shipping or a fee.")
    quantity: Number | None = Field(
        default=None, exclude_if=ss.not_named, description=uw.QUANTITY_BACK_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=ss.not_named, description=uw.UNIT_FIELD_COUNT)
    line: int | None = Field(
        default=None, ge=1, le=99, description="The invoice line's number, only when the owner named one.")
    text: str | None = Field(
        default=None, max_length=300, exclude_if=ss.not_named,
        description="For a line with no item: its exact text on the invoice, only when the owner named no number.")
    amount: Number | None = Field(
        default=None, exclude_if=ss.not_named,
        description="For a line with no item: the amount that goes back, as on the invoice line (a tax inside "
                    "the price counts). Leave it out for all that is left of the line.")
    lot: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The lot the goods come back into, only when the owner named one.")
    serial: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The serial number that comes back, only when the owner named one.")

    @model_validator(mode="after")
    def _by_quantity_or_by_amount(self):
        if self.item:
            if self.quantity is None:
                raise ValueError("an item that comes back needs a quantity")
            if self.text or self.amount is not None:
                raise ValueError("text and amount are for a line with no item; an item comes back by quantity")
        else:
            if self.line is None and not self.text:
                raise ValueError("a line with no item is named by its number or by its exact text")
            if self.quantity is not None or self.unit or self.lot or self.serial:
                raise ValueError("a line with no item goes back by amount, with no quantity, unit, lot or serial")
        return self


class CreateCreditNote(Input):
    invoice: str = Field(
        description="The invoice it credits, e.g. INV-2026-00003.", max_length=30)
    items: list[CreditItem] | None = Field(
        default=None, max_length=20, description="What comes back, unless the owner credits everything.")
    everything: bool = Field(
        default=False, description="true only if the owner credits the whole invoice.")
    date: dt.date | None = Field(
        default=None, description="The credit note's date, only if the owner said one (ISO).")
    refund_from: str | None = Field(
        default=None, max_length=200, exclude_if=ss.not_named,
        description="The bank account the money goes back from, only when the owner gives the money back with "
                    "the credit note (the invoice is paid, so the credit is more than it owes).")

    @model_validator(mode="after")
    def _items_or_everything(self):
        if bool(self.items) == self.everything:
            raise ValueError("a credit note names what comes back, or credits everything, not both")
        return self


def _in_stock_units(ctx: Ctx, inp: CreateCreditNote) -> tuple[CreateCreditNote, list]:
    """The credit note as every later step reads it: each line said in a unit put into the item's stock unit, once,
    here; and beside it what each line said, for the card only."""
    if not inp.items or not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items or [])
    lines, said = uw.in_stock_units(ctx, inp.items, ctx.currency, priced=False)
    return inp.model_copy(update={"items": lines}), said


def _credit_plan(ctx: Ctx, inp: CreateCreditNote, *, refunding: Decimal = Decimal(0)) -> ss.CreditPlan:
    """A credit note's plan with its tax overlaid: the stock plan, then each credited line's stored invoice
    taxes pro-rated (never recomputed). Untaxed stays the stock plan with empty tax; taxed carries the
    untaxed credit, the per-line and per-tax totals, the sales leg and the tax reads, checked as posted."""
    inv = s.find_invoice(ctx, inp.invoice)
    if inv["rate"] is not None:  # a foreign invoice keeps both figures; crediting it is not in 3.0
        raise Refusal("A credit note on a foreign invoice is not in ERPClaw yet.", "foreign_credit_unsupported")
    asked = None if inp.everything else [
        (find_item(ctx, li.item), to_decimal(li.quantity), li.line, ss.named_fields(lot=li.lot, serial=li.serial))
        if li.item else (None, None if li.amount is None else to_decimal(li.amount), li.line, {"text": li.text})
        for li in inp.items]
    plan = ss.plan_credit(ctx, inv, asked, inp.date or ctx.today, refunding=refunding)
    s.refuse_if_income_counted(ctx, inv, [cl.invoice_line["id"] for cl in plan.lines])
    plan.tag_rows = [dimensions.validate(ctx, mapping)  # type: ignore[attr-defined]  (as below)
                     for mapping in ss.credit_tag_maps(ctx, plan)]
    numbered = ss.invoice_lines_numbered(ctx, inv)
    so_far = ss.credited(ctx, [ln["id"] for _, ln in numbered])
    picked = [(cl.number, cl.invoice_line, cl.qty, cl.amount) for cl in plan.lines]
    overlay = s.plan_credit_tax(ctx, inv, picked, so_far, ss.discounted_nets(ctx, inv, numbered))
    for cl, inside in zip(plan.lines, overlay.inside, strict=True):
        cl.inside = inside
    # the net credit before its tax: each line's amount less the price-included tax already inside it
    plan.untaxed = plan.total - sum(overlay.inside, Decimal(0))  # type: ignore[attr-defined]
    plan.line_taxes = overlay.lines  # type: ignore[attr-defined]  # per credit line, in pick order
    plan.by_tax = overlay.by_tax  # type: ignore[attr-defined]  # per tax, ordered by name
    plan.shown_tax = overlay.shown  # type: ignore[attr-defined]  # the same, with the taxes that come to 0.00
    # the rows the note stores (its own taxes, also at 0.00) are read, whether or not the posting carries a tax
    # a whole credit of a final reads each deposit that it puts back
    plan.read_set = sorted(set([*plan.read_set, *[("account", cl.account["id"]) for cl in plan.lines if cl.account],
                               *[("sales_invoice", cl.invoice_line["deposit_invoice_id"]) for cl in plan.lines
                                 if cl.invoice_line.get("deposit_invoice_id") is not None],
                               *[("tax_line", i) for i in overlay.stored_ids],
                                *[("tax_rate", i) for i in overlay.rate_ids]]))
    if not overlay.by_tax:
        return plan
    taxed_total = plan.total + overlay.excluded  # an included tax is inside plan.total, never added on top
    owed = to_decimal(inv["outstanding"]) + refunding
    if taxed_total > owed:
        raise Refusal(f"{inv['number']} owes {owed} now; a credit of {taxed_total} would leave money owed to "
                      "the customer. To give the money back with the credit note, send refund_from with the bank "
                      "account.", "refund_not_available")
    plan.total = taxed_total
    plan.outstanding = owed - taxed_total
    plan.status = s.invoice_status(ctx, inv, plan.outstanding, "credit_note", kept=-refunding, credits=taxed_total)
    # a taxed credit mirrors the invoice's posting, whose income leg is sales
    plan.returns_account = ledger.account_by_number(ctx, s.SALES)
    ledger.check_post(ctx, plan.when, "sales_credit_note", None,  # the posting it will make
                      [*ss.returns_legs(ctx, plan, plan.untaxed),
                       *s.credit_tax_lines(ctx, plan.by_tax),
                       ledger.Line(ledger.account_by_number(ctx, s.AR)["id"], credit=plan.total,
                                   party_id=plan.customer["id"]),
                       *plan.stock_lines])
    return plan


def _plan_with_money(ctx: Ctx, inp: CreateCreditNote):
    """The note's plan, and the money it gives back (a refund plan on the invoice) when the owner sends
    `refund_from` and the credit is more than the invoice owes; else no money."""
    if not inp.refund_from:
        return _credit_plan(ctx, inp), None
    inv = s.find_invoice(ctx, inp.invoice)
    priced = _credit_plan(ctx, inp, refunding=to_decimal(inv["total"]))  # its figures, before the money is known
    money = priced.total - to_decimal(inv["outstanding"])
    if money <= 0:
        return _credit_plan(ctx, inp), None
    back = rf.money_back_plan(ctx, inv, money, inp.refund_from, priced.when)
    return _credit_plan(ctx, inp, refunding=money), back


def preview_credit_note(ctx: Ctx, inp: CreateCreditNote) -> Preview:
    inp, said = _in_stock_units(ctx, inp)
    plan, back = _plan_with_money(ctx, inp)
    return credit_card(ctx, inp, plan, money_back=back, said=said)


def credit_card(ctx, inp, plan, *, refunding=False, money_back=None, said=()):
    inv, sh = plan.invoice, Shown(ctx.currency)
    status = inv["status"].replace("_", " ")
    owed = sh.amount(to_decimal(inv["outstanding"]))  # each figure recorded in the order the line reads it
    paid = f"{sh.amount(plan.paid)} paid" if plan.paid else "nothing paid"
    sh.line("Invoice", f"{inv['number']}: {status}, {owed} outstanding, {paid}")
    sh.line("Customer", _label(ctx, inv["customer_id"]))
    book_units = uw.books_units(ctx, [cl.item for cl in plan.lines], said)
    for k, (cl, slot) in enumerate(zip(plan.lines, plan.line_taxes)):
        if cl.item is None:  # by amount, back to the account it was posted to
            value = f"{cl.label} {sh.amount(cl.amount)}"
        else:
            value = (f"line {cl.number}: {fmt_qty(cl.qty)} x {cl.item['name']} @ "
                     f"{sh.unit_price(cl.invoice_line['rate'])} = {sh.amount(cl.amount)}")
        for item in slot.taxes:
            value += f" plus {item['name']} {sh.amount(item['amount'])}"
        if cl.item is None:
            value += f", back to {ss.account_words(cl.account)}."
        else:
            value = uw.with_unit_words(ctx, sh, value, cl.item, cl.qty, book_units,
                                       said[k] if k < len(said) else None, cl.invoice_line["rate"])
            # (no amount: the bracket's price is checked against count x rate, the line before the discount)
        sh.line("Credit", value)
        for p in cl.parts:  # where each quantity goes back against, and at what cost: inside the digest
            sh.line("Back into stock", f"{fmt_qty(p.qty)} into {p.warehouse_name} against {p.against} at "
                                       f"{sh.amount(p.cost)}")
            show_card_rows(sh, p.card_rows)
    # a credit with no unit of a line that was whole cases, and is not: a warning for each case line
    picked = [(k + 1, cl, said[k] if k < len(said) else None) for k, cl in enumerate(plan.lines)
              if cl.item is not None]
    ud.show(sh, ud.Doubts() if refunding else ud.find(
        ctx, plan.customer["id"], [ud.Line(cl.item, cl.qty, None, sd, to_decimal(cl.invoice_line["quantity"]))
                                   for _, cl, sd in picked], ctx.currency, credit=True,
        numbers=[n for n, _, _ in picked]))
    sh.line("Total credit", _money(sh, plan.total))
    sh.line("Outstanding after", _money(sh, plan.outstanding))
    if money_back is not None:
        sh.line("Refund", f"Money back {sh.amount(money_back.amount)} from {money_back.bank['number']} "
                          f"{money_back.bank['name']}.")
    deposit_words = dp.given_back_words(ctx, sh, inv, _deposit_rows(plan))
    if deposit_words:
        sh.line("Deposit", " ".join(deposit_words))
    sh.line("Date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if plan.shown_tax:
        if plan.by_tax:
            sh.line("Untaxed", f"{sh.amount(plan.untaxed)} {sh.currency}")
        for item in plan.shown_tax:
            sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
    elif s.tax_on(ctx):
        sh.line("Tax", s.NO_LINE_TAX)
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    names = {plan.returns_account["id"]: plan.returns_account["name"],
             **{cl.account["id"]: cl.account["name"] for cl in plan.lines if cl.account is not None}}
    for leg in ss.returns_legs(ctx, plan, plan.untaxed if plan.by_tax else plan.total):
        # each leg names the account it posts to; a deposit put back on its account is a credit
        row = (f"{names[leg.account_id]} +{sh.amount(leg.debit)}" if leg.debit
               else f"{names[leg.account_id]} -{sh.amount(leg.credit)}")
        if leg.dimensions:
            row += f"; tags {dimensions.card_tags(leg.dimensions)}"
        sh.book(row)
    for item in plan.by_tax:
        if item["amount"] > 0:
            sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
        else:  # the tax of a deposit put back
            sh.book(f"{item['name']} -{sh.amount(-item['amount'])}")
    sh.book(f"Accounts Receivable ({plan.customer['name']}) -{sh.amount(plan.total)}")
    _stock_books(sh, ctx, plan.stock_lines)
    if money_back is not None:
        sh.book(f"Accounts Receivable ({plan.customer['name']}) +{sh.amount(money_back.amount)}")
        sh.book(f"{money_back.bank['number']} {money_back.bank['name']} -{sh.amount(money_back.amount)}")
        sh.book("The invoice is credited, and the money goes back on it.")
    elif refunding:
        sh.book("The invoice is credited, and the named payment is refunded with it.")
    else:
        sh.book("The invoice is credited, not paid: no payment or refund is recorded.")
    link_words = pl.note(ctx, sh, [inv["number"]], "credited")
    sh.title("Create a credit note")
    return Preview(sh.card(), state_token(inv["id"], inv["status"], inv["outstanding"], plan.when, plan.total,
                                     s.tax_on(ctx), *link_words,
                                     *[(p["id"], take) for p, _, take in (money_back.on_invoices if money_back else [])],
                                     *[(c.invoice_line["id"], c.qty, c.amount,
                                        *[(p.voucher_id, p.stock_line, p.lot, p.serial, p.qty, p.cost) for p in c.parts])
                                       for c in plan.lines],
                                     *[(item["tax_id"], item["base"], item["amount"])
                                       for slot in plan.line_taxes for item in slot.taxes],
                                     *[f"{name}={row['id']}" for tag in plan.tag_rows
                                       for name, row in sorted(tag.items())]),
                   needs=ApprovalNeeds(amount=plan.total))  # the credit total, taxed or untaxed, in books money


def _deposit_rows(plan) -> list[tuple[str | None, Decimal, dict]]:
    """The note's lines without an item, as the deposit words read them: the deposit a line puts back (or None),
    its amount and its account."""
    return [(cl.invoice_line.get("deposit_invoice_id"), cl.amount, cl.account) for cl in plan.lines
            if cl.item is None]


def read_set_credit_note(ctx: Ctx, inp: CreateCreditNote) -> list[tuple[str, str]]:
    inp, _ = _in_stock_units(ctx, inp)
    plan, back = _plan_with_money(ctx, inp)
    money = [("account", back.bank["id"]), *[("sales_payment", p["id"]) for p, _, _ in back.on_invoices]] if back else []
    return [("company", ctx.company_id), _period(ctx, plan.when), *_invoice_rows(ctx, plan.invoice),
            *plan.read_set, *money,
            *[("dimension_value", row["id"]) for tag in plan.tag_rows for row in tag.values()]]


def _credit_result(ctx: Ctx, cn: dict) -> Result:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == cn["invoice_id"])).mappings().one()
    sh = Shown(ctx.currency)
    total = _money(sh, to_decimal(cn["total"]), "total", cn["number"])
    left = _money(sh, to_decimal(inv["outstanding"]), "outstanding", inv["number"])
    line = t.credit_note_line
    bare = [(r.deposit_invoice_id, to_decimal(r.amount), dict(ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id, m.account.c.id == r.account_id)).mappings().one()))
            for r in ctx.conn.execute(select(line.c.deposit_invoice_id, line.c.amount, line.c.account_id).where(
                line.c.company_id == ctx.company_id, line.c.credit_note_id == cn["id"], line.c.item_id.is_(None),
                line.c.account_id.is_not(None)).order_by(line.c.line_no))]
    figures = [total, left]
    words = "".join(f" {w}" for w in dp.given_back_words(ctx, sh, dict(inv), bare, figures))
    return Result(f"Saved credit note {cn['number']} against {inv['number']}: {total}; {inv['number']} now has "
                  f"{left} outstanding.{words}", {"number": cn["number"], "total": str(cn["total"])}, figures,
                  sh.amounts)


def commit_credit_note(ctx: Ctx, inp: CreateCreditNote, key: str) -> Result:
    inp, _ = _in_stock_units(ctx, inp)
    plan, back = _plan_with_money(ctx, inp)
    if back is None:
        return write_credit_plan(ctx, plan, key)
    made = rf.apply_refund(ctx, back)  # the money first: the invoice owes it again, then the note takes it off
    fresh = _credit_plan(ctx, inp)
    if fresh.total != plan.total or fresh.outstanding != plan.outstanding:
        raise Refusal("The invoice changed. Review the credit note again.", "conflict")
    result = write_credit_plan(ctx, fresh, key)
    sh = Shown(ctx.currency)
    shown = _money(sh, back.amount, "refund", made["number"])
    return Result(f"{result.text} Refund {made['number']}: {shown} back from {back.bank['number']} "
                  f"{back.bank['name']}.", {**result.data, "refund": made["number"]}, [*result.figures, shown],
                  [*result.amounts, *sh.amounts])


def write_credit_plan(ctx, plan, key):
    r = s.credit_taxed(ctx, plan, key) if plan.by_tax else ss.credit(ctx, plan, key)
    pl.switch_off(ctx, [plan.invoice["number"]], "credited")
    return _credit_result(ctx, dict(ctx.conn.execute(select(t.credit_note).where(
        t.credit_note.c.id == r["id"])).mappings().one()))


def credit_note_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.credit_note).where(t.credit_note.c.operation_key == key)).mappings().first()
    return None if r is None else _credit_result(ctx, dict(r))


# ---------- contracts (moved with the actions; registration finds this module) ----------

CREATE_CREDIT_NOTE = WriteContract(
    "create_credit_note", "sales", "write",
    "Credit an invoice for goods returned or billed in error.",
    CreateCreditNote, preview=preview_credit_note, commit=commit_credit_note,
    find_by_operation_key=credit_note_by_key, read_set=read_set_credit_note,
    amounts=("total", "outstanding", "refund", "deposit"),
    planned=None, moves_money=True, policy_class="ask")

CONTRACTS = [CREATE_CREDIT_NOTE]
