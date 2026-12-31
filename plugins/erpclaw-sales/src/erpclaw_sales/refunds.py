"""Send money back to a customer from unallocated payment credit.

A refund pays from the bank to the party account, and it is refused unless
the difference amount is zero, in exact decimal text throughout.

An overpayment or a cancelled visit leaves credit on the customer's
submitted payments (`unallocated`). A refund posts Dr 1200 Accounts
Receivable with the customer as party against Cr bank, and consumes that
credit oldest-first by payment date then number, one allocation row per
payment. The consumed sum always equals the refund: the difference is zero.
A credit note only lowers what its invoice owes and keeps no open balance,
so its amounts are never consumed here.

A refund the owner records here and the provider's refund of the same payment
posted from the staged results may be one refund recorded twice: while the
payment's credit lasts, nothing refuses the second. Each card that records a
refund of a payment names every standing refund of the same payment and the
same amount on a "Possible repeat" line, with its number and date. It warns
and never refuses.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, card_has_room,
                                    state_token)
from erpclaw_core.masters import customer_label, find_customer
from erpclaw_core.money import MoneyError, fmt, quantize, to_amount, to_decimal
from erpclaw_core.numbering import next_number

from . import service as s
from . import tables as t

RECEIVABLE = "1200"
VOUCHER = "sales_refund"


def _no_float(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


# A refund amount as the model sends it: exact decimal text (or a whole number), never a float.
RefundText = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=18, decimal_places=4)]


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _refund_amount(ctx: Ctx, value) -> Decimal:
    """A refund amount as a posted amount; a malformed one, or one at or below zero, is refused."""
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"The refund must be a plain amount in {ctx.currency}: {e}.",
                      "bad_amount", field="amount") from None
    if amount <= 0:
        raise Refusal("The refund must be more than zero.", "bad_amount", field="amount")
    return amount


@dataclass
class RefundPlan:
    """Everything a refund will write, worked out once from the books: the card shows it, the read
    set names its rows, and the commit writes exactly it (recomputed under the commit's locks)."""
    customer: dict
    amount: Decimal
    when: date
    bank: dict
    receivable: dict
    allocations: list[tuple[dict, Decimal]]  # (submitted payment as read, credit consumed), oldest first
    refundable: Decimal       # the customer's unallocated credit over submitted payments
    method: str | None
    reference: str | None
    # the parts that stand on an invoice: (payment as read, invoice as read, amount), the invoice owing it again
    on_invoices: list[tuple[dict, dict, Decimal]] = field(default_factory=list)

    def invoices_after(self, ctx: Ctx) -> list[tuple[dict, Decimal, str]]:
        """Each invoice a part stands on, once: what it owes after the refund and its status then."""
        out = []
        for inv in {i["id"]: i for _, i, _ in self.on_invoices}.values():
            back = sum((amt for _, i, amt in self.on_invoices if i["id"] == inv["id"]), Decimal(0))
            owed = to_decimal(inv["outstanding"]) + back
            out.append((inv, owed, s.invoice_status(ctx, inv, owed, "refund", kept=-back)))
        return out

    def posting_lines(self) -> list:
        return [ledger.Line(self.receivable["id"], debit=self.amount, party_id=self.customer["id"]),
                ledger.Line(self.bank["id"], credit=self.amount)]


def standing(ctx: Ctx, refund_id):
    """The refund whose id is `refund_id` (a column) still stands: its posting has no reversal posting. A refund
    undone no longer counts as refunded."""
    original, reversal = m.posting.alias("refund_posting"), m.posting.alias("refund_reversal")
    return ~select(reversal.c.id).select_from(original.join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id))).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == VOUCHER,
        original.c.voucher_id == refund_id).exists()


@dataclass(frozen=True)
class Repeat:
    """A standing refund this one may repeat: it took credit from the same payment, and its amount is the same."""
    id: str
    number: str
    when: date
    payment: str  # the number of the payment both refunds come off


def possible_repeats(ctx: Ctx, payments: list[dict], amount: Decimal) -> list[Repeat]:
    """Each standing refund of exactly `amount` that took credit from one of these payments, oldest first, recorded
    here or posted from a provider's staged row alike."""
    numbers = {pay["id"]: pay["number"] for pay in payments}
    if not numbers:
        return []
    rows = ctx.conn.execute(select(
        t.refund.c.id, t.refund.c.number, t.refund.c.posting_date, t.refund.c.amount,
        t.refund_allocation.c.payment_id).select_from(t.refund.join(
            t.refund_allocation, (t.refund_allocation.c.company_id == t.refund.c.company_id)
            & (t.refund_allocation.c.refund_id == t.refund.c.id))).where(
        t.refund.c.company_id == ctx.company_id, t.refund_allocation.c.payment_id.in_(list(numbers)),
        t.refund.c.status == "submitted", standing(ctx, t.refund.c.id)).order_by(
        t.refund.c.posting_date, t.refund.c.number, t.refund_allocation.c.payment_id)).all()
    found: dict[str, Repeat] = {}
    for row in rows:
        if row.id not in found and to_decimal(row.amount) == amount:
            found[row.id] = Repeat(row.id, row.number, row.posting_date, numbers[row.payment_id])
    return list(found.values())


@dataclass(frozen=True)
class OwedBack:
    """A part of a standing refund that took the money ahead of a payment undone since: that money went back to
    the customer and never came in, so the customer owes it."""
    refund: str   # the refund's number
    payment: str  # the number of the payment that was undone
    amount: Decimal


def owed_back(ctx: Ctx, customer_id: str) -> list[OwedBack]:
    """Each part of a standing refund of the customer that took the money ahead of a payment undone since, oldest
    refund first. A part that stands on an invoice is left out: that invoice owes the money again."""
    a, r, p = t.refund_allocation, t.refund, t.payment
    rows = ctx.conn.execute(select(r.c.number, p.c.number.label("payment"), a.c.amount).select_from(a.join(
        r, (r.c.company_id == a.c.company_id) & (r.c.id == a.c.refund_id)).join(
        p, (p.c.company_id == a.c.company_id) & (p.c.id == a.c.payment_id))).where(
        a.c.company_id == ctx.company_id, r.c.customer_id == customer_id, r.c.status == "submitted",
        standing(ctx, r.c.id), a.c.invoice_id.is_(None), p.c.status == "cancelled").order_by(
        r.c.posting_date, r.c.number, p.c.number)).all()
    return [OwedBack(row.number, row.payment, to_decimal(row.amount)) for row in rows]


def not_covered(owed: list[OwedBack], credit: Decimal) -> list[OwedBack]:
    """What of `owed` the customer's credit does not cover: the credit covers the oldest refund first."""
    out = []
    for part in owed:
        take = min(credit, part.amount)
        credit -= take
        if part.amount > take:
            out.append(replace(part, amount=part.amount - take))
    return out


def books_credit(ctx: Ctx, customer_id: str, leave_out: str | None = None) -> Decimal:
    """The customer's money ahead on payments that stand, in books money only (a foreign one is not refunded),
    without the payment `leave_out`."""
    q = select(t.payment.c.id, t.payment.c.currency, t.payment.c.rate, t.payment.c.unallocated).where(
        t.payment.c.company_id == ctx.company_id, t.payment.c.customer_id == customer_id,
        t.payment.c.status == "submitted")
    return sum((to_decimal(row.unallocated) for row in ctx.conn.execute(q)
                if row.id != leave_out and (row.currency or ctx.currency) == ctx.currency and row.rate is None),
               Decimal("0"))


def covered(ctx: Ctx, customer_id: str, money: Decimal, leave_out: str | None = None
            ) -> tuple[Decimal, list[OwedBack]]:
    """What `money` ahead of a payment covers first: the parts owed back that the customer's other credit (without
    the payment `leave_out`) does not cover, oldest first. The money covered, and the parts it touches."""
    take, parts = Decimal("0"), []
    for part in not_covered(owed_back(ctx, customer_id), books_credit(ctx, customer_id, leave_out)):
        if take >= money:
            break
        parts.append(part)
        take += min(part.amount, money - take)
    return take, parts


def owed_words(name: str, parts: list[OwedBack]) -> str:
    """What the customer owes for these parts, in words: "what the customer owes for refund ..., whose payment
    ... was undone", with the customer's name."""
    refunds = list(dict.fromkeys(part.refund for part in parts))
    payments = list(dict.fromkeys(part.payment for part in parts))
    which = f"refund {refunds[0]}" if len(refunds) == 1 else \
        "refunds " + ", ".join(refunds[:-1]) + f" and {refunds[-1]}"
    whose = f"payment {payments[0]} was undone" if len(payments) == 1 else \
        "payments " + ", ".join(payments[:-1]) + f" and {payments[-1]} were undone"
    return f"what {name} owes for {which}, whose {whose}"


def repeat_words(repeat: Repeat) -> str:
    """The "Possible repeat" line of a card that records a refund by hand."""
    return (f"Refund {repeat.number} of {repeat.when:%d %b %Y} already refunds the same amount of "
            f"{repeat.payment}. Record this refund only if it is a second one.")


def first_day(ctx: Ctx, day: date) -> date:
    """The day itself when its period is open, else the first open day after it."""
    from .recurring import posting_date

    return posting_date(ctx, day) or day


def refuse_before_payment(ctx: Ctx, when: date, payments: list[dict]) -> None:
    """A refund is dated on the day of each payment it takes from, or later: before it, the list of open invoices
    and the ledger of the days between would disagree. The refusal names the first day that works."""
    if not payments:
        return
    late = max(payments, key=lambda p: (p["posting_date"], p["number"]))
    if when >= late["posting_date"]:
        return
    first = first_day(ctx, late["posting_date"])
    raise Refusal(f"{late['number']} came in on {late['posting_date']:%d %b %Y}. The first day for this refund is "
                  f"{first:%d %b %Y}.", "refund_before_payment", field="date", payment=late["number"],
                  payment_date=late["posting_date"].isoformat(),
                  choices=[{"label": f"{first:%d %b %Y}", "ref": {"date": first.isoformat()}}])


def money_back_plan(ctx: Ctx, inv: dict, money: Decimal, account: str | None, when: date) -> RefundPlan:
    """The money of a credit note given back with it: it stands on the invoice of the note, from the payments that
    stand on it, the newest first, each at most what it paid there. The payments themselves stay as they are."""
    customer = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == inv["customer_id"])).mappings().one())
    bank = s.bank_account(ctx, account, money_out=True)
    receivable = ledger.account_by_number(ctx, RECEIVABLE)
    ids = list(dict.fromkeys(a["payment_id"] for a in s.live_allocations(ctx, inv["id"])))
    pays = sorted((dict(r) for r in ctx.conn.execute(select(t.payment).where(
        t.payment.c.company_id == ctx.company_id, t.payment.c.id.in_(ids))).mappings()),
        key=lambda p: (p["posting_date"], p["number"]), reverse=True) if ids else []
    left, rows = money, []
    for pay in pays:
        take = min(left, s.paid_on(ctx, inv["id"], pay["id"]))
        if take > 0:
            rows.append((pay, inv, take))
            left -= take
    # A refund of a payment that bounced later stands on the invoice but on no standing payment: what the invoice
    # has paid caps the money too, not only each payment's part.
    paid = min(money - left, max(s.paid_on(ctx, inv["id"]), Decimal(0)))
    if money > paid:
        words = (f"{inv['number']} has {fmt(paid, ctx.currency)} {ctx.currency} paid on it that can go back, less "
                 f"than the {fmt(money, ctx.currency)} {ctx.currency} this credit gives back.")
        if s._standing_on(ctx, t.discount, "sales_discount", inv["id"]):
            raise Refusal(f"{words} Undo the discount first.", "refund_exceeds_payment", next_action="reverse_discount")
        if s._standing_on(ctx, t.writeoff, "sales_write_off", inv["id"]):
            raise Refusal(f"{words} Undo the write-off first.", "refund_exceeds_payment",
                          next_action="reverse_write_off")
        raise Refusal(words, "refund_exceeds_payment")
    refuse_before_payment(ctx, when, [pay for pay, _, _ in rows])
    plan = RefundPlan(customer, money, when, bank, receivable, [], Decimal(0), None, inv["number"], on_invoices=rows)
    ledger.check_post(ctx, when, VOUCHER, None, plan.posting_lines())
    return plan


def plan_refund(ctx: Ctx, said: str, amount, account: str | None, method: str | None,
                reference: str | None, when: date) -> RefundPlan:
    """What refunding the customer writes: the customer exists, the amount is above zero and at most
    the refundable credit, the bank resolves by the payment rule, and the date is not in the future.
    The credit is consumed oldest-first by payment date then number; the consumed sum equals the refund."""
    customer = find_customer(ctx, said)
    money = _refund_amount(ctx, amount)
    if when > ctx.today:
        raise Refusal("A refund can't be dated in the future.", "future_date")
    bank = s.bank_account(ctx, account, money_out=True)
    receivable = ledger.account_by_number(ctx, RECEIVABLE)
    payments = [dict(r) for r in ctx.conn.execute(select(t.payment).where(
        t.payment.c.company_id == ctx.company_id, t.payment.c.customer_id == customer["id"],
        t.payment.c.status == "submitted").order_by(
        t.payment.c.posting_date, t.payment.c.number)).mappings()]
    def _is_foreign(p) -> bool:  # foreign credit is left out of the refundable sum; refunding it is not in 3.0
        return (p["currency"] or ctx.currency) != ctx.currency or p["rate"] is not None
    foreign_has_credit = any(
        to_decimal(p["unallocated"]) > 0 for p in payments if _is_foreign(p))
    credited = [(p, to_decimal(p["unallocated"])) for p in payments if not _is_foreign(p)]
    credit = sum((u for _, u in credited), Decimal("0"))
    # The credit covers first what the customer owes for refunds whose payments were undone, oldest credit first.
    owed = owed_back(ctx, customer["id"])
    held = min(credit, sum((part.amount for part in owed), Decimal("0")))
    refundable = credit - held
    if money > refundable:
        if refundable == 0 and foreign_has_credit and held == 0:
            raise Refusal("A refund of credit in a foreign currency is not in ERPClaw yet.",
                          "foreign_refund_unsupported")
        words = (f"The refund of {fmt(money, ctx.currency)} {ctx.currency} is more than the refundable "
                 f"credit {fmt(refundable, ctx.currency)} {ctx.currency} for {customer['name']}.")
        if held:
            words += (f" {fmt(held, ctx.currency)} {ctx.currency} of the credit covers "
                      f"{owed_words(customer['name'], owed)}.")
        elif owed:
            words += f" New credit goes first to {owed_words(customer['name'], owed)}."
        raise Refusal(words, "refund_exceeds_credit", field="amount")
    left, allocations, skip = money, [], held
    for pay, avail in credited:
        if left <= 0:
            break
        kept = min(skip, avail)
        skip -= kept
        avail -= kept
        if avail <= 0:
            continue
        take = min(left, avail)
        allocations.append((pay, take))
        left -= take
    if left != 0 or sum((a for _, a in allocations), Decimal("0")) != money:
        raise Refusal("The refunded amount must equal the consumed credit.", "refund_exceeds_credit",
                      field="amount")
    refuse_before_payment(ctx, when, [pay for pay, _ in allocations])
    plan = RefundPlan(customer, money, when, bank, receivable, allocations, refundable, method, reference)
    # no card for a posting the books would refuse
    ledger.check_post(ctx, when, VOUCHER, None, plan.posting_lines())
    return plan


def apply_refund(ctx: Ctx, plan: RefundPlan, operation_key: str | None = None) -> dict:
    """Store one refund row with its number, post it, and consume each payment's unallocated credit
    (conditional on the unallocated read). The payments' own allocations and postings are never
    touched. The number comes before the chain head, the writes under it."""
    number = next_number(ctx, "REF", plan.when)
    ledger.lock_chain(ctx)
    rid = new_id()
    ctx.conn.execute(t.refund.insert().values(
        id=rid, company_id=ctx.company_id, number=number, customer_id=plan.customer["id"],
        bank_account_id=plan.bank["id"], posting_date=plan.when, currency=ctx.currency,
        amount=plan.amount, method=plan.method, reference=plan.reference, status="submitted",
        operation_key=operation_key, created_at=now()))
    ledger.post(ctx, plan.when, VOUCHER, rid, plan.posting_lines())
    for pay, take in plan.allocations:
        ctx.conn.execute(t.refund_allocation.insert().values(
            id=new_id(), company_id=ctx.company_id, refund_id=rid, payment_id=pay["id"],
            currency=ctx.currency, amount=take))
        res = ctx.conn.execute(t.payment.update().where(
            t.payment.c.id == pay["id"], t.payment.c.unallocated == pay["unallocated"]).values(
            unallocated=to_decimal(pay["unallocated"]) - take))
        if res.rowcount != 1:
            raise Refusal("That payment changed while the refund was being saved; nothing was saved.", "conflict")
    # A part on an invoice leaves its payment as it is: the invoice owes the money again.
    for pay, inv, take in plan.on_invoices:
        ctx.conn.execute(t.refund_allocation.insert().values(
            id=new_id(), company_id=ctx.company_id, refund_id=rid, payment_id=pay["id"],
            currency=ctx.currency, amount=take, invoice_id=inv["id"]))
    for inv in {i["id"]: i for _, i, _ in plan.on_invoices}.values():
        back = sum((amt for _, i, amt in plan.on_invoices if i["id"] == inv["id"]), Decimal(0))
        owed = to_decimal(inv["outstanding"]) + back
        res = ctx.conn.execute(t.invoice.update().where(
            t.invoice.c.id == inv["id"], t.invoice.c.outstanding == inv["outstanding"],
            t.invoice.c.functional_outstanding == inv["functional_outstanding"]).values(
            outstanding=owed, functional_outstanding=to_decimal(inv["functional_outstanding"]) + back,
            status=s.invoice_status(ctx, inv, owed, "refund")))
        if res.rowcount != 1:
            raise Refusal("That invoice changed while the refund was being saved; nothing was saved.", "conflict")
    audit(ctx, "refund_customer", "sales_refund", rid,
          detail={"number": number, "amount": str(plan.amount)})
    return {"id": rid, "number": number}


# ---------- refund_customer ----------

class RefundCustomer(Input):
    customer: str = Field(description="Customer name exactly as the owner said it.", max_length=200)
    amount: RefundText = Field(description="Amount to refund, exactly as the owner said.")
    account: str | None = Field(
        default=None, max_length=200,
        description="The bank account the money goes from, only if the owner named one.")
    method: str | None = Field(
        default=None, max_length=60, description="How it was refunded if the owner said.")
    reference: str | None = Field(
        default=None, max_length=140, description="A reference the owner gave.")
    date: dt.date | None = Field(default=None, description="The refund date, only if the owner said one (ISO).")


def _refund_plan(ctx: Ctx, inp: RefundCustomer) -> RefundPlan:
    return plan_refund(ctx, inp.customer, inp.amount, inp.account, inp.method, inp.reference,
                       inp.date or ctx.today)


def preview_refund(ctx: Ctx, inp: RefundCustomer) -> Preview:
    plan = _refund_plan(ctx, inp)
    preview = _refund_preview(ctx, inp, plan)
    count = len(plan.allocations)
    if count <= 1 or card_has_room(preview.card.as_dict(), s.ONE_CARD_SPARE_LINES):
        return preview

    def first(number: int) -> Preview:
        taken = plan.allocations[:number]
        return _refund_preview(ctx, inp, replace(plan, allocations=taken,
                                                 amount=sum((take for _, take in taken), Decimal(0))))

    fits = s.most_on_one_card(count, first)
    if not fits:
        return preview  # the card's own limits decide
    step = sum((take for _, take in plan.allocations[:fits]), Decimal(0))
    way = f"Refund {fmt(step, ctx.currency)} first"
    raise Refusal(
        f"This refund of {fmt(plan.amount, ctx.currency)} to {plan.customer['name']} would take credit from {count} "
        f"payments, and one refund card can show at most {fits} of them. Nothing was saved. Refund "
        f"{fmt(step, ctx.currency)} first, the credit of the oldest {fits}, {plan.allocations[0][0]['number']} to "
        f"{plan.allocations[fits - 1][0]['number']}. Then refund the remaining "
        f"{fmt(plan.amount - step, ctx.currency)}.",
        "refund_credits_limit", options=[way],
        choices=[{"label": way, "ref": {"amount": format(quantize(step, ctx.currency), "f")}}])


def _refund_preview(ctx: Ctx, inp: RefundCustomer, plan: RefundPlan) -> Preview:
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, plan.customer))
    sh.line("Amount", _money(sh, plan.amount))
    sh.line("From account", f"{plan.bank['number']} {plan.bank['name']}")
    for pay, take in plan.allocations:
        sh.line("Against", f"{pay['number']} ({sh.amount(take)} of "
                           f"{sh.amount(to_decimal(pay['unallocated']))} credit)")
    repeats = possible_repeats(ctx, [pay for pay, _ in plan.allocations], plan.amount)
    for repeat in repeats:
        sh.line("Possible repeat", repeat_words(repeat))
    sh.line("Method", plan.method or "not stated (will be saved as not recorded)")
    if plan.reference:
        sh.line("Reference", plan.reference)
    if inp.account is None:
        label = f"{plan.bank['number']} {plan.bank['name']}"
        sh.filled("account", label, "only_one",
                  f"{label}: you did not name an account, and it is the only bank account.")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if inp.method is None:
        sh.filled("method", "not recorded", "standard",
                  "not recorded: you did not send method, so not recorded is saved.")
    sh.book(f"Accounts Receivable ({plan.customer['name']}) -{sh.amount(plan.amount)}")
    sh.book(f"{plan.bank['number']} {plan.bank['name']} -{sh.amount(plan.amount)}")
    sh.title("Refund a customer")
    return Preview(sh.card(), state_token(plan.customer["id"], plan.amount, plan.bank["id"], plan.when,
                                     plan.method, plan.reference,
                                     *[(p["id"], p["status"], p["unallocated"]) for p, _ in plan.allocations],
                                     *[repeat.id for repeat in repeats]),
                   needs=ApprovalNeeds(amount=plan.amount))


def read_set_refund(ctx: Ctx, inp: RefundCustomer) -> list[tuple[str, str]]:
    plan = _refund_plan(ctx, inp)
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
            ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
            ("account", plan.bank["id"]), ("account", plan.receivable["id"]),
            *[("sales_payment", pay["id"]) for pay, _ in plan.allocations]]


def _refund_result(ctx: Ctx, number: str, customer: str, amount: Decimal, bank_label: str) -> Result:
    sh = Shown(ctx.currency)
    paid = _money(sh, amount, "amount", number)
    return Result(f"Refunded {paid} to {customer} from {bank_label}. Refund {number}.",
                  {"number": number, "amount": str(amount)}, [paid], sh.amounts)


def commit_refund(ctx: Ctx, inp: RefundCustomer, key: str) -> Result:
    plan = _refund_plan(ctx, inp)
    r = apply_refund(ctx, plan, key)
    return _refund_result(ctx, r["number"], plan.customer["name"], plan.amount,
                          f"{plan.bank['number']} {plan.bank['name']}")


def refund_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.refund).where(t.refund.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    bank = dict(ctx.conn.execute(select(m.account).where(m.account.c.id == row["bank_account_id"])).mappings().one())
    return _refund_result(ctx, row["number"], s.customer_name(ctx, row["customer_id"]), row["amount"],
                          f"{bank['number']} {bank['name']}")


CONTRACT = WriteContract(
    "refund_customer", "sales", "write",
    "Refund a customer from their unallocated payment credit.",
    RefundCustomer, preview=preview_refund, commit=commit_refund,
    find_by_operation_key=refund_by_key, read_set=read_set_refund,
    amounts=("amount",), moves_money=True, policy_class="money_out")
