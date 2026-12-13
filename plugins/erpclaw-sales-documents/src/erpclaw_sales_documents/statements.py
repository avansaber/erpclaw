"""Customer statement: opening, dated rows, totals and closing for one customer.

Each line contributes debit minus credit; opening is the sum before the
from-date; the buckets are opening, invoiced, paid, return and closing. The
statement uses exact decimal
text throughout and reads the sales tables and core's hand opening items.

Two currencies are never added: each document counts in its own
currency, at that currency's scale. A customer whose documents are in one
currency gets one statement in that currency, named; with documents in two
or more currencies the statement holds one block per currency (the books
currency first, then by code), each with its own opening, rows, totals and
closing, each named.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.db import metadata
from erpclaw_core.masters import find_customer
from erpclaw_core.money import fmt, quantize, to_decimal

ZERO = Decimal("0")


def _table(name: str):
    """A table through core's shared metadata: a plugin never imports
    another plugin's package. Looked up late, so the import order of the
    plugins cannot matter."""
    return metadata.tables[name]


class CustomerStatement(Input):
    customer: str = Field(description="Customer name exactly as the owner said it.", max_length=200)
    from_date: dt.date | None = Field(
        default=None, validation_alias=AliasChoices("from_date", "from"),
        description="First date covered, YYYY-MM-DD.")
    to: dt.date | None = Field(default=None, description="Last date covered, YYYY-MM-DD.")
    include_paid: bool = Field(
        default=False, description="true only if the owner asked for paid items too.")


# Invoices that count toward the balance: everything posted and not reversed.
# Drafts owe nothing yet; cancelled invoices were reversed in full.
STATEMENT_INVOICE = ("submitted", "partly_paid", "paid", "credited", "written_off")
OPEN_INVOICE = ("submitted", "partly_paid")


def _q(currency: str, value) -> Decimal:
    """At the currency's scale, with no negative zero."""
    out = quantize(to_decimal(value), currency)
    return quantize(ZERO, currency) if out == 0 else out


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _invoices(ctx: Ctx, customer_id: str) -> list[dict]:
    inv = _table("sales_invoice")
    return [dict(r) for r in ctx.conn.execute(select(inv).where(
        inv.c.company_id == ctx.company_id, inv.c.customer_id == customer_id,
        inv.c.status.in_(STATEMENT_INVOICE))).mappings()]


def _payments(ctx: Ctx, customer_id: str) -> list[dict]:
    pay = _table("sales_payment")
    return [dict(r) for r in ctx.conn.execute(select(pay).where(
        pay.c.company_id == ctx.company_id, pay.c.customer_id == customer_id,
        pay.c.status == "submitted")).mappings()]


def _reversed(ctx: Ctx, voucher_type: str) -> set[str]:
    """The documents of the type whose posting has a reversal posting: an undone credit note, refund,
    write-off or discount leaves the statement, as a reversed payment does."""
    original, reversal = m.posting.alias("original"), m.posting.alias("reversal")
    return set(ctx.conn.execute(select(original.c.voucher_id).join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id)).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == voucher_type)).scalars())


def _credit_notes(ctx: Ctx, customer_id: str) -> list[dict]:
    note = _table("sales_credit_note")
    undone = _reversed(ctx, "sales_credit_note")
    return [dict(r) for r in ctx.conn.execute(select(note).where(
        note.c.company_id == ctx.company_id,
        note.c.customer_id == customer_id)).mappings() if r["id"] not in undone]


def _refunds(ctx: Ctx, customer_id: str) -> list[dict]:
    ref = _table("sales_refund")
    undone = _reversed(ctx, "sales_refund")
    return [dict(r) for r in ctx.conn.execute(select(ref).where(
        ref.c.company_id == ctx.company_id, ref.c.customer_id == customer_id,
        ref.c.status == "submitted")).mappings() if r["id"] not in undone]


def _writeoffs(ctx: Ctx, customer_id: str) -> list[dict]:
    """Write-offs for the customer's invoices, each with its invoice's number."""
    wo, inv = _table("sales_write_off"), _table("sales_invoice")
    undone = _reversed(ctx, "sales_write_off")
    rows = ctx.conn.execute(select(
        wo.c.id, wo.c.posting_date, wo.c.amount, wo.c.currency, inv.c.number.label("number"))
        .join(inv, inv.c.id == wo.c.invoice_id)
        .where(wo.c.company_id == ctx.company_id,
               inv.c.customer_id == customer_id)).mappings().all()
    return [{k: v for k, v in r.items() if k != "id"} for r in rows if r["id"] not in undone]


def _discounts(ctx: Ctx, customer_id: str) -> list[dict]:
    """Discounts granted after submit on the customer's invoices, each with its
    invoice's number. An undone discount leaves the statement, as an undone write-off does."""
    disc, inv = _table("sales_invoice_discount"), _table("sales_invoice")
    undone = _reversed(ctx, "sales_discount")
    rows = ctx.conn.execute(select(
        disc.c.id, disc.c.posting_date, disc.c.amount, disc.c.currency, inv.c.number.label("number"))
        .join(inv, inv.c.id == disc.c.invoice_id)
        .where(disc.c.company_id == ctx.company_id,
               inv.c.customer_id == customer_id)).mappings().all()
    return [{k: v for k, v in r.items() if k != "id"} for r in rows if r["id"] not in undone]


def _openings(ctx: Ctx, customer_id: str) -> list[dict]:
    """The hand opening items of the customer: each counts at its full amount,
    never its open rest, since the payments that settled it are rows of their own."""
    op = _table("customer_opening_receivable")
    rows = ctx.conn.execute(select(op).where(
        op.c.company_id == ctx.company_id, op.c.customer_id == customer_id)).mappings().all()
    out = []
    for r in rows:
        row = dict(r)
        row["number"] = row["old_reference"] or row["source_number"]
        out.append(row)
    return out


def _default_from(ctx: Ctx, customer_id: str, to_eff: dt.date, include_paid: bool) -> dt.date:
    """The first date covered when none was sent: the first open item's date,
    or, when paid items were asked for too, the first item's date."""
    if not include_paid:
        inv = _table("sales_invoice")
        dates = [r["posting_date"] for r in ctx.conn.execute(select(inv.c.posting_date).where(
            inv.c.company_id == ctx.company_id, inv.c.customer_id == customer_id,
            inv.c.status.in_(OPEN_INVOICE))).mappings().all()]
        op = _table("customer_opening_receivable")
        dates += [r["posting_date"] for r in ctx.conn.execute(select(op.c.posting_date).where(
            op.c.company_id == ctx.company_id, op.c.customer_id == customer_id,
            op.c.status == "open")).mappings().all()]
        if dates:
            first = min(dates)
            return first if first <= to_eff else to_eff
        return to_eff
    dates = []
    dates += [r["posting_date"] for r in _invoices(ctx, customer_id)]
    dates += [r["posting_date"] for r in _payments(ctx, customer_id)]
    dates += [r["posting_date"] for r in _credit_notes(ctx, customer_id)]
    dates += [r["posting_date"] for r in _refunds(ctx, customer_id)]
    dates += [r["posting_date"] for r in _writeoffs(ctx, customer_id)]
    dates += [r["posting_date"] for r in _discounts(ctx, customer_id)]
    dates += [r["posting_date"] for r in _openings(ctx, customer_id)]
    if not dates:
        return to_eff
    first = min(dates)
    return first if first <= to_eff else to_eff


# Each kind of document: its rows' money column and its sign on the balance.
# Invoices, refunds and hand opening items add; payments, credit notes,
# write-offs and discounts subtract.
KINDS = ("invoices", "payments", "notes", "refunds", "writeoffs", "discounts", "openings")
COLUMN = {"invoices": "total", "payments": "amount", "notes": "total", "refunds": "amount",
          "writeoffs": "amount", "discounts": "amount", "openings": "amount"}
SIGN = {"invoices": 1, "payments": -1, "notes": -1, "refunds": 1, "writeoffs": -1,
        "discounts": -1, "openings": 1}
ROWS_SHOWN = 50


def _block(currency: str, docs: dict[str, list[dict]], from_eff: dt.date, to_eff: dt.date) -> dict:
    """One currency's figures: the documents of that currency only, each at
    that currency's scale."""
    def total(kind: str, rows: list[dict]) -> Decimal:
        return _q(currency, sum((to_decimal(r[COLUMN[kind]]) for r in rows), ZERO))

    before = {k: [r for r in docs[k] if r["posting_date"] < from_eff] for k in KINDS}
    inside = {k: [r for r in docs[k] if from_eff <= r["posting_date"] <= to_eff] for k in KINDS}
    opening = _q(currency, sum((SIGN[k] * total(k, before[k]) for k in KINDS), ZERO))
    sums = {k: total(k, inside[k]) for k in KINDS}
    closing = _q(currency, opening + sum((SIGN[k] * sums[k] for k in KINDS), ZERO))
    rows = [{"date": r["posting_date"], "number": r["number"],
             "amount": _q(currency, SIGN[k] * to_decimal(r[COLUMN[k]]))}
            for k in KINDS for r in inside[k]]
    rows.sort(key=lambda r: (r["date"], r["number"]))
    return {"currency": currency, "opening": opening,
            "invoiced": _q(currency, sums["invoices"] + sums["openings"]),
            "paid": sums["payments"], "returns": sums["notes"], "refunds": sums["refunds"],
            "writeoffs": sums["writeoffs"], "discounts": sums["discounts"],
            "closing": closing, "rows": rows, "has_rows": bool(rows)}


def _render(block: dict, name: str, head: str, from_eff: dt.date, to_eff: dt.date
            ) -> tuple[list[str], list[str], Shown, dict]:
    """One block's sentences, figures, recorded amounts and data. `head` opens
    the first sentence before "Opening"."""
    currency = block["currency"]
    zero = _q(currency, ZERO)
    sh = Shown(currency)
    shown_rows = block["rows"][:ROWS_SHOWN]
    more = len(block["rows"]) - len(shown_rows)
    opening_text = _money(sh, block["opening"], "amount", "opening")
    parts = [f"{head}Opening {opening_text}."]
    figures = [opening_text]
    for r in shown_rows:
        figure = sh.amount(r["amount"], "row", r["number"])
        figures.append(figure)
        parts.append(f"{r['date']:%d %b %Y} {r['number']} {figure}.")
    if more:
        parts.append(f"plus {more} more.")
    if not shown_rows and not more:
        parts.append(f"No items from {from_eff:%d %b %Y} to {to_eff:%d %b %Y}.")
    invoiced_text = sh.amount(block["invoiced"], "amount", "invoiced")
    paid_text = sh.amount(block["paid"], "amount", "paid")
    figures += [invoiced_text, paid_text]
    totals = f"Invoiced {invoiced_text}, paid {paid_text}"
    for key, what, label in (("returns", "returns", "returns"), ("discounts", "discounts", "discounts"),
                             ("refunds", "refunds", "refunds"), ("writeoffs", "writeoffs", "write-offs")):
        if block[key] != zero:
            text = sh.amount(block[key], "amount", what)
            figures.append(text)
            totals += f", {label} {text}"
    closing_text = _money(sh, block["closing"], "total", name)
    figures.append(closing_text)
    totals += f", closing {closing_text}."
    parts.append(totals)
    data = {"currency": currency, "opening": format(block["opening"], "f"),
            "invoiced": format(block["invoiced"], "f"), "paid": format(block["paid"], "f"),
            "closing": format(block["closing"], "f"),
            "rows": [{"date": r["date"].isoformat(), "number": r["number"],
                      "amount": format(r["amount"], "f")} for r in shown_rows]}
    for key in ("returns", "discounts", "refunds", "writeoffs"):
        if block[key] != zero:
            data[key] = format(block[key], "f")
    return parts, figures, sh, data


def get_customer_statement(ctx: Ctx, inp: CustomerStatement) -> Result:
    cust = find_customer(ctx, inp.customer)
    to_eff = inp.to or ctx.today
    if inp.from_date is not None and inp.from_date > to_eff:
        raise Refusal(f"The from date {inp.from_date.isoformat()} is after the to date "
                      f"{to_eff.isoformat()}.", "date_range", field="from_date")
    from_eff = inp.from_date if inp.from_date is not None else _default_from(
        ctx, cust["id"], to_eff, inp.include_paid)

    docs = {"invoices": _invoices(ctx, cust["id"]), "payments": _payments(ctx, cust["id"]),
            "notes": _credit_notes(ctx, cust["id"]), "refunds": _refunds(ctx, cust["id"]),
            "writeoffs": _writeoffs(ctx, cust["id"]), "discounts": _discounts(ctx, cust["id"]),
            "openings": _openings(ctx, cust["id"])}
    # Each currency of a document up to the to date; the books currency first.
    seen = {r["currency"] for k in KINDS for r in docs[k] if r["posting_date"] <= to_eff}
    order = sorted(seen, key=lambda c: (c != ctx.currency, c))
    blocks = []
    for currency in order:
        block = _block(currency, {k: [r for r in docs[k] if r["currency"] == currency] for k in KINDS},
                       from_eff, to_eff)
        # A currency with nothing in the dates and nothing owed before them has nothing to say.
        if block["has_rows"] or block["opening"] != 0:
            blocks.append(block)
    if not blocks:  # nothing to show: one empty block, in the customer's first currency
        blocks = [_block(order[0] if order else ctx.currency, {k: [] for k in KINDS}, from_eff, to_eff)]

    name = cust["name"]
    if len(blocks) == 1:
        parts, figures, sh, data = _render(blocks[0], name, f"Statement for {name}. ", from_eff, to_eff)
        return Result(" ".join(parts), {"customer": name, **data}, figures, sh.amounts)
    parts = [f"Statement for {name}, in {len(blocks)} currencies."]
    figures, amounts, groups = [], [], []
    for block in blocks:
        block_parts, block_figures, sh, data = _render(
            block, name, f"{block['currency']}: ", from_eff, to_eff)
        parts += block_parts
        figures += block_figures
        amounts += sh.amounts
        groups.append(data)
    return Result(" ".join(parts), {"customer": name, "currencies": groups}, figures, amounts)


CONTRACT = Contract(
    "get_customer_statement", "sales_documents", "read",
    "Show one customer's statement: opening balance, dated rows, totals and closing.",
    CustomerStatement, run=get_customer_statement, amounts=("total", "amount", "row"))
