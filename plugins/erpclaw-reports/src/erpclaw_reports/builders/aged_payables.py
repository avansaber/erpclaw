"""Aged payables: per supplier and per bill what is owed, bucketed by lateness.

The mirror of aged receivables for suppliers: submitted bills joined to their
payable item, plus opening and delivery payable items counted as bills dated at
their posting date. Supplier credits dated on or before the date lower each
item, and what no counted item took is a row of its own. Read with SELECT
only, plus the purchases read of those credits. Nothing posts. With purchases
off and no supplier credit posted, no credit exists, so the report runs on the
core tables alone.

A delivery that no bill has taken over yet has no due day. It is read as due on an expected day: the day of
the delivery plus the days of its supplier, or 30, as a bill is dated when it has no due day of its own. Age
and bucket count from that day, the row says "no bill yet", and its `due_date` stays empty. The expected day is
read each time; nothing is stored. A delivery that a bill took over is due on the bill's due day, which the
purchases app answers. An old open item with no due day at all stays dated by its posting.

Every figure is books money: a bill in another currency counts at its open
amount in the books (`functional_outstanding`), its own figure named beside
it, so the total is what the payable account holds.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import dialect, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation
from erpclaw_core.plugins import call_service

from erpclaw_reports import shared
from erpclaw_reports.builders.aged_receivables import revaluation_balances

REPORT_NAME = "aged_payables"
TITLE = "Aged payables"

BUCKETS = ("current", "1_30", "31_60", "61_90", "over_90")
LABELS = {
    "current": "current",
    "1_30": "1-30 days",
    "31_60": "31-60 days",
    "61_90": "61-90 days",
    "over_90": "over 90 days",
}
OTHER_SOURCES = ("opening", "stock_goods_received")
DELIVERY = "stock_goods_received"
DELIVERY_PREFIX = "GR-"  # a delivery's own number; a bill's number on its item means a bill took it over
DEFAULT_DAYS = 30
ZERO = Decimal("0")


def _bucket(age_days: int) -> str:
    if age_days <= 0:
        return "current"
    if age_days <= 30:
        return "1_30"
    if age_days <= 60:
        return "31_60"
    if age_days <= 90:
        return "61_90"
    return "over_90"


def _days(count: int) -> str:
    return f"{count} day" if count == 1 else f"{count} days"


def _money(value: Decimal, currency: str) -> str:
    return format(quantize(value, currency), "f")


def _undone(ctx: Ctx, voucher_type: str, as_of) -> set[str]:
    """The documents of `voucher_type` whose posting a reversal dated on or before `as_of` undid. A reversal
    dated later does not count yet."""
    original, reversal = m.posting.alias("original"), m.posting.alias("reversal")
    return set(ctx.conn.execute(select(original.c.voucher_id).join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id)).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == voucher_type,
        reversal.c.posting_date <= as_of)).scalars())


def _posted(ctx: Ctx, voucher_type: str, as_of) -> set[str]:
    """The documents of `voucher_type` with a posting dated on or before `as_of`."""
    p = m.posting
    return set(ctx.conn.execute(select(p.c.voucher_id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
        p.c.posting_date <= as_of)).scalars())


def _bill_dues(ctx: Ctx, numbers: list[str]) -> dict[tuple[str, str], dt.date]:
    """The due day of each bill that holds one of `numbers`, by supplier and number, through the purchases read.
    With purchases off no bill can have taken a delivery over, so the answer is empty."""
    if not numbers:
        return {}
    try:
        found = call_service(ctx, "reports", "purchases.bill_due_dates", {"numbers": numbers})["bills"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {}
    return {(b["supplier_id"], b["number"]): dt.date.fromisoformat(str(b["due_date"])) for b in found}


def _supplier_days(ctx: Ctx, supplier_ids: set[str]) -> dict[str, int]:
    """The payment days of each supplier that has them; a supplier with none is not in the answer."""
    if not supplier_ids:
        return {}
    days: dict[str, int] = {}
    for named in dialect.id_filters(ctx.conn, m.party.c.id, sorted(supplier_ids)):
        for row in ctx.conn.execute(select(m.party.c.id, m.party.c.payment_days).where(
                m.party.c.company_id == ctx.company_id, named)):
            if row.payment_days is not None:
                days[row.id] = row.payment_days
    return days


def _supplier_credits(ctx: Ctx, args: dict) -> list[dict]:
    """The supplier credits through the purchases read. With purchases off, a credit exists only if one was posted:
    with none posted in these books the list is empty; with one posted the purchases refusal stands (naming
    purchases), so a credit that cannot be read never leaves a payable too high."""
    try:
        return call_service(ctx, "reports", "purchases.supplier_credits", args)["credits"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        if ctx.conn.execute(select(m.posting.c.id).where(
                m.posting.c.company_id == ctx.company_id,
                m.posting.c.voucher_type == "supplier_credit").limit(1)).first():
            raise
        return []


def build(ctx: Ctx, inp) -> Result:
    if inp.period is not None:
        shared.resolve_period(ctx, inp)
    as_of, capped = shared.resolve_as_of(ctx, inp)
    asked = inp.as_of
    supplier = None
    if inp.supplier is not None:
        supplier = masters.find_supplier(ctx, inp.supplier)

    sp = supplier_payable
    party = m.party
    cols = (sp.c.id, sp.c.supplier_id, sp.c.source_id, sp.c.posting_id, sp.c.posting_date, sp.c.due_date,
            sp.c.amount, sp.c.functional_amount, sp.c.currency,
            sp.c.source_type, sp.c.source_number, sp.c.old_reference, party.c.name.label("supplier_name"))
    # No join to the bills table: a "supplier_bill" payable item opens only when
    # its bill is submitted, so drafts never appear here. The item carries the
    # bill number, dates and totals; core tables are all this reads.
    bill_q = (select(*cols)
              .join(party, (party.c.company_id == sp.c.company_id)
                    & (party.c.id == sp.c.supplier_id))
              .where(sp.c.company_id == ctx.company_id,
                     sp.c.source_type == "supplier_bill",
                     sp.c.posting_date <= as_of))
    other_q = (select(*cols)
               .join(party, (party.c.company_id == sp.c.company_id)
                     & (party.c.id == sp.c.supplier_id))
               .where(sp.c.company_id == ctx.company_id,
                      sp.c.source_type.in_(OTHER_SOURCES),
                      sp.c.posting_date <= as_of))
    if supplier is not None:
        bill_q = bill_q.where(sp.c.supplier_id == supplier["id"])
        other_q = other_q.where(sp.c.supplier_id == supplier["id"])
    found = (list(ctx.conn.execute(bill_q).mappings())
             + list(ctx.conn.execute(other_q).mappings()))

    # A payable counts when its own posting still stood on the date: a reversal dated on or before it takes
    # the item out, one dated later does not count yet. Bills are reversed by cancel_bill
    # (supplier_bill:reversal); deliveries are reversed too.
    undone_bill = _undone(ctx, "supplier_bill", as_of)
    undone_delivery = _undone(ctx, "stock_goods_received", as_of)
    undone_opening: set[str] = set()
    if any(r["source_type"] == "opening" for r in found):
        # The opening items' postings by a subquery, not one parameter for each item.
        opening_postings = select(sp.c.posting_id).where(sp.c.company_id == ctx.company_id,
                                                         sp.c.source_type == "opening")
        undone_opening = set(ctx.conn.execute(select(m.posting.c.reverses_posting_id).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.reverses_posting_id.in_(opening_postings),
            m.posting.c.posting_date <= as_of)).scalars())
    live_items = []
    for row in found:
        if row["source_type"] == "supplier_bill" and row["source_id"] in undone_bill:
            continue
        if row["source_type"] == "stock_goods_received" and row["source_id"] in undone_delivery:
            continue
        if row["source_type"] == "opening" and row["posting_id"] in undone_opening:
            continue
        live_items.append(row)

    # What each supplier credit dated on or before the date took off each payable item, once for the report.
    credit_args: dict = {"as_of": as_of.isoformat()}
    if supplier is not None:
        credit_args["supplier_id"] = supplier["id"]
    credits = _supplier_credits(ctx, credit_args)
    credited: dict[str, Decimal] = {}
    for credit in credits:
        for take in credit["taken"]:
            credited[take["payable_id"]] = credited.get(take["payable_id"], ZERO) + to_decimal(take["amount"])
    live_ids = {row["id"] for row in live_items}

    # Each payable's open amount at the date is its total less what stood against it on it: allocations of
    # payments posted on or before it and not reversed by then, in its own currency and in books money,
    # and supplier credits dated on or before it, in books money on both figures.
    pay_q = select(supplier_payment.c.id).where(supplier_payment.c.company_id == ctx.company_id,
                                                supplier_payment.c.posting_date <= as_of)
    if supplier is not None:
        pay_q = pay_q.where(supplier_payment.c.supplier_id == supplier["id"])
    payment_ids = list(ctx.conn.execute(pay_q).scalars())
    posted = _posted(ctx, "supplier_payment", as_of)
    undone = _undone(ctx, "supplier_payment", as_of)
    live = {pid for pid in payment_ids if pid in posted and pid not in undone}
    paid: dict[str, list[Decimal]] = {}
    if live:
        # Joined to the payments of the date, not one parameter for each payment; the standing ones count.
        alloc, payment = supplier_payment_allocation, supplier_payment
        alloc_q = select(alloc.c.payment_id, alloc.c.payable_id, alloc.c.amount, alloc.c.functional_amount).join(
            payment, (payment.c.company_id == alloc.c.company_id) & (payment.c.id == alloc.c.payment_id)).where(
            alloc.c.company_id == ctx.company_id, payment.c.posting_date <= as_of)
        if supplier is not None:
            alloc_q = alloc_q.where(payment.c.supplier_id == supplier["id"])
        for r in ctx.conn.execute(alloc_q).mappings():
            if r["payment_id"] not in live:
                continue
            sums = paid.setdefault(r["payable_id"], [ZERO, ZERO])
            sums[0] += to_decimal(r["amount"])
            sums[1] += to_decimal(r["functional_amount"])

    # Deliveries: one that a bill took over (its item holds the bill's number) is due on the bill's due day; one
    # without a bill is expected on its day plus its supplier's days. Both are read here, once for the report.
    delivered = [r for r in live_items if r["source_type"] == DELIVERY]
    bill_dues = _bill_dues(ctx, sorted({r["source_number"] for r in delivered
                                        if not r["source_number"].startswith(DELIVERY_PREFIX)}))
    days = _supplier_days(ctx, {r["supplier_id"] for r in delivered
                                if r["source_number"].startswith(DELIVERY_PREFIX)})

    detail = []
    for row in live_items:
        taken, taken_functional = paid.get(row["id"], [ZERO, ZERO])
        credit_taken = credited.get(row["id"], ZERO)
        own = to_decimal(row["amount"]) - taken - credit_taken
        out = to_decimal(row["functional_amount"]) - taken_functional - credit_taken
        if own == 0 and out == 0:
            continue
        due_date, expected = row["due_date"], None
        if row["source_type"] == DELIVERY:
            if row["source_number"].startswith(DELIVERY_PREFIX):
                expected = row["posting_date"] + dt.timedelta(days=days.get(row["supplier_id"], DEFAULT_DAYS))
            else:
                due_date = bill_dues.get((row["supplier_id"], row["source_number"]), due_date)
        age_date = due_date or expected or row["posting_date"]
        age_days = (as_of - age_date).days
        currency = row["currency"] or ctx.currency
        foreign = {}
        if currency != ctx.currency:
            foreign = {"transaction_currency": currency, "transaction_outstanding": _money(own, currency),
                       "_own_shown": f"{fmt(own, currency)} {currency}"}
        # A bill brought in from earlier books keeps its old number beside its own.
        old = ({"old_number": row["old_reference"]}
               if row["source_type"] == "supplier_bill" and row["old_reference"] else {})
        detail.append({
            "supplier": row["supplier_name"],
            "bill": row["source_number"],
            **old,
            "source_type": row["source_type"],
            "due_date": due_date.isoformat() if due_date else None,
            **({"expected_date": expected.isoformat()} if expected is not None else {}),
            "posting_date": row["posting_date"].isoformat(),
            "age_days": age_days,
            "outstanding": _money(out, ctx.currency),
            "bucket": _bucket(age_days),
            **foreign,
            "_out": out,
            "_due": due_date,
            "_expected": expected,
            "_posting": row["posting_date"],
        })
    for credit in credits:
        total_credit = to_decimal(credit["total"])
        used = sum((to_decimal(take["amount"]) for take in credit["taken"]
                    if take["payable_id"] in live_ids), ZERO)
        rest = total_credit - used
        if rest <= 0:
            continue
        credit_date = dt.date.fromisoformat(credit["credit_date"])
        age_days = (as_of - credit_date).days
        out = -rest
        detail.append({
            "supplier": credit["supplier"],
            "bill": credit["number"],
            "source_type": "supplier_credit",
            "kind": "unallocated_credit",
            "due_date": None,
            "posting_date": credit["credit_date"],
            "age_days": age_days,
            "outstanding": _money(out, ctx.currency),
            "bucket": _bucket(age_days),
            "_out": out,
            "_due": None,
            "_posting": credit_date,
        })
    for row in revaluation_balances(ctx, "payable", as_of, supplier["id"] if supplier is not None else None):
        # What an exchange revaluation still adds on the date, aged from the revaluation's date.
        age_days = (as_of - row["date"]).days
        detail.append({
            "supplier": row["party"],
            "bill": row["number"],
            "source_type": "revaluation",
            "kind": "revaluation",
            "due_date": row["date"].isoformat(),
            "posting_date": row["date"].isoformat(),
            "age_days": age_days,
            "outstanding": _money(row["balance"], ctx.currency),
            "bucket": _bucket(age_days),
            "_out": row["balance"],
            "_due": row["date"],
            "_posting": row["date"],
        })
    detail.sort(key=lambda d: (-d["age_days"], -d["_out"], d["bill"]))

    buckets: dict[str, Decimal] = {b: ZERO for b in BUCKETS}
    for d in detail:
        buckets[d["bucket"]] += d["_out"]
    total = sum((d["_out"] for d in detail), ZERO)

    supplier_name = supplier["name"] if supplier is not None else None
    if not detail:
        text = shared.nobody_owes_text()
        if capped and asked is not None:
            text = f"{text} Asked {asked:%d %b %Y}, answered as of today {as_of:%d %b %Y}."
        data = {"report": REPORT_NAME, "as_of": as_of.isoformat(), "currency": ctx.currency,
                "supplier": supplier_name, "total": _money(ZERO, ctx.currency),
                "buckets": {b: _money(ZERO, ctx.currency) for b in BUCKETS},
                "rows": [], "subtotals": [],
                "total_row": {"supplier": "Total", "total": _money(ZERO, ctx.currency)}}
        return Result(text, data)

    sh = Shown(ctx.currency)
    total_shown = sh.amount(total, "total", "owed")
    figures = [total_shown]
    parts = []
    for name in BUCKETS:
        if buckets[name] != 0:
            shown = sh.amount(buckets[name], "row", LABELS[name])
            figures.append(shown)
            parts.append(f"{shown} {LABELS[name]}")
    if capped and asked is not None:
        head = (f"{total_shown} owed at {as_of:%d %b %Y} "
                f"(today; you asked for {asked:%d %b %Y}): {', '.join(parts)}.")
    else:
        head = f"{total_shown} owed at {as_of:%d %b %Y}: {', '.join(parts)}."
    lines = [head]
    visible = detail[:8]
    for d in visible:
        shown = sh.amount(d["_out"], "outstanding", d["bill"])
        figures.append(shown)
        if d.get("kind") == "unallocated_credit":
            lines.append(f"  {d['bill']} {d['supplier']}  {shown} unallocated credit from "
                         f"{d['_posting']:%d %b %Y}")
            continue
        if "_own_shown" in d:
            shown = f"{shown} ({d['_own_shown']})"
        if d.get("kind") == "revaluation":
            lines.append(f"  {d['bill']} {d['supplier']}  {shown} exchange revaluation of {d['_posting']:%d %b %Y}")
            continue
        if d.get("_expected") is not None:
            # No bill yet: the day is the expected one, and the words say so.
            when = f"payment expected {d['_expected']:%d %b %Y}"
            if d["age_days"] > 0:
                when += f", {_days(d['age_days'])} ago"
            elif d["age_days"] == 0:
                when += " (today)"
            else:
                when += f" (in {_days(-d['age_days'])})"
            lines.append(f"  {d['bill']} {d['supplier']} {shown}, no bill yet, {when}")
            continue
        if d["age_days"] > 0:
            age_phrase = f"{d['age_days']} days late"
        elif d["age_days"] == 0:
            age_phrase = "due today"
        else:
            age_phrase = f"due in {-d['age_days']} days"
        if d["_due"] is not None:
            date_phrase = f"due {d['_due']:%d %b %Y}"
        else:
            date_phrase = f"dated {d['_posting']:%d %b %Y}"
        number = f"{d['bill']} (old {d['old_number']})" if "old_number" in d else d["bill"]
        lines.append(f"  {number} {d['supplier']}  {shown} {age_phrase} ({date_phrase})")
    tail_line = shared.tail(len(detail), len(visible))
    if tail_line:
        lines.append(tail_line)

    sub: dict[str, Decimal] = {}
    for d in detail:
        sub[d["supplier"]] = sub.get(d["supplier"], ZERO) + d["_out"]
    rows = [{k: d[k] for k in ("supplier", "bill", "old_number", "source_type", "kind", "due_date",
                               "expected_date", "posting_date", "age_days", "outstanding", "bucket",
                               "transaction_currency", "transaction_outstanding")
             if k in d} for d in detail]
    data = {"report": REPORT_NAME, "as_of": as_of.isoformat(), "currency": ctx.currency,
            "supplier": supplier_name, "total": _money(total, ctx.currency),
            "buckets": {b: _money(buckets[b], ctx.currency) for b in BUCKETS},
            "rows": rows,
            "subtotals": [{"supplier": name, "total": _money(sub[name], ctx.currency)}
                          for name in sorted(sub)],
            "total_row": {"supplier": "Total", "total": _money(total, ctx.currency)}}
    return Result("\n".join(lines), data, figures, sh.amounts)
