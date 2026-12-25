"""Aged receivables: per customer and per invoice what is owed, bucketed by lateness.

Every figure is books money: an invoice in another currency counts at its open
amount in the books (its own figure is named beside it), so the total is what
the receivable account holds. The open amounts are those of the date asked,
from what was posted on or before it; a payment's unallocated credit is a row
of its own.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.plugins import call_service

from erpclaw_reports import shared

REPORT_NAME = "aged_receivables"
TITLE = "Aged receivables"

BUCKETS = ("current", "1_30", "31_60", "61_90", "over_90")
LABELS = {
    "current": "current",
    "1_30": "1-30 days",
    "31_60": "31-60 days",
    "61_90": "61-90 days",
    "over_90": "over 90 days",
}
ZERO = Decimal("0")
SALES_OFF_NOTE = "Sales invoices are not included: the sales app is switched off."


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


def _own_figure(ctx: Ctx, row: dict) -> dict:
    """A document in another currency: its own currency and open amount, named beside the books figure."""
    currency = row["currency"]
    if currency == ctx.currency:
        return {}
    own = to_decimal(row["outstanding"])
    return {"transaction_currency": currency, "transaction_outstanding": format(quantize(own, currency), "f"),
            "_own_shown": f"{fmt(own, currency)} {currency}"}



# The exchange revaluation's two voucher types: home-currency lines on the receivable or payable with the party,
# the run on a period's last day and its mirror the next day. Each run number is one row per party while it stands.
REVALUATION_TYPES = ("currency_revaluation", "currency_revaluation_undo")


def revaluation_balances(ctx: Ctx, side: str, as_of: dt.date, party_id: str | None = None) -> list[dict]:
    """Each party's unreversed revaluation balance on the date, per run number, from the core ledger lines on the
    accounts of `side` ("receivable" or "payable"): what is owed, positive on either side, with the run's date. A run
    whose reversal is dated on or before the date nets to zero and is left out."""
    e, p, a = m.ledger_entry, m.posting, m.account
    q = (select(p.c.voucher_id, p.c.voucher_type, p.c.posting_date, e.c.party_id, m.party.c.name,
                e.c.functional_debit, e.c.functional_credit)
         .select_from(e.join(p, (p.c.id == e.c.posting_id) & (p.c.company_id == e.c.company_id))
                      .join(a, (a.c.id == e.c.account_id) & (a.c.company_id == e.c.company_id))
                      .join(m.party, (m.party.c.id == e.c.party_id) & (m.party.c.company_id == e.c.company_id)))
         .where(e.c.company_id == ctx.company_id, a.c.account_type == side, e.c.party_id.is_not(None),
                p.c.voucher_type.in_(REVALUATION_TYPES), p.c.posting_date <= as_of))
    if party_id is not None:
        q = q.where(e.c.party_id == party_id)
    runs: dict[tuple[str, str], dict] = {}
    for row in ctx.conn.execute(q).mappings():
        net = to_decimal(row["functional_debit"]) - to_decimal(row["functional_credit"])
        got = runs.setdefault((row["voucher_id"], row["party_id"]), {
            "number": row["voucher_id"], "party": row["name"], "date": None, "balance": ZERO})
        got["balance"] += net if side == "receivable" else -net
        if row["voucher_type"] == REVALUATION_TYPES[0]:
            got["date"] = row["posting_date"]
    return sorted((r for r in runs.values() if r["balance"] != 0 and r["date"] is not None),
                  key=lambda r: (r["date"], r["number"], r["party"]))

def build(ctx: Ctx, inp) -> Result:
    if inp.period is not None:
        shared.resolve_period(ctx, inp)
    as_of, capped = shared.resolve_as_of(ctx, inp)
    asked = inp.as_of

    customer_id = None
    customer_name = None
    if inp.customer is not None:
        cust = masters.find_customer(ctx, inp.customer)
        customer_id = cust["id"]
        customer_name = cust["name"]

    items: list[dict] = []

    args: dict = {"as_of": as_of.isoformat()}
    if customer_id is not None:
        args["customer_id"] = customer_id
    try:
        out = call_service(ctx, "reports", "sales.open_invoices", args)
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        sales_off = True
        out = {"invoices": []}
    else:
        sales_off = False
    for row in out["invoices"]:
        outstanding = Decimal(row["functional_outstanding"])
        if outstanding == 0:
            continue
        posting = dt.date.fromisoformat(row["posting_date"])
        due = dt.date.fromisoformat(row["due_date"])
        age = (as_of - due).days
        old: dict = {}
        if row.get("old_number"):
            old = {"old_number": row["old_number"],
                   "original_date": dt.date.fromisoformat(row["original_date"])}
        items.append(
            {
                "customer": row["customer"],
                "invoice": row["invoice"],
                "posting_date": posting,
                "due_date": due,
                "age_days": age,
                "outstanding": outstanding,
                "bucket": _bucket(age),
                **_own_figure(ctx, row),
                **old,
            }
        )
    for row in out.get("credits", []):
        # Credit a customer holds on the date, aged from the day the payment came in.
        outstanding = Decimal(row["functional_outstanding"])
        if outstanding == 0:
            continue
        posting = dt.date.fromisoformat(row["posting_date"])
        age = (as_of - posting).days
        items.append(
            {
                "customer": row["customer"],
                "invoice": row["payment"],
                "posting_date": posting,
                "due_date": posting,
                "age_days": age,
                "outstanding": outstanding,
                "bucket": _bucket(age),
                **_own_figure(ctx, row),
                "kind": "unallocated_credit",
            }
        )
    settled = {r["receivable_id"]: to_decimal(r["settled"]) for r in out.get("opening_settled", [])}

    opening = m.customer_opening_receivable
    q2 = (
        select(opening, m.party.c.name.label("customer_name"))
        .join(
            m.party,
            (m.party.c.id == opening.c.customer_id)
            & (m.party.c.company_id == opening.c.company_id),
        )
        .where(
            opening.c.company_id == ctx.company_id,
            opening.c.posting_date <= as_of,
        )
    )
    if customer_id is not None:
        q2 = q2.where(opening.c.customer_id == customer_id)
    for row in ctx.conn.execute(q2).mappings().all():
        # As of the date: the opening amount less what payments standing on the date settled of it. With the
        # sales plugin off no payment can be read, so the stored open amount stands.
        outstanding = (row["outstanding"] if sales_off
                       else to_decimal(row["amount"]) - settled.get(row["id"], ZERO))
        if outstanding is None or outstanding == 0:
            continue
        posting = row["posting_date"]
        due = row["due_date"] if row["due_date"] is not None else posting
        age = (as_of - due).days
        label = row["old_reference"] or row["source_number"]
        items.append(
            {
                "customer": row["customer_name"],
                "invoice": label,
                "posting_date": posting,
                "due_date": due,
                "age_days": age,
                "outstanding": outstanding,
                "bucket": _bucket(age),
            }
        )
    for row in revaluation_balances(ctx, "receivable", as_of, customer_id):
        # What an exchange revaluation still adds on the date, aged from the revaluation's date.
        age = (as_of - row["date"]).days
        items.append(
            {
                "customer": row["party"],
                "invoice": row["number"],
                "posting_date": row["date"],
                "due_date": row["date"],
                "age_days": age,
                "outstanding": row["balance"],
                "bucket": _bucket(age),
                "kind": "revaluation",
            }
        )

    if not items:
        text = shared.nobody_owes_text()
        if capped and asked is not None:
            text = f"{text} Asked {asked:%d %b %Y}, answered as of today {as_of:%d %b %Y}."
        if sales_off:
            text = f"{text}\n{SALES_OFF_NOTE}"
        zeroes = {b: format(ZERO, "f") for b in BUCKETS}
        data = {
            "report": REPORT_NAME,
            "as_of": as_of.isoformat(),
            "currency": ctx.currency,
            "customer": customer_name,
            "total": format(ZERO, "f"),
            "buckets": dict(zeroes),
            "bucket_totals": dict(zeroes),
            "rows": [],
            "subtotals": [],
            "total_row": {"total": format(ZERO, "f"), "buckets": dict(zeroes)},
        }
        return Result(text, data)

    bucket_totals: dict[str, Decimal] = {b: ZERO for b in BUCKETS}
    for it in items:
        bucket_totals[it["bucket"]] = bucket_totals[it["bucket"]] + it["outstanding"]
    total = sum((it["outstanding"] for it in items), ZERO)

    # Worst rows first: most days late, then largest outstanding.
    items.sort(
        key=lambda it: (-it["age_days"], -it["outstanding"], it["customer"], it["invoice"])
    )

    # Per-customer subtotals, A first.
    by_customer: dict[str, dict] = {}
    for it in items:
        entry = by_customer.setdefault(
            it["customer"], {"total": ZERO, "buckets": {b: ZERO for b in BUCKETS}}
        )
        entry["total"] = entry["total"] + it["outstanding"]
        entry["buckets"][it["bucket"]] = entry["buckets"][it["bucket"]] + it["outstanding"]
    subtotals = [
        {
            "customer": name,
            "total": format(entry["total"], "f"),
            "buckets": {b: format(entry["buckets"][b], "f") for b in BUCKETS},
        }
        for name, entry in sorted(by_customer.items(), key=lambda kv: kv[0])
    ]

    sh = Shown(ctx.currency)
    total_shown = sh.amount(total, "total", "owed")
    figures = [total_shown]
    parts: list[str] = []
    for bucket in BUCKETS:
        amount = bucket_totals[bucket]
        if amount != 0:
            shown = sh.amount(amount, "row", LABELS[bucket])
            figures.append(shown)
            parts.append(f"{shown} {LABELS[bucket]}")
    bucket_str = ", ".join(parts)
    capped_note = (
        f" (today; you asked for {asked:%d %b %Y})" if capped and asked is not None else ""
    )
    customer_note = f" for {customer_name}" if customer_name is not None else ""
    head = f"{total_shown} owed at {as_of:%d %b %Y}{capped_note}{customer_note}: {bucket_str}."
    lines = [head]
    visible = items[:8]
    for it in visible:
        out_shown = sh.amount(it["outstanding"], "outstanding", it["invoice"])
        figures.append(out_shown)
        if "transaction_currency" in it:
            out_shown = f"{out_shown} ({it['_own_shown']})"
        if it.get("kind") == "revaluation":
            lines.append(
                f"  {it['customer']}  {it['invoice']}  exchange revaluation of {it['posting_date']:%d %b %Y}  "
                f"{out_shown}  {LABELS[it['bucket']]}"
            )
            continue
        if it.get("kind") == "unallocated_credit":
            lines.append(
                f"  {it['customer']}  {it['invoice']}  unallocated credit from {it['posting_date']:%d %b %Y}  "
                f"{out_shown}  {LABELS[it['bucket']]}"
            )
            continue
        due_fmt = it["due_date"].strftime("%d %b %Y")
        shown_invoice = it["invoice"]
        if "old_number" in it:
            shown_invoice = (f"{it['invoice']} (old {it['old_number']}, "
                             f"dated {it['original_date']:%d %b %Y})")
        if it["bucket"] == "current":
            if it["age_days"] == 0:
                age_phrase = "due today"
            elif it["age_days"] < 0:
                age_phrase = f"due in {-it['age_days']} days"
            else:
                age_phrase = f"{it['age_days']} days late"
        else:
            age_phrase = f"{it['age_days']} days late"
        lines.append(
            f"  {it['customer']}  {shown_invoice}  due {due_fmt}  "
            f"{age_phrase}  {out_shown}  {LABELS[it['bucket']]}"
        )
    tail_line = shared.tail(len(items), len(visible))
    if tail_line:
        lines.append(tail_line)
    if sales_off:
        lines.append(SALES_OFF_NOTE)

    rows = [
        {
            "customer": it["customer"],
            "invoice": it["invoice"],
            "posting_date": it["posting_date"].isoformat(),
            "due_date": it["due_date"].isoformat(),
            "age_days": it["age_days"],
            "outstanding": format(it["outstanding"], "f"),
            "bucket": it["bucket"],
            **{k: it[k] for k in ("transaction_currency", "transaction_outstanding", "kind") if k in it},
            **({"old_number": it["old_number"], "original_date": it["original_date"].isoformat()}
               if "old_number" in it else {}),
        }
        for it in items
    ]
    buckets_text = {b: format(bucket_totals[b], "f") for b in BUCKETS}
    data = {
        "report": REPORT_NAME,
        "as_of": as_of.isoformat(),
        "currency": ctx.currency,
        "customer": customer_name,
        "total": format(total, "f"),
        "buckets": dict(buckets_text),
        "bucket_totals": dict(buckets_text),
        "rows": rows,
        "subtotals": subtotals,
        "total_row": {"total": format(total, "f"), "buckets": dict(buckets_text)},
    }
    return Result("\n".join(lines), data, figures, sh.amounts)
