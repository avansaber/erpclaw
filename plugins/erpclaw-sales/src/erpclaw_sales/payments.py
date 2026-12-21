"""Sales payments: record a customer payment and reverse one.

Moved out of `__init__.py`; a move only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, field_validator, model_serializer, model_validator
from sqlalchemy import select

from erpclaw_core import ledger, outbox
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import (ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract, inline_refs,
                                    card_has_room, planned_text, state_token)
from erpclaw_core.dates import display_day
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import upper_code, fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.periods import Period
from erpclaw_core.plugins import call_service
from erpclaw_core.textkey import text_key

from . import attachments as at
from . import discounts as d
from . import pay_links as pl
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import writeoff as wo

from .invoices import (NO_TAX_NOTICE, Number, _books, _label, _money, _period, _period_warning,
                       _rate_row_id, _reversal_posting)


# ---------- record_payment ----------

class RecordPayment(Input):
    customer: str | None = Field(
        default=None, max_length=200,
        description=("Leave this out when the owner named an invoice. "
                     "Else the customer name exactly as the owner said it."))
    amount: Number = Field(
        description=("Amount received, exactly as the owner said. An amount above what is owed is allowed; "
                     "the rest stays as the customer's credit."))
    invoice: str | None = Field(
        default=None, max_length=30,
        description=("Invoice number, only if the owner named one. Never look one up to fill this. When the "
                     "owner said oldest, set oldest_first and leave this out."))
    oldest_first: bool = Field(default=False, description=(
        "true when the owner wants the money put on the oldest unpaid invoice, in any words; "
        "then leave invoice out."))
    date: dt.date | None = Field(
        default=None, description="The date received, only if the owner said one (ISO).")
    account: str | None = Field(
        default=None, max_length=200, description="The bank account the money went into, only if the owner named one.")
    method: str | None = Field(
        default=None, max_length=60, description="How it was paid if the owner said, e.g. 'bank transfer', 'check'.")
    reference: str | None = Field(
        default=None, max_length=140, description="A reference the owner gave, e.g. a cheque or transfer number.")
    currency: Annotated[str | None, BeforeValidator(upper_code)] = Field(
        default=None, min_length=3, max_length=3,
        description="The payment currency. It must match the invoice currency.")
    rate: str | None = Field(
        default=None, max_length=40,
        description="Custom rate for this payment only. Leave empty for the stored rate.")


def _payment_plan(ctx: Ctx, inp: RecordPayment) -> s.PaymentPlan:
    invoice = s.find_invoice(ctx, inp.invoice) if inp.invoice else None
    sent_currency = inp.currency.strip().upper() if isinstance(inp.currency, str) and inp.currency.strip() else None
    if isinstance(inp.rate, str):
        sent_rate = inp.rate.strip() or None
    else:
        sent_rate = inp.rate
    if invoice is None and (sent_currency is not None or sent_rate is not None):
        raise Refusal("Name the invoice to pay it in another currency.", "foreign_needs_invoice")
    if invoice is not None:
        cust = dict(ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                           m.party.c.id == invoice["customer_id"])).mappings().one())
        if inp.customer:
            said = find_customer(ctx, inp.customer)
            if said["id"] != cust["id"]:
                raise Refusal(f"{invoice['number']} is {cust['name']}'s invoice, not {said['name']}'s. Is the payment "
                              f"from {cust['name']}?", "customer_ambiguous", options=[cust["name"]])
    elif inp.customer:
        cust = find_customer(ctx, inp.customer)
    else:
        raise Refusal("Which customer paid?", "customer_missing")
    return s.plan_payment(ctx, cust, inp.amount, inp.date or ctx.today, invoice=invoice,
                          oldest_first=inp.oldest_first, account=inp.account, method=inp.method,
                          reference=inp.reference, currency=inp.currency, rate=inp.rate)


def _opening_label(item: dict, customer: str) -> str:
    return "opening balance " + (item["old_reference"] or f"{customer}, position {item['opening_sequence']}")


# Warnings about documents dated after the payment are listed one by one up to this many, then counted.
LEFT_OUT_LISTED = 20
# So are the warnings about earlier payments that look like this one.
REPEATS_LISTED = 20


def _oldest_first(plan: s.PaymentPlan) -> list[tuple]:
    """What the plan settles, in the order the money went to it: (opening balance or not, document, amount)."""
    rows = [(i["posting_date"], 1, i["number"], i["id"], False, i, amt) for i, amt in plan.allocations]
    rows += [(i["posting_date"], 0, i["opening_sequence"], i["id"], True, i, amt)
             for i, amt in plan.opening_allocations]
    return [row[4:] for row in sorted(rows, key=lambda row: row[:4])]


def _first_targets(plan: s.PaymentPlan, targets: list[tuple]) -> s.PaymentPlan:
    """The plan of a payment of exactly what these oldest documents are still owed."""
    return replace(plan, allocations=[(doc, amt) for opening, doc, amt in targets if not opening],
                   opening_allocations=[(doc, amt) for opening, doc, amt in targets if opening],
                   amount=sum((amt for _, _, amt in targets), Decimal(0)), unallocated=Decimal(0))


def preview_payment(ctx: Ctx, inp: RecordPayment) -> Preview:
    plan = _payment_plan(ctx, inp)
    preview = _payment_preview(ctx, inp, plan)
    targets = _oldest_first(plan)
    if len(targets) <= 1 or card_has_room(preview.card.as_dict(), s.ONE_CARD_SPARE_LINES):
        return preview
    fits = s.most_on_one_card(
        len(targets), lambda count: _payment_preview(ctx, inp, _first_targets(plan, targets[:count])))
    if not fits:
        return preview  # the card's own limits decide
    name = plan.customer["name"]
    first = targets[:fits]
    step = sum((amt for _, _, amt in first), Decimal(0))
    labels = [_opening_label(doc, name) if opening else doc["number"] for opening, doc, _ in (first[0], first[-1])]
    way = f"Record the oldest {fits}: {fmt(step, ctx.currency)}"
    raise Refusal(
        f"This payment of {fmt(plan.amount, ctx.currency)} from {name} would settle {len(targets)} invoices, and one "
        f"payment card can show at most {fits} of them. Nothing was saved. Record the oldest {fits} first: "
        f"{fmt(step, ctx.currency)} in all, {labels[0]} to {labels[1]}. Then record the remaining "
        f"{fmt(plan.amount - step, ctx.currency)} as the next payment, oldest first.",
        "payment_invoices_limit", options=[way],
        choices=[{"label": way, "ref": {"amount": format(quantize(step, ctx.currency), "f"), "oldest_first": True}}])


def _payment_preview(ctx: Ctx, inp: RecordPayment, plan: s.PaymentPlan) -> Preview:
    name, sh = plan.customer["name"], Shown(ctx.currency)
    foreign = plan.rate is not None
    pay_ccy = plan.currency or ctx.currency
    sh.line("Customer", customer_label(ctx, plan.customer))
    if foreign:
        assert plan.rate_spelling is not None and plan.functional_amount is not None
        sh.line("Currency", pay_ccy)
        if plan.custom_rate:
            sh.line("Rate", f"1 {pay_ccy} = {plan.rate_spelling} {ctx.currency} (custom)")
        else:
            sh.line("Rate", f"1 {pay_ccy} = {plan.rate_spelling} {ctx.currency} (stored {display_day(plan.rate_date)})")
        sh.line("Amount received",
                f"{fmt(plan.amount, pay_ccy)} {pay_ccy} = {sh.amount(plan.functional_amount)} {ctx.currency}")
    else:
        sh.line("Amount received", _money(sh, plan.amount))
    sh.line("Date", f"Received {plan.received:%d %b %Y}")
    sh.line("Account", f"{plan.bank['number']} {plan.bank['name']}")
    sh.line("Method", plan.method or "not stated (will be saved as not recorded)")
    if plan.reference:
        sh.line("Reference", plan.reference)
    if foreign:
        for pos, (inv, amt) in enumerate(plan.allocations):
            after = "paid" if amt == to_decimal(inv["outstanding"]) else "partly paid"
            bloc = plan.allocation_bs[pos] if pos < len(plan.allocation_bs) else amt
            gain = plan.allocation_gains[pos] if pos < len(plan.allocation_gains) else Decimal(0)
            floc = bloc + gain
            sh.line("Applied to",
                    f"{inv['number']} ({fmt(amt, pay_ccy)} {pay_ccy} = {sh.amount(floc)} {ctx.currency} of "
                    f"{fmt(inv['outstanding'], pay_ccy)} {pay_ccy} = "
                    f"{sh.amount(inv['functional_outstanding'])} {ctx.currency} outstanding), now {after}")
            if gain > 0:
                sh.line("Exchange gain", f"{sh.amount(gain)} {ctx.currency}")
            elif gain < 0:
                sh.line("Exchange loss", f"{sh.amount(-gain)} {ctx.currency}")
    else:
        for inv, amt in plan.allocations:
            after = "paid" if amt == to_decimal(inv["outstanding"]) else "partly paid"
            sh.line("Applied to", f"{inv['number']} ({sh.amount(amt)} of {sh.amount(inv['outstanding'])} outstanding), "
                                  f"now {after}")
    for item, amt in plan.opening_allocations:
        after = "paid" if amt == to_decimal(item["outstanding"]) else "partly paid"
        sh.line("Applied to", f"{_opening_label(item, name)} ({sh.amount(amt)} of "
                f"{sh.amount(item['outstanding'])} outstanding), now {after}")
    if plan.unallocated > 0:
        if foreign:
            assert plan.rate_spelling is not None
            func_left = s.convert_to_books(ctx, plan.unallocated, pay_ccy, plan.rate_spelling)
            sh.line("Credit left",
                    f"{fmt(plan.unallocated, pay_ccy)} {pay_ccy} = {sh.amount(func_left)} {ctx.currency}")
        else:
            sh.line("Credit left", _money(sh, plan.unallocated))
    if inp.invoice and not inp.customer:
        cust_name = plan.customer["name"]
        inv_number = plan.allocations[0][0]["number"] if plan.allocations else inp.invoice.strip()
        sh.filled("customer", cust_name, "from_invoice",
                  f"{cust_name}: you did not send customer, and {inv_number} is {cust_name}'s invoice.")
    if inp.invoice is None and plan.allocations:
        number = plan.allocations[0][0]["number"]
        sh.filled("invoice", number, "oldest_open",
                  f"{number}: you did not send invoice, and it is the oldest open one.")
    if inp.account is None:
        label = f"{plan.bank['number']} {plan.bank['name']}"
        if "Detail" in plan.bank:
            sh.filled("account", label, "default_account",
                      f"{label}: you did not name an account, and it is the default bank account.")
        else:
            sh.filled("account", label, "only_one",
                      f"{label}: you did not name an account, and it is the only bank account.")
    if inp.date is None:
        iso = plan.received.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if inp.method is None:
        sh.filled("method", "not recorded", "standard",
                  "not recorded: you did not send method, so not recorded is saved.")
    sh.line("Tax", "A payment carries no tax of its own.")
    if foreign:
        assert plan.functional_amount is not None and plan.rate_spelling is not None
        sh.book(f"{plan.bank['name']} ({plan.bank['number']} {plan.bank['name']}) "
                f"+{sh.amount(plan.functional_amount)}")
        sh.book(f"{plan.receivable['name']} ({name}) -{fmt(plan.amount, pay_ccy)} {pay_ccy} = "
                f"{sh.amount(plan.functional_amount)} {ctx.currency}")
        for gain in plan.allocation_gains:
            if gain == 0:
                continue
            assert plan.exchange is not None
            if gain > 0:
                sh.book(f"{plan.receivable['name']} ({name}) +{sh.amount(gain)}")
                sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) -{sh.amount(gain)}")
            else:
                sh.book(f"{plan.receivable['name']} ({name}) -{sh.amount(-gain)}")
                sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) +{sh.amount(-gain)}")
    else:
        sh.book(f"{plan.bank['name']} ({plan.bank['number']} {plan.bank['name']}) +{sh.amount(plan.amount)}")
        sh.book(f"{plan.receivable['name']} ({name}) -{sh.amount(plan.amount)}")
    if plan.unallocated > 0:
        where = (f"more than {name} owes on {plan.allocations[0][0]['number']}" if inp.invoice and plan.allocations
                 else f"more than {name} owes on open invoices and opening balances" if plan.opening_allocations
                 else f"more than {name} owes on open invoices" if plan.allocations
                 else f"not applied to any invoice ({name} has none open on that date)")
        if foreign:
            assert plan.functional_amount is not None and plan.rate_spelling is not None
            func_left = s.convert_to_books(ctx, plan.unallocated, pay_ccy, plan.rate_spelling)
            sh.warning(f"{fmt(plan.amount, pay_ccy)} {pay_ccy} = {sh.amount(plan.functional_amount)} {ctx.currency} "
                       f"is {where}; {fmt(plan.unallocated, pay_ccy)} {pay_ccy} = {sh.amount(func_left)} "
                       f"{ctx.currency} stays as credit in {name}'s favour.")
        else:
            sh.warning(f"{_money(sh, plan.amount)} is {where}; {_money(sh, plan.unallocated)} stays as credit in "
                       f"{name}'s favour.")
    left_out = len(plan.skipped) + len(plan.skipped_opening)
    if left_out > LEFT_OUT_LISTED:
        sh.warning(f"{left_out} invoices and opening balances are dated after this payment, so they were left out.")
    else:
        for inv in plan.skipped:
            sh.warning(f"{inv['number']} is dated {inv['posting_date']:%d %b %Y}, after this payment, so it was left out.")
        for item in plan.skipped_opening:
            sh.warning(f"{_opening_label(item, name)} is dated {item['posting_date']:%d %b %Y}, after this payment, so it was left out.")
    if len(plan.duplicates) > REPEATS_LISTED:
        latest = plan.duplicates[-1]
        sh.warning(f"{name} already has {len(plan.duplicates)} payments like this one, by amount or reference, the "
                   f"latest on {latest['posting_date']:%d %b %Y} ({latest['number']}). Is this a second payment?")
    for d in plan.duplicates if len(plan.duplicates) <= REPEATS_LISTED else ():
        if foreign:
            dup_amt = to_decimal(d["amount"])
            if d["rate"] is not None:
                dup_func = s.convert_to_books(ctx, dup_amt, pay_ccy, format(to_decimal(d["rate"]), "f"))
            else:
                dup_func = dup_amt
            sh.warning(f"{name} already has a {fmt(dup_amt, pay_ccy)} {pay_ccy} = {sh.amount(dup_func)} "
                       f"{ctx.currency} payment on {d['posting_date']:%d %b %Y} ({d['number']}). "
                       "Is this a second payment?")
        else:
            sh.warning(f"{name} already has a {_money(sh, to_decimal(d['amount']))} payment on "
                       f"{d['posting_date']:%d %b %Y} ({d['number']}). Is this a second payment?")
    link_words = pl.note(ctx, sh, [inv["number"] for inv, _ in plan.allocations], "paid another way")
    sh.title("Record a customer payment")
    token = state_token(plan.customer["id"], plan.received, plan.bank["id"], plan.amount,
                   *[(i["id"], i["status"], i["outstanding"]) for i, _ in plan.allocations + plan.opening_allocations],
                   *[d["id"] for d in plan.duplicates], *link_words)
    # the approval amount: what the bank receives, in the books currency
    received = plan.functional_amount if foreign else plan.amount
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=received))


def read_set_payment(ctx: Ctx, inp) -> list[tuple[str, str]]:
    plan = _payment_plan(ctx, inp)
    rate_rows: list[tuple[str, str]] = []
    pay_ccy = plan.currency or ctx.currency
    if pay_ccy != ctx.currency and not plan.custom_rate and plan.rate_date is not None:
        rate_id = _rate_row_id(ctx, pay_ccy, plan.rate_date)
        if rate_id is not None:
            rate_rows.append(("currency_rate", rate_id))
    rows: list[tuple[str, str]] = [
        ("company", ctx.company_id), ("party", plan.customer["id"]), _period(ctx, plan.received),
        ("account", plan.bank["id"]), ("account", plan.receivable["id"]),
        *[("sales_invoice", inv["id"]) for inv, _ in plan.allocations],
        *plan.opening_read_set, *rate_rows]
    if inp.account is None and "Detail" in plan.bank:
        rows.append(("bank_account_detail", plan.bank["Detail"]))
    return rows


def _not_undone_by(seq):
    """The document posting joined as `posting` had no reversal posted up to the sequence: a credit note, a
    discount or a write-off undone before the payment no longer lowered the invoice then."""
    reversal = m.posting.alias("document_reversal")
    return ~select(reversal.c.id).where(reversal.c.company_id == m.posting.c.company_id,
                                        reversal.c.reverses_posting_id == m.posting.c.id,
                                        reversal.c.seq <= seq).exists()


def _payment_text(ctx: Ctx, pay: dict) -> Result:
    """The result of a payment, rendered from its stored rows: the commit and the read-back say the same."""
    pay_ccy = pay.get("currency") or ctx.currency
    if pay_ccy == ctx.currency:
        allocs = ctx.conn.execute(select(t.allocation.c.amount, t.allocation.c.invoice_id, t.invoice.c.number,
                                         t.invoice.c.total).join(
            t.invoice, t.invoice.c.id == t.allocation.c.invoice_id).where(
            t.allocation.c.payment_id == pay["id"]).order_by(t.invoice.c.posting_date, t.invoice.c.number)).all()

        def seq_of(payment_id):
            return select(m.posting.c.seq).where(m.posting.c.company_id == ctx.company_id,
                                                 m.posting.c.voucher_type == "sales_payment",
                                                 m.posting.c.voucher_id == payment_id).scalar_subquery()

        def status_then(a) -> str:
            """The invoice's status just after this payment, from the allocations of payments posted up to it, in the
            ledger's own order (its sequence, taken under the chain head: never tied, never out of order), so a later
            payment never changes this text."""
            reversal = m.posting.alias("payment_reversal")
            upto = ctx.conn.execute(select(t.allocation.c.amount).join(
                t.payment, t.payment.c.id == t.allocation.c.payment_id).join(
                m.posting, (m.posting.c.voucher_type == "sales_payment") & (m.posting.c.voucher_id == t.payment.c.id)
                & (m.posting.c.company_id == t.payment.c.company_id)).where(
                t.allocation.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
                ~select(reversal.c.id).where(reversal.c.reverses_posting_id == m.posting.c.id,
                                             reversal.c.seq <= seq_of(pay["id"])).exists())).scalars()
            credits = ctx.conn.execute(select(t.credit_note.c.total).join(
                m.posting, (m.posting.c.voucher_type == "sales_credit_note") &
                (m.posting.c.voucher_id == t.credit_note.c.id) &
                (m.posting.c.company_id == t.credit_note.c.company_id)).where(
                t.credit_note.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
                _not_undone_by(seq_of(pay["id"])))).scalars()
            given = ctx.conn.execute(select(t.discount.c.amount).join(
                m.posting, (m.posting.c.voucher_type == d.VOUCHER) &
                (m.posting.c.voucher_id == t.discount.c.id) &
                (m.posting.c.company_id == t.discount.c.company_id)).where(
                t.discount.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
                _not_undone_by(seq_of(pay["id"])))).scalars()
            written = ctx.conn.execute(select(t.writeoff.c.amount).join(
                m.posting, (m.posting.c.voucher_type == wo.VOUCHER) &
                (m.posting.c.voucher_id == t.writeoff.c.id) &
                (m.posting.c.company_id == t.writeoff.c.company_id)).where(
                t.writeoff.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
                _not_undone_by(seq_of(pay["id"])))).scalars()
            left = to_decimal(a.total) - sum((to_decimal(x) for x in upto), Decimal(0)) - \
                sum((to_decimal(x) for x in credits), Decimal(0)) - \
                sum((to_decimal(x) for x in given), Decimal(0)) - \
                sum((to_decimal(x) for x in written), Decimal(0))
            return "paid" if left == 0 else "partly paid"
        name, amount = s.customer_name(ctx, pay["customer_id"]), to_decimal(pay["amount"])
        sh = Shown(ctx.currency)
        received = _money(sh, amount, "amount", pay["number"])
        text = f"Recorded {pay['number']}: {received} from {name}, received {pay['posting_date']:%d %b %Y}"
        text += f" by {pay['method']}." if pay["method"] else "."
        figures = [received]
        if allocs:
            applied = [_money(sh, to_decimal(a.amount), "applied", a.number) for a in allocs]
            text += " Applied to " + "; ".join(f"{a.number} {x} (now {status_then(a)})" for a, x in zip(allocs, applied)) + "."
            figures += applied
        opening = ctx.conn.execute(select(t.opening_allocation.c.amount.label("applied"), m.customer_opening_receivable)
            .join(m.customer_opening_receivable, m.customer_opening_receivable.c.id == t.opening_allocation.c.receivable_id)
            .where(t.opening_allocation.c.company_id == ctx.company_id, t.opening_allocation.c.payment_id == pay["id"])
            .order_by(m.customer_opening_receivable.c.opening_sequence)).mappings().all()
        if opening:
            parts = []
            for row in opening:
                label = _opening_label(row, name)
                value = _money(sh, to_decimal(row["applied"]), "applied", label)
                reversal = m.posting.alias("opening_payment_reversal")
                upto = ctx.conn.execute(select(t.opening_allocation.c.amount).join(
                    t.payment, t.payment.c.id == t.opening_allocation.c.payment_id).join(
                    m.posting, (m.posting.c.voucher_type == "sales_payment") &
                    (m.posting.c.voucher_id == t.payment.c.id) &
                    (m.posting.c.company_id == t.payment.c.company_id)).where(
                    t.opening_allocation.c.receivable_id == row["id"], m.posting.c.seq <= seq_of(pay["id"]),
                    ~select(reversal.c.id).where(reversal.c.reverses_posting_id == m.posting.c.id,
                        reversal.c.seq <= seq_of(pay["id"])).exists())).scalars()
                remaining = to_decimal(row["amount"]) - sum((to_decimal(x) for x in upto), Decimal(0))
                status = "paid" if remaining == 0 else "partly paid"
                parts.append(f"{label} {value} (now {status})")
                figures.append(value)
            text += " Applied to " + "; ".join(parts) + "."
        left = to_decimal(pay["unallocated"])
        if left > 0:
            credit = _money(sh, left, "credit", pay["number"])
            text += f" {credit} stays as credit in {name}'s favour."
            figures.append(credit)
        return Result(text, {"number": pay["number"], "amount": str(amount)}, figures, sh.amounts)
    allocs = ctx.conn.execute(select(t.allocation.c.amount, t.allocation.c.functional_amount,
                                     t.allocation.c.invoice_id, t.invoice.c.number, t.invoice.c.total).join(
        t.invoice, t.invoice.c.id == t.allocation.c.invoice_id).where(
        t.allocation.c.payment_id == pay["id"]).order_by(t.invoice.c.posting_date, t.invoice.c.number)).all()

    def seq_of(payment_id):
        return select(m.posting.c.seq).where(m.posting.c.company_id == ctx.company_id,
                                             m.posting.c.voucher_type == "sales_payment",
                                             m.posting.c.voucher_id == payment_id).scalar_subquery()

    def status_then(a) -> str:
        reversal = m.posting.alias("payment_reversal")
        upto = ctx.conn.execute(select(t.allocation.c.amount).join(
            t.payment, t.payment.c.id == t.allocation.c.payment_id).join(
            m.posting, (m.posting.c.voucher_type == "sales_payment") & (m.posting.c.voucher_id == t.payment.c.id)
            & (m.posting.c.company_id == t.payment.c.company_id)).where(
            t.allocation.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
            ~select(reversal.c.id).where(reversal.c.reverses_posting_id == m.posting.c.id,
                                         reversal.c.seq <= seq_of(pay["id"])).exists())).scalars()
        credits = ctx.conn.execute(select(t.credit_note.c.total).join(
            m.posting, (m.posting.c.voucher_type == "sales_credit_note") &
            (m.posting.c.voucher_id == t.credit_note.c.id) &
            (m.posting.c.company_id == t.credit_note.c.company_id)).where(
            t.credit_note.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
            _not_undone_by(seq_of(pay["id"])))).scalars()
        given = ctx.conn.execute(select(t.discount.c.amount).join(
            m.posting, (m.posting.c.voucher_type == d.VOUCHER) &
            (m.posting.c.voucher_id == t.discount.c.id) &
            (m.posting.c.company_id == t.discount.c.company_id)).where(
            t.discount.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
            _not_undone_by(seq_of(pay["id"])))).scalars()
        left = to_decimal(a.total) - sum((to_decimal(x) for x in upto), Decimal(0)) - \
            sum((to_decimal(x) for x in credits), Decimal(0)) - \
            sum((to_decimal(x) for x in given), Decimal(0))
        return "paid" if left == 0 else "partly paid"
    name = s.customer_name(ctx, pay["customer_id"])
    amount_foreign = to_decimal(pay["amount"])
    rate_spelling = format(to_decimal(pay["rate"]), "f")
    func_total = s.convert_to_books(ctx, amount_foreign, pay_ccy, rate_spelling)
    sh = Shown(ctx.currency)
    received = f"{fmt(amount_foreign, pay_ccy)} {pay_ccy} = {sh.amount(func_total, 'amount', pay['number'])} {ctx.currency}"
    text = f"Recorded {pay['number']}: {received} from {name}, received {pay['posting_date']:%d %b %Y}"
    text += f" by {pay['method']}." if pay["method"] else "."
    figures = [received]
    total_gain = Decimal(0)
    if allocs:
        pairs = []
        for a in allocs:
            foreign_a = to_decimal(a.amount)
            bloc = to_decimal(a.functional_amount)
            floc = s.convert_to_books(ctx, foreign_a, pay_ccy, rate_spelling)
            total_gain += floc - bloc
            applied = (f"{fmt(foreign_a, pay_ccy)} {pay_ccy} = "
                       f"{sh.amount(floc, 'applied', a.number)} {ctx.currency}")
            pairs.append((a, applied))
        text += " Applied to " + "; ".join(f"{a.number} {x} (now {status_then(a)})" for a, x in pairs) + "."
        figures += [x for _, x in pairs]
        if total_gain != 0:
            assert text.endswith(".")
            if total_gain > 0:
                text = text[:-1] + f", with an exchange gain of {fmt(total_gain, ctx.currency)} {ctx.currency}."
            else:
                text = text[:-1] + f", with an exchange loss of {fmt(-total_gain, ctx.currency)} {ctx.currency}."
    left = to_decimal(pay["unallocated"])
    if left > 0:
        func_left = s.convert_to_books(ctx, left, pay_ccy, rate_spelling)
        credit = (f"{fmt(left, pay_ccy)} {pay_ccy} = "
                  f"{sh.amount(func_left, 'credit', pay['number'])} {ctx.currency}")
        text += f" {credit} stays as credit in {name}'s favour."
        figures.append(credit)
    data: dict = {"number": pay["number"], "amount": str(amount_foreign),
                  "currency": pay_ccy, "rate": rate_spelling}
    if total_gain > 0:
        data["exchange_gain"] = format(total_gain, "f")
    elif total_gain < 0:
        data["exchange_loss"] = format(-total_gain, "f")
    return Result(text, data, figures, sh.amounts)


def commit_payment(ctx: Ctx, inp: RecordPayment, key: str) -> Result:
    plan = _payment_plan(ctx, inp)
    r = s.record_payment(ctx, plan, key)
    pl.switch_off(ctx, [inv["number"] for inv, _ in plan.allocations], "paid another way")
    pay = ctx.conn.execute(select(t.payment).where(t.payment.c.id == r["id"])).mappings().one()
    return _payment_text(ctx, dict(pay))


def payment_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.payment).where(t.payment.c.operation_key == key)).mappings().first()
    return None if r is None else _payment_text(ctx, dict(r))


# ---------- reverse_payment ----------

class ReversePayment(Input):
    payment: str | None = Field(
        default=None, max_length=30, description="The payment number, e.g. PAY-2026-00012.")
    customer: str | None = Field(
        default=None, max_length=200, description="The customer, when the owner named no payment number.")
    latest: bool = Field(default=False, description="true only if the owner said the latest payment.")
    date: dt.date | None = Field(
        default=None, description="The reversal date, only if the owner said one (ISO).")
    reason: str | None = Field(default=None, max_length=140, description="Why, if the owner said.")


def _reverse_plan(ctx: Ctx, inp: ReversePayment) -> s.Reversal:
    if inp.payment:
        pay = s.find_payment(ctx, inp.payment)
        if inp.customer:  # a customer the owner named is checked against the payment's, never ignored
            said = find_customer(ctx, inp.customer)
            if said["id"] != pay["customer_id"]:
                whose = s.customer_name(ctx, pay["customer_id"])
                raise Refusal(f"{pay['number']} is {whose}'s payment, not {said['name']}'s. Is it {whose}'s payment "
                              "you want to reverse?", "customer_ambiguous", options=[whose])
    elif inp.customer:
        cust = find_customer(ctx, inp.customer)
        rows = [dict(r) for r in ctx.conn.execute(select(t.payment).where(
            t.payment.c.company_id == ctx.company_id, t.payment.c.customer_id == cust["id"],
            t.payment.c.status == "submitted").order_by(t.payment.c.posting_date.desc(),
                                                        t.payment.c.number.desc()).limit(10)).mappings()]
        if not rows:
            raise Refusal(f"{cust['name']} has no payments to reverse.", "no_payments")
        if inp.latest:  # the newest submitted payment, already first (posting date, then number)
            pay = rows[0]
        else:
            def paid(r) -> str:
                nums = ctx.conn.execute(select(t.invoice.c.number).join(
                    t.allocation, t.allocation.c.invoice_id == t.invoice.c.id).where(
                    t.allocation.c.payment_id == r["id"]).order_by(t.invoice.c.number)).scalars().all()
                return f", paid {', '.join(nums)}" if nums else ", not applied to an invoice"
            options = [s.payment_option(ctx, r, paid(r)) for r in rows]  # the question's words, not a card's
            raise Refusal(f"Which payment from {cust['name']}: {'; '.join(options)}?", "payment_ambiguous", options=options,
                          field="payment", choices=[{"label": o, "ref": {"payment": r["number"]}} for o, r in zip(options, rows)])
    else:
        raise Refusal("Which payment should be reversed?", "payment_missing")
    return s.plan_reverse_payment(ctx, pay, inp.date or ctx.today)


def preview_reverse_payment(ctx: Ctx, inp: ReversePayment) -> Preview:
    plan = _reverse_plan(ctx, inp)
    pay, sh = plan.document, Shown(ctx.currency)
    sh.line("Payment", pay["number"])
    sh.line("Customer", _label(ctx, pay["customer_id"]))
    sh.line("Amount received", _money(sh, to_decimal(pay["amount"])))
    sh.line("Dated", f"{pay['posting_date']:%d %b %Y}")
    sh.line("Reversal date", f"{plan.reversal_date:%d %b %Y}")
    if pay["method"]:
        sh.line("Method", pay["method"])
    if pay["reference"]:
        sh.line("Reference", pay["reference"])
    if inp.reason:
        sh.line("Reason", inp.reason)
    if inp.payment is None:
        sh.filled("payment", pay["number"], "latest",
                  f"{pay['number']}: you did not send payment, and it is the latest one.")
    if inp.date is None:
        iso = plan.reversal_date.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    for inv, amt in plan.invoices:
        before = to_decimal(inv["outstanding"])
        sh.line("Owes again", f"{inv['number']} ({sh.amount(amt)} of {sh.amount(before + amt)} outstanding)")
    for item, amt in plan.opening_items:
        sh.line("Owes again", f"{_opening_label(item, s.customer_name(ctx, pay['customer_id']))} "
                f"({sh.amount(amt)} of {sh.amount(to_decimal(item['outstanding']) + amt)} outstanding)")
    if to_decimal(pay["unallocated"]) > 0:
        sh.line("Credit removed", _money(sh, to_decimal(pay["unallocated"])))
    _books(sh, ctx, plan.mirror)
    for w in _period_warning(ctx, pay["number"], plan.original, plan.reversal_date):
        sh.warning(w)
    sh.warning("Use this when the money did not arrive or was recorded by mistake: it takes the money out of the "
               "bank account in the books.")
    sh.title("Reverse a customer payment")
    # the approval amount: the payment's books value, at the rate it was received
    books_value = to_decimal(pay["amount"])
    if (pay["currency"] or ctx.currency) != ctx.currency and pay["rate"] is not None:
        books_value = s.convert_to_books(ctx, books_value, pay["currency"], format(to_decimal(pay["rate"]), "f"))
    return Preview(sh.card(), state_token(pay["id"], pay["status"], plan.reversal_date,
                                     *[(i["id"], i["outstanding"]) for i, _ in plan.invoices + plan.opening_items]),
                   needs=ApprovalNeeds(amount=books_value))


def read_set_reverse_payment(ctx: Ctx, inp) -> list[tuple[str, str]]:
    plan = _reverse_plan(ctx, inp)
    pay = plan.document
    return [("company", ctx.company_id), ("party", pay["customer_id"]), _period(ctx, plan.reversal_date),
            ("sales_payment", pay["id"]), *[("sales_invoice", inv["id"]) for inv, _ in plan.invoices],
            *[dep for item, _ in plan.opening_items for dep in s.opening_dependencies(ctx, item, s.receivable_account(ctx))]]


def _reverse_text(ctx: Ctx, pay: dict) -> Result:
    sh = Shown(ctx.currency)
    amount = _money(sh, to_decimal(pay["amount"]), "amount", pay["number"])
    rev = _reversal_posting(ctx, "sales_payment", pay["id"])
    allocs = ctx.conn.execute(select(t.allocation.c.amount, t.invoice.c.number).join(
        t.invoice, t.invoice.c.id == t.allocation.c.invoice_id).where(
        t.allocation.c.payment_id == pay["id"]).order_by(t.invoice.c.posting_date, t.invoice.c.number)).all()
    text = f"Reversed {pay['number']} ({amount}) on {rev['posting_date']:%d %b %Y}"
    figures = [amount]
    if allocs:
        owes = [_money(sh, to_decimal(a.amount), "reopened", a.number) for a in allocs]
        text += ": " + "; ".join(f"{a.number} owes {x} again" for a, x in zip(allocs, owes))
        figures += owes
    opening = ctx.conn.execute(select(t.opening_allocation.c.amount.label("applied"), m.customer_opening_receivable)
        .join(m.customer_opening_receivable, m.customer_opening_receivable.c.id == t.opening_allocation.c.receivable_id)
        .where(t.opening_allocation.c.company_id == ctx.company_id, t.opening_allocation.c.payment_id == pay["id"])
        .order_by(m.customer_opening_receivable.c.opening_sequence)).mappings().all()
    for row in opening:
        label = _opening_label(row, s.customer_name(ctx, pay["customer_id"]))
        amount = _money(sh, to_decimal(row["applied"]), "reopened", label)
        text += f"; {label} owes {amount} again"
        figures.append(amount)
    if to_decimal(pay["unallocated"]) > 0:
        credit = _money(sh, to_decimal(pay["unallocated"]), "credit_removed", pay["number"])
        text += f"; the {credit} credit is removed"
        figures.append(credit)
    return Result(text + ".", {"number": pay["number"]}, figures, sh.amounts)


def commit_reverse_payment(ctx: Ctx, inp: ReversePayment, key: str) -> Result:
    plan = _reverse_plan(ctx, inp)
    s.reverse_payment(ctx, plan, key, inp.reason)
    s.undo_provider_rows(ctx, "sales_payment", plan.document["number"])
    pay = ctx.conn.execute(select(t.payment).where(t.payment.c.id == plan.document["id"])).mappings().one()
    return _reverse_text(ctx, dict(pay))


def reverse_by_key(ctx: Ctx, key: str) -> Result | None:
    pay = ctx.conn.execute(select(t.payment).where(t.payment.c.cancel_operation_key == key)).mappings().first()
    return None if pay is None else _reverse_text(ctx, dict(pay))


# ---------- contracts (moved with the actions; registration finds this module) ----------

RECORD_PAYMENT = WriteContract(
    "record_payment", "sales", "write",
    "Record money received from a customer.",
    RecordPayment, preview=preview_payment, commit=commit_payment, find_by_operation_key=payment_by_key,
    read_set=read_set_payment, amounts=("amount", "applied", "credit"),
    moves_money=True, policy_class="routine")

REVERSE_PAYMENT = WriteContract(
    "reverse_payment", "sales", "write",
    "Reverse a customer payment that did not arrive or was recorded by mistake.", ReversePayment,
    preview=preview_reverse_payment, commit=commit_reverse_payment, find_by_operation_key=reverse_by_key,
    read_set=read_set_reverse_payment, amounts=("amount", "reopened", "credit_removed"),
    moves_money=True, policy_class="ask")

CONTRACTS = [RECORD_PAYMENT, REVERSE_PAYMENT]
