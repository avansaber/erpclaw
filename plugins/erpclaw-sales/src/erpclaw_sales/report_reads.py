"""Read services the reports plugin calls through the core.

Aged receivables needs the invoice number, due date and open amount of each
open invoice; income by customer needs the invoiced and credited totals per
customer with the sales-side rules (submitted, credited). The ledger does not
hold those fields, so the sales plugin offers them here as read services.

Book money reads the functional columns: every row names its
currency and carries its books figure, and every total adds books figures only.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import ClassVar

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import to_decimal

from . import tables as t
from .service import convert_to_books

ZERO = Decimal("0")
OPEN_INCOME = ("submitted", "partly_paid", "paid")


class OpenInvoicesIn(ServiceModel):
    as_of: dt.date
    customer_id: str | None = Field(default=None)


class OpenInvoiceRow(ServiceModel):
    customer_id: str
    customer: str
    invoice: str
    posting_date: dt.date
    due_date: dt.date
    currency: str  # the invoice's own currency: `outstanding` is in it
    outstanding: str
    functional_outstanding: str  # the same open amount in books money
    original_date: dt.date | None = None  # an opening invoice's own date
    old_number: str | None = None  # its number in the old books


class OpenCreditRow(ServiceModel):
    """A payment's credit not allocated to any invoice on the date: what the customer is owed back (negative
    amounts), or, for a payment reversed after part of its credit was refunded, the refunded cash they owe."""
    customer_id: str
    customer: str
    payment: str
    posting_date: dt.date
    currency: str
    outstanding: str
    functional_outstanding: str


class OpeningSettledRow(ServiceModel):
    """How much of one opening receivable payments dated on or before the date had settled."""
    receivable_id: str
    settled: str


class OpenInvoicesOut(ServiceModel):
    invoices: list[OpenInvoiceRow]
    credits: list[OpenCreditRow] = Field(default_factory=list)
    opening_settled: list[OpeningSettledRow] = Field(default_factory=list)


def _undone(ctx: Ctx, voucher_type: str, as_of: dt.date) -> set[str]:
    """The documents of `voucher_type` whose posting a reversal dated on or before `as_of` undid: a cancelled
    invoice, a reversed payment. A reversal dated later does not count yet."""
    original, reversal = m.posting.alias("original"), m.posting.alias("reversal")
    return set(ctx.conn.execute(select(original.c.voucher_id).join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id)).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == voucher_type,
        reversal.c.posting_date <= as_of)).scalars())


def _posted(ctx: Ctx, voucher_type: str, as_of: dt.date) -> set[str]:
    """The documents of `voucher_type` with a posting dated on or before `as_of` (a draft has none)."""
    p = m.posting
    return set(ctx.conn.execute(select(p.c.voucher_id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
        p.c.posting_date <= as_of)).scalars())


def _payments(ctx: Ctx, as_of: dt.date, customer_id: str | None) -> tuple[dict[str, dict], set[str]]:
    """Every payment received on or before the date, and those of them that still stood on it (not reversed on
    or before it)."""
    q = (select(t.payment, m.party.c.name.label("customer_name"))
         .join(m.party, (m.party.c.id == t.payment.c.customer_id)
               & (m.party.c.company_id == t.payment.c.company_id))
         .where(t.payment.c.company_id == ctx.company_id, t.payment.c.posting_date <= as_of)
         .order_by(t.payment.c.posting_date, t.payment.c.number))
    if customer_id is not None:
        q = q.where(t.payment.c.customer_id == customer_id)
    posted = _posted(ctx, "sales_payment", as_of)
    rows = {r["id"]: dict(r) for r in ctx.conn.execute(q).mappings() if r["id"] in posted}
    undone = _undone(ctx, "sales_payment", as_of)
    return rows, {pid for pid in rows if pid not in undone}


def _refunded(ctx: Ctx, as_of: dt.date, payment_ids: list[str]) -> dict[str, Decimal]:
    """Per payment, the credit that refunds dated on or before the date paid back; a refund reversed on or before
    the date gave its credit back."""
    undone = _undone(ctx, "sales_refund", as_of)
    rows = [r for r in ctx.conn.execute(select(t.refund_allocation.c.payment_id, t.refund_allocation.c.amount,
                                               t.refund.c.id.label("refund_id"))
                                        .join(t.refund, (t.refund.c.id == t.refund_allocation.c.refund_id)
                                              & (t.refund.c.company_id == t.refund_allocation.c.company_id))
                                        .where(t.refund_allocation.c.company_id == ctx.company_id,
                                               t.refund_allocation.c.payment_id.in_(payment_ids),
                                               t.refund.c.posting_date <= as_of)).mappings()
            if r["refund_id"] not in undone]
    return {pid: sums[0] for pid, sums in _by(rows, "payment_id", "amount").items()}


def _by(rows, key: str, *columns: str) -> dict[str, list[Decimal]]:
    """Sum `columns` per `key` over `rows`, exactly."""
    out: dict[str, list[Decimal]] = {}
    for r in rows:
        sums = out.setdefault(r[key], [ZERO] * len(columns))
        for i, col in enumerate(columns):
            sums[i] += to_decimal(r[col])
    return out


def _stood_against(ctx: Ctx, as_of: dt.date, invoice_ids: list[str], live: set[str]):
    """What stood against each named invoice on a day, and the documents that stood there.

    `live` is the standing set `_payments` returns. The sums count the allocations of those
    payments and the credit notes, discounts and write-offs dated by the day; credit notes, discounts
    and write-offs are in books money only (a foreign one is refused), so each lowers the invoice's own
    open amount and its books open amount alike. One reversed on or before the day no longer stood
    against the invoice; one reversed later still did on the day. Returns `(sums, rows)`: `sums` maps
    an invoice id to its `paid`, `functional_paid`, `credited`, `discounted` and `written_off` figures;
    `rows` holds the allocations of the live payments (every invoice's, as the credits leg of
    `open_invoices` needs them) and, per kind, each document against a named invoice with its number
    where it has one, its date and its amount.
    """
    ids = list(invoice_ids)
    allocations = [dict(r) for r in ctx.conn.execute(select(
        t.allocation.c.payment_id, t.allocation.c.invoice_id, t.allocation.c.amount,
        t.allocation.c.functional_amount).where(
        t.allocation.c.company_id == ctx.company_id,
        t.allocation.c.payment_id.in_(list(live)))).mappings()]
    paid = _by([a for a in allocations if a["invoice_id"] in ids], "invoice_id", "amount",
               "functional_amount")
    sums = {i: {"paid": paid.get(i, [ZERO, ZERO])[0], "functional_paid": paid.get(i, [ZERO, ZERO])[1],
                "credited": ZERO, "discounted": ZERO, "written_off": ZERO} for i in ids}
    rows: dict[str, list[dict]] = {"allocations": allocations, "credit_notes": [], "discounts": [],
                                   "write_offs": []}
    for kind, table, column, key, voucher_type in (
            ("credit_notes", t.credit_note, t.credit_note.c.total, "credited", "sales_credit_note"),
            ("discounts", t.discount, t.discount.c.amount, "discounted", "sales_discount"),
            ("write_offs", t.writeoff, t.writeoff.c.amount, "written_off", "sales_write_off")):
        undone = _undone(ctx, voucher_type, as_of)
        columns = [table.c.id, table.c.invoice_id, column.label("amount"), table.c.posting_date]
        if kind == "credit_notes":
            columns.append(table.c.number)
        got = ctx.conn.execute(select(*columns).where(
            table.c.company_id == ctx.company_id, table.c.posting_date <= as_of,
            table.c.invoice_id.in_(ids)).order_by(table.c.posting_date)).mappings()
        for row in got:
            if row["id"] in undone:
                continue
            sums[row["invoice_id"]][key] += to_decimal(row["amount"])
            entry = {"invoice_id": row["invoice_id"], "posting_date": row["posting_date"],
                     "amount": to_decimal(row["amount"])}
            if kind == "credit_notes":
                entry["number"] = row["number"]
            rows[kind].append(entry)
    return sums, rows


def open_invoices_fn(ctx: Ctx, inp: OpenInvoicesIn) -> dict:
    """What customers owed at a date, from what was posted on or before it.

    An invoice counts when it posted on or before the date and no cancel dated
    on or before it undid it. Its open amount is its total less what stood
    against it on the date: allocations of payments received and not reversed
    by then, and credit notes, discounts and write-offs dated by then; in the
    invoice's currency and in books money (an allocation carries both). A
    payment's unallocated credit is a row of its own; refunds dated by
    then lower it. Opening receivables
    stay with the caller, which reads them from core: `opening_settled` says
    how much of each the standing payments had settled on the date.
    """
    as_of = inp.as_of
    q = (
        select(t.invoice, m.party.c.name.label("customer_name"))
        .join(
            m.party,
            (m.party.c.id == t.invoice.c.customer_id)
            & (m.party.c.company_id == t.invoice.c.company_id),
        )
        .where(
            t.invoice.c.company_id == ctx.company_id,
            t.invoice.c.status != "draft",
            t.invoice.c.posting_date <= as_of,
        )
        .order_by(t.invoice.c.posting_date, t.invoice.c.number)
    )
    if inp.customer_id is not None:
        q = q.where(t.invoice.c.customer_id == inp.customer_id)
    posted = _posted(ctx, "sales_invoice", as_of)
    cancelled = _undone(ctx, "sales_invoice", as_of)
    invoices = [dict(r) for r in ctx.conn.execute(q).mappings()
                if r["id"] in posted and r["id"] not in cancelled]
    ids = [r["id"] for r in invoices]
    payments, live = _payments(ctx, as_of, inp.customer_id)

    stood, stood_rows = _stood_against(ctx, as_of, ids, live)
    allocations = stood_rows["allocations"]

    out = []
    for row in invoices:
        against = stood[row["id"]]
        amount, functional = against["paid"], against["functional_paid"]
        less = against["credited"] + against["discounted"] + against["written_off"]
        outstanding = to_decimal(row["total"]) - amount - less
        functional_outstanding = to_decimal(row["functional_total"]) - functional - less
        if outstanding == 0 and functional_outstanding == 0:
            continue
        out.append(
            {
                "customer_id": row["customer_id"],
                "customer": row["customer_name"],
                "invoice": row["number"],
                "posting_date": row["posting_date"].isoformat(),
                "due_date": row["due_date"].isoformat(),
                "currency": row["currency"] or ctx.currency,
                "outstanding": format(outstanding, "f"),
                "functional_outstanding": format(functional_outstanding, "f"),
                "original_date": row["original_date"].isoformat() if row.get("original_date") else None,
                "old_number": row.get("old_number"),
            }
        )

    opening = [dict(r) for r in ctx.conn.execute(select(
        t.opening_allocation.c.payment_id, t.opening_allocation.c.receivable_id, t.opening_allocation.c.amount).where(
        t.opening_allocation.c.company_id == ctx.company_id,
        t.opening_allocation.c.payment_id.in_(list(live)))).mappings()]
    settled = _by(opening, "receivable_id", "amount")
    used = _by(allocations, "payment_id", "amount")
    used_opening = _by(opening, "payment_id", "amount")
    refunds = _refunded(ctx, as_of, list(payments))
    credits = []
    for pid, pay in payments.items():
        left = ZERO
        if pid in live:  # a reversed payment holds no credit; what refunds took from it stays owed
            left = to_decimal(pay["amount"]) - used.get(pid, [ZERO])[0] - used_opening.get(pid, [ZERO])[0]
        left -= refunds.get(pid, ZERO)
        if left == 0:
            continue
        currency = pay["currency"] or ctx.currency
        functional = left
        if currency != ctx.currency and pay["rate"] is not None:
            # The unallocated part in books money at the payment's rate, as `record_payment` posted it.
            functional = convert_to_books(ctx, abs(left), currency, format(to_decimal(pay["rate"]), "f"))
            functional = functional if left > 0 else -functional
        credits.append({
            "customer_id": pay["customer_id"],
            "customer": pay["customer_name"],
            "payment": pay["number"],
            "posting_date": pay["posting_date"].isoformat(),
            "currency": currency,
            "outstanding": format(-left, "f"),
            "functional_outstanding": format(-functional, "f"),
        })
    return {"invoices": out, "credits": credits,
            "opening_settled": [{"receivable_id": rid, "settled": format(amount[0], "f")}
                                for rid, amount in sorted(settled.items())]}


class IncomeIn(ServiceModel):
    start: dt.date
    end: dt.date
    customer_id: str | None = Field(default=None)


class IncomeRow(ServiceModel):
    customer_id: str
    customer: str
    currency: str  # the books currency: `invoiced` and `credit_notes` are books money
    invoiced: str
    credit_notes: str


class IncomeOut(ServiceModel):
    rows: list[IncomeRow]


def income_by_customer_fn(ctx: Ctx, inp: IncomeIn) -> dict:
    """Income per customer in a period, with the sales-side rules, in books money.

    Invoiced counts submitted, partly paid and paid invoices in the period at
    their books totals (a foreign invoice at its functional total); a credited
    invoice stays out of invoiced, and an opening invoice is no income of the
    period. Credit notes in the period count in full
    (they are in books money); a credit note's reversal counts back in its own
    period, so a period that holds both counts neither. Customers with neither
    stay out. A deposit invoice is no income (it posts to a liability), so it
    stays out; a final invoice that takes deposits off counts its total with each
    deposit's total back on it.
    """
    from . import deposits as dp

    inv = (
        select(t.invoice.c.id, t.invoice.c.customer_id, t.invoice.c.functional_total.label("total"),
               m.party.c.name)
        .join(m.party, m.party.c.id == t.invoice.c.customer_id)
        .where(
            t.invoice.c.company_id == ctx.company_id,
            t.invoice.c.status.in_(OPEN_INCOME),
            t.invoice.c.opening.is_(False),
            t.invoice.c.posting_date >= inp.start,
            t.invoice.c.posting_date <= inp.end,
        )
    )
    reversal = m.posting.alias("note_reversal")
    note = (
        select(t.credit_note.c.customer_id, t.credit_note.c.total, m.party.c.name, t.credit_note.c.posting_date,
               reversal.c.posting_date.label("reversed_on"))
        .join(m.party, m.party.c.id == t.credit_note.c.customer_id)
        .outerjoin(reversal, (reversal.c.company_id == t.credit_note.c.company_id)
                   & (reversal.c.voucher_type == "sales_credit_note:reversal")
                   & (reversal.c.voucher_id == t.credit_note.c.id))
        .where(
            t.credit_note.c.company_id == ctx.company_id,
            ((t.credit_note.c.posting_date >= inp.start) & (t.credit_note.c.posting_date <= inp.end))
            | ((reversal.c.posting_date >= inp.start) & (reversal.c.posting_date <= inp.end)),
        )
    )
    if inp.customer_id is not None:
        inv = inv.where(t.invoice.c.customer_id == inp.customer_id)
        note = note.where(t.credit_note.c.customer_id == inp.customer_id)
    names: dict[str, str] = {}
    invoiced: dict[str, Decimal] = {}
    found = ctx.conn.execute(inv).all()
    ids = [row.id for row in found]
    deposits = dp.deposit_invoice_ids(ctx, ids)
    netted = dp.netted_deposits(ctx, ids)
    for row in found:
        if row.id in deposits:
            continue
        back = sum((d["functional_total"] for d in netted.get(row.id, [])), ZERO)
        names[row.customer_id] = row.name
        invoiced[row.customer_id] = invoiced.get(row.customer_id, ZERO) + row.total + back
    notes: dict[str, Decimal] = {}
    for row in ctx.conn.execute(note).all():
        names[row.customer_id] = row.name
        sign = (1 if inp.start <= row.posting_date <= inp.end else 0) - (
            1 if row.reversed_on is not None and inp.start <= row.reversed_on <= inp.end else 0)
        notes[row.customer_id] = notes.get(row.customer_id, ZERO) + sign * to_decimal(row.total)
    rows = []
    for cid, name in names.items():
        inv_total = invoiced.get(cid, ZERO)
        cn_total = notes.get(cid, ZERO)
        if inv_total == 0 and cn_total == 0:
            continue
        rows.append(
            {
                "customer_id": cid,
                "customer": name,
                "currency": ctx.currency,
                "invoiced": format(inv_total, "f"),
                "credit_notes": format(cn_total, "f"),
            }
        )
    return {"rows": rows}


class DraftInvoicesIn(ServiceModel):
    start: dt.date | None = Field(default=None)
    end: dt.date | None = Field(default=None)


class DraftInvoiceRow(ServiceModel):
    id: str
    number: str
    total: str  # the books figure: the draft's functional total, so a foreign draft counts in books money
    posting_date: dt.date


class DraftInvoicesOut(ServiceModel):
    rows: list[DraftInvoiceRow]
    # the tools that finish a draft, named on the switch-off card beside the count (not a field of the output)
    closed_by: ClassVar[tuple[str, ...]] = ("submit_invoice", "cancel_invoice")


def draft_invoices_fn(ctx: Ctx, inp: DraftInvoicesIn) -> dict:
    """The company's draft invoices, by date then number: the open work only sales can close (submit or cancel
    each). With `start` or `end`, only the drafts dated within them; with neither, every draft."""
    q = select(t.invoice.c.id, t.invoice.c.number, t.invoice.c.functional_total,
               t.invoice.c.posting_date).where(t.invoice.c.company_id == ctx.company_id,
                                               t.invoice.c.status == "draft")
    if inp.start is not None:
        q = q.where(t.invoice.c.posting_date >= inp.start)
    if inp.end is not None:
        q = q.where(t.invoice.c.posting_date <= inp.end)
    q = q.order_by(t.invoice.c.posting_date, t.invoice.c.number)
    return {"rows": [{"id": r["id"], "number": r["number"], "total": format(to_decimal(r["functional_total"]), "f"),
                      "posting_date": r["posting_date"].isoformat()} for r in ctx.conn.execute(q).mappings()]}


SERVICES = [
    Service("open_invoices", "read", OpenInvoicesIn, OpenInvoicesOut, open_invoices_fn),
    Service("draft_invoices", "read", DraftInvoicesIn, DraftInvoicesOut, draft_invoices_fn),
    Service("income_by_customer", "read", IncomeIn, IncomeOut, income_by_customer_fn),
]
