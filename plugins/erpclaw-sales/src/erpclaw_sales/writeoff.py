"""Write off an invoice nobody will pay, in full or in part.

A nonzero remainder without a write-off method is refused; the write-off
move carries an AR line for minus the amount and an expense line for the
amount, in exact decimal text throughout.

The sale stands; an expense recognizes the loss. A full or part write-off
posts Dr 6830 Bad Debt Expense against Cr 1200 with the customer as party,
cutting the outstanding. Zero means the new status `written_off`, else
`partly_paid`. A `written_off` invoice cannot be paid or cancelled, and its
payment history stays. Submitted invoices stay immutable: this path writes a
posting, never an edit.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customer_label
from erpclaw_core.money import MoneyError, fmt, to_amount, to_decimal

from . import pay_links as pl
from . import service as s
from . import tables as t

BAD_DEBT_ACCOUNT = "6830"  # Bad Debt Expense
RECEIVABLE = "1200"
VOUCHER = "sales_write_off"


def _no_float(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


# A write-off amount as the model sends it: exact decimal text (or a whole number), never a float.
WriteOffText = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=18, decimal_places=4)]


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _fixed_amount(ctx: Ctx, value) -> Decimal:
    """A write-off amount as a posted amount; a malformed one is refused with the amount code."""
    try:
        return to_amount(value, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"The write-off must be a plain amount in {ctx.currency}: {e}.",
                      "writeoff_exceeds_outstanding", field="amount") from None


def writeoff_posting_lines(ctx: Ctx, customer_id: str, amount: Decimal) -> list:
    """The write-off posting: Bad Debt Expense against the receivable (the customer)."""
    try:
        expense = ledger.account_by_number(ctx, BAD_DEBT_ACCOUNT)
    except Refusal as refusal:
        if refusal.code != "no_account":
            raise
        raise Refusal(f"Account {BAD_DEBT_ACCOUNT} does not exist in {ctx.company_name}, "
                      "so the write-off can't be posted.", "bad_debt_account") from None
    return [ledger.Line(expense["id"], debit=amount),
            ledger.Line(ledger.account_by_number(ctx, RECEIVABLE)["id"], credit=amount, party_id=customer_id)]


def _not_open(inv: dict) -> str:
    return {"paid": f"{inv['number']} is already paid.",
            "cancelled": f"{inv['number']} is cancelled.",
            "draft": f"{inv['number']} is a draft, so nothing is owed on it yet.",
            "credited": f"{inv['number']} is already credited in full.",
            "written_off": f"{inv['number']} is already written off."}.get(
        inv["status"], f"{inv['number']} is not open.")


@dataclass
class WriteOffPlan:
    """Everything a write-off will write, worked out once from the books: the card shows it, the read
    set names its rows, and the commit writes exactly it (recomputed under the commit's locks)."""
    invoice: dict
    customer: dict
    when: date
    writeoff: Decimal
    owed: Decimal           # outstanding before the write-off
    outstanding: Decimal    # after the write-off
    status: str             # the invoice's, after the write-off

    def posting_lines(self, ctx: Ctx) -> list:
        return writeoff_posting_lines(ctx, self.customer["id"], self.writeoff)


def plan_writeoff(ctx: Ctx, said: str, amount, when: date) -> WriteOffPlan:
    """What writing off the invoice writes: the invoice must be submitted or partly paid, the amount
    defaults to the full outstanding and must be above zero and at most the outstanding."""
    inv = s.find_invoice(ctx, said)
    from .deposits import refuse_deposit

    refuse_deposit(ctx, inv)  # a written-off deposit would leave the netting with its money still held
    if inv["rate"] is not None:  # a foreign invoice keeps both figures; writing it off is not in 3.0
        raise Refusal("A write-off of a foreign invoice is not in ERPClaw yet.", "foreign_writeoff_unsupported")
    if inv["status"] not in ("submitted", "partly_paid"):
        raise Refusal(_not_open(inv), "invoice_not_open")
    owed = to_decimal(inv["outstanding"])
    if owed <= 0:
        raise Refusal(_not_open(inv), "invoice_not_open")
    if amount is None:
        money = owed
    else:
        money = _fixed_amount(ctx, amount)
        if money <= 0:
            raise Refusal(f"The write-off must be more than zero; {inv['number']} has "
                          f"{fmt(owed, ctx.currency)} {ctx.currency} outstanding.",
                          "writeoff_exceeds_outstanding", field="amount")
        if money > owed:
            raise Refusal(f"The write-off of {fmt(money, ctx.currency)} {ctx.currency} is more than the outstanding "
                          f"{fmt(owed, ctx.currency)} {ctx.currency} on {inv['number']}.",
                          "writeoff_exceeds_outstanding", field="amount")
    if when > ctx.today:
        raise Refusal("A write-off can't be dated in the future.", "future_date")
    after = owed - money
    customer = dict(ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                           m.party.c.id == inv["customer_id"])).mappings().one())
    plan = WriteOffPlan(inv, customer, when, money, owed, after,
                        s.invoice_status(ctx, inv, after, "write_off", cuts=money))
    # no card for a posting the books would refuse
    ledger.check_post(ctx, when, VOUCHER, None, plan.posting_lines(ctx))
    return plan


def apply_writeoff(ctx: Ctx, plan: WriteOffPlan, operation_key: str | None = None,
                   reason: str | None = None) -> dict:
    """Store one write-off row, post it, and cut the invoice's outstanding (conditional on the outstanding
    read). The invoice's own lines and postings are never touched. The caller holds the chain head."""
    ledger.lock_chain(ctx)
    wid = new_id()
    ctx.conn.execute(t.writeoff.insert().values(
        id=wid, company_id=ctx.company_id, invoice_id=plan.invoice["id"], currency=ctx.currency,
        amount=plan.writeoff, account=BAD_DEBT_ACCOUNT, reason=reason, posting_date=plan.when,
        operation_key=operation_key))
    ledger.post(ctx, plan.when, VOUCHER, wid, plan.posting_lines(ctx))
    res = ctx.conn.execute(t.invoice.update().where(
        t.invoice.c.id == plan.invoice["id"], t.invoice.c.outstanding == plan.invoice["outstanding"],
        t.invoice.c.functional_outstanding == plan.invoice["functional_outstanding"]).values(
        outstanding=plan.outstanding,
        functional_outstanding=to_decimal(plan.invoice["functional_outstanding"]) - plan.writeoff,
        status=plan.status))
    if res.rowcount != 1:
        raise Refusal("That invoice changed while the write-off was being saved; nothing was saved.", "conflict")
    audit(ctx, "write_off_invoice", "sales_write_off", wid,
          detail={"invoice": plan.invoice["number"], "written_off": str(plan.writeoff)})
    return {"id": wid}


# ---------- write_off_invoice ----------

class WriteOffInvoice(Input):
    invoice: str = Field(description="The invoice number.", max_length=30)
    amount: WriteOffText | None = Field(default=None, description="How much to write off; the full outstanding when left out.")
    reason: str | None = Field(default=None, max_length=140,
                               description="Why, if the owner said.")
    date: dt.date | None = Field(default=None, description="The write-off date, only if the owner said one (ISO).")


def _writeoff_plan(ctx: Ctx, inp: WriteOffInvoice) -> WriteOffPlan:
    return plan_writeoff(ctx, inp.invoice, inp.amount, inp.date or ctx.today)


def preview_writeoff(ctx: Ctx, inp: WriteOffInvoice) -> Preview:
    plan = _writeoff_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Invoice", plan.invoice["number"])
    sh.line("Customer", customer_label(ctx, plan.customer))
    sh.line("Outstanding", _money(sh, plan.owed))
    sh.line("Write-off", _money(sh, plan.writeoff))
    sh.line("Left", _money(sh, plan.outstanding))
    if inp.reason:
        sh.line("Reason", inp.reason)
    if inp.date is not None:
        sh.line("Date", f"{plan.when:%d %b %Y}")
    else:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if inp.amount is None:
        value = format(plan.writeoff, "f")
        sh.filled("amount", value, "full_outstanding",
                  f"{value}: you did not send amount, so the full outstanding is used.")
    link_words = pl.note(ctx, sh, [plan.invoice["number"]], "written off")
    sh.book(f"Bad Debt Expense +{sh.amount(plan.writeoff)}")
    sh.book(f"Accounts Receivable ({plan.customer['name']}) -{sh.amount(plan.writeoff)}")
    sh.title("Write off a bad debt")
    return Preview(sh.card(), state_token(plan.invoice["id"], plan.invoice["status"], plan.invoice["outstanding"],
                                     plan.when, plan.writeoff, inp.reason, *link_words),
                   needs=ApprovalNeeds(amount=plan.writeoff))


def read_set_writeoff(ctx: Ctx, inp: WriteOffInvoice) -> list[tuple[str, str]]:
    plan = _writeoff_plan(ctx, inp)
    expense = ledger.account_by_number(ctx, BAD_DEBT_ACCOUNT)
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
            ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
            ("sales_invoice", plan.invoice["id"]), ("account", expense["id"]),
            ("account", ledger.account_by_number(ctx, RECEIVABLE)["id"])]


def _writeoff_result(ctx: Ctx, number: str, customer: str, written_off: Decimal, outstanding: Decimal) -> Result:
    sh = Shown(ctx.currency)
    off = _money(sh, written_off, "amount", number)
    left = _money(sh, outstanding, "outstanding", number)
    return Result(f"Wrote off {off} on {number} for {customer}. Outstanding is now {left}.",
                  {"number": number, "written_off": str(written_off), "outstanding": str(outstanding)}, [off, left],
                  sh.amounts)


def commit_writeoff(ctx: Ctx, inp: WriteOffInvoice, key: str) -> Result:
    plan = _writeoff_plan(ctx, inp)
    apply_writeoff(ctx, plan, key, inp.reason)
    pl.switch_off(ctx, [plan.invoice["number"]], "written off")
    return _writeoff_result(ctx, plan.invoice["number"], plan.customer["name"], plan.writeoff, plan.outstanding)


def writeoff_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.writeoff).where(t.writeoff.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == row["invoice_id"])).mappings().one()
    return _writeoff_result(ctx, inv["number"], s.customer_name(ctx, inv["customer_id"]), row["amount"],
                            inv["outstanding"])


CONTRACT = WriteContract(
    "write_off_invoice", "sales", "write",
    "Write off an invoice that will never be paid, in full or in part.",
    WriteOffInvoice, preview=preview_writeoff, commit=commit_writeoff,
    find_by_operation_key=writeoff_by_key, read_set=read_set_writeoff,
    amounts=("amount", "outstanding"), moves_money=True, policy_class="ask")
