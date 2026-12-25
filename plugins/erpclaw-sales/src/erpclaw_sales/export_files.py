"""Sales' export files: invoices, invoice lines, payments and allocations as CSV rows.

Each builder returns its header and its rows as plain dicts; money crosses as the database's exact spelling
(SQL casts, like the journal CSV). The builders read the sales tables from this plugin's own tables.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import Text, cast, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.export_rows import money, reversal_dates, stood_at
from erpclaw_core.money import to_decimal

from . import tables as t
from .report_reads import _refunds_on_invoices
from .service import new_status

INVOICE_HEADER = ("number", "customer", "posting_date", "due_date", "currency", "total", "outstanding", "status")
INVOICE_LINE_HEADER = ("invoice", "line_no", "item", "quantity", "rate", "amount")
PAYMENT_HEADER = ("number", "customer", "posting_date", "currency", "amount", "unallocated", "method", "reference",
                  "status")
ALLOCATION_HEADER = ("payment", "invoice", "currency", "amount")


# A zeroed invoice's status comes from the latest event that cut it, as `new_status` reads it: a discount closes
# it as `paid`, a write-off as `written_off`, anything else leaves the word to what stands (money kept: `paid`;
# only a credit note: `credited`). Same-day ties break pay, credit note, discount, write-off; the books keep no
# order between kinds on one day.
_CLOSING = (("pay", None), ("credit", None), ("discount", "discount"), ("writeoff", "write_off"))


def _no_cut() -> dict:
    return {"pay": Decimal(0), "back": Decimal(0), "credit": Decimal(0), "discount": Decimal(0),
            "writeoff": Decimal(0), "when": {}}


def _invoices(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    inv, party = t.invoice, m.party
    rows = ctx.conn.execute(select(
        inv.c.id, inv.c.number, party.c.name.label("customer"), inv.c.posting_date, inv.c.due_date,
        inv.c.currency, inv.c.total, inv.c.status).select_from(inv.join(
            party, (party.c.company_id == inv.c.company_id) & (party.c.id == inv.c.customer_id))).where(
        inv.c.company_id == ctx.company_id, inv.c.posting_date >= lo, inv.c.posting_date <= hi,
        inv.c.status != "draft"
    ).order_by(inv.c.number)).mappings().all()
    alloc, pay = t.allocation, t.payment
    pay_rows = ctx.conn.execute(select(
        alloc.c.invoice_id, alloc.c.amount, pay.c.posting_date, pay.c.id).select_from(alloc.join(
            pay, (pay.c.company_id == alloc.c.company_id) & (pay.c.id == alloc.c.payment_id))).where(
        alloc.c.company_id == ctx.company_id)).mappings().all()
    pay_reversed = reversal_dates(ctx, "sales_payment")
    # A credit note, a discount or a write-off reversed on or before hi no longer cuts its invoice; one reversed
    # after hi still did at hi.
    note = t.credit_note
    note_reversed = reversal_dates(ctx, "sales_credit_note")
    note_rows = [r for r in ctx.conn.execute(select(
        note.c.id, note.c.invoice_id, note.c.posting_date, note.c.total).where(
        note.c.company_id == ctx.company_id)).mappings().all() if stood_at(note_reversed, r["id"], hi)]
    discount = t.discount
    disc_reversed = reversal_dates(ctx, "sales_discount")
    disc_rows = [r for r in ctx.conn.execute(select(
        discount.c.id, discount.c.invoice_id, discount.c.posting_date, discount.c.amount).where(
        discount.c.company_id == ctx.company_id)).mappings().all() if stood_at(disc_reversed, r["id"], hi)]
    writeoff = t.writeoff
    wo_reversed = reversal_dates(ctx, "sales_write_off")
    wo_rows = [r for r in ctx.conn.execute(select(
        writeoff.c.id, writeoff.c.invoice_id, writeoff.c.posting_date, writeoff.c.amount).where(
        writeoff.c.company_id == ctx.company_id)).mappings().all() if stood_at(wo_reversed, r["id"], hi)]
    inv_reversed = reversal_dates(ctx, "sales_invoice")
    # The money given back on invoices that stood on hi: each on its own day, undone or not since.
    refund_rows = _refunds_on_invoices(ctx, hi)
    # What had cut each invoice by hi: payments standing then, credit notes,
    # discounts and write-offs dated then, each with its latest date; the refunds in `back`.
    cut: dict[str, dict] = {}
    for invoice_id, day, amount, kind in (
            [(r["invoice_id"], r["posting_date"], r["amount"], "pay") for r in pay_rows
             if r["posting_date"] <= hi and stood_at(pay_reversed, r["id"], hi)]
            + [(r["invoice_id"], r["posting_date"], r["total"], "credit") for r in note_rows
               if r["posting_date"] <= hi]
            + [(r["invoice_id"], r["posting_date"], r["amount"], "discount") for r in disc_rows
               if r["posting_date"] <= hi]
            + [(r["invoice_id"], r["posting_date"], r["amount"], "writeoff") for r in wo_rows
               if r["posting_date"] <= hi]):
        state = cut.setdefault(invoice_id, _no_cut())
        state[kind] += to_decimal(amount)
        state["when"][kind] = max(day, state["when"].get(kind, day))
    for refund in refund_rows:
        cut.setdefault(refund["invoice_id"], _no_cut())["back"] += to_decimal(refund["amount"])
    out = []
    for row in rows:
        row = dict(row)
        currency = row["currency"]
        total = to_decimal(row["total"])
        state = cut.get(row["id"]) or _no_cut()
        cancelled = row["id"] in inv_reversed
        if row["status"] == "cancelled" and not cancelled:
            continue  # a cancelled draft never posted
        if cancelled and inv_reversed[row["id"]] <= hi:
            shown, owed, status = Decimal(0), Decimal(0), "cancelled"
        else:
            kept = state["pay"] - state["back"]  # what is paid on it: payments less the money given back
            shown = total - state["credit"]
            owed = shown - kept - state["discount"] - state["writeoff"]
            closing = None
            latest: date | None = None
            for kind, word in _CLOSING:
                if kind in state["when"] and (latest is None or state["when"][kind] > latest):
                    latest, closing = state["when"][kind], word
            status = new_status(total, owed, kept, state["discount"] != 0 or state["writeoff"] != 0, closing,
                                state["credit"] != 0)
        out.append({"number": row["number"], "customer": row["customer"], "posting_date": row["posting_date"],
                    "due_date": row["due_date"], "currency": currency, "total": money(shown, currency),
                    "outstanding": money(owed, currency), "status": status})
    return INVOICE_HEADER, out


def _invoice_lines(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    inv, line, item = t.invoice, t.invoice_line, m.item
    acc = m.account
    rows = ctx.conn.execute(select(
        inv.c.number.label("invoice"), line.c.line_no, item.c.name.label("item"),
        line.c.note, acc.c.name.label("account_name"), inv.c.opening, inv.c.old_number,
        inv.c.original_date,
        cast(line.c.quantity, Text).label("quantity"), cast(line.c.rate, Text).label("rate"),
        cast(line.c.amount, Text).label("amount")).select_from(line.join(
            inv, (inv.c.company_id == line.c.company_id) & (inv.c.id == line.c.invoice_id)).outerjoin(
            item, (item.c.company_id == line.c.company_id) & (item.c.id == line.c.item_id)).outerjoin(
            acc, (acc.c.company_id == line.c.company_id) & (acc.c.id == line.c.account_id))).where(
        line.c.company_id == ctx.company_id, inv.c.posting_date >= lo, inv.c.posting_date <= hi
    ).order_by(inv.c.number, line.c.line_no.asc().nullsfirst(), item.c.name)).mappings().all()
    out = []
    for row in rows:
        text = row["item"]
        if text is None:
            text = row["note"] or row["account_name"]
            if text is None and row["opening"]:
                text = f"Opening balance, {row['old_number']} of {row['original_date']:%d %b %Y}"
        out.append({"invoice": row["invoice"], "line_no": row["line_no"], "item": text,
                    "quantity": row["quantity"], "rate": row["rate"], "amount": row["amount"]})
    return INVOICE_LINE_HEADER, out


def _payments(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    pay, party = t.payment, m.party
    rows = ctx.conn.execute(select(
        pay.c.number, party.c.name.label("customer"), pay.c.posting_date, pay.c.currency,
        cast(pay.c.amount, Text).label("amount"), cast(pay.c.unallocated, Text).label("unallocated"),
        pay.c.method, pay.c.reference, pay.c.status).select_from(pay.join(
            party, (party.c.company_id == pay.c.company_id) & (party.c.id == pay.c.customer_id))).where(
        pay.c.company_id == ctx.company_id, pay.c.posting_date >= lo, pay.c.posting_date <= hi
    ).order_by(pay.c.number)).mappings().all()
    return PAYMENT_HEADER, [dict(row) for row in rows]


def _allocations(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    """The allocations of the payments still standing, as `live_allocations` reads them: an undone payment's
    allocations are history and leave the file (the payments file still lists the payment, as cancelled). The
    money given back on an invoice that stands (`live_refunds`) is a row of its own with a minus, under the
    payment that it came from, so the rows of one invoice add up to what is paid on it."""
    alloc, pay, inv = t.allocation, t.payment, t.invoice
    rows = ctx.conn.execute(select(
        pay.c.number.label("payment"), inv.c.number.label("invoice"), alloc.c.currency,
        cast(alloc.c.amount, Text).label("amount")).select_from(alloc.join(
            pay, (pay.c.company_id == alloc.c.company_id) & (pay.c.id == alloc.c.payment_id)).join(
            inv, (inv.c.company_id == alloc.c.company_id) & (inv.c.id == alloc.c.invoice_id))).where(
        alloc.c.company_id == ctx.company_id, pay.c.posting_date >= lo, pay.c.posting_date <= hi,
        pay.c.status == "submitted"
    ).order_by(pay.c.number, inv.c.number)).mappings().all()
    out = [(row["payment"], row["invoice"], 0, "", {**row}) for row in rows]
    back, refund = t.refund_allocation, t.refund
    given = ctx.conn.execute(select(
        pay.c.number.label("payment"), inv.c.number.label("invoice"), back.c.currency,
        cast(back.c.amount, Text).label("amount"), refund.c.number.label("refund"), refund.c.id.label("refund_id")
    ).select_from(back.join(
        pay, (pay.c.company_id == back.c.company_id) & (pay.c.id == back.c.payment_id)).join(
        refund, (refund.c.company_id == back.c.company_id) & (refund.c.id == back.c.refund_id)).join(
        inv, (inv.c.company_id == back.c.company_id) & (inv.c.id == back.c.invoice_id))).where(
        back.c.company_id == ctx.company_id, pay.c.posting_date >= lo, pay.c.posting_date <= hi)).mappings().all()
    undone = reversal_dates(ctx, "sales_refund")
    for row in given:
        if row["refund_id"] in undone:
            continue
        out.append((row["payment"], row["invoice"], 1, row["refund"], {
            "payment": row["payment"], "invoice": row["invoice"], "currency": row["currency"],
            "amount": f"-{row['amount']}"}))
    out.sort(key=lambda item: item[:4])
    return ALLOCATION_HEADER, [dict(item[4]) for item in out]
