"""What customers had paid on each invoice by a date, and the documents that stood against it, for profit and loss
on a cash basis.

A payment is tied to invoices only when it is recorded, and an allocation has no date of its own: its date is
its payment's date. Each allocation carries its books amount at the invoice's own rate, and the allocation that
closes an invoice takes its whole books outstanding, so the books amounts of a fully paid invoice add up to its
books total. A payment counts on a day when it was received on or before it and no reversal dated on or before
it undid it: the same rule aged receivables reads. A refund on an invoice comes off what is paid on it on its own
day, also below zero.

An invoice is changed in a period when what is paid on it differs between the day before the start and the end,
when a credit note or a discount on it was entered or undone in the period, when it was cancelled in the period,
or when it was entered in the period and takes a deposit off. A final invoice and the deposits it takes off come
together: the money of each counts in the other. For each changed invoice the read gives its lines with their
accounts, and each credit note and discount on it with the day it stands from and the day it was undone, so the
report can tell what stood on any evening. Old balances entered by hand get a row of their own. All of it is read
with a few joined statements, never one for each invoice.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from pydantic import Field
from sqlalchemy import and_, select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import quantize, to_decimal

from . import tables as t
from .report_reads import _by, _of_payments, _payments, _refunds_on_invoices
from .service import SALES

ZERO = Decimal("0")


class PaidOnInvoicesIn(ServiceModel):
    start: dt.date
    end: dt.date


class InvoiceLineRow(ServiceModel):
    line_id: str
    account_id: str  # the account its sales leg posts to
    deposit_invoice_id: str | None = None  # a line that takes this deposit off


class CreditLineRow(ServiceModel):
    invoice_line_id: str
    amount: str
    account_id: str | None = None  # a line with no item goes back to this account; goods go to sales returns
    deposit_invoice_id: str | None = None  # the mirror of a line that took this deposit off


class CreditNoteRow(ServiceModel):
    credit_note_id: str
    number: str
    posting_date: str  # ISO days, as each day here
    undone_on: str | None = None  # the day its undo is dated, else none
    entered: int  # its place in the order of entry of the invoice's credit notes, from 1
    total: str
    lines: list[CreditLineRow]


class DiscountRow(ServiceModel):
    discount_id: str
    posting_date: str
    undone_on: str | None = None
    amount: str


class PaidOnInvoiceRow(ServiceModel):
    invoice_id: str  # the voucher id its posting carries
    invoice: str
    functional_total: str  # books money, as every figure here
    paid_before: str  # paid by the day before `start`: payments less money given back on it
    paid_by_end: str  # paid by `end`
    opening: bool  # brought in from earlier books
    posting_date: str
    cancelled_on: str | None = None
    deposit: bool = False  # a deposit asked on a quote
    lines: list[InvoiceLineRow] = Field(default_factory=list)
    credit_notes: list[CreditNoteRow] = Field(default_factory=list)
    discounts: list[DiscountRow] = Field(default_factory=list)


class OpeningPaidRow(ServiceModel):
    """An old balance of a customer entered by hand, whose paid amount changed in the period."""
    receivable_id: str
    amount: str
    paid_before: str
    paid_by_end: str


class PaidOnInvoicesOut(ServiceModel):
    rows: list[PaidOnInvoiceRow]
    opening: list[OpeningPaidRow] = Field(default_factory=list)


def _paid_by(ctx: Ctx, day: dt.date) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Per invoice, the books amount of the payments that stood on the day, less the money given back on it by
    refunds dated by the day and not reversed by it; and per old balance by hand, what the standing payments
    settled. A refund counts on its own day, and also below zero: the payment may be undone while its refund
    stands."""
    _, live = _payments(ctx, day, None)
    a, oa = t.allocation, t.opening_allocation
    rows = [r for r in ctx.conn.execute(_of_payments(
        ctx, a, day, None, a.c.payment_id, a.c.invoice_id, a.c.functional_amount)).mappings()
        if r["payment_id"] in live] if live else []
    paid = {invoice_id: sums[0] for invoice_id, sums in _by(rows, "invoice_id", "functional_amount").items()}
    for refund in _refunds_on_invoices(ctx, day):
        paid[refund["invoice_id"]] = paid.get(refund["invoice_id"], ZERO) - to_decimal(refund["amount"])
    old = [r for r in ctx.conn.execute(_of_payments(
        ctx, oa, day, None, oa.c.payment_id, oa.c.receivable_id, oa.c.amount)).mappings()
        if r["payment_id"] in live] if live else []
    return paid, {rid: sums[0] for rid, sums in _by(old, "receivable_id", "amount").items()}


def _undo_days(voucher_type: str, table):
    """`table` joined to its own posting and to the reversal of that posting, if any: (the join, the undo day)."""
    original, undo = m.posting.alias(f"{voucher_type}_posted"), m.posting.alias(f"{voucher_type}_undone")
    joined = table.join(original, and_(original.c.company_id == table.c.company_id,
                                       original.c.voucher_type == voucher_type,
                                       original.c.voucher_id == table.c.id)).outerjoin(
        undo, and_(undo.c.company_id == original.c.company_id, undo.c.reverses_posting_id == original.c.id))
    return joined, undo.c.posting_date


def _day(value) -> str | None:
    return None if value is None else value.isoformat()


def _in_window(day: dt.date | None, low: dt.date, high: dt.date) -> bool:
    """Whether a day falls after the earlier of the two evenings and on or before the later one."""
    return day is not None and low < day <= high


def paid_on_invoices_fn(ctx: Ctx, inp: PaidOnInvoicesIn) -> dict:
    """One row for each invoice that changed in the period (see the module), with its documents."""
    start, end = inp.start, inp.end
    low, last = min(start - dt.timedelta(days=1), end), max(end, start - dt.timedelta(days=1))
    (before, old_before), (by_end, old_by_end) = _paid_by(ctx, start - dt.timedelta(days=1)), _paid_by(ctx, end)
    changed = {iid for iid in set(before) | set(by_end) if before.get(iid, ZERO) != by_end.get(iid, ZERO)}

    cn, cl = t.credit_note, t.credit_note_line
    joined, undone = _undo_days("sales_credit_note", cn)
    notes = [dict(r) for r in ctx.conn.execute(select(
        cn.c.id, cn.c.number, cn.c.invoice_id, cn.c.posting_date, cn.c.total, cn.c.created_at,
        undone.label("undone_on"), cl.c.invoice_line_id, cl.c.amount.label("line_amount"),
        cl.c.account_id, cl.c.deposit_invoice_id, cl.c.line_no).select_from(joined.join(
            cl, and_(cl.c.company_id == cn.c.company_id, cl.c.credit_note_id == cn.c.id))).where(
        cn.c.company_id == ctx.company_id, cn.c.posting_date <= last).order_by(
        cn.c.invoice_id, cn.c.created_at, cn.c.number, cl.c.line_no)).mappings()]
    dc = t.discount
    joined, undone = _undo_days("sales_discount", dc)
    discounts = [dict(r) for r in ctx.conn.execute(select(
        dc.c.id, dc.c.invoice_id, dc.c.posting_date, dc.c.amount, undone.label("undone_on")).select_from(
        joined).where(dc.c.company_id == ctx.company_id, dc.c.posting_date <= last).order_by(
        dc.c.posting_date, dc.c.id)).mappings()]
    for doc in (*notes, *discounts):
        if _in_window(doc["posting_date"], low, last) or _in_window(doc["undone_on"], low, last):
            changed.add(doc["invoice_id"])

    inv, il, dep = t.invoice, t.invoice_line, t.invoice_deposit
    joined, cancelled = _undo_days("sales_invoice", inv)
    heads = {r["id"]: dict(r) for r in ctx.conn.execute(select(
        inv.c.id, inv.c.number, inv.c.functional_total, inv.c.opening, inv.c.posting_date,
        cancelled.label("cancelled_on"), dep.c.id.label("deposit_row")).select_from(joined.outerjoin(
            dep, and_(dep.c.company_id == inv.c.company_id, dep.c.invoice_id == inv.c.id))).where(
        inv.c.company_id == ctx.company_id, inv.c.status != "draft", inv.c.posting_date <= last)).mappings()}
    sales_id = ledger.account_by_number(ctx, SALES)["id"]
    lines: dict[str, list[dict]] = {}
    for r in ctx.conn.execute(select(il.c.invoice_id, il.c.id, il.c.account_id, il.c.deposit_invoice_id).select_from(
            il.join(inv, and_(inv.c.company_id == il.c.company_id, inv.c.id == il.c.invoice_id))).where(
            il.c.company_id == ctx.company_id, inv.c.status != "draft", inv.c.posting_date <= last).order_by(
            il.c.invoice_id, il.c.line_no, il.c.id)).mappings():
        lines.setdefault(r["invoice_id"], []).append({
            "line_id": r["id"], "account_id": r["account_id"] or sales_id,
            "deposit_invoice_id": r["deposit_invoice_id"]})
    takes = {iid: [ln["deposit_invoice_id"] for ln in rows if ln["deposit_invoice_id"]] for iid, rows in lines.items()}
    for iid, head in heads.items():
        if _in_window(head["cancelled_on"], low, last) or (
                takes.get(iid) and _in_window(head["posting_date"], low, last)):
            changed.add(iid)
    # A final and the deposits it takes off come together.
    for iid, deposits in takes.items():
        if iid in heads and (iid in changed or changed.intersection(deposits)):
            changed.add(iid)
            changed.update(d for d in deposits if d in heads)
    changed &= set(heads)

    def money(value) -> str:
        return format(quantize(to_decimal(value), ctx.currency), "f")

    by_note: dict[str, dict] = {}
    for r in notes:
        if r["invoice_id"] not in changed:
            continue
        note = by_note.setdefault(r["id"], {
            "invoice_id": r["invoice_id"], "credit_note_id": r["id"], "number": r["number"],
            "posting_date": _day(r["posting_date"]), "undone_on": _day(r["undone_on"]), "total": money(r["total"]),
            "lines": []})
        note["lines"].append({"invoice_line_id": r["invoice_line_id"], "amount": money(r["line_amount"]),
                              "account_id": r["account_id"], "deposit_invoice_id": r["deposit_invoice_id"]})
    notes_of: dict[str, list[dict]] = {}
    for note in by_note.values():  # in the order of entry: the query reads them so
        listed = notes_of.setdefault(note.pop("invoice_id"), [])
        note["entered"] = len(listed) + 1
        listed.append(note)
    discounts_of: dict[str, list[dict]] = {}
    for r in discounts:
        if r["invoice_id"] in changed:
            discounts_of.setdefault(r["invoice_id"], []).append({
                "discount_id": r["id"], "posting_date": _day(r["posting_date"]), "undone_on": _day(r["undone_on"]),
                "amount": money(r["amount"])})

    rows = [{
        "invoice_id": iid, "invoice": head["number"], "functional_total": money(head["functional_total"]),
        "paid_before": money(before.get(iid, ZERO)), "paid_by_end": money(by_end.get(iid, ZERO)),
        "opening": bool(head["opening"]), "posting_date": _day(head["posting_date"]),
        "cancelled_on": _day(head["cancelled_on"]), "deposit": head["deposit_row"] is not None,
        "lines": lines.get(iid, []), "credit_notes": notes_of.get(iid, []), "discounts": discounts_of.get(iid, [])}
        for iid, head in sorted(heads.items(), key=lambda item: item[1]["number"]) if iid in changed]

    opening = []
    moved = sorted(rid for rid in set(old_before) | set(old_by_end)
                   if old_before.get(rid, ZERO) != old_by_end.get(rid, ZERO))
    if moved:
        cor = m.customer_opening_receivable
        amounts = {r.id: r.amount for r in ctx.conn.execute(select(cor.c.id, cor.c.amount).where(
            cor.c.company_id == ctx.company_id)).all()}
        opening = [{"receivable_id": rid, "amount": money(amounts.get(rid, ZERO)),
                    "paid_before": money(old_before.get(rid, ZERO)), "paid_by_end": money(old_by_end.get(rid, ZERO))}
                   for rid in moved]
    return {"rows": rows, "opening": opening}


class OldInvoicesIn(ServiceModel):
    pass


class OldInvoiceRow(ServiceModel):
    invoice_id: str
    number: str
    customer: str  # the customer's name
    amount: str  # the invoice's total in books money
    old_number: str | None = None  # its number in the earlier books


class OldInvoicesOut(ServiceModel):
    rows: list[OldInvoiceRow]


def old_invoices_fn(ctx: Ctx, inp: OldInvoicesIn) -> dict:
    """The invoices brought in from earlier books that stand (not cancelled): number, customer, amount and old
    number, by number. The books ask the owner about them once, and the cash report counts them when they are paid."""
    inv = t.invoice
    joined, cancelled = _undo_days("sales_invoice", inv)
    rows = ctx.conn.execute(select(
        inv.c.id, inv.c.number, inv.c.old_number, inv.c.functional_total, m.party.c.name,
        cancelled.label("cancelled_on")).select_from(
        joined.join(m.party, and_(m.party.c.company_id == inv.c.company_id, m.party.c.id == inv.c.customer_id))).where(
        inv.c.company_id == ctx.company_id, inv.c.opening.is_(True), inv.c.status != "draft").order_by(
        inv.c.number)).mappings()
    return {"rows": [{
        "invoice_id": r["id"], "number": r["number"], "customer": r["name"],
        "amount": format(quantize(to_decimal(r["functional_total"]), ctx.currency), "f"), "old_number": r["old_number"]}
        for r in rows if r["cancelled_on"] is None]}


SERVICES = [Service("paid_on_invoices", "read", PaidOnInvoicesIn, PaidOnInvoicesOut, paid_on_invoices_fn),
            Service("old_invoices", "read", OldInvoicesIn, OldInvoicesOut, old_invoices_fn)]
