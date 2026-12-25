"""Read services the reports plugin calls through the core.

Aged receivables needs the invoice number, due date and open amount of each
open invoice. The ledger does not hold those fields, so the sales plugin
offers them here as read services.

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


def _received(ctx: Ctx, query, as_of: dt.date, customer_id: str | None):
    """`query`, which holds the payment table, narrowed to the payments received on or before the date."""
    query = query.where(t.payment.c.company_id == ctx.company_id, t.payment.c.posting_date <= as_of)
    if customer_id is not None:
        query = query.where(t.payment.c.customer_id == customer_id)
    return query


def _of_payments(ctx: Ctx, table, as_of: dt.date, customer_id: str | None, *columns):
    """`columns` of the rows of `table` (allocations) that belong to the payments received on or before the date.
    A join, not a list of ids: the books can hold more payments than one statement can carry as parameters."""
    query = select(*columns).select_from(table.join(
        t.payment, (t.payment.c.company_id == table.c.company_id) & (t.payment.c.id == table.c.payment_id))).where(
        table.c.company_id == ctx.company_id)
    return _received(ctx, query, as_of, customer_id)


def _payments(ctx: Ctx, as_of: dt.date, customer_id: str | None) -> tuple[dict[str, dict], set[str]]:
    """Every payment received on or before the date, and those of them that still stood on it (not reversed on
    or before it)."""
    q = _received(ctx, select(t.payment, m.party.c.name.label("customer_name"))
                  .join(m.party, (m.party.c.id == t.payment.c.customer_id)
                        & (m.party.c.company_id == t.payment.c.company_id))
                  .order_by(t.payment.c.posting_date, t.payment.c.number), as_of, customer_id)
    posted = _posted(ctx, "sales_payment", as_of)
    rows = {r["id"]: dict(r) for r in ctx.conn.execute(q).mappings() if r["id"] in posted}
    undone = _undone(ctx, "sales_payment", as_of)
    return rows, {pid for pid in rows if pid not in undone}


def _refunded(ctx: Ctx, as_of: dt.date, customer_id: str | None, payments: dict) -> dict[str, Decimal]:
    """Per payment, the money ahead that refunds dated on or before the date paid back: only the rows that stand on
    no invoice (a row on an invoice lowers what that invoice shows as paid, see `_refunds_on_invoices`). A refund
    reversed on or before the date gave its credit back."""
    undone = _undone(ctx, "sales_refund", as_of)
    query = _of_payments(ctx, t.refund_allocation, as_of, customer_id, t.refund_allocation.c.payment_id,
                         t.refund_allocation.c.amount, t.refund.c.id.label("refund_id")).join(
        t.refund, (t.refund.c.id == t.refund_allocation.c.refund_id)
        & (t.refund.c.company_id == t.refund_allocation.c.company_id)).where(
        t.refund.c.posting_date <= as_of, t.refund_allocation.c.invoice_id.is_(None))
    rows = [r for r in ctx.conn.execute(query).mappings()
            if r["refund_id"] not in undone and r["payment_id"] in payments]
    return {pid: sums[0] for pid, sums in _by(rows, "payment_id", "amount").items()}


def _refunds_on_invoices(ctx: Ctx, as_of: dt.date, customer_id: str | None = None,
                         invoice_id: str | None = None) -> list[dict]:
    """The money given back on invoices that stood on the date: each part of a refund that stands on an invoice,
    dated on or before the date and not reversed on or before it, with its invoice, its payment, its refund's number
    and its day. A refund has the day of its own, never the day of its payment; and it stands whether or not its
    payment was undone since (the invoice owes the money again either way)."""
    a, r = t.refund_allocation, t.refund
    undone = _undone(ctx, "sales_refund", as_of)
    posted = _posted(ctx, "sales_refund", as_of)
    query = select(a.c.invoice_id, a.c.payment_id, a.c.amount, r.c.id.label("refund_id"), r.c.number,
                   r.c.posting_date).select_from(a.join(
        r, (r.c.company_id == a.c.company_id) & (r.c.id == a.c.refund_id))).where(
        a.c.company_id == ctx.company_id, a.c.invoice_id.is_not(None), r.c.posting_date <= as_of)
    if customer_id is not None:
        query = query.where(r.c.customer_id == customer_id)
    if invoice_id is not None:
        query = query.where(a.c.invoice_id == invoice_id)
    return [dict(row) for row in ctx.conn.execute(query.order_by(r.c.posting_date, r.c.number)).mappings()
            if row["refund_id"] in posted and row["refund_id"] not in undone]


def _by(rows, key: str, *columns: str) -> dict[str, list[Decimal]]:
    """Sum `columns` per `key` over `rows`, exactly."""
    out: dict[str, list[Decimal]] = {}
    for r in rows:
        sums = out.setdefault(r[key], [ZERO] * len(columns))
        for i, col in enumerate(columns):
            sums[i] += to_decimal(r[col])
    return out


def _sums(invoice_ids, allocations: list[dict], refunds: list[dict] = ()) -> dict[str, dict]:
    """Per invoice, what the allocations paid on it less the money given back on it (below zero when its payment
    was undone while its refund stands), with nothing yet taken off. `gross` is what the payments paid and
    `given_back` what the refunds took, each by itself."""
    paid = _by([a for a in allocations if a["invoice_id"] in invoice_ids], "invoice_id", "amount",
               "functional_amount")
    back = _by([r for r in refunds if r["invoice_id"] in invoice_ids], "invoice_id", "amount")
    out = {}
    for i in invoice_ids:
        got, functional = paid.get(i, [ZERO, ZERO])
        gave = back.get(i, [ZERO])[0]
        out[i] = {"paid": got - gave, "functional_paid": functional - gave, "gross": got, "given_back": gave,
                  "credited": ZERO, "discounted": ZERO, "written_off": ZERO}
    return out


def _take_off(ctx: Ctx, as_of: dt.date, sums: dict[str, dict], only: str | None = None) -> dict[str, list[dict]]:
    """Add to `sums` (invoice id to figures) the credit notes, discounts and write-offs dated by the day, and
    return them per kind, each with its number where it has one, its date and its amount.

    These are in books money only (a foreign one is refused), so each lowers the invoice's own open amount and
    its books open amount alike. One reversed on or before the day no longer stood against the invoice; one
    reversed later still did on the day. With `only`, the documents of that one invoice are read; else every
    document dated by the day, of which those of the invoices in `sums` count.
    """
    rows: dict[str, list[dict]] = {"credit_notes": [], "discounts": [], "write_offs": []}
    for kind, table, column, key, voucher_type in (
            ("credit_notes", t.credit_note, t.credit_note.c.total, "credited", "sales_credit_note"),
            ("discounts", t.discount, t.discount.c.amount, "discounted", "sales_discount"),
            ("write_offs", t.writeoff, t.writeoff.c.amount, "written_off", "sales_write_off")):
        undone = _undone(ctx, voucher_type, as_of)
        columns = [table.c.id, table.c.invoice_id, column.label("amount"), table.c.posting_date]
        if kind == "credit_notes":
            columns.append(table.c.number)
        query = select(*columns).where(table.c.company_id == ctx.company_id, table.c.posting_date <= as_of)
        if only is not None:
            query = query.where(table.c.invoice_id == only)
        for row in ctx.conn.execute(query.order_by(table.c.posting_date)).mappings():
            if row["id"] in undone or row["invoice_id"] not in sums:
                continue
            sums[row["invoice_id"]][key] += to_decimal(row["amount"])
            entry = {"invoice_id": row["invoice_id"], "posting_date": row["posting_date"],
                     "amount": to_decimal(row["amount"])}
            if kind == "credit_notes":
                entry["number"] = row["number"]
            rows[kind].append(entry)
    return rows


def open_invoices_fn(ctx: Ctx, inp: OpenInvoicesIn) -> dict:
    """What customers owed at a date, from what was posted on or before it.

    An invoice counts when it posted on or before the date and no cancel dated
    on or before it undid it. Its open amount is its total less what stood
    against it on the date: allocations of payments received and not reversed
    by then, plus the money given back on it by refunds dated by then and not
    reversed by then (each on its own day), and less credit notes, discounts
    and write-offs dated by then; in the
    invoice's currency and in books money (an allocation carries both). A
    payment's unallocated credit is a row of its own; refunds dated by
    then that took no invoice's money lower it. Opening receivables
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
    payments, live = _payments(ctx, as_of, inp.customer_id)

    # Every allocation of a standing payment, whatever its invoice: the credits below need them all.
    a = t.allocation
    allocations = [dict(r) for r in ctx.conn.execute(_of_payments(
        ctx, a, as_of, inp.customer_id, a.c.payment_id, a.c.invoice_id, a.c.amount,
        a.c.functional_amount)).mappings() if r["payment_id"] in live]
    stood = _sums({r["id"] for r in invoices}, allocations, _refunds_on_invoices(ctx, as_of, inp.customer_id))
    _take_off(ctx, as_of, stood)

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

    oa = t.opening_allocation
    opening = [dict(r) for r in ctx.conn.execute(_of_payments(
        ctx, oa, as_of, inp.customer_id, oa.c.payment_id, oa.c.receivable_id, oa.c.amount)).mappings()
        if r["payment_id"] in live]
    settled = _by(opening, "receivable_id", "amount")
    used = _by(allocations, "payment_id", "amount")
    used_opening = _by(opening, "payment_id", "amount")
    refunds = _refunded(ctx, as_of, inp.customer_id, payments)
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


class UntaggedInvoicesIn(ServiceModel):
    customer_id: str
    kind: str  # the name of the tag kind a job is, for example "Project"
    start: dt.date | None = Field(default=None)
    end: dt.date | None = Field(default=None)


class UntaggedInvoiceRow(ServiceModel):
    invoice: str
    amount: str  # before tax, in books money, less the credit notes on those lines


class UntaggedInvoicesOut(ServiceModel):
    invoices: list[UntaggedInvoiceRow]
    total: str


def untagged_invoices_fn(ctx: Ctx, inp: UntaggedInvoicesIn) -> dict:
    """The lines of one customer's invoices that carry no tag of the given kind (no job), less the credit notes
    on those lines, as one amount before tax for each invoice. An invoice whose lines without the tag come to
    nothing is left out; a draft, a cancelled invoice and a credit note that was undone count for nothing. A
    deposit invoice is no sale on no job, and the lines that take a deposit off a final invoice are no goods
    line: both are left out. With `start` or `end`, only the invoices dated within them."""
    from erpclaw_core import dimensions

    from .deposits import deposit_invoice_ids

    q = select(t.invoice.c.id, t.invoice.c.number, t.invoice.c.currency, t.invoice.c.rate).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.customer_id == inp.customer_id,
        t.invoice.c.status.notin_(("draft", "cancelled")))
    if inp.start is not None:
        q = q.where(t.invoice.c.posting_date >= inp.start)
    if inp.end is not None:
        q = q.where(t.invoice.c.posting_date <= inp.end)
    gone = _undone(ctx, "sales_invoice", dt.date.max)
    invoices = {r["id"]: dict(r) for r in ctx.conn.execute(q).mappings() if r["id"] not in gone}
    for deposit in deposit_invoice_ids(ctx, sorted(invoices)):
        del invoices[deposit]
    lines = [dict(r) for r in ctx.conn.execute(select(
        t.invoice_line.c.id, t.invoice_line.c.invoice_id, t.invoice_line.c.amount, t.invoice_line.c.dimension_set_id
    ).where(t.invoice_line.c.company_id == ctx.company_id,
            t.invoice_line.c.deposit_invoice_id.is_(None),
            t.invoice_line.c.invoice_id.in_(sorted(invoices)))).mappings()] if invoices else []
    named = dimensions.names_of(ctx, [ln["dimension_set_id"] for ln in lines])
    open_lines = {ln["id"]: ln for ln in lines if inp.kind not in named.get(ln["dimension_set_id"], {})}
    net: dict[str, Decimal] = {}
    for ln in open_lines.values():
        net[ln["invoice_id"]] = net.get(ln["invoice_id"], ZERO) + to_decimal(ln["amount"])
    if open_lines:
        undone = _undone(ctx, "sales_credit_note", dt.date.max)
        credit = t.credit_note_line
        for row in ctx.conn.execute(select(credit.c.invoice_line_id, credit.c.credit_note_id, credit.c.amount).where(
                credit.c.company_id == ctx.company_id, credit.c.invoice_line_id.in_(sorted(open_lines)))).mappings():
            if row["credit_note_id"] not in undone:
                invoice_id = open_lines[row["invoice_line_id"]]["invoice_id"]
                net[invoice_id] -= to_decimal(row["amount"])
    rows, total = [], ZERO
    for invoice_id, amount in sorted(net.items(), key=lambda kv: invoices[kv[0]]["number"]):
        if amount == 0:
            continue
        invoice = invoices[invoice_id]
        if invoice["currency"] != ctx.currency and invoice["rate"] is not None:
            amount = convert_to_books(ctx, abs(amount), invoice["currency"], format(to_decimal(invoice["rate"]), "f")
                                      ) * (1 if amount > 0 else -1)
        rows.append({"invoice": invoice["number"], "amount": format(amount, "f")})
        total += amount
    return {"invoices": rows, "total": format(total, "f")}


SERVICES = [
    Service("open_invoices", "read", OpenInvoicesIn, OpenInvoicesOut, open_invoices_fn),
    Service("draft_invoices", "read", DraftInvoicesIn, DraftInvoicesOut, draft_invoices_fn),
    Service("untagged_invoices", "read", UntaggedInvoicesIn, UntaggedInvoicesOut, untagged_invoices_fn),
]
