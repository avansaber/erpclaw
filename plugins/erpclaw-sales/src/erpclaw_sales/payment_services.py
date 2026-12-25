"""A customer payment and a customer refund for other plugins.

Another plugin calls these services inside its own approved card: a payment
received through a provider or a bank line, and a refund the provider made.
Each pair is a `preview_<x>` read, which runs every check of the write and
shows what the caller's card binds, and a `make_<x>` write, which plans again
under the commit's locks and writes. A caller lists the services it calls in
its manifest's `uses`; every refusal reaches the caller unchanged.

A payment names the account the money went into (a bank or clearing account),
and either a single invoice, the oldest open invoices first, or no invoice at
all: then the whole amount stays as credit on the customer. A refund names the
sales payment the provider refunded, and the invoice when the caller knows it:
it takes the payment's own credit first, then stands on the invoices the
payment paid, which owe that part again. The payment, its bank line and its
statement never change.
The refund's preview names each standing refund of the same payment and the
same amount (`possible_repeats`), for the caller's card: a refund recorded by
hand may be the provider's one recorded twice.
"""
from __future__ import annotations

import types
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_serializer, model_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Money, Service, ServiceModel
from erpclaw_core.makers import card_plugin
from erpclaw_core.money import MoneyError, fmt, quantize, to_amount, to_decimal
from erpclaw_core.previews import PostingLine, PreviewBase, require_bank_or_clearing

from . import pay_links as pl
from . import payments as pm
from . import refunds as rf
from . import service as s
from . import tables as t


class _Omitting(ServiceModel):
    """An output whose optional fields are left out when empty, never sent as null."""

    @model_serializer(mode="wrap")
    def _omit_empty(self, handler):
        return {k: v for k, v in handler(self).items() if v is not None}


class CustomerPaymentIn(ServiceModel):
    """A customer payment as the caller sends it: ids from the caller's code, the amount as money, the invoice
    number only with mode `invoice`."""

    customer_id: str
    amount: Money
    date: date
    account_id: str
    mode: Literal["invoice", "oldest_first", "on_account"]
    invoice: str | None = None
    method: str | None = Field(default=None, max_length=60)
    reference: str | None = Field(default=None, max_length=140)

    @model_validator(mode="after")
    def _mode_shapes(self):
        if self.mode == "invoice":
            if not (self.invoice or "").strip():
                raise ValueError("mode 'invoice' names the invoice to pay")
        elif self.invoice is not None:
            raise ValueError(f"mode '{self.mode}' takes no invoice")
        return self


class BookLineOut(_Omitting, PostingLine):
    """A posting line as the caller's card shows it. `debit` and `credit` are the line's own amounts; a line in
    another currency than the books' also names that currency, its rate, and the books amounts the ledger posts
    for it (the amount at the rate, rounded as the ledger rounds). A line in the books' currency has none of
    them, so it reads as a plain posting line."""

    currency: str | None = None
    rate: str | None = None
    functional_debit: str | None = None
    functional_credit: str | None = None


class PaymentAllocation(ServiceModel):
    number: str
    amount: str


class PreviewPaymentOut(PreviewBase):
    allocations: list[PaymentAllocation]
    unallocated: str
    possible_repeats: list[str]
    lines: list[BookLineOut] = []


class MakePaymentOut(ServiceModel):
    payment_id: str
    number: str
    allocations: list[PaymentAllocation]
    unallocated: str
    lines: list[BookLineOut]


class CustomerRefundIn(ServiceModel):
    """A customer refund as the caller sends it: the number of the sales payment the provider refunded, the
    amount in the books currency, the account the money leaves, and the invoice it is for when the caller knows
    it (a payment that paid two invoices needs it for a part)."""

    payment: str
    amount: Money
    date: date
    account_id: str
    method: str | None = Field(default=None, max_length=60)
    reference: str | None = Field(default=None, max_length=140)
    invoice: str | None = Field(default=None, max_length=30)


class RefundRepeat(ServiceModel):
    """A standing refund of the same payment and the same amount: its number, its date, and the payment's number."""
    number: str
    date: date
    payment: str


class RefundRowOut(_Omitting):
    """One part of a refund: the invoice it stands on (none: from the payment's money ahead), its amount, and what
    that invoice owes after the refund with its status then."""
    invoice: str | None = None
    amount: str
    owes_after: str | None = None
    status_after: str | None = None


class PreviewRefundOut(_Omitting, PreviewBase):
    path: Literal["credit", "invoice"]
    invoice: str | None = None
    owes_after: str | None = None
    status_after: str | None = None
    rows: list[RefundRowOut] = []
    lines: list[BookLineOut] = []
    possible_repeats: list[RefundRepeat] | None = None


class MakeRefundOut(_Omitting):
    """`reversed` and `new_payment` stay empty: a refund no longer undoes its payment."""
    refund_number: str | None = None
    reversed: str | None = None
    new_payment: str | None = None
    invoice: str | None = None
    owes_after: str | None = None
    invoice_status: str | None = None
    rows: list[RefundRowOut] = []
    lines: list[BookLineOut]


def _customer(ctx: Ctx, customer_id: str) -> dict:
    """The customer by id: of these books, and a customer, never another party."""
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id,
        m.party.c.kind == "customer")).mappings().first()
    if row is None:
        raise Refusal(f"I can't find a customer with id '{customer_id}'.", "customer_unknown")
    return dict(row)


def _account(ctx: Ctx, account_id: str) -> dict:
    """The account by id: of these books, and a bank or clearing leaf the money may move through."""
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal(f"I can't find an account with id '{account_id}'.", "account_unknown")
    found = dict(row)
    require_bank_or_clearing(found)
    return found


def _refund_money(ctx: Ctx, value) -> Decimal:
    """A refund amount as a posted amount; a malformed one, or one at or below zero, is refused."""
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"The refund must be a plain amount in {ctx.currency}: {e}.",
                      "bad_amount", field="amount") from None
    if amount <= 0:
        raise Refusal("The refund must be more than zero.", "bad_amount", field="amount")
    return amount


def _rows(read_set) -> list[list[str]]:
    return [list(r) for r in read_set]


def _in_books(ctx: Ctx, ln) -> dict:
    """A line in another currency: its currency and rate, and the books amounts the ledger posts for it, its own
    amount times its rate rounded half up at the books' scale (`ledger._check_lines`, which refuses any other
    books amount). A line in the books' currency: nothing, it posts as it reads."""
    currency = ln.currency or ctx.currency
    if currency == ctx.currency:
        return {}
    rate = to_decimal(ln.rate)
    return {"currency": currency, "rate": format(rate.normalize(), "f"),
            "functional_debit": format(quantize(to_decimal(ln.debit) * rate, ctx.currency), "f"),
            "functional_credit": format(quantize(to_decimal(ln.credit) * rate, ctx.currency), "f")}


def _lines_out(ctx: Ctx, lines) -> list[dict]:
    """Each posting line as the card shows it, in posting order; a line in another currency keeps its currency
    and rate, with the books amounts it posts."""
    account_ids = list(dict.fromkeys(ln.account_id for ln in lines))
    accounts = {r["id"]: r for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(account_ids))).mappings()} \
        if account_ids else {}
    party_ids = list(dict.fromkeys(ln.party_id for ln in lines if ln.party_id))
    parties = {r["id"]: r["name"] for r in ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id.in_(party_ids))).mappings()} \
        if party_ids else {}
    return [{"account_number": accounts[ln.account_id]["number"],
             "account_name": accounts[ln.account_id]["name"],
             "debit": format(to_decimal(ln.debit), "f"), "credit": format(to_decimal(ln.credit), "f"),
             "party": parties.get(ln.party_id) or "", **_in_books(ctx, ln)} for ln in lines]


def _allocations_out(plan: s.PaymentPlan) -> list[dict]:
    return [{"number": inv["number"], "amount": format(to_decimal(amt), "f")}
            for inv, amt in plan.allocations]


# ---------------------------------------------------------------- a customer payment


def _payment_plan(ctx: Ctx, inp: CustomerPaymentIn) -> s.PaymentPlan:
    """Today's payment plan against the checked account: a named invoice, the oldest open invoices first, or the
    whole amount as credit with no invoice touched."""
    customer = _customer(ctx, inp.customer_id)
    account = _account(ctx, inp.account_id)
    if inp.mode == "invoice":
        invoice = s.find_invoice(ctx, inp.invoice or "")
        if invoice["customer_id"] != customer["id"]:
            owner = ctx.conn.execute(select(m.party.c.name).where(
                m.party.c.company_id == ctx.company_id, m.party.c.id == invoice["customer_id"])).scalar_one()
            raise Refusal(f"{invoice['number']} is {owner}'s invoice, not {customer['name']}'s.",
                          "customer_ambiguous")
        return s.plan_payment(ctx, customer, inp.amount.value, inp.date, invoice=invoice,
                              method=inp.method, reference=inp.reference, currency=inp.amount.currency,
                              rate=None, debit_account=account)
    # Without a named invoice the plan names none either, so books money plans and a foreign one refuses
    # for a missing invoice, as the card does.
    settled = inp.amount.currency if inp.amount.currency != ctx.currency else None
    if inp.mode == "oldest_first":
        return s.plan_payment(ctx, customer, inp.amount.value, inp.date, oldest_first=True,
                              method=inp.method, reference=inp.reference, currency=settled,
                              rate=None, debit_account=account)
    return s.plan_payment(ctx, customer, inp.amount.value, inp.date, method=inp.method,
                          reference=inp.reference, currency=settled, rate=None,
                          debit_account=account, on_account=True)


def _on_plan(card_fn, plan: s.PaymentPlan):
    """A copy of a record-card function of the payments module that runs on this plan instead of planning from
    the owner's words: its plan lookup is bound to the plan in a private copy of its globals (the module itself
    is not touched), so what it gives stays the card's own and cannot drift from it."""
    if "_payment_plan" not in card_fn.__code__.co_names:
        raise RuntimeError(f"The record card's {card_fn.__name__} no longer plans through _payment_plan.")
    return types.FunctionType(card_fn.__code__, {**vars(pm), "_payment_plan": lambda _ctx, _said: plan},
                              card_fn.__name__, card_fn.__defaults__, card_fn.__closure__)


def _said(plan: s.PaymentPlan, inp: CustomerPaymentIn) -> pm.RecordPayment:
    """The record card's input for the planned payment. It names the customer, the account and the date, so
    the card adds no note about a value it filled in."""
    return pm.RecordPayment.model_construct(
        customer=plan.customer["name"], amount=format(to_decimal(plan.amount), "f"),
        invoice=inp.invoice if inp.mode == "invoice" else None, oldest_first=inp.mode == "oldest_first",
        date=inp.date, account=plan.bank["number"], method=inp.method, reference=inp.reference)


def _payment_read_set(ctx: Ctx, plan: s.PaymentPlan, inp: CustomerPaymentIn) -> list[tuple[str, str]]:
    """The rows the caller's card binds: the record card's read set of this plan, the checked account in it."""
    return _on_plan(pm.read_set_payment, plan)(ctx, _said(plan, inp))


def _card_rows(ctx: Ctx, plan: s.PaymentPlan, inp: CustomerPaymentIn) -> list[dict]:
    """The record card's rows for the planned payment, made by the record card's own preview."""
    try:
        card = _on_plan(pm.preview_payment, plan)(ctx, _said(plan, inp)).card
    except Refusal as refusal:
        if refusal.code != "payment_invoices_limit":
            raise
        # The caller's amount is one payment and cannot take the offered choice, so the way on is in words.
        raise Refusal(f"{refusal.message} To do this, record the money in those steps as customer payments. A bank "
                      "statement line can then be matched to them when you reconcile the account.",
                      refusal.code) from None
    return [{"label": label, "value": text} for label, text in card.lines]


def preview_customer_payment(ctx: Ctx, inp: CustomerPaymentIn) -> dict:
    """What a customer payment would write, without writing: every check of the write runs."""
    plan = _payment_plan(ctx, inp)
    return {"allocations": _allocations_out(plan), "unallocated": format(to_decimal(plan.unallocated), "f"),
            "possible_repeats": [d["number"] for d in plan.duplicates],
            "lines": _lines_out(ctx, plan.posting_lines()),
            "read_set": _rows(_payment_read_set(ctx, plan, inp)),
            "card_rows": _card_rows(ctx, plan, inp)}


def make_customer_payment(ctx: Ctx, inp: CustomerPaymentIn) -> dict:
    """Write the planned customer payment, numbered PAY, inside the caller's approved card."""
    plan = _payment_plan(ctx, inp)
    made = s.record_payment(ctx, plan, None)
    pl.switch_off(ctx, [inv["number"] for inv, _ in plan.allocations], "paid another way")
    audit(ctx, "make_customer_payment", "sales_payment", made["id"],
          detail={"number": made["number"], "calling_plugin": card_plugin(ctx)})
    return {"payment_id": made["id"], "number": made["number"], "allocations": _allocations_out(plan),
            "unallocated": format(to_decimal(plan.unallocated), "f"),
            "lines": _lines_out(ctx, plan.posting_lines())}


# ---------------------------------------------------------------- a customer refund


@dataclass
class _RefundPlan:
    """Everything a refund of a sales payment writes: one refund document with one posting, and one row for each
    part. A part comes from the payment's money ahead, or stands on an invoice the payment paid, which then owes it
    again. The payment itself, its bank line and its statement never change."""
    path: str                 # "credit": all from the money ahead; "invoice": a part stands on an invoice
    pay: dict
    customer: dict
    account: dict
    receivable: dict
    when: date
    amount: Decimal
    method: str | None
    reference: str | None
    credit: rf.RefundPlan

    @property
    def rows(self) -> list[tuple[dict | None, Decimal]]:
        """Each part in plan order: (the invoice, or None for the money ahead, amount)."""
        return [*((None, take) for _, take in self.credit.allocations),
                *((inv, take) for _, inv, take in self.credit.on_invoices)]


def _refund_standing(ctx: Ctx):
    """The refund allocation's refund still stands: its posting has no reversal posting (a reversed refund no
    longer counts as refunded)."""
    return rf.standing(ctx, t.refund_allocation.c.refund_id)


def _earlier_refunds(ctx: Ctx, payment_id: str) -> Decimal:
    """All money given back from the payment that stands: from its money ahead and on its invoices alike."""
    rows = ctx.conn.execute(select(t.refund_allocation.c.amount).where(
        t.refund_allocation.c.company_id == ctx.company_id,
        t.refund_allocation.c.payment_id == payment_id, _refund_standing(ctx))).scalars().all()
    return sum((to_decimal(v) for v in rows), Decimal("0"))


def _customer_refundable(ctx: Ctx, customer_id: str) -> Decimal:
    """The customer's unallocated credit over submitted books-currency payments."""
    rows = ctx.conn.execute(select(
        t.payment.c.currency, t.payment.c.rate, t.payment.c.unallocated).where(
        t.payment.c.company_id == ctx.company_id, t.payment.c.customer_id == customer_id,
        t.payment.c.status == "submitted")).all()
    total = Decimal("0")
    for currency, rate, unallocated in rows:
        if (currency or ctx.currency) != ctx.currency or rate is not None:
            continue
        total += to_decimal(unallocated)
    return total


def paid_invoices(ctx: Ctx, pay: dict) -> list[tuple[dict, Decimal]]:
    """Each invoice the payment paid, oldest first by date then number, with what this payment still has on it
    (paid less given back from it there)."""
    rows = ctx.conn.execute(select(t.invoice).join(
        t.allocation, (t.allocation.c.company_id == t.invoice.c.company_id)
        & (t.allocation.c.invoice_id == t.invoice.c.id)).where(
        t.allocation.c.company_id == ctx.company_id, t.allocation.c.payment_id == pay["id"])
        .order_by(t.invoice.c.posting_date, t.invoice.c.number)).mappings().all()
    seen = {r["id"]: dict(r) for r in rows}
    return [(inv, s.paid_on(ctx, inv["id"], pay["id"])) for inv in seen.values()]


def _old_item_words(ctx: Ctx, pay: dict, customer: dict, kept: Decimal) -> str | None:
    """The way on for money that a payment paid on an old item from the move: it can not stand on an invoice."""
    item = ctx.conn.execute(select(m.customer_opening_receivable.c.source_number).join(
        t.opening_allocation, (t.opening_allocation.c.company_id == m.customer_opening_receivable.c.company_id)
        & (t.opening_allocation.c.receivable_id == m.customer_opening_receivable.c.id)).where(
        t.opening_allocation.c.company_id == ctx.company_id,
        t.opening_allocation.c.payment_id == pay["id"])).scalar()
    if item is None:
        return None
    return (f"{pay['number']} paid the old item {item}. Undo {pay['number']}, then record the "
            f"{fmt(kept, ctx.currency)} that you kept as a payment from {customer['name']}.")


def _which_invoice(ctx: Ctx, pay: dict, holds: list[tuple[dict, Decimal]], money: Decimal) -> Refusal:
    names = " and ".join(inv["number"] for inv, _ in holds) if len(holds) == 2 else \
        ", ".join(inv["number"] for inv, _ in holds)
    labels = [f"{inv['number']} ({fmt(left, ctx.currency)} paid by {pay['number']})" for inv, left in holds]
    return Refusal(f"{pay['number']} paid {names}. Which one is the refund for?", "refund_which_invoice",
                   options=labels, field="invoice",
                   choices=[{"label": label, "ref": {"invoice": inv["number"]}}
                            for label, (inv, _) in zip(labels, holds)])


def split_refund(ctx: Ctx, pay: dict, money: Decimal, named: dict | None, *, note_invoice: dict | None = None
                 ) -> tuple[Decimal, list[tuple[dict, Decimal]]]:
    """Where a refund of the payment comes from: (from its money ahead, [(invoice, amount)]). A refund alone takes
    the money ahead first, then the named invoice, then the payment's other invoices by date; when a part is left
    that two invoices could take and none is named, it asks. The refund of a credit note stands only on the
    invoice of the note, at most what the payment paid there."""
    holds = [(inv, left) for inv, left in paid_invoices(ctx, pay) if left > 0]
    if note_invoice is not None:
        there = next((left for inv, left in holds if inv["id"] == note_invoice["id"]), Decimal(0))
        there = min(there, max(s.paid_on(ctx, note_invoice["id"]), Decimal(0)))  # a bounced payment's refund counts
        if money > there:
            raise Refusal(f"{pay['number']} has {fmt(there, ctx.currency)} {ctx.currency} paid on "
                          f"{note_invoice['number']} that can go back, less than {fmt(money, ctx.currency)}.",
                          "refund_exceeds_payment")
        return Decimal(0), [(next(inv for inv, _ in holds if inv["id"] == note_invoice["id"]), money)]
    ahead = min(money, to_decimal(pay["unallocated"]))
    left = money - ahead
    if named is not None and not any(inv["id"] == named["id"] for inv, _ in paid_invoices(ctx, pay)):
        numbers = [inv["number"] for inv, _ in holds]
        raise Refusal(f"{pay['number']} did not pay {named['number']}.", "refund_wrong_invoice", field="invoice",
                      options=numbers, choices=[{"label": n, "ref": {"invoice": n}} for n in numbers])
    if named is not None and not any(inv["id"] == named["id"] for inv, _ in holds):
        named = None  # its part of the payment went back already: the others take the refund
    if named is None and left > 0 and len(holds) > 1 and left < sum((x for _, x in holds), Decimal(0)):
        raise _which_invoice(ctx, pay, holds, money)
    parts = []
    for inv, there in sorted(holds, key=lambda h: named is None or h[0]["id"] != named["id"]):
        take = min(left, there)
        if take > 0:
            parts.append((inv, take))
            left -= take
    if left > 0:
        customer = _customer(ctx, pay["customer_id"])
        kept = to_decimal(pay["amount"]) - _earlier_refunds(ctx, pay["id"]) - money
        words = _old_item_words(ctx, pay, customer, kept)
        raise Refusal(words or f"{pay['number']} has only {fmt(money - left, ctx.currency)} {ctx.currency} that can "
                      "go back.", "refund_old_item" if words else "refund_exceeds_payment")
    return ahead, parts


def _refund_plan(ctx: Ctx, inp: CustomerRefundIn, *, note_invoice: dict | None = None) -> _RefundPlan:
    """What refunding the named sales payment writes: one refund, its parts from the payment's money ahead and on
    the invoices it paid (a refund alone takes the money ahead first; the refund of a credit note stands only on
    the note's invoice). Checks in this order: the invoice, a write-off, the day. Nothing is written."""
    pay = s.find_payment(ctx, inp.payment)
    if inp.amount.currency != ctx.currency:
        raise Refusal("A refund of credit in a foreign currency is not in ERPClaw yet.",
                      "foreign_refund_unsupported")
    money = _refund_money(ctx, inp.amount.value)
    if inp.date > ctx.today:
        raise Refusal("A refund can't be dated in the future.", "future_date")
    account = _account(ctx, inp.account_id)
    receivable = s.receivable_account(ctx)
    pay_ccy = pay["currency"] or ctx.currency
    if pay_ccy != ctx.currency or pay["rate"] is not None:
        raise Refusal("A refund of credit in a foreign currency is not in ERPClaw yet.",
                      "foreign_refund_unsupported")
    if pay["status"] == "cancelled":
        raise Refusal(f"{pay['number']} is already reversed.", "already_reversed")
    customer = _customer(ctx, pay["customer_id"])
    left = to_decimal(pay["amount"]) - _earlier_refunds(ctx, pay["id"])
    if money > left:
        raise Refusal(f"The refund of {fmt(money, ctx.currency)} {ctx.currency} is more than "
                      f"{pay['number']}'s {fmt(left, ctx.currency)} {ctx.currency} left to refund.",
                      "refund_exceeds_payment")
    named = s.find_invoice(ctx, inp.invoice) if (inp.invoice or "").strip() else None
    ahead, parts = split_refund(ctx, pay, money, named, note_invoice=note_invoice)
    shut = next((inv for inv, _ in parts if inv["status"] == "written_off"), None)
    if shut is not None:
        raise Refusal(s.written_off_words(shut), "is_written_off", next_action="reverse_write_off")
    rf.refuse_before_payment(ctx, inp.date, [pay])
    plan = rf.RefundPlan(customer, money, inp.date, account, receivable, [(pay, ahead)] if ahead > 0 else [],
                         _customer_refundable(ctx, customer["id"]), inp.method, inp.reference,
                         on_invoices=[(pay, inv, take) for inv, take in parts])
    ledger.check_post(ctx, inp.date, rf.VOUCHER, None, plan.posting_lines())
    return _RefundPlan("invoice" if parts else "credit", pay, customer, account, receivable, inp.date, money,
                       inp.method, inp.reference, plan)


def _refund_read_set(ctx: Ctx, plan: _RefundPlan) -> list[tuple[str, str]]:
    """The rows the caller's card binds: the payment, each invoice a part stands on, the customer, the accounts,
    the period."""
    rows: list[tuple[str, str]] = [
        ("company", ctx.company_id), ("party", plan.customer["id"]),
        ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
        ("account", plan.account["id"]), ("account", plan.receivable["id"]),
        ("sales_payment", plan.pay["id"])]
    rows += [("sales_invoice", inv["id"]) for inv in {i["id"]: i for _, i, _ in plan.credit.on_invoices}.values()]
    return rows


def refund_rows_out(ctx: Ctx, plan: _RefundPlan) -> tuple[list[dict], dict | None]:
    """Each part as the caller's card shows it, with what its invoice owes after and its status then; and the first
    invoice with its figures (the one the refund is for), or None when all came from the money ahead."""
    after = {inv["id"]: (owed, status) for inv, owed, status in plan.credit.invoices_after(ctx)}
    rows, first = [], None
    for inv, take in plan.rows:
        row: dict = {"invoice": None, "amount": format(to_decimal(take), "f")}
        if inv is not None:
            owed, status = after[inv["id"]]
            row.update(invoice=inv["number"], owes_after=format(owed, "f"), status_after=status)
            first = first or row
        rows.append(row)
    return rows, first


def preview_customer_refund(ctx: Ctx, inp: CustomerRefundIn) -> dict:
    """What refunding the sales payment would write, without writing: every check of the write runs."""
    plan = _refund_plan(ctx, inp)
    repeats = [{"number": repeat.number, "date": repeat.when.isoformat(), "payment": repeat.payment}
               for repeat in rf.possible_repeats(ctx, [plan.pay], plan.amount)] or None
    rows, first = refund_rows_out(ctx, plan)
    out = {"path": plan.path, "rows": rows, "lines": _lines_out(ctx, plan.credit.posting_lines()),
           "read_set": _rows(_refund_read_set(ctx, plan)), "possible_repeats": repeats}
    if first is not None:
        out.update(invoice=first["invoice"], owes_after=first["owes_after"], status_after=first["status_after"])
    return out


def make_customer_refund(ctx: Ctx, inp: CustomerRefundIn) -> dict:
    """Write the planned refund inside the caller's approved card: one refund posting, its parts from the payment's
    money ahead and on its invoices. The payment stays as it is."""
    return write_refund_plan(ctx, _refund_plan(ctx, inp), None)


def write_refund_plan(ctx: Ctx, plan: _RefundPlan, key: str | None) -> dict:
    """Apply a checked refund: the answer names each part, and each invoice with what it owes and its status."""
    rows, first = refund_rows_out(ctx, plan)
    made = rf.apply_refund(ctx, plan.credit, key)
    audit(ctx, "make_customer_refund", "sales_refund", made["id"],
          detail={"number": made["number"], "calling_plugin": card_plugin(ctx)})
    out: dict = {"refund_number": made["number"], "rows": rows,
                 "lines": _lines_out(ctx, plan.credit.posting_lines())}
    if first is not None:
        fresh = ctx.conn.execute(select(t.invoice.c.status, t.invoice.c.outstanding).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.number == first["invoice"])).one()
        out.update(invoice=first["invoice"], owes_after=format(to_decimal(fresh.outstanding), "f"),
                   invoice_status=fresh.status)
    return out


SERVICES = [
    Service("preview_customer_payment", "read", CustomerPaymentIn, PreviewPaymentOut,
            preview_customer_payment),
    Service("make_customer_payment", "write", CustomerPaymentIn, MakePaymentOut, make_customer_payment),
    Service("preview_customer_refund", "read", CustomerRefundIn, PreviewRefundOut, preview_customer_refund),
    Service("make_customer_refund", "write", CustomerRefundIn, MakeRefundOut, make_customer_refund),
]
