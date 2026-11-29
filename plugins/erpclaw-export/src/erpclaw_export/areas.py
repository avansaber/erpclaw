"""The export's CSV builders: one header row plus one row per record.

Each builder returns its file name, its header and its rows as plain dicts;
money crosses as the database's exact spelling (SQL casts, like the journal
CSV) and `csv_text` quotes every row the way `/export` does.
"""
from __future__ import annotations

import csv
import io
from datetime import date
from decimal import Decimal

from sqlalchemy import Table, Text, cast, func, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.db import metadata
from erpclaw_core.journal_export import HEADER as JOURNAL_HEADER
from erpclaw_core.journal_export import _cell, _journal_query
from erpclaw_core.money import quantize, to_decimal
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation


def _table(name: str) -> Table:
    """Another plugin's table from core's shared metadata: a plugin never imports another plugin's package."""
    return metadata.tables[name]

AREA_FILES = {
    "accounts": ("chart.csv",),
    "journal": ("journal.csv",),
    "customers": ("customers.csv",),
    "suppliers": ("suppliers.csv",),
    "items": ("items.csv",),
    "invoices": ("invoices.csv", "invoice_lines.csv"),
    "payments": ("payments.csv", "allocations.csv"),
    "bills": ("bills.csv",),
    "stock": ("stock.csv",),
}
AREAS = tuple(AREA_FILES)

CHART_HEADER = ("number", "name", "root", "role", "group", "parent", "frozen")
PARTY_HEADER = ("name", "email", "city")
ITEM_HEADER = ("name", "unit", "standard_rate", "kind")
INVOICE_HEADER = ("number", "customer", "posting_date", "due_date", "currency", "total", "outstanding", "status")
INVOICE_LINE_HEADER = ("invoice", "line_no", "item", "quantity", "rate", "amount")
PAYMENT_HEADER = ("number", "customer", "posting_date", "currency", "amount", "unallocated", "method", "reference",
                  "status")
ALLOCATION_HEADER = ("payment", "invoice", "currency", "amount")
BILL_HEADER = ("number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status")
STOCK_HEADER = ("warehouse", "item", "quantity", "value")

BILL_SOURCE = "supplier_bill"


def csv_text(header: tuple[str, ...], rows: list[dict]) -> str:
    """One CSV document: the header row, then one row per record, each cell quoted like `/export`."""
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    out = io.StringIO(newline="")

    def write_row(values) -> None:
        record.seek(0)
        record.truncate()
        writer.writerow(values)
        out.write(record.getvalue()[:-2] + "\n")

    write_row(header)
    for row in rows:
        write_row([_cell(column, row[column]) for column in header])
    return out.getvalue()


def _chart(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    rows = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id).order_by(m.account.c.number)).mappings().all()
    numbers = {row["id"]: row["number"] for row in rows}
    return CHART_HEADER, [{
        "number": row["number"], "name": row["name"], "root": row["root_type"],
        "role": row["account_type"] or "", "group": "true" if row["is_group"] else "false",
        "parent": numbers.get(row["parent_id"], "") if row["parent_id"] else "",
        "frozen": "true" if row["frozen"] else "false"} for row in rows]


def _journal(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    rows = ctx.conn.execute(_journal_query(ctx.company_id, lo, hi)).mappings().all()
    return JOURNAL_HEADER, [dict(row) for row in rows]


def _parties(ctx: Ctx, kind: str) -> list[dict]:
    rows = ctx.conn.execute(select(m.party.c.name, m.party.c.email, m.party.c.city).where(
        m.party.c.company_id == ctx.company_id, m.party.c.kind == kind
    ).order_by(m.party.c.name)).mappings().all()
    return [dict(row) for row in rows]


def _customers(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    return PARTY_HEADER, _parties(ctx, "customer")


def _suppliers(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    return PARTY_HEADER, _parties(ctx, "supplier")


def _items(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    rows = ctx.conn.execute(select(
        m.item.c.name, m.item.c.unit, cast(m.item.c.standard_rate, Text).label("standard_rate"),
        m.item.c.kind).where(m.item.c.company_id == ctx.company_id
                             ).order_by(m.item.c.name)).mappings().all()
    return ITEM_HEADER, [dict(row) for row in rows]


def _money(value: Decimal, currency: str) -> str:
    """A computed amount's exact spelling, as the books store money."""
    return format(quantize(value, currency), "f")


def _reversal_dates(ctx: Ctx, voucher_type: str) -> dict[str, date]:
    """Each voucher's reversal business date, by voucher id: a document keeps no
    cancellation date itself, but core's ledger dates every reversal."""
    post = m.posting
    rows = ctx.conn.execute(select(post.c.voucher_id, post.c.posting_date).where(
        post.c.company_id == ctx.company_id, post.c.voucher_type == voucher_type + ":reversal")).all()
    return {voucher_id: day for voucher_id, day in rows}


def _stood_at(reversals: dict[str, date], voucher_id: str, hi: date) -> bool:
    """A document reversed after hi still stood at hi."""
    return voucher_id not in reversals or reversals[voucher_id] > hi


# A zeroed invoice's status comes from the latest event that cut it: a payment
# or discount leaves `paid`, a credit note `credited`, a write-off
# `written_off`. Same-day ties break pay, credit note, discount, write-off; the
# books keep no order between kinds on one day.
_ZERO_STATUS = (("pay", "paid"), ("credit", "credited"), ("discount", "paid"), ("writeoff", "written_off"))


def _invoices(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    inv, party = _table("sales_invoice"), m.party
    rows = ctx.conn.execute(select(
        inv.c.id, inv.c.number, party.c.name.label("customer"), inv.c.posting_date, inv.c.due_date,
        inv.c.currency, inv.c.total, inv.c.status).select_from(inv.join(
            party, (party.c.company_id == inv.c.company_id) & (party.c.id == inv.c.customer_id))).where(
        inv.c.company_id == ctx.company_id, inv.c.posting_date >= lo, inv.c.posting_date <= hi,
        inv.c.status != "draft"
    ).order_by(inv.c.number)).mappings().all()
    alloc, pay = _table("sales_payment_allocation"), _table("sales_payment")
    pay_rows = ctx.conn.execute(select(
        alloc.c.invoice_id, alloc.c.amount, pay.c.posting_date, pay.c.id).select_from(alloc.join(
            pay, (pay.c.company_id == alloc.c.company_id) & (pay.c.id == alloc.c.payment_id))).where(
        alloc.c.company_id == ctx.company_id)).mappings().all()
    pay_reversed = _reversal_dates(ctx, "sales_payment")
    note = _table("sales_credit_note")
    note_rows = ctx.conn.execute(select(
        note.c.invoice_id, note.c.posting_date, note.c.total).where(
        note.c.company_id == ctx.company_id)).mappings().all()
    discount = _table("sales_invoice_discount")
    disc_rows = ctx.conn.execute(select(
        discount.c.invoice_id, discount.c.posting_date, discount.c.amount).where(
        discount.c.company_id == ctx.company_id)).mappings().all()
    writeoff = _table("sales_write_off")
    wo_rows = ctx.conn.execute(select(
        writeoff.c.invoice_id, writeoff.c.posting_date, writeoff.c.amount).where(
        writeoff.c.company_id == ctx.company_id)).mappings().all()
    inv_reversed = _reversal_dates(ctx, "sales_invoice")
    # What had cut each invoice by hi: payments standing then, credit notes,
    # discounts and write-offs dated then, each with its latest date.
    cut: dict[str, dict] = {}
    for invoice_id, day, amount, kind in (
            [(r["invoice_id"], r["posting_date"], r["amount"], "pay") for r in pay_rows
             if r["posting_date"] <= hi and _stood_at(pay_reversed, r["id"], hi)]
            + [(r["invoice_id"], r["posting_date"], r["total"], "credit") for r in note_rows
               if r["posting_date"] <= hi]
            + [(r["invoice_id"], r["posting_date"], r["amount"], "discount") for r in disc_rows
               if r["posting_date"] <= hi]
            + [(r["invoice_id"], r["posting_date"], r["amount"], "writeoff") for r in wo_rows
               if r["posting_date"] <= hi]):
        state = cut.setdefault(invoice_id, {"pay": Decimal(0), "credit": Decimal(0),
                                            "discount": Decimal(0), "writeoff": Decimal(0), "when": {}})
        state[kind] += to_decimal(amount)
        state["when"][kind] = max(day, state["when"].get(kind, day))
    out = []
    for row in rows:
        row = dict(row)
        currency = row["currency"]
        total = to_decimal(row["total"])
        state = cut.get(row["id"], {"pay": Decimal(0), "credit": Decimal(0), "discount": Decimal(0),
                                    "writeoff": Decimal(0), "when": {}})
        cancelled = row["id"] in inv_reversed
        if row["status"] == "cancelled" and not cancelled:
            continue  # a cancelled draft never posted
        if cancelled and inv_reversed[row["id"]] <= hi:
            shown, owed, status = Decimal(0), Decimal(0), "cancelled"
        else:
            shown = total - state["credit"]
            owed = shown - state["pay"] - state["discount"] - state["writeoff"]
            if owed > 0:
                # A credit note keeps an open invoice's status; a payment, a
                # discount or a write-off moves it to partly paid.
                status = ("partly_paid" if state["pay"] > 0 or state["discount"] > 0 or state["writeoff"] > 0
                          else "submitted")
            else:
                status = "paid"  # a positive total with no cut still owes; this is unreachable
                latest: date | None = None
                for kind, zeroed in _ZERO_STATUS:
                    if kind in state["when"] and (latest is None or state["when"][kind] > latest):
                        latest, status = state["when"][kind], zeroed
        out.append({"number": row["number"], "customer": row["customer"], "posting_date": row["posting_date"],
                    "due_date": row["due_date"], "currency": currency, "total": _money(shown, currency),
                    "outstanding": _money(owed, currency), "status": status})
    return INVOICE_HEADER, out


def _invoice_lines(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    inv, line, item = _table("sales_invoice"), _table("sales_invoice_line"), m.item
    rows = ctx.conn.execute(select(
        inv.c.number.label("invoice"), line.c.line_no, item.c.name.label("item"),
        cast(line.c.quantity, Text).label("quantity"), cast(line.c.rate, Text).label("rate"),
        cast(line.c.amount, Text).label("amount")).select_from(line.join(
            inv, (inv.c.company_id == line.c.company_id) & (inv.c.id == line.c.invoice_id)).join(
            item, (item.c.company_id == line.c.company_id) & (item.c.id == line.c.item_id))).where(
        line.c.company_id == ctx.company_id, inv.c.posting_date >= lo, inv.c.posting_date <= hi
    ).order_by(inv.c.number, line.c.line_no.asc().nullsfirst(), item.c.name)).mappings().all()
    return INVOICE_LINE_HEADER, [dict(row) for row in rows]


def _payments(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    pay, party = _table("sales_payment"), m.party
    rows = ctx.conn.execute(select(
        pay.c.number, party.c.name.label("customer"), pay.c.posting_date, pay.c.currency,
        cast(pay.c.amount, Text).label("amount"), cast(pay.c.unallocated, Text).label("unallocated"),
        pay.c.method, pay.c.reference, pay.c.status).select_from(pay.join(
            party, (party.c.company_id == pay.c.company_id) & (party.c.id == pay.c.customer_id))).where(
        pay.c.company_id == ctx.company_id, pay.c.posting_date >= lo, pay.c.posting_date <= hi
    ).order_by(pay.c.number)).mappings().all()
    return PAYMENT_HEADER, [dict(row) for row in rows]


def _allocations(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    alloc, pay, inv = _table("sales_payment_allocation"), _table("sales_payment"), _table("sales_invoice")
    rows = ctx.conn.execute(select(
        pay.c.number.label("payment"), inv.c.number.label("invoice"), alloc.c.currency,
        cast(alloc.c.amount, Text).label("amount")).select_from(alloc.join(
            pay, (pay.c.company_id == alloc.c.company_id) & (pay.c.id == alloc.c.payment_id)).join(
            inv, (inv.c.company_id == alloc.c.company_id) & (inv.c.id == alloc.c.invoice_id))).where(
        alloc.c.company_id == ctx.company_id, pay.c.posting_date >= lo, pay.c.posting_date <= hi
    ).order_by(pay.c.number, inv.c.number)).mappings().all()
    return ALLOCATION_HEADER, [dict(row) for row in rows]


def _bills(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    bill = _table("purchase_bill")
    wanted = ("number", "supplier_id", "bill_date", "due_date", "currency", "total", "status")
    missing = [name for name in wanted if name not in bill.c]
    if missing:
        raise Refusal(f"The purchases bill table has no column {missing[0]}; bills cannot be exported.",
                      "bill_columns_missing")
    party, open_item = m.party, supplier_payable
    rows = ctx.conn.execute(select(
        bill.c.id.label("bill_id"), bill.c.number, party.c.name.label("supplier"), bill.c.bill_date,
        bill.c.due_date, bill.c.currency,
        bill.c.total, bill.c.status, open_item.c.id.label("payable_id")).select_from(bill.join(
            party, (party.c.company_id == bill.c.company_id) & (party.c.id == bill.c.supplier_id)).outerjoin(
            open_item, (open_item.c.company_id == bill.c.company_id)
            & (open_item.c.source_type == BILL_SOURCE) & (open_item.c.source_id == bill.c.id))).where(
        bill.c.company_id == ctx.company_id, bill.c.bill_date >= lo, bill.c.bill_date <= hi
    ).order_by(bill.c.number)).mappings().all()
    alloc_rows = ctx.conn.execute(select(
        supplier_payment_allocation.c.payable_id, supplier_payment_allocation.c.amount,
        supplier_payment.c.posting_date, supplier_payment.c.id).select_from(
        supplier_payment_allocation.join(supplier_payment, (supplier_payment.c.company_id
                                                             == supplier_payment_allocation.c.company_id)
                                         & (supplier_payment.c.id
                                            == supplier_payment_allocation.c.payment_id))).where(
        supplier_payment_allocation.c.company_id == ctx.company_id)).mappings().all()
    pay_reversed = _reversal_dates(ctx, "supplier_payment")
    paid: dict[str, Decimal] = {}
    for alloc_row in alloc_rows:
        if alloc_row["posting_date"] <= hi and _stood_at(pay_reversed, alloc_row["id"], hi):
            key = alloc_row["payable_id"]
            paid[key] = paid.get(key, Decimal(0)) + to_decimal(alloc_row["amount"])
    bill_reversed = _reversal_dates(ctx, BILL_SOURCE)
    out = []
    for row in rows:
        row = dict(row)
        # A draft bill opens no payable, so it owes nothing yet. A cancelled bill owes nothing once its
        # reversal is dated on or before the end date; cancelled later, it still owes what it owed then.
        if row["status"] == "draft":
            owed = Decimal(0)
        elif row["bill_id"] in bill_reversed and bill_reversed[row["bill_id"]] <= hi:
            owed = Decimal(0)
        else:
            owed = to_decimal(row["total"]) - paid.get(row["payable_id"], Decimal(0))
        entry = {"number": row["number"], "supplier": row["supplier"], "bill_date": row["bill_date"],
                 "due_date": row["due_date"], "currency": row["currency"],
                 "total": _money(to_decimal(row["total"]), row["currency"]),
                 "outstanding": _money(owed, row["currency"]), "status": row["status"]}
        out.append(entry)
    return BILL_HEADER, out


def _stock(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    warehouse, entry, item = _table("stock_warehouse"), _table("stock_ledger_entry"), m.item
    # A pair's movements never go back in time, so its latest entry then is its
    # on-hand then; a pair with no movement by hi held nothing.
    latest = select(entry.c.warehouse_id, entry.c.item_id,
                    func.max(entry.c.seq).label("seq")).where(
        entry.c.company_id == ctx.company_id, entry.c.posting_date <= hi).group_by(
        entry.c.warehouse_id, entry.c.item_id).subquery()
    rows = ctx.conn.execute(select(
        warehouse.c.name.label("warehouse"), item.c.name.label("item"),
        cast(entry.c.qty_after, Text).label("quantity"),
        cast(entry.c.value_after, Text).label("value")).select_from(entry.join(
            latest, (latest.c.warehouse_id == entry.c.warehouse_id) & (latest.c.item_id == entry.c.item_id)
            & (latest.c.seq == entry.c.seq)).join(
            warehouse, (warehouse.c.company_id == entry.c.company_id)
            & (warehouse.c.id == entry.c.warehouse_id)).join(
            item, (item.c.company_id == entry.c.company_id) & (item.c.id == entry.c.item_id))).where(
        entry.c.company_id == ctx.company_id
    ).order_by(warehouse.c.position, item.c.name)).mappings().all()
    return STOCK_HEADER, [dict(row) for row in rows]


FILE_BUILDERS = {
    "chart.csv": _chart,
    "journal.csv": _journal,
    "customers.csv": _customers,
    "suppliers.csv": _suppliers,
    "items.csv": _items,
    "invoices.csv": _invoices,
    "invoice_lines.csv": _invoice_lines,
    "payments.csv": _payments,
    "allocations.csv": _allocations,
    "bills.csv": _bills,
    "stock.csv": _stock,
}


def build_area(ctx: Ctx, area: str, lo: date, hi: date) -> list[tuple[str, tuple[str, ...], list[dict]]]:
    """One area's files as (name, header, rows), in the area's own file order."""
    return [(name, *FILE_BUILDERS[name](ctx, lo, hi)) for name in AREA_FILES[area]]
