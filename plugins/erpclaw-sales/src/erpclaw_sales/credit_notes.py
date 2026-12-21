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
from erpclaw_core.textkey import text_key

from . import attachments as at
from . import discounts as d
from . import pay_links as pl
from . import service as s
from . import stock_sales as ss
from . import tables as t

from .invoices import (NO_TAX_NOTICE, Number, _invoice_rows, _label, _money, _period, _stock_books)


# ---------- create_credit_note ----------

class CreditItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description="How many come back, as the owner said.")
    line: int | None = Field(
        default=None, ge=1, le=99, description="The invoice line's number, only when the owner named one.")
    lot: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The lot the goods come back into, only when the owner named one.")
    serial: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The serial number that comes back, only when the owner named one.")


class CreateCreditNote(Input):
    invoice: str = Field(
        description="The invoice it credits, e.g. INV-2026-00003.", max_length=30)
    items: list[CreditItem] | None = Field(
        default=None, max_length=20, description="What comes back, unless the owner credits everything.")
    everything: bool = Field(
        default=False, description="true only if the owner credits the whole invoice.")
    date: dt.date | None = Field(
        default=None, description="The credit note's date, only if the owner said one (ISO).")

    @model_validator(mode="after")
    def _items_or_everything(self):
        if bool(self.items) == self.everything:
            raise ValueError("a credit note names what comes back, or credits everything, not both")
        return self


def _credit_plan(ctx: Ctx, inp: CreateCreditNote, *, refunding: Decimal = Decimal(0)) -> ss.CreditPlan:
    """A credit note's plan with its tax overlaid: the stock plan, then each credited line's stored invoice
    taxes pro-rated (never recomputed). Untaxed stays the stock plan with empty tax; taxed carries the
    untaxed credit, the per-line and per-tax totals, the sales leg and the tax reads, checked as posted."""
    inv = s.find_invoice(ctx, inp.invoice)
    if inv["rate"] is not None:  # a foreign invoice keeps both figures; crediting it is not in 3.0
        raise Refusal("A credit note on a foreign invoice is not in ERPClaw yet.", "foreign_credit_unsupported")
    asked = None if inp.everything else [(find_item(ctx, li.item), to_decimal(li.quantity), li.line,
                                                 ss.named_fields(lot=li.lot, serial=li.serial))
                                        for li in inp.items]
    plan = ss.plan_credit(ctx, inv, asked, inp.date or ctx.today, refunding=refunding)
    s.refuse_if_income_counted(ctx, inv, [cl.invoice_line["id"] for cl in plan.lines])
    plan.tag_rows = [dimensions.validate(ctx, mapping)  # type: ignore[attr-defined]  (as below)
                     for mapping in ss.credit_tag_maps(ctx, plan)]
    numbered = ss.invoice_lines_numbered(ctx, inv)
    so_far = ss.credited(ctx, [ln["id"] for _, ln in numbered])
    picked = [(cl.number, cl.invoice_line, cl.qty) for cl in plan.lines]
    overlay = s.plan_credit_tax(ctx, inv, picked, so_far)
    for cl, inside in zip(plan.lines, overlay.inside, strict=True):
        cl.inside = inside
    # the net credit before its tax: each line's amount less the price-included tax already inside it
    plan.untaxed = plan.total - sum(overlay.inside, Decimal(0))  # type: ignore[attr-defined]
    plan.line_taxes = overlay.lines  # type: ignore[attr-defined]  # per credit line, in pick order
    plan.by_tax = overlay.by_tax  # type: ignore[attr-defined]  # per tax, ordered by name
    if not overlay.by_tax:
        return plan
    taxed_total = plan.total + overlay.excluded  # an included tax is inside plan.total, never added on top
    owed = to_decimal(inv["outstanding"]) + refunding
    if taxed_total > owed:
        raise Refusal(f"{inv['number']} owes {owed} now; a credit of {taxed_total} would leave money owed to "
                      "the customer, and a refund is not available.", "refund_not_available")
    plan.total = taxed_total
    plan.outstanding = owed - taxed_total
    plan.status = "credited" if plan.outstanding == 0 else inv["status"]
    # a taxed credit mirrors the invoice's posting, whose income leg is sales
    plan.returns_account = ledger.account_by_number(ctx, s.SALES)
    plan.read_set = sorted(set([*plan.read_set, *[("tax_line", i) for i in overlay.stored_ids],
                                *[("tax_rate", i) for i in overlay.rate_ids]]))
    ledger.check_post(ctx, plan.when, "sales_credit_note", None,  # the posting it will make
                      [*ss.returns_legs(ctx, plan, plan.untaxed),
                       *s.credit_tax_lines(ctx, plan.by_tax),
                       ledger.Line(ledger.account_by_number(ctx, s.AR)["id"], credit=plan.total,
                                   party_id=plan.customer["id"]),
                       *plan.stock_lines])
    return plan


def preview_credit_note(ctx: Ctx, inp: CreateCreditNote) -> Preview:
    return credit_card(ctx, inp, _credit_plan(ctx, inp))


def credit_card(ctx, inp, plan, *, refunding=False):
    inv, sh = plan.invoice, Shown(ctx.currency)
    status = inv["status"].replace("_", " ")
    owed = sh.amount(to_decimal(inv["outstanding"]))  # each figure recorded in the order the line reads it
    paid = f"{sh.amount(plan.paid)} paid" if plan.paid else "nothing paid"
    sh.line("Invoice", f"{inv['number']}: {status}, {owed} outstanding, {paid}")
    sh.line("Customer", _label(ctx, inv["customer_id"]))
    for cl, slot in zip(plan.lines, plan.line_taxes):
        value = (f"line {cl.number}: {fmt_qty(cl.qty)} x {cl.item['name']} @ "
                 f"{sh.unit_price(cl.invoice_line['rate'])} = {sh.amount(cl.amount)}")
        for item in slot.taxes:
            value += f" plus {item['name']} {sh.amount(item['amount'])}"
        sh.line("Credit", value)
        for p in cl.parts:  # where each quantity goes back against, and at what cost: inside the digest
            sh.line("Back into stock", f"{fmt_qty(p.qty)} into {p.warehouse_name} against {p.against} at "
                                       f"{sh.amount(p.cost)}")
            ss.show_card_rows(sh, p.card_rows)
    sh.line("Total credit", _money(sh, plan.total))
    sh.line("Outstanding after", _money(sh, plan.outstanding))
    sh.line("Date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if plan.by_tax:
        sh.line("Untaxed", f"{sh.amount(plan.untaxed)} {sh.currency}")
        for item in plan.by_tax:
            sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
    elif s.tax_on(ctx):
        sh.line("Tax", s.NO_LINE_TAX)
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    for leg in ss.returns_legs(ctx, plan, plan.untaxed if plan.by_tax else plan.total):
        row = f"{plan.returns_account['name']} +{sh.amount(leg.debit)}"
        if leg.dimensions:
            row += f"; tags {dimensions.card_tags(leg.dimensions)}"
        sh.book(row)
    for item in plan.by_tax:
        sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
    sh.book(f"Accounts Receivable ({plan.customer['name']}) -{sh.amount(plan.total)}")
    _stock_books(sh, ctx, plan.stock_lines)
    if refunding:
        sh.book("The invoice is credited, and the named payment is refunded with it.")
    else:
        sh.book("The invoice is credited, not paid: no payment or refund is recorded.")
    link_words = pl.note(ctx, sh, [inv["number"]], "credited")
    sh.title("Create a credit note")
    return Preview(sh.card(), state_token(inv["id"], inv["status"], inv["outstanding"], plan.when, plan.total,
                                     s.tax_on(ctx), *link_words,
                                     *[(c.invoice_line["id"], c.qty, c.amount,
                                        *[(p.voucher_id, p.stock_line, p.qty, p.cost) for p in c.parts])
                                       for c in plan.lines],
                                     *[(item["tax_id"], item["base"], item["amount"])
                                       for slot in plan.line_taxes for item in slot.taxes],
                                     *[f"{name}={row['id']}" for tag in plan.tag_rows
                                       for name, row in sorted(tag.items())]),
                   needs=ApprovalNeeds(amount=plan.total))  # the credit total, taxed or untaxed, in books money


def read_set_credit_note(ctx: Ctx, inp: CreateCreditNote) -> list[tuple[str, str]]:
    plan = _credit_plan(ctx, inp)
    return [("company", ctx.company_id), _period(ctx, plan.when), *_invoice_rows(ctx, plan.invoice),
            *plan.read_set,
            *[("dimension_value", row["id"]) for tag in plan.tag_rows for row in tag.values()]]


def _credit_result(ctx: Ctx, cn: dict) -> Result:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == cn["invoice_id"])).mappings().one()
    sh = Shown(ctx.currency)
    total = _money(sh, to_decimal(cn["total"]), "total", cn["number"])
    left = _money(sh, to_decimal(inv["outstanding"]), "outstanding", inv["number"])
    return Result(f"Saved credit note {cn['number']} against {inv['number']}: {total}; {inv['number']} now has "
                  f"{left} outstanding.", {"number": cn["number"], "total": str(cn["total"])}, [total, left],
                  sh.amounts)


def commit_credit_note(ctx: Ctx, inp: CreateCreditNote, key: str) -> Result:
    return write_credit_plan(ctx, _credit_plan(ctx, inp), key)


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
    amounts=("total", "outstanding"),
    planned=None, moves_money=True, policy_class="ask")

CONTRACTS = [CREATE_CREDIT_NOTE]
