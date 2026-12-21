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
sales payment the provider refunded: when the amount fits the payment's own
credit it is today's refund of that credit, else the payment is reversed so
the invoice owes its share again, and the rest is recorded as a new payment.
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
    amount in the books currency, and the account the money leaves."""

    payment: str
    amount: Money
    date: date
    account_id: str
    method: str | None = Field(default=None, max_length=60)
    reference: str | None = Field(default=None, max_length=140)


class RefundRepeat(ServiceModel):
    """A standing refund of the same payment and the same amount: its number, its date, and the payment's number."""
    number: str
    date: date
    payment: str


class PreviewRefundOut(_Omitting, PreviewBase):
    path: Literal["credit", "reversal"]
    invoice: str | None = None
    status_after: str | None = None
    rest: str | None = None
    lines: list[BookLineOut] = []
    possible_repeats: list[RefundRepeat] | None = None


class MakeRefundOut(_Omitting):
    refund_number: str | None = None
    reversed: str | None = None
    new_payment: str | None = None
    invoice_status: str | None = None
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
    """Everything a refund of a sales payment writes: the payment's own credit (`credit`), or the payment reversed
    so its invoice owes its share again, with a new payment of the rest (`reversal` and `rest_plan`)."""
    path: str
    pay: dict
    customer: dict
    account: dict
    receivable: dict
    when: date
    amount: Decimal
    method: str | None
    reference: str | None
    credit: rf.RefundPlan | None = None
    reversal: s.Reversal | None = None
    invoice_after: dict | None = None
    rest_plan: s.PaymentPlan | None = None
    status_after: str | None = None


def _refund_standing(ctx: Ctx):
    """The refund allocation's refund still stands: its posting has no reversal posting (a reversed refund no
    longer counts as refunded)."""
    return rf.standing(ctx, t.refund_allocation.c.refund_id)


def _earlier_refunds(ctx: Ctx, payment_id: str) -> Decimal:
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


def _refund_plan(ctx: Ctx, inp: CustomerRefundIn) -> _RefundPlan:
    """What refunding the named sales payment writes: from its own credit when the amount fits, else by reversing
    it and recording the rest again. Everything is planned before anything is written."""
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
    if money <= to_decimal(pay["unallocated"]):
        plan = rf.RefundPlan(customer, money, inp.date, account, receivable, [(pay, money)],
                             _customer_refundable(ctx, customer["id"]), inp.method, inp.reference)
        ledger.check_post(ctx, inp.date, rf.VOUCHER, None, plan.posting_lines())
        return _RefundPlan("credit", pay, customer, account, receivable, inp.date, money, inp.method,
                           inp.reference, credit=plan)
    applied = ctx.conn.execute(select(t.allocation.c.invoice_id).where(
        t.allocation.c.company_id == ctx.company_id,
        t.allocation.c.payment_id == pay["id"]).distinct()).scalars().all()
    touches_opening = ctx.conn.execute(select(t.opening_allocation.c.id).where(
        t.opening_allocation.c.company_id == ctx.company_id,
        t.opening_allocation.c.payment_id == pay["id"]).limit(1)).first() is not None
    refunded_before = ctx.conn.execute(select(t.refund_allocation.c.id).where(
        t.refund_allocation.c.company_id == ctx.company_id,
        t.refund_allocation.c.payment_id == pay["id"], _refund_standing(ctx)).limit(1)).first() is not None
    if len(applied) > 1 or touches_opening or refunded_before:
        raise Refusal(f"{pay['number']} paid more than one invoice, or was refunded before; "
                      "record this refund by hand.", "refund_needs_review")
    reversal = s.plan_reverse_payment(ctx, pay, inp.date)
    rest = to_decimal(pay["amount"]) - money
    simulated: dict | None = None
    rest_plan: s.PaymentPlan | None = None
    status_after: str | None = None
    if rest > 0:
        if reversal.invoices:
            inv, share = reversal.invoices[0]
            bloc = ctx.conn.execute(select(t.allocation.c.functional_amount).where(
                t.allocation.c.company_id == ctx.company_id, t.allocation.c.payment_id == pay["id"],
                t.allocation.c.invoice_id == inv["id"])).scalar_one()
            out_after = to_decimal(inv["outstanding"]) + share
            others = [a for a in s.live_allocations(ctx, inv["id"]) if a["payment_id"] != pay["id"]]
            simulated = {**inv, "outstanding": out_after,
                         "functional_outstanding": to_decimal(inv["functional_outstanding"]) + to_decimal(bloc),
                         "status": s.new_status(to_decimal(inv["total"]), out_after, paid=bool(others))}
            rest_plan = s.plan_payment(ctx, customer, rest, inp.date, invoice=simulated,
                                       method=inp.method, reference=inp.reference, currency=pay_ccy,
                                       rate=None, debit_account=account)
            applied = sum((amt for _, amt in rest_plan.allocations), Decimal("0"))
            final_out = out_after - applied
            status_after = s.new_status(to_decimal(inv["total"]), final_out,
                                        paid=bool(others or rest_plan.allocations))
        else:
            rest_plan = s.plan_payment(ctx, customer, rest, inp.date, method=inp.method,
                                       reference=inp.reference,
                                       currency=pay_ccy if pay_ccy != ctx.currency else None, rate=None,
                                       debit_account=account, on_account=True)
    elif reversal.invoices:
        inv, share = reversal.invoices[0]
        out_after = to_decimal(inv["outstanding"]) + share
        others = [a for a in s.live_allocations(ctx, inv["id"]) if a["payment_id"] != pay["id"]]
        simulated = {**inv, "outstanding": out_after,
                     "status": s.new_status(to_decimal(inv["total"]), out_after, paid=bool(others))}
        status_after = simulated["status"]
    return _RefundPlan("reversal", pay, customer, account, receivable, inp.date, money, inp.method,
                       inp.reference, reversal=reversal, invoice_after=simulated, rest_plan=rest_plan,
                       status_after=status_after)


def _refund_read_set(ctx: Ctx, plan: _RefundPlan) -> list[tuple[str, str]]:
    """The rows the caller's card binds: the payment, its invoice, the customer, the accounts, the period."""
    rows: list[tuple[str, str]] = [
        ("company", ctx.company_id), ("party", plan.customer["id"]),
        ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
        ("account", plan.account["id"]), ("account", plan.receivable["id"]),
        ("sales_payment", plan.pay["id"])]
    if plan.invoice_after is not None:
        rows.append(("sales_invoice", plan.invoice_after["id"]))
    return rows


def _reversal_lines(plan: _RefundPlan) -> list:
    assert plan.reversal is not None
    return [*plan.reversal.mirror, *(plan.rest_plan.posting_lines() if plan.rest_plan is not None else [])]


def preview_customer_refund(ctx: Ctx, inp: CustomerRefundIn) -> dict:
    """What refunding the sales payment would write, without writing: every check of the write runs."""
    plan = _refund_plan(ctx, inp)
    repeats = [{"number": repeat.number, "date": repeat.when.isoformat(), "payment": repeat.payment}
               for repeat in rf.possible_repeats(ctx, [plan.pay], plan.amount)] or None
    if plan.path == "credit":
        assert plan.credit is not None
        return {"path": "credit", "lines": _lines_out(ctx, plan.credit.posting_lines()),
                "read_set": _rows(_refund_read_set(ctx, plan)), "possible_repeats": repeats}
    return {"path": "reversal",
            "invoice": plan.invoice_after["number"] if plan.invoice_after is not None else None,
            "status_after": plan.status_after,
            "rest": format(to_decimal(plan.rest_plan.amount), "f") if plan.rest_plan is not None else None,
            "lines": _lines_out(ctx, _reversal_lines(plan)),
            "read_set": _rows(_refund_read_set(ctx, plan)), "possible_repeats": repeats}


def make_customer_refund(ctx: Ctx, inp: CustomerRefundIn) -> dict:
    """Write the planned refund inside the caller's approved card: one refund posting from the payment's credit,
    or the payment reversed with the rest recorded again."""
    return write_refund_plan(ctx, _refund_plan(ctx, inp), None)


def write_refund_plan(ctx: Ctx, plan: _RefundPlan, key: str | None) -> dict:
    """Apply a checked refund and link any replacement payment to the operation."""
    if plan.path == "credit":
        assert plan.credit is not None
        made = rf.apply_refund(ctx, plan.credit, key)
        audit(ctx, "make_customer_refund", "sales_refund", made["id"],
              detail={"number": made["number"], "calling_plugin": card_plugin(ctx)})
        return {"refund_number": made["number"], "lines": _lines_out(ctx, plan.credit.posting_lines())}
    assert plan.reversal is not None
    s.reverse_payment(ctx, plan.reversal, key)
    audit(ctx, "make_customer_refund", "sales_payment", plan.pay["id"],
          detail={"number": plan.pay["number"], "calling_plugin": card_plugin(ctx)})
    out: dict = {"reversed": plan.pay["number"]}
    if plan.rest_plan is not None:
        made = s.record_payment(ctx, plan.rest_plan, key)
        audit(ctx, "make_customer_refund", "sales_payment", made["id"],
              detail={"number": made["number"], "calling_plugin": card_plugin(ctx)})
        out["new_payment"] = made["number"]
    if plan.invoice_after is not None:
        fresh = ctx.conn.execute(select(t.invoice).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == plan.invoice_after["id"])).mappings().one()
        out["invoice_status"] = dict(fresh)["status"]
    out["lines"] = _lines_out(ctx, _reversal_lines(plan))
    return out


SERVICES = [
    Service("preview_customer_payment", "read", CustomerPaymentIn, PreviewPaymentOut,
            preview_customer_payment),
    Service("make_customer_payment", "write", CustomerPaymentIn, MakePaymentOut, make_customer_payment),
    Service("preview_customer_refund", "read", CustomerRefundIn, PreviewRefundOut, preview_customer_refund),
    Service("make_customer_refund", "write", CustomerRefundIn, MakeRefundOut, make_customer_refund),
]
