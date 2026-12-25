"""Invoice discounts: a percent or a fixed amount off, at creation or after submit.

A percent of the net, or a fixed amount, refused when it reaches the total,
posted to a discount account as a debit, in exact decimal text throughout.

Two paths, one rule. At creation, `create_invoice` takes a percent or a fixed
discount and posts the reduced total as income. After submit,
`apply_invoice_discount` posts the discount to account 4120 Discounts Given
against the receivable. Submitted invoices stay immutable: the after-submit
path writes a posting, never an edit.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customer_label
from erpclaw_core.money import MoneyError, fmt, fmt_qty, quantize, to_amount, to_decimal

from . import pay_links as pl
from . import service as s
from . import tables as t

DISCOUNT_ACCOUNT = "4120"  # Discounts Given, debit-normal income
RECEIVABLE = "1200"
VOUCHER = "sales_discount"


def _no_float(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


# A percent as the model sends it: a JSON number or exact text, never a float. The schema documents 0-100;
# the code refuses out-of-range values with discount_bad_percent, never invalid_field.
Percent = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=18, decimal_places=4),
                    WithJsonSchema({"type": "number", "minimum": 0, "maximum": 100})]

# A fixed discount as the model sends it: exact decimal text (or a whole number), never a float.
DiscountText = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=18, decimal_places=4)]


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _percent_money(ctx: Ctx, base: Decimal, percent: Decimal) -> Decimal:
    """Percent times the base, rounded half-up to the currency scale, as price_lines rounds."""
    return quantize(to_decimal(base) * to_decimal(percent) / 100, ctx.currency)


def _fixed_amount(ctx: Ctx, value, code: str) -> Decimal:
    """A fixed discount as a posted amount; a malformed one is refused with the path's amount code."""
    try:
        return to_amount(value, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"The discount must be a plain amount in {ctx.currency}: {e}.", code) from None


def creation_discount(ctx: Ctx, net: Decimal, percent: Decimal | None,
                      amount) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """A creation-path discount: (percent stored or null, money off or null, total).

    Exactly one of percent or amount when a discount is given; neither means no
    discount. At creation 0 < percent < 100 (the total stays positive) and
    0 < amount < net.
    """
    net = to_decimal(net)
    if percent is not None and amount is not None:
        raise Refusal("Give either discount_percent or discount_amount, not both.", "discount_both")
    if percent is None and amount is None:
        return None, None, net
    if percent is not None:
        p = to_decimal(percent)
        if p <= 0 or p >= 100:
            raise Refusal("The discount percent must be more than 0 and less than 100.", "discount_bad_percent",
                          field="discount_percent")
        money = _percent_money(ctx, net, p)
        if money <= 0:
            raise Refusal(f"A discount of {fmt_qty(p)}% on {fmt(net, ctx.currency)} {ctx.currency} comes to nothing "
                          "at the currency's smallest unit.", "discount_bad_percent", field="discount_percent")
        if money >= net:
            raise Refusal(f"The discount ({fmt(money, ctx.currency)} {ctx.currency}) must be less than the net "
                          f"({fmt(net, ctx.currency)} {ctx.currency}).", "discount_exceeds_total",
                          field="discount_percent")
        return p, money, net - money
    fixed = _fixed_amount(ctx, amount, "discount_exceeds_total")
    if fixed <= 0:
        raise Refusal(f"The discount must be more than zero and less than the net "
                      f"({fmt(net, ctx.currency)} {ctx.currency}).", "discount_exceeds_total",
                      field="discount_amount")
    if fixed >= net:
        raise Refusal(f"The discount ({fmt(fixed, ctx.currency)} {ctx.currency}) must be less than the net "
                      f"({fmt(net, ctx.currency)} {ctx.currency}).", "discount_exceeds_total",
                      field="discount_amount")
    return None, fixed, net - fixed


def card_net_discount(sh: Shown, net: Decimal, percent: Decimal | None, money: Decimal,
                      before: str = "Net") -> None:
    """Net and Discount rows above Total, for a creation or submission card. The card of a discount after the
    invoice is made names the first row "Owed before the discount" (`before`): it is what the customer owes with
    the tax in it, not a net."""
    sh.line(before, f"{sh.amount(net)} {sh.currency}")
    text = f"{sh.amount(money)} {sh.currency}"
    if percent is not None:
        text += f" ({fmt_qty(percent)}%)"
    sh.line("Discount", text)


def tax_stays_words(sh: Shown, ctx: Ctx, invoice: dict) -> None:
    """A discount after the invoice does not lower its tax. The card says so with the tax that stands, and the
    way to lower it too. Nothing for an invoice with no tax."""
    stored = s.read_stored_tax(ctx, "sales_invoice", invoice["id"], invoice["total"])
    owed = sum((item["amount"] for item in stored.by_tax), Decimal(0)) if stored is not None else Decimal(0)
    if owed != 0:
        sh.line("Tax note", f"The tax of this invoice stays {sh.amount(owed)}. To lower it too, use a credit note.")


def discount_posting_lines(ctx: Ctx, customer_id: str, discount: Decimal) -> list:
    """The after-submit posting: Discounts Given (debit-normal income) against the receivable (the customer)."""
    try:
        giving = ledger.account_by_number(ctx, DISCOUNT_ACCOUNT)
    except Refusal as refusal:
        if refusal.code != "no_account":
            raise
        raise Refusal(f"Account {DISCOUNT_ACCOUNT} does not exist in {ctx.company_name}, "
                      "so the discount can't be posted.", "discount_account") from None
    return [ledger.Line(giving["id"], debit=discount),
            ledger.Line(ledger.account_by_number(ctx, RECEIVABLE)["id"], credit=discount, party_id=customer_id)]


def _not_open(inv: dict) -> str:
    return {"paid": f"{inv['number']} is already paid.",
            "cancelled": f"{inv['number']} is cancelled.",
            "draft": f"{inv['number']} is a draft, so nothing is owed on it yet.",
            "credited": f"{inv['number']} is already credited in full."}.get(
        inv["status"], f"{inv['number']} is not open.")


@dataclass
class DiscountPlan:
    """Everything an after-submit discount will write, worked out once from the books: the card shows it, the read
    set names its rows, and the commit writes exactly it (recomputed under the commit's locks)."""
    invoice: dict
    customer: dict
    when: date
    percent: Decimal | None
    discount: Decimal
    owed: Decimal           # outstanding before the discount
    outstanding: Decimal    # after the discount
    status: str             # the invoice's, after the discount

    def posting_lines(self, ctx: Ctx) -> list:
        return discount_posting_lines(ctx, self.customer["id"], self.discount)


def plan_discount(ctx: Ctx, said: str, percent: Decimal | None, amount,
                  when: date) -> DiscountPlan:
    """What granting the discount writes: the invoice must be open, exactly one of percent or amount is given,
    0 < percent <= 100 of the outstanding and 0 < amount <= outstanding."""
    inv = s.find_invoice(ctx, said)
    from .deposits import refuse_deposit

    refuse_deposit(ctx, inv)  # a discounted deposit would leave the netting with its money still held
    if inv["rate"] is not None:  # a foreign invoice keeps both figures; discounting it is not in 3.0
        raise Refusal("A discount on a foreign invoice is not in ERPClaw yet.", "foreign_discount_unsupported")
    if inv["status"] not in ("submitted", "partly_paid"):
        raise Refusal(_not_open(inv), "invoice_not_open")
    if percent is not None and amount is not None:
        raise Refusal("Give either percent or amount, not both.", "discount_both")
    if percent is None and amount is None:
        raise Refusal("Give a percent or an amount for the discount.", "discount_missing")
    owed = to_decimal(inv["outstanding"])
    if percent is not None:
        p = to_decimal(percent)
        if p <= 0 or p > 100:
            raise Refusal("The discount percent must be more than 0 and at most 100.", "discount_bad_percent",
                          field="percent")
        money = _percent_money(ctx, owed, p)
        if money <= 0:
            raise Refusal(f"A discount of {fmt_qty(p)}% on {fmt(owed, ctx.currency)} {ctx.currency} comes to nothing "
                          "at the currency's smallest unit.", "discount_bad_percent", field="percent")
        if money > owed:
            raise Refusal(f"The discount of {fmt(money, ctx.currency)} {ctx.currency} is more than the outstanding "
                          f"{fmt(owed, ctx.currency)} {ctx.currency} on {inv['number']}.",
                          "discount_exceeds_outstanding", field="percent")
    else:
        p, money = None, _fixed_amount(ctx, amount, "discount_exceeds_outstanding")
        if money <= 0:
            raise Refusal(f"The discount must be more than zero; {inv['number']} has "
                          f"{fmt(owed, ctx.currency)} {ctx.currency} outstanding.", "discount_exceeds_outstanding",
                          field="amount")
        if money > owed:
            raise Refusal(f"The discount of {fmt(money, ctx.currency)} {ctx.currency} is more than the outstanding "
                          f"{fmt(owed, ctx.currency)} {ctx.currency} on {inv['number']}.",
                          "discount_exceeds_outstanding", field="amount")
    s.refuse_if_income_counted(ctx, inv, None)
    after = owed - money
    customer = dict(ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                           m.party.c.id == inv["customer_id"])).mappings().one())
    plan = DiscountPlan(inv, customer, when, p, money, owed, after,
                        s.invoice_status(ctx, inv, after, "discount", cuts=money))
    # no card for a posting the books would refuse
    ledger.check_post(ctx, when, VOUCHER, None, plan.posting_lines(ctx))
    return plan


def apply_discount(ctx: Ctx, plan: DiscountPlan, operation_key: str | None = None,
                   reason: str | None = None) -> dict:
    """Store one discount row, post it, and cut the invoice's outstanding (conditional on the outstanding read).
    The invoice's own lines and postings are never touched. The caller holds the chain head."""
    ledger.lock_chain(ctx)
    did = new_id()
    ctx.conn.execute(t.discount.insert().values(
        id=did, company_id=ctx.company_id, invoice_id=plan.invoice["id"], currency=ctx.currency,
        amount=plan.discount, reason=reason, posting_date=plan.when, operation_key=operation_key))
    ledger.post(ctx, plan.when, VOUCHER, did, plan.posting_lines(ctx))
    res = ctx.conn.execute(t.invoice.update().where(
        t.invoice.c.id == plan.invoice["id"], t.invoice.c.outstanding == plan.invoice["outstanding"],
        t.invoice.c.functional_outstanding == plan.invoice["functional_outstanding"]).values(
        outstanding=plan.outstanding,
        functional_outstanding=to_decimal(plan.invoice["functional_outstanding"]) - plan.discount,
        status=plan.status))
    if res.rowcount != 1:
        raise Refusal("That invoice changed while the discount was being saved; nothing was saved.", "conflict")
    audit(ctx, "apply_invoice_discount", "sales_invoice_discount", did,
          detail={"invoice": plan.invoice["number"], "discount": str(plan.discount)})
    return {"id": did}


# ---------- apply_invoice_discount ----------

class ApplyInvoiceDiscount(Input):
    invoice: str = Field(description="The invoice number.", max_length=30)
    percent: Percent | None = Field(default=None, description="Percent off, e.g. 10.")
    amount: DiscountText | None = Field(default=None, description="Fixed amount off, e.g. 25.00.")
    reason: str | None = Field(default=None, max_length=140,
                               description="Why, if the owner said.")
    date: dt.date | None = Field(default=None, description="The discount date, only if the owner said one (ISO).")


def _discount_plan(ctx: Ctx, inp: ApplyInvoiceDiscount) -> DiscountPlan:
    return plan_discount(ctx, inp.invoice, inp.percent, inp.amount, inp.date or ctx.today)


def preview_discount(ctx: Ctx, inp: ApplyInvoiceDiscount) -> Preview:
    plan = _discount_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Invoice", plan.invoice["number"])
    sh.line("Customer", customer_label(ctx, plan.customer))
    card_net_discount(sh, plan.owed, plan.percent, plan.discount, "Owed before the discount")
    sh.line("New outstanding", _money(sh, plan.outstanding))
    tax_stays_words(sh, ctx, plan.invoice)
    if inp.reason:
        sh.line("Reason", inp.reason)
    if inp.date is not None:
        sh.line("Date", f"{plan.when:%d %b %Y}")
    else:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    link_words = pl.note(ctx, sh, [plan.invoice["number"]], "changed")
    sh.book(f"Discounts Given +{sh.amount(plan.discount)}")
    sh.book(f"Accounts Receivable ({plan.customer['name']}) -{sh.amount(plan.discount)}")
    sh.title("Grant an invoice discount")
    return Preview(sh.card(), state_token(plan.invoice["id"], plan.invoice["status"], plan.invoice["outstanding"],
                                     plan.when, plan.discount, plan.percent, inp.reason, *link_words),
                   needs=ApprovalNeeds(amount=plan.discount))


def read_set_discount(ctx: Ctx, inp: ApplyInvoiceDiscount) -> list[tuple[str, str]]:
    plan = _discount_plan(ctx, inp)
    giving = ledger.account_by_number(ctx, DISCOUNT_ACCOUNT)
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
            ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
            ("sales_invoice", plan.invoice["id"]), ("account", giving["id"]),
            ("account", ledger.account_by_number(ctx, RECEIVABLE)["id"])]


def _discount_result(ctx: Ctx, number: str, customer: str, discount: Decimal, outstanding: Decimal) -> Result:
    sh = Shown(ctx.currency)
    off = _money(sh, discount, "amount", number)
    left = _money(sh, outstanding, "outstanding", number)
    return Result(f"Granted discount {off} on {number} for {customer}. Outstanding is now {left}.",
                  {"number": number, "discount": str(discount), "outstanding": str(outstanding)}, [off, left],
                  sh.amounts)


def commit_discount(ctx: Ctx, inp: ApplyInvoiceDiscount, key: str) -> Result:
    plan = _discount_plan(ctx, inp)
    apply_discount(ctx, plan, key, inp.reason)
    pl.switch_off(ctx, [plan.invoice["number"]], "changed")
    return _discount_result(ctx, plan.invoice["number"], plan.customer["name"], plan.discount, plan.outstanding)


def discount_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.discount).where(t.discount.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == row["invoice_id"])).mappings().one()
    return _discount_result(ctx, inv["number"], s.customer_name(ctx, inv["customer_id"]), row["amount"],
                            inv["outstanding"])


CONTRACT = WriteContract(
    "apply_invoice_discount", "sales", "write",
    "Grant an invoice discount after it was submitted, as a percent or a fixed amount.",
    ApplyInvoiceDiscount, preview=preview_discount, commit=commit_discount,
    find_by_operation_key=discount_by_key, read_set=read_set_discount,
    amounts=("amount", "outstanding"), moves_money=True, policy_class="ask")
