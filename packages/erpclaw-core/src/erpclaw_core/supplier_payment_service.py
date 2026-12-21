"""The core's supplier payment as a service for other plugins.

The core owns supplier payments, so a plugin that pays a supplier from its
own card (a bank line, for instance) plans and writes through here instead
of posting to the payable account itself. The preview runs every check the
write runs and binds its rows through the read set it returns; the write
re-plans under the caller's approved commit and writes through the same
writer the pay_supplier card uses.

A caller lists the write as an optional use ("core.make_supplier_payment?"):
core is never in a plugin's depends, since core has no install row.
"""
from __future__ import annotations

import datetime as dt

from pydantic import Field

from . import ledger
from . import supplier_payments
from .common import Ctx, Refusal
from .contracts import Money, Service, ServiceModel
from .makers import card_plugin
from .previews import PostingLine, PreviewBase
from .supplier_payments import PaySupplier


class SupplierPaymentIn(ServiceModel):
    supplier_id: str
    account_id: str
    amount: Money
    date: dt.date
    reference: str | None = Field(default=None, max_length=140)


class PaymentAppliedOut(ServiceModel):
    bill: str
    applied: str
    remains: str


class PreviewSupplierPaymentOut(PreviewBase):
    supplier: str
    bank: str
    date: str
    amount: str
    currency: str
    owed_after: str
    allocations: list[PaymentAppliedOut] = []


class MakeSupplierPaymentOut(ServiceModel):
    id: str
    number: str
    lines: list[PostingLine] = []


def _request(inp: SupplierPaymentIn) -> PaySupplier:
    return PaySupplier(supplier_id=inp.supplier_id, bank_account_id=inp.account_id,
                       amount=inp.amount.value, posting_date=inp.date, currency=inp.amount.currency)


def _lines(ctx: Ctx, plan: supplier_payments.PaymentPlan) -> list[dict]:
    by_id = {plan.payable["id"]: plan.payable, plan.bank["id"]: plan.bank}
    if plan.exchange is not None:
        by_id[plan.exchange["id"]] = plan.exchange
    out = []
    for line in plan.posting_lines():
        account = by_id[line.account_id]
        out.append({"account_number": account["number"], "account_name": account["name"],
                    "debit": format(line.debit, "f"), "credit": format(line.credit, "f"),
                    "party": plan.supplier["name"] if line.party_id else ""})
    return out


def _card_rows(ctx: Ctx, plan: supplier_payments.PaymentPlan) -> list[dict]:
    card = supplier_payments._preview_plan(ctx, plan).card
    return [{"label": label, "value": text} for label, text in card.lines]


def _plan(ctx: Ctx, inp: SupplierPaymentIn) -> supplier_payments.PaymentPlan:
    try:
        return supplier_payments.plan_payment(ctx, _request(inp))
    except Refusal as refusal:
        if refusal.code != "payment_bills_limit":
            raise
        # The caller's amount is one payment and cannot take the offered choice, so the way on is in words.
        raise Refusal(f"{refusal.message} To do this, pay the supplier in those steps. A bank statement line can "
                      "then be matched to those payments when you reconcile the account.", refusal.code) from None


def preview_supplier_payment(ctx: Ctx, inp: SupplierPaymentIn) -> dict:
    """What the payment would do, without writing and without taking a number."""
    plan = _plan(ctx, inp)
    return {"supplier": plan.supplier["name"], "bank": f"{plan.bank['number']} {plan.bank['name']}",
            "date": plan.request.posting_date.isoformat(), "amount": format(plan.amount, "f"),
            "currency": plan.currency or ctx.currency, "owed_after": format(plan.owed_after, "f"),
            "allocations": [{"bill": a.item.source_number, "applied": format(a.amount, "f"),
                             "remains": format(a.outstanding_after, "f")} for a in plan.allocations],
            "lines": _lines(ctx, plan),
            "read_set": [[table, key] for table, key in plan.read_set],
            "card_rows": _card_rows(ctx, plan)}


def make_supplier_payment(ctx: Ctx, inp: SupplierPaymentIn) -> dict:
    """Plan the payment again and write it, in the caller's approved commit."""
    plan = _plan(ctx, inp)
    payment_id, number, _ = supplier_payments.write_planned_payment(
        ctx, plan, operation_key=None, reference=inp.reference,
        audit_action="make_supplier_payment", audit_extra={"caller": card_plugin(ctx)})
    return {"id": payment_id, "number": number, "lines": _lines(ctx, plan)}


SERVICES = [
    Service("preview_supplier_payment", "read", SupplierPaymentIn, PreviewSupplierPaymentOut,
            preview_supplier_payment),
    Service("make_supplier_payment", "write", SupplierPaymentIn, MakeSupplierPaymentOut,
            make_supplier_payment),
]
