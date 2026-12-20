"""Tax owed: the one servicing query plus the ``tax_owed`` measure.

One grouped sum over stored tax line records, split invoice vs credit by
sign, with the base/tax split. The query keeps the grouped sum over stored rows and the sign split (credit notes carry
negative amounts); the draft gate is ours (a row counts only when a core
posting exists for its voucher, so draft rows never count), and money is exact
decimal text throughout.

``owed_by_tax`` is the shared math: the ``tax_owed`` metric calls it with the
asked period, and the payment cards call it unbounded for the owed-before and
owed-after figures. One math, two callers.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.accounts import merged_ids
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import books_amount, fmt, quantize, to_decimal
from erpclaw_core.periods import Period
from erpclaw_core.plugins import call_service

from . import tables_lines as lt
from .rates import _company_rates, _latest_versions

BASIS = ("posted lines dated in the period, accrual; a cancelled invoice or bill comes off on the date "
         "of its cancel")

PAYMENT_VOUCHERS = ("tax_payment", "tax_payment:reversal")
REVERSAL = ":reversal"
_NUMBER_SERVICES = {
    "sales.voucher_numbers": {"sales_invoice", "sales_credit_note"},
    "purchases.voucher_numbers": {"supplier_bill"},
}


@dataclass(frozen=True)
class TaxCheck:
    """A foreign voucher whose tax rows, valued at its rate, differ from the tax its posting holds (rows
    stored the old way and recomputed by tax_0004): both figures stay visible, and the ledger is unchanged."""

    number: str
    rows: Decimal    # what the stored rows come to in books money
    ledger: Decimal  # what the voucher's posting holds on the tax's account


@dataclass(frozen=True)
class TaxOwed:
    """One tax's figures for a date range: what was collected, what bills
    took off, what went to the office, and what is still owed."""

    name: str
    collected: Decimal  # kind tax, direction out (credit notes negative)
    base: Decimal       # kind base, direction out (credit notes negative)
    on_bills: Decimal   # kind tax, direction in
    to_office: Decimal  # debits minus credits on the tax account (refunds credit)
    owed: Decimal       # collected - on_bills - to_office
    checks: tuple[TaxCheck, ...] = ()


def _voucher_rates(ctx: Ctx) -> dict[tuple[str, str], Decimal]:
    """Each voucher with foreign ledger lines: its document rate. Every foreign line of one
    voucher carries the same rate (the document's rate), so the first one names it."""
    out: dict[tuple[str, str], Decimal] = {}
    q = (select(m.posting.c.voucher_type, m.posting.c.voucher_id, m.ledger_entry.c.rate)
         .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
         .where(m.posting.c.company_id == ctx.company_id,
                m.ledger_entry.c.currency != ctx.currency))
    for row in ctx.conn.execute(q):
        out.setdefault((row.voucher_type, row.voucher_id), to_decimal(row.rate))
    return out


def _voucher_labels(ctx: Ctx, keys: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Ask the owning apps for the numbers printed in tax checks."""
    labels: dict[tuple[str, str], str] = {}
    for service, types in _NUMBER_SERVICES.items():
        pairs = [{"voucher_type": vtype, "voucher_id": vid} for vtype, vid in sorted(keys) if vtype in types]
        if not pairs:
            continue
        try:
            result = call_service(ctx, "tax", service, {"pairs": pairs})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            continue
        labels.update({(row["voucher_type"], row["voucher_id"]): row["number"] for row in result["numbers"]})
    return labels


def _counted_on(ctx: Ctx, accounts: set[str]) -> dict[str, str]:
    """Each account id and every account merged into it -> the account it counts on."""
    return {source: aid for aid in sorted(accounts) for source in merged_ids(ctx, aid)}


def _posted_tax(ctx: Ctx, keys: set[tuple[str, str]], accounts: set[str]) -> dict[tuple, Decimal]:
    """What each voucher's own posting (not its reversal) holds on each tax account, in books money:
    (voucher_type, voucher_id, account_id) -> functional credit less debit (a bill's input tax comes out
    negative; the caller turns it). A line on an account merged into a tax account counts on that account."""
    if not keys or not accounts:
        return {}
    counted = _counted_on(ctx, accounts)
    out: dict[tuple, Decimal] = {}
    q = (select(m.posting.c.voucher_type, m.posting.c.voucher_id, m.ledger_entry.c.account_id,
                m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit)
         .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
         .where(m.posting.c.company_id == ctx.company_id,
                m.posting.c.voucher_id.in_(sorted({vid for _, vid in keys})),
                m.ledger_entry.c.account_id.in_(sorted(counted))))
    for row in ctx.conn.execute(q):
        if (row.voucher_type, row.voucher_id) not in keys:
            continue
        key = (row.voucher_type, row.voucher_id, counted[row.account_id])
        out[key] = out.get(key, Decimal(0)) + to_decimal(row.functional_credit) - to_decimal(row.functional_debit)
    return out


def owed_by_tax(ctx: Ctx, start: date | None = None, end: date | None = None) -> list[TaxOwed]:
    """Per-tax owed for posting dates in [start, end]; None bounds the range
    nowhere, so the payment cards call it unbounded for lifetime figures.

    Accrual, posted rows only: a ``tax_line`` row counts only when a core
    posting row exists for its (voucher_type, voucher_id). A voucher whose
    posting was reversed (a cancelled invoice or bill: a ``:reversal`` posting
    of the same voucher) counts its rows again, negated, on the reversal's
    date: before it the document stood, from it on it is as if it never was.
    Every company tax is listed, even with zeros, so the report text names
    every tax and an empty period answers zeros, never "no data".

    Figures are books money: a voucher's rows stored in a foreign currency
    convert once per voucher and tax at its document rate, as its posting
    converts each tax, so the collected figures tie to the liability ledger
    to the cent. A foreign voucher whose rows come to another figure than its
    posting holds (rows stored the old way, recomputed by tax_0004) is listed
    in ``checks`` with both figures; the ledger is never changed.
    """
    rates = _company_rates(ctx)
    if not rates:
        return []
    name_of = {r["id"]: r["name"] for r in rates}
    liability_of = {r["name"]: r["liability_account_id"] for r in _latest_versions(rates)}
    zero = quantize(Decimal(0), ctx.currency)
    acc: dict[str, list[Decimal]] = {name: [zero, zero, zero, zero] for name in liability_of}
    posted: set[tuple[str, str]] = set()
    reversed_on: dict[tuple[str, str], date] = {}
    for r in ctx.conn.execute(select(m.posting.c.voucher_type, m.posting.c.voucher_id,
                                     m.posting.c.posting_date).where(m.posting.c.company_id == ctx.company_id)):
        posted.add((r.voucher_type, r.voucher_id))
        if r.voucher_type.endswith(REVERSAL):
            reversed_on[(r.voucher_type[:-len(REVERSAL)], r.voucher_id)] = r.posting_date
    doc_rates = _voucher_rates(ctx)
    # one figure per voucher, tax version, kind and direction: the posting converts each tax once
    groups: dict[tuple, list] = {}
    for ln in ctx.conn.execute(select(lt.tax_line).where(lt.tax_line.c.company_id == ctx.company_id)).mappings():
        voucher = (ln["voucher_type"], ln["voucher_id"])
        if voucher not in posted or ln["tax_rate_id"] not in name_of:
            continue
        key = (*voucher, ln["tax_rate_id"], ln["kind"], ln["direction"], ln["currency"], ln["posting_date"])
        slot = groups.setdefault(key, [Decimal(0)])
        slot[0] += to_decimal(ln["amount"])
    foreign_tax: dict[tuple, list] = {}  # (voucher_type, voucher_id, account_id) -> [books figure, direction, day]
    for (vtype, vid, tax_id, kind, direction, currency, day), (amount,) in groups.items():
        name = name_of[tax_id]
        figure = amount
        if currency != ctx.currency:
            rate = doc_rates.get((vtype, vid))
            if rate is None:
                raise Refusal(f"The tax report can't value {name} without its document rate.",
                              "tax_rate_missing")
            figure = books_amount(amount, rate, ctx.currency)
            if kind == "tax":
                held = foreign_tax.setdefault((vtype, vid, liability_of.get(name)), [Decimal(0), direction, day])
                held[0] += figure
        slot = acc.setdefault(name, [zero, zero, zero, zero])
        dated = [(day, figure)]
        if (vtype, vid) in reversed_on:
            dated.append((reversed_on[(vtype, vid)], -figure))
        for when, value in dated:
            if (start is not None and when < start) or (end is not None and when > end):
                continue
            if direction == "out" and kind == "tax":
                slot[0] += value
            elif direction == "out" and kind == "base":
                slot[1] += value
            elif direction == "in" and kind == "tax":
                slot[2] += value
    checks: dict[str, list[TaxCheck]] = {}
    shown = {key: v for key, v in foreign_tax.items() if key[2] is not None
             and not ((start is not None and v[2] < start) or (end is not None and v[2] > end))}
    if shown:
        account_name = {aid: name for name, aid in liability_of.items()}
        ledger_tax = _posted_tax(ctx, {(vt, vid) for vt, vid, _ in shown}, {aid for _, _, aid in shown})
        differences = []
        for (vtype, vid, aid), (rows, direction, _) in sorted(shown.items()):
            held = ledger_tax.get((vtype, vid, aid), Decimal(0))
            held = quantize(-held if direction == "in" else held, ctx.currency)  # input tax is a debit
            if held != rows:
                differences.append((vtype, vid, aid, rows, held))
        labels = _voucher_labels(ctx, {(vtype, vid) for vtype, vid, *_ in differences})
        for vtype, vid, aid, rows, held in differences:
            checks.setdefault(account_name[aid], []).append(
                TaxCheck(labels.get((vtype, vid)) or vid, rows, held))
    want = _counted_on(ctx, set(liability_of.values()))
    q = (select(m.ledger_entry.c.account_id, m.ledger_entry.c.debit,
                m.ledger_entry.c.credit)
         .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
         .where(m.posting.c.company_id == ctx.company_id,
                m.posting.c.voucher_type.in_(PAYMENT_VOUCHERS),
                m.ledger_entry.c.account_id.in_(sorted(want))))
    if start is not None:
        q = q.where(m.posting.c.posting_date >= start)
    if end is not None:
        q = q.where(m.posting.c.posting_date <= end)
    account_name = {aid: name for name, aid in liability_of.items()}
    for row in ctx.conn.execute(q):
        name = account_name.get(want[row.account_id])
        if name is None:  # a renamed tax keeps its account; its name still maps above
            continue
        acc[name][3] += to_decimal(row.debit) - to_decimal(row.credit)
    out = []
    for name in sorted(acc):
        collected, base, bills, office = acc[name]
        out.append(TaxOwed(name, collected, base, bills, office, collected - bills - office,
                           tuple(checks.get(name, ()))))
    return out


def _run_tax_owed(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> MetricResult:
    """Sales tax collected, paid and owed per tax for a period. Customer and
    city are ignored: there is no tax filter field in 3.0."""
    per = owed_by_tax(ctx, period.start, period.end)
    total = sum((p.owed for p in per), quantize(Decimal(0), ctx.currency))
    rows = [MetricRow(
        p.name, p.owed,
        f"collected {fmt(p.collected, ctx.currency)} on base {fmt(p.base, ctx.currency)}; "
        f"paid {fmt(p.to_office, ctx.currency)} to the office" + "".join(
            f"; check {c.number}: its tax rows give {fmt(c.rows, ctx.currency)}, "
            f"its posting holds {fmt(c.ledger, ctx.currency)}" for c in p.checks)) for p in per]
    return MetricResult("tax_owed", "Tax owed", period, BASIS, total, rows=rows, row_count=len(rows))


TAX_OWED = Metric("tax_owed", "Tax owed",
                  "sales tax collected, paid and owed per tax for a period",
                  _run_tax_owed, planned=None)
