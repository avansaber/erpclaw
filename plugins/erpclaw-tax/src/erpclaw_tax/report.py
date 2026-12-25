"""Tax owed: the one servicing query plus the ``tax_owed`` measure.

One grouped sum over stored tax line records, split invoice vs credit by
sign, with the base/tax split. The query keeps the grouped sum over stored rows and the sign split (credit notes carry
negative amounts); the draft gate is ours (a row counts only when a core
posting exists for its voucher, so draft rows never count), and money is exact
decimal text throughout.

What is owed at a day is the balance of the tax account at that day, with the
accounts merged into it. ``owed_by_tax`` reads the lines of that account in one
pass and sorts them: what stood before the period, the tax of the sales and bills
of the period (from the stored rows), what went to the office, and every other
entry on the account (``other``). The parts add up to the balance at the end.

``owed_by_tax`` is the shared math: the ``tax_owed`` metric and the sales tax
report call it with the asked period, and the payment cards call it up to today
for the balance they show. One math, three callers.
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

BASIS = ("the balance of each tax account at the end of the period; the parts are those of the period, "
         "accrual; a cancelled invoice or bill comes off on the date of its cancel")

PAYMENT_VOUCHERS = ("tax_payment", "tax_payment:reversal")
OPENING_VOUCHERS = ("opening", "opening:reversal")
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
    took off, what went to the office, every other entry on the account, and
    what is owed. ``before`` + ``owed`` = ``at_end``, the balance of the account."""

    name: str
    collected: Decimal  # kind tax, direction out (credit notes negative)
    base: Decimal       # kind base, direction out (credit notes negative)
    on_bills: Decimal   # kind tax, direction in
    to_office: Decimal  # debits minus credits on the tax account (refunds credit)
    owed: Decimal       # collected - on_bills + other - to_office
    checks: tuple[TaxCheck, ...] = ()
    other: Decimal = Decimal(0)        # lines on the account that no tax document, opening or payment made
    before_move: Decimal = Decimal(0)  # the opening entries dated in the range; they count in ``before``
    before: Decimal = Decimal(0)       # the balance of the day before the range, plus ``before_move``
    at_end: Decimal = Decimal(0)       # the balance of the account at the end of the range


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


def _posting_days(ctx: Ctx) -> tuple[set[tuple[str, str]], dict[tuple[str, str], date]]:
    """Every voucher that has a posting, and the day each cancelled one was undone (the day of its reversal)."""
    posted: set[tuple[str, str]] = set()
    reversed_on: dict[tuple[str, str], date] = {}
    for r in ctx.conn.execute(select(m.posting.c.voucher_type, m.posting.c.voucher_id,
                                     m.posting.c.posting_date).where(m.posting.c.company_id == ctx.company_id)):
        posted.add((r.voucher_type, r.voucher_id))
        if r.voucher_type.endswith(REVERSAL):
            reversed_on[(r.voucher_type[:-len(REVERSAL)], r.voucher_id)] = r.posting_date
    return posted, reversed_on


def sales_without_tax(ctx: Ctx, start: date | None = None, end: date | None = None) -> Decimal | None:
    """What the invoices of the range sold that no tax row holds, in books money, less what credit notes took
    back: for each posted invoice and credit note, its total less the base of its taxed lines (each line once,
    a 0% line too) and less its stored taxes. A credit note counts negative and an undo counts negative on the
    day of its reversal, as the tax rows do; a draft, an opening invoice and a credit note against one are not
    in it. A foreign document is worked out in its own money, then converted once at its own rate. None when
    the sales app is not on in these books.

    The base of the taxed lines and this figure add up to all the sales of the range before tax."""
    try:
        docs = call_service(ctx, "tax", "sales.sale_totals",
                            {"until": end.isoformat() if end is not None else None})["rows"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return None
    posted, reversed_on = _posting_days(ctx)
    docs = [d for d in docs if (d["voucher_type"], d["voucher_id"]) in posted]
    return _untaxed_rest(ctx, docs, "out", "sales_credit_note", reversed_on, start, end, "sales")


def purchases_without_tax(ctx: Ctx, start: date | None = None, end: date | None = None) -> Decimal | None:
    """What the bills of the range bought that no tax row holds, in books money, less what supplier's credits
    took back: the same sum as for sales, over the rows that bills take in. A supplier's credit counts negative
    and a cancelled bill counts negative on the day it was cancelled. A draft and an opening bill (and a credit
    against one) are not in it, and neither are goods received without a bill and costs booked from a bank
    line: no bill holds them. A bill that took over the payable of goods received posts nothing of its own, so
    it counts when it was not cancelled. None when the purchases app is not on in these books."""
    try:
        docs = call_service(ctx, "tax", "purchases.bill_totals",
                            {"until": end.isoformat() if end is not None else None})["rows"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return None
    posted, reversed_on = _posting_days(ctx)
    docs = [d for d in docs if (d["voucher_type"], d["voucher_id"]) in posted
            or (d["voucher_type"] == "supplier_bill" and d["status"] != "cancelled")]
    return _untaxed_rest(ctx, docs, "in", "supplier_credit", reversed_on, start, end, "purchases")


def _untaxed_rest(ctx: Ctx, docs: list[dict], direction: str, credit_type: str,
                  reversed_on: dict[tuple[str, str], date], start: date | None, end: date | None,
                  what: str) -> Decimal:
    """The sum behind both lines: for each document, its total less the base of its taxed lines (each line once,
    whatever its taxes) and less its stored taxes, in its own money, then in books money; a credit counts
    negative; a reversal counts negative on its own day."""
    zero = quantize(Decimal(0), ctx.currency)
    if not docs:
        return zero
    kinds = sorted({d["voucher_type"] for d in docs})
    ids = {d["voucher_id"] for d in docs}
    line_base: dict[tuple[str, str, int], Decimal] = {}   # one base for each line of a voucher, whatever its taxes
    taxes: dict[tuple[str, str], Decimal] = {}
    q = (select(lt.tax_line.c.voucher_type, lt.tax_line.c.voucher_id, lt.tax_line.c.line_no,
                lt.tax_line.c.tax_rate_id, lt.tax_line.c.kind, lt.tax_line.c.base, lt.tax_line.c.amount)
         .where(lt.tax_line.c.company_id == ctx.company_id, lt.tax_line.c.direction == direction,
                lt.tax_line.c.voucher_type.in_(kinds))
         .order_by(lt.tax_line.c.tax_rate_id))
    for r in ctx.conn.execute(q):
        if r.voucher_id not in ids:
            continue
        if r.kind == "tax":
            taxes[(r.voucher_type, r.voucher_id)] = taxes.get((r.voucher_type, r.voucher_id), Decimal(0)) \
                + to_decimal(r.amount)
        else:
            line_base.setdefault((r.voucher_type, r.voucher_id, r.line_no), to_decimal(r.base))
    taxed_base: dict[tuple[str, str], Decimal] = {}
    for (vtype, vid, _), base in line_base.items():
        taxed_base[(vtype, vid)] = taxed_base.get((vtype, vid), Decimal(0)) + base
    doc_rates = None
    out = zero
    for d in docs:
        key = (d["voucher_type"], d["voucher_id"])
        total = to_decimal(d["total"])
        if d["voucher_type"] == credit_type:
            total = -total  # its stored rows are negative too
        rest = total - taxed_base.get(key, Decimal(0)) - taxes.get(key, Decimal(0))
        if d["currency"] != ctx.currency and rest != 0:
            if doc_rates is None:
                doc_rates = _voucher_rates(ctx)
            rate = doc_rates.get(key)
            if rate is None:
                raise Refusal(f"The tax report can't value the {what} without a tax of a foreign document "
                              "without its document rate.", "tax_rate_missing")
            rest = books_amount(rest, rate, ctx.currency)
        dated = [(date.fromisoformat(d["posting_date"]), rest)]
        if key in reversed_on:
            dated.append((reversed_on[key], -rest))
        for when, value in dated:
            if (start is not None and when < start) or (end is not None and when > end):
                continue
            out += value
    return quantize(out, ctx.currency)


def owed_by_tax(ctx: Ctx, start: date | None = None, end: date | None = None) -> list[TaxOwed]:
    """Per-tax owed for posting dates in [start, end]; None bounds the range
    nowhere. The flows are those of the range; ``before`` and ``at_end`` are
    balances of the tax account, and the payment cards call it up to today.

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
    posted, reversed_on = _posting_days(ctx)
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
    account_name = {aid: name for name, aid in liability_of.items()}
    # every line on a tax account, once: (before the range, opening in the range, to the office, the rest)
    ledger_parts: dict[str, list[Decimal]] = {name: [zero, zero, zero, zero] for name in acc}
    q = (select(m.posting.c.voucher_type, m.posting.c.posting_date, m.ledger_entry.c.account_id,
                m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit)
         .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
         .where(m.posting.c.company_id == ctx.company_id,
                m.ledger_entry.c.account_id.in_(sorted(want))))
    if end is not None:
        q = q.where(m.posting.c.posting_date <= end)
    for row in ctx.conn.execute(q):
        name = account_name.get(want[row.account_id])
        if name is None:  # a renamed tax keeps its account; its name still maps above
            continue
        credit = to_decimal(row.functional_credit) - to_decimal(row.functional_debit)
        held = ledger_parts[name]
        if start is not None and row.posting_date < start:
            held[0] += credit
        elif row.voucher_type in OPENING_VOUCHERS:
            held[1] += credit
        elif row.voucher_type in PAYMENT_VOUCHERS:
            held[2] -= credit
        else:
            held[3] += credit
    # tax rows of the range, per account: what the stored rows say the documents put on it
    rows_on: dict[str, Decimal] = {}
    for name, (collected, _, bills, _) in acc.items():
        aid = liability_of.get(name)
        rows_on[aid] = rows_on.get(aid, zero) + collected - bills
    out = []
    for name in sorted(acc):
        collected, base, bills, _ = acc[name]
        earlier, opening, office, rest = ledger_parts[name][:4]
        aid = liability_of.get(name)
        # a tax that shares its account with another one is named for the account's last name only
        other = rest - rows_on.get(aid, zero) if account_name.get(aid) == name else zero
        owed = collected - bills + other - office
        before = earlier + opening
        out.append(TaxOwed(name, collected, base, bills, office, owed, tuple(checks.get(name, ())),
                           other, opening, before, before + owed))
    return out


def _run_tax_owed(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> MetricResult:
    """What is owed per tax at the end of the period: the balance of each tax account. The parts of the
    period are in each row's text. Customer and city are ignored: there is no tax filter field in 3.0."""
    per = owed_by_tax(ctx, period.start, period.end)
    total = sum((p.at_end for p in per), quantize(Decimal(0), ctx.currency))
    zero = quantize(Decimal(0), ctx.currency)
    rows = [MetricRow(
        p.name, p.at_end,
        f"owed before {fmt(p.before, ctx.currency)}; "
        f"collected {fmt(p.collected, ctx.currency)} on base {fmt(p.base, ctx.currency)}; "
        f"paid {fmt(p.to_office, ctx.currency)} to the office"
        + (f"; other entries {fmt(p.other, ctx.currency)}" if p.other != zero else "")
        + "".join(f"; check {c.number}: its tax rows give {fmt(c.rows, ctx.currency)}, "
                  f"its posting holds {fmt(c.ledger, ctx.currency)}" for c in p.checks)) for p in per]
    return MetricResult("tax_owed", "Tax owed", period, BASIS, total, rows=rows, row_count=len(rows))


TAX_OWED = Metric("tax_owed", "Tax owed",
                  "what is owed per tax at the end of a period, with what was collected and paid in it",
                  _run_tax_owed, planned=None)
