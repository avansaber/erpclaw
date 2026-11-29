"""Contracts and metrics the core itself provides: get_metric and receivables; and the owner's own books by chat
(set_up_company, add_customer, add_supplier, add_cash_account, add_item)."""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import inspect
import json
import os
import re
from decimal import Decimal, Inexact, Rounded, localcontext
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, StringConstraints, field_validator, model_validator
from sqlalchemy import exists, func, select

from . import administration, models as m, opening_position, outbox, supplier_payments, supplier_payment_reversals as supplier_reversal
from .payables import paying_account
from .catalogue import stock_item_creation_on
from .common import Ctx, Refusal, audit, new_id, company_today, validate_time_zone
from .contracts import FIGURES, Amount, Contract, Input, Preview, Result, Shown, WriteContract
from .ledger import account_by_number, cash_account
from .masters import (_core_words, _distance, _near, _norm, _same_name, create_item, create_party, customer_label, customers, find_customer, find_item,
                      find_supplier, master_page, suppliers)
from .metrics import Metric, MetricResult, MetricRow, render
from .periods import Period, fiscal_year_bounds, fiscal_year_of, period_for
from .manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from .plugin_switch import LIST_PLUGINS, SWITCH_ON_PLUGIN, _check_can_enable
from .plugins import REGISTRY, Plugin, call_service, enable_plugin, enabled_plugins
from .textkey import text_key
from .profit import PROFIT
from .dimension_contracts import (ADD_DIMENSION_KIND, ADD_DIMENSION_VALUE, FREEZE_DIMENSION_VALUE, LIST_DIMENSIONS,
                                  LIST_TAGGED_LINES)
from .unpaid_bills import UNPAID_BILLS
from .setup import insert_standard_leaves, open_year


EXACT_METRICS = ("receivables", "payables")


def receivables(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> MetricResult:
    le, p, a, po = m.ledger_entry, m.party, m.account, m.posting
    q = (select(p.c.id, p.c.name, p.c.city, le.c.functional_debit, le.c.functional_credit)
         .join(a, a.c.id == le.c.account_id).join(p, p.c.id == le.c.party_id).join(po, po.c.id == le.c.posting_id)
         .where(le.c.company_id == ctx.company_id, a.c.account_type == "receivable",
                po.c.posting_date <= min(period.end, ctx.today)))
    if customer:
        q = q.where(p.c.id == find_customer(ctx, customer)["id"])
    if city:
        q = q.where(p.c.city_key == text_key(city))
    rows = ctx.conn.execute(q).all()
    basis = "submitted invoices less payments received, from the receivables ledger; drafts are not owed"
    if not rows:
        return MetricResult("receivables", "Owed to us", period, basis, None, as_of=True)
    # Sum exact minor units independently of the caller's decimal context.
    from .money import MINOR_UNITS
    places = MINOR_UNITS.get(ctx.currency, 2)
    def minor(value):
        sign, digits, exponent = value.as_tuple()
        integer = int("".join(map(str, digits)) or "0")
        shift = exponent + places
        integer = integer * 10 ** shift if shift >= 0 else integer // 10 ** -shift
        return -integer if sign else integer
    def amount(value):
        return Decimal((int(value < 0), tuple(map(int, str(abs(value)))), -places))
    by = {}
    for r in rows:
        name, balance = by.get(r.id, (r.name, 0))
        by[r.id] = (name, balance + minor(r.functional_debit) - minor(r.functional_credit))
    @dataclass
    class PartyRow(MetricRow):
        party_id: str = ""
    ordered = sorted(by.items(), key=lambda x: (-x[1][1], x[1][0], x[0]))
    out = [PartyRow(name, amount(value), "(credit in their favour)" if value < 0 else "", party_id)
           for party_id, (name, value) in ordered if value]
    total = amount(sum(value for _, value in by.values()))
    return MetricResult("receivables", "Owed to us", period, basis, total, rows=out, row_count=len(rows),
                        method="net balance per customer; credits shown, not hidden", as_of=True)


# Other reports remain planned; receivables is enabled independently.
REPORTS = "Core"


RECEIVABLES = Metric("receivables", "Owed to us",
                     "Net amount customers owe: submitted invoices minus payments, per customer.",
                     receivables, as_of=True, planned=None)


def payables(ctx: Ctx, period: Period, supplier: str | None, city: str | None) -> MetricResult:
    """Reconstruct dated supplier balances from immutable item and allocation postings."""
    if REGISTRY.metrics["payables"].planned:
        raise Refusal("Saying what you owe suppliers is not in ERPClaw yet.", "planned",
                      capability="planned.metric.payables")
    from .money import MINOR_UNITS
    from .payable_tables import supplier_payable as item, supplier_payment as payment, supplier_payment_allocation as alloc
    from .payables import BILL, DELIVERY, OPENING

    end = min(period.end, ctx.today)
    period = Period(period.start, end, period.phrase)
    party, posting = m.party, m.posting
    original = posting.alias("payable_original")
    reverse = posting.alias("payable_reverse")
    item_post = ((item.c.source_type == OPENING) & (original.c.id == item.c.posting_id)) | (
        (item.c.source_type == DELIVERY) & (original.c.voucher_type == DELIVERY) &
        (original.c.voucher_id == item.c.source_id)) | (
        (item.c.source_type == BILL) & (original.c.voucher_type == BILL) &
        (original.c.voucher_id == item.c.source_id))
    reversed_item = exists(select(reverse.c.id).where(reverse.c.company_id == ctx.company_id,
        reverse.c.reverses_posting_id == original.c.id, reverse.c.posting_date <= end))
    q = (select(item.c.id, item.c.functional_amount, party.c.id.label("supplier_id"), party.c.name)
         .join(party, (party.c.id == item.c.supplier_id) & (party.c.company_id == item.c.company_id))
         .join(original, (original.c.company_id == item.c.company_id) & item_post)
         .where(item.c.company_id == ctx.company_id, item.c.posting_date <= end, ~reversed_item))
    if supplier:
        q = q.where(party.c.id == find_supplier(ctx, supplier)["id"])
    items = ctx.conn.execute(q.limit(201)).all()
    if len(items) > 200:
        raise Refusal("There are more than 200 supplier items, so no complete balance can be stated.", "owed_items_limit")
    basis = "opening supplier items and deliveries less supplier payments"
    if not items:
        return MetricResult("payables", "Owed by us", period, basis, None, as_of=True)
    scale = MINOR_UNITS[ctx.currency]
    def minor(value):
        sign, digits, exponent = Decimal(value).as_tuple()
        n = int("".join(map(str, digits)) or "0")
        shift = exponent + scale
        if shift < 0:
            n, remainder = divmod(n, 10 ** -shift)
            if remainder:
                raise Refusal("The stored supplier amounts are inconsistent.", "owed_source")
        else:
            n *= 10 ** shift
        return -n if sign else n
    balances = {}
    for row in items:
        key = (row.supplier_id, row.name)
        balances[key] = balances.get(key, 0) + minor(row.functional_amount)
    payment_post = posting.alias("supplier_payment_original")
    payment_reverse = posting.alias("supplier_payment_reverse")
    reversed_payment = exists(select(payment_reverse.c.id).where(payment_reverse.c.company_id == ctx.company_id,
        payment_reverse.c.reverses_posting_id == payment_post.c.id, payment_reverse.c.posting_date <= end))
    payments = (select(alloc.c.payable_id, alloc.c.functional_amount)
        .join(payment, (payment.c.id == alloc.c.payment_id) & (payment.c.company_id == alloc.c.company_id))
        .join(payment_post, (payment_post.c.company_id == payment.c.company_id) &
              (payment_post.c.voucher_type == "supplier_payment") & (payment_post.c.voucher_id == payment.c.id))
        .where(alloc.c.company_id == ctx.company_id, alloc.c.payable_id.in_([r.id for r in items]),
               payment.c.posting_date <= end, ~reversed_payment))
    by_item = {r.id: (r.supplier_id, r.name) for r in items}
    for row in ctx.conn.execute(payments):
        balances[by_item[row.payable_id]] -= minor(row.functional_amount)
    def decimal(n):
        sign = 1 if n < 0 else 0
        return Decimal((sign, tuple(int(c) for c in str(abs(n))), -scale))
    ordered = sorted(balances.items(), key=lambda x: (-x[1], x[0][1], x[0][0]))
    rows = [MetricRow(name, decimal(amount), "(credit in their favour)" if amount < 0 else "", party_id)
            for (party_id, name), amount in ordered if amount]
    count = len(rows)
    if count > 5:
        chosen = rows[:5]
        if any(r.value > 0 for r in rows) and any(r.value < 0 for r in rows):
            if not any(r.value < 0 for r in chosen):
                chosen[-1] = next(r for r in rows if r.value < 0)
        rows = chosen
    return MetricResult("payables", "Owed by us", period, basis, decimal(sum(balances.values())),
                        rows=rows, row_count=len(items), as_of=True, supplier_count=count)


PAYABLES = Metric("payables", "Owed by us",
                  "Net amount we owe suppliers, per supplier.", payables,
                  as_of=True, planned=None)


class MetricPeriod(Input):
    kind: Literal["this_month", "last_month", "year", "from_to"] = Field(
        description="this_month, last_month, year or from_to.")
    year: int | None = Field(default=None, description="The year in four digits, e.g. 2025, for kind year.")
    start: dt.date | None = Field(default=None, description="The first date the figure covers, YYYY-MM-DD, for kind from_to.")
    end: dt.date | None = Field(default=None, description="The last date the figure covers, YYYY-MM-DD, for kind from_to.")


class GetMetric(Input):
    metric: str = Field(description="Which measure. One of the listed names.")
    period: MetricPeriod | Literal["this_month", "last_month"] | None = Field(default=None, description=(
        "Which dates the figure covers: kind this_month, last_month, year (with year) or from_to "
        "(with start and end). Leave empty for as of today (a balance) or the current financial year to today. "
        "Send a period only when the owner named one."))
    customer: str | None = Field(default=None, description="A customer name the figure is limited to.")
    city: str | None = Field(default=None, description="A city the figure is limited to.")
    supplier: str | None = Field(default=None, description="A supplier name the figure is limited to.")
    item: str | None = Field(default=None, description="An item name, for the stock_on_hand figure.")
    warehouse: str | None = Field(default=None, description="A warehouse name, for the stock_on_hand figure.")

    @field_validator("period", mode="before")
    @classmethod
    def _period_text(cls, value):
        """The short text form of a kind that needs no other value: "this_month" is {"kind": "this_month"}. Models
        send it, and the offered schema allows it, so the period is always a MetricPeriod after validation."""
        if value in ("this_month", "last_month"):
            return {"kind": value}
        return value


# The offered wording of a measure, where it differs from the registry's
# definition. The profit text points profit after expenses at the
# profit and loss report.
METRIC_LABELS = {
    "profit": ("gross profit (sales less the cost of goods sold); for profit after expenses, "
               "read the profit and loss report"),
}


def _metric_hook(schema: dict) -> dict:
    names = sorted(n for n, mt in REGISTRY.metrics.items() if not mt.planned)  # a planned metric is not offered
    schema["properties"]["metric"]["enum"] = names + ["other"]
    labels = (f"{n} = {METRIC_LABELS.get(n, REGISTRY.metrics[n].definition)}" for n in names)
    schema["properties"]["metric"]["description"] = (
        "Which measure: " + "; ".join(labels) + "; other = anything else the owner asked for.")
    return schema


def _metrics_taking(filter_name: str) -> list[str]:
    """Names of registered figures whose run takes a filter field. A figure's third and fourth run arguments
    are its filters (customer or supplier, then city; item_name, then warehouse_name for stock_on_hand), so the
    figures that take a filter are read from the registry, never written as a list of names."""
    found = []
    for name, mt in REGISTRY.metrics.items():
        try:
            params = list(inspect.signature(mt.run).parameters)
        except (TypeError, ValueError):
            continue
        takes = {p[:-len("_name")] if p.endswith("_name") else p for p in params[2:]}
        if filter_name in takes:
            found.append(name)
    return sorted(found)


def get_metric(ctx: Ctx, inp: GetMetric) -> Result:
    mt = REGISTRY.metrics.get(inp.metric)
    if mt is not None and REGISTRY.metric_plugin[inp.metric] not in enabled_plugins(ctx.conn):
        mt = None  # its plugin is not enabled in these books
    if mt is not None and inp.metric == "payables" and mt.planned:
        raise Refusal("Saying what you owe suppliers is not in ERPClaw yet.", "planned",
                      capability="planned.metric.payables")
    if inp.metric == "payables" and inp.city:
        raise Refusal("Saying what you owe suppliers is not in ERPClaw yet.", "planned",
                      capability="planned.metric.payables")
    if mt is None:
        known = ", ".join(sorted(x.title.lower() for x in REGISTRY.metrics.values()))
        return Result(f"ERPClaw doesn't track that measure yet, so I won't guess a number. "
                      f"Measures I can give you now: {known}. "
                      f"For a cash or bank balance use get_report with account_balances or "
                      f"balance_sheet; for net profit use get_report with profit_and_loss. "
                      f"If no report holds it, a plugin that is switched off may add it "
                      f"(list_plugins).",
                      {"known": False})
    for filter_name in ("customer", "city", "supplier", "item", "warehouse"):
        # An ignored filter reads as a filtered figure, so every filter the figure does not take (read from the
        # registry) is refused, naming the figures that take it: the payables refusal's "planned" code does not
        # fit (the door reads it as a missing action), hence one new code. Unknown measures keep the answer above.
        if getattr(inp, filter_name) is None:
            continue
        takers = _metrics_taking(filter_name)
        if inp.metric not in takers:
            if len(takers) == 1:
                message = f"The {filter_name} filter is only for the {takers[0]} figure."
            elif takers:
                message = f"The {filter_name} filter is only for these figures: {', '.join(takers)}."
            else:
                message = f"The {filter_name} filter cannot be used with the {inp.metric} figure."
            raise Refusal(message, "metric_filter_not_supported", field=filter_name)
    co = ctx.conn.execute(select(m.company.c.fiscal_year_start_month).where(
        m.company.c.id == ctx.company_id)).scalar_one()
    if inp.period is None:
        if mt.as_of:
            period = Period(ctx.today, ctx.today, "today")
        else:
            start, _ = fiscal_year_bounds(fiscal_year_of(ctx.today, co), co)
            period = Period(start, ctx.today, "this year")
    else:
        period = period_for(inp.period.kind, ctx.today, co, year=inp.period.year,
                            start=inp.period.start, end=inp.period.end)
    asked_end = None
    if mt.as_of and period.end > ctx.today:
        # A balance can only be known as of today: query and label use today, and the answer says so.
        asked_end, period = period.end, Period(period.start, ctx.today, period.phrase)
    try:
        if inp.metric == "stock_on_hand":
            res = mt.run(ctx, period, inp.item, inp.warehouse)
        else:
            res = mt.run(ctx, period, inp.supplier if inp.metric == "payables" else inp.customer, inp.city)
    except Refusal:
        raise
    scope = []
    if inp.metric == "payables" and inp.supplier:
        scope.append(inp.supplier)
    if inp.customer:
        scope.append(inp.customer)
    if inp.city:
        scope.append(f"customers in {inp.city}")
    res.asked_end = asked_end
    sh = Shown(ctx.currency)
    omitted = 0
    if inp.metric == "receivables" and len(res.rows) > 5:
        all_rows = res.rows
        chosen = all_rows[:5]
        if any(row.value < 0 for row in all_rows) and not any(row.value < 0 for row in chosen):
            chosen[-1] = next(row for row in all_rows if row.value < 0)
        if any(row.value > 0 for row in all_rows) and not any(row.value > 0 for row in chosen):
            chosen[-1] = next(row for row in all_rows if row.value > 0)
        omitted = len(all_rows) - len(chosen)
        res.rows = chosen
    if inp.metric in EXACT_METRICS:
        with localcontext() as arithmetic:
            arithmetic.prec = 40
            arithmetic.traps[Inexact] = True
            arithmetic.traps[Rounded] = True
            text, figures = render(res, sh)
    else:
        text, figures = render(res, sh)
    if omitted:
        text += "\n" + say("receivables_more", total=len(res.rows) + omitted, omitted=omitted)
    if scope:
        text = text.replace(res.title, f"{res.title} ({', '.join(scope)})", 1)
    return Result(text, {"metric": res.metric, "value": None if res.value is None else str(res.value),
                         "unit": res.unit, "row_count": res.row_count,
                         "rows": [{"name": r.label, "value": str(r.value)} for r in res.rows[:5]],
                         "from": str(period.start), "to": str(period.end),
                         **({"supplier_ids": [r.party_id for r in res.rows]} if inp.metric == "payables" else {})},
                  figures, sh.amounts)


def _run_metric(ctx: Ctx, inp: GetMetric) -> Result:
    from .contracts import figures_planned_text, planned_capability
    mt = REGISTRY.metrics.get(inp.metric)
    if mt is not None and mt.planned:
        raise Refusal(figures_planned_text(mt.planned), "planned", capability=planned_capability(REGISTRY.contracts["get_metric"]))
    return get_metric(ctx, inp)


# ---------- the owner's own books: setup and masters ----------

SETUP = "set_up_company"
# The owner-facing wording that core says itself. Core keeps it here, by key, and reads no other
# package's table.
INTENT_PATTERNS = {
    "receipt_intent_pattern": r"(?:^| )(?:receive|receiving)(?= |$)|(?:^| )record(?= |$).*(?:^| )(?:goods received|stock receipt|delivery)(?= |$)|(?:^| )(?:goods|stock) +in(?= |$)|(?:^| )into +stock(?= |$)",
    "invoice_send_intent_pattern": r"(?:^| )(?:send|email)(?= |$).*(?:^| )invoice(?= |$)|(?:^| )invoice(?= |$).*(?:^| )(?:send|email)(?= |$)",
}

TEXT = {"en": {
    "customer_count_reply": "Customer counts are not in ERPClaw yet.",
    "receivables_more": "{total} customers with balances; {omitted} not shown.",
    "metric_receivables_plain": "say what customers owe you",
    "no_records": "There are no {what}s yet.",
    "master_no_match": "No {plural} match \"{name_filter}\".",
    "master_all_one": "There is 1 {what} in all.",
    "master_all": "There are {count} {plural} in all.",
    "master_total": "Total {plural}: {count}.",
    "master_page": "{plural_capitalised}, page {page}:",
    "master_empty_page": "There are no {plural} on this page.",
    "master_name": "{name}",
    "master_item": "{name}: {price} {currency} per {unit}",
    "master_more": "Ask for page {next_page} to see more, or ask for a {what} by name.",
    "master_add": "You can add {article} {what}.",
    "planned_singular": "{name} is not in ERPClaw yet.",
    "planned_plural": "{name} are not in ERPClaw yet.",
    "none_installed_not_done": "I didn't do anything with that.",
    "none_installed_action": "If you want to {action}, say so with the details.",
    "none_installed_multiple": "If you want to do one of those, say so with the details.",
    "setup_name_missing": "What's your business called?",
    "setup_currency_missing": "Which currency do you keep your books in?",
    "currency_not_supported": "ERPClaw cannot keep books in {currency}.",
    "setup_fy_start_missing": "When does your financial year start? January, or another month?",
    "setup_time_zone_missing": "What time zone should the books use? Please confirm UTC or name another, such as America/Chicago.",
    "time_zone_unknown": "Please choose a valid time zone, such as UTC or America/Chicago.",
    "setup_date_order_missing": "How do you write dates: 03/04 for 3 April, or for 4 March?",
    "books_not_set_up": "Your books aren't set up yet.",
    "change_missing": "What would you like to change?",
    "change_title": "Change {what}",
    "change_customer_label": "Customer",
    "change_supplier_label": "Supplier",
    "change_item_label": "Item",
    "change_no_location": "no city or email on file",
    "change_none": "none",
    "change_name_warning": "Past invoices and payments will show the new name.",
    "change_email_warning": "The new email applies to future deliveries only; nothing is re-sent.",
    "change_done": "Changed {what}.",
    "customer_exists": "{name} is already a customer.",
    "customer_near": "Did you mean {name} ({city}), already a customer, or is {said} a new one?",
    "supplier_exists": "{name} is already a supplier.",
    "supplier_near": "Did you mean {name} ({city}), already a supplier, or is {said} a new one?",
    "item_unit_missing": "What unit do you sell {name} in: each, hour, meter, or another?",
    "item_price_missing": "At what price do you usually sell {name}?",
    "item_exists": "{name} is already an item.",
    "item_near": "Did you mean {name}, already an item, or is {said} a new one?",
    "payment_reversal_pointer": "To reverse this payment, ask to reverse it by its payment number.",
    "receipt_reversal_pointer": "To reverse this delivery, ask to reverse it by its delivery number.",
    "supplier_missing_for_payment": "I can't find a supplier called {name}. Add them first?",
    "service_item_not_stock": "{name} is a service item; nothing goes into stock.",
}}
LANGUAGE = "en"
SET_UP_ALREADY = "These books are already set up."
NOTHING_POSTED = "Nothing is posted."
READY = ("Your books are ready. You can add your first customer, like 'add a customer called Acme Corp, "
         "accounts@acme.example'. If your business already has money in the bank or customers who owe you, you can "
         "record your opening balances next.")
DATE_ORDER_CHOICES = (("03/04 is 3 April (day first)", "DMY"), ("03/04 is 4 March (month first)", "MDY"))
DATE_ORDER_LINE = {"DMY": "Day first: 03/04 is 3 April", "MDY": "Month first: 03/04 is 4 March"}
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
QUOTES = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}


def say(key: str, **kw) -> str:
    return TEXT[LANGUAGE][key].format(**kw)


MASTER_PAGE_SIZE = 25


class ListMasters(Input):
    name_filter: str | None = Field(default=None, min_length=1, max_length=200,
                                    description="Name or part of a name to filter the list.")
    page: int = Field(default=1, ge=1, le=1000000,
                      description="Page number requested by the owner; the first page is 1.")


def _list_masters(ctx: Ctx, inp: ListMasters, what: str) -> Result:
    plural = {"customer": "customers", "supplier": "suppliers", "item": "items"}[what]
    total, rows = master_page(ctx, what, (inp.page - 1) * MASTER_PAGE_SIZE, MASTER_PAGE_SIZE, inp.name_filter)
    lines = []
    all_total = total
    if total == 0 and inp.name_filter is not None:
        all_total, _ = master_page(ctx, what, 0, 0)
    if total == 0 and all_total:
        lines.append(say("master_no_match", plural=plural, name_filter=inp.name_filter))
        lines.append(say("master_all_one", what=what) if all_total == 1 else
                     say("master_all", count=all_total, plural=plural))
    elif total == 0:
        lines.append(say("no_records", what=what))
    elif not rows:
        lines.append(say("master_empty_page", plural=plural))
    else:
        lines.append(say("master_page", plural_capitalised=plural.capitalize(), page=inp.page))
    lines.append(say("master_total", plural=plural, count=total))
    amounts = []
    for row in rows:
        if what == "item":
            price = format(row["standard_rate"], "f")
            lines.append(say("master_item", name=row["name"], price=price, currency=ctx.currency, unit=row["unit"]))
            amounts.append(Amount("rate", row["name"], price, ctx.currency, kind="unit_price"))
        else:
            lines.append(say("master_name", name=row["name"]))
    if not all_total:
        lines.append(say("master_add", article="an" if what[0] in "aeiou" else "a", what=what))
    elif inp.page * MASTER_PAGE_SIZE < total:
        lines.append(say("master_more", next_page=inp.page + 1, what=what))
    return Result("\n".join(lines), {"count": total, "page": inp.page}, amounts=amounts)


def list_customers(ctx: Ctx, inp: ListMasters) -> Result:
    return _list_masters(ctx, inp, "customer")


def list_suppliers(ctx: Ctx, inp: ListMasters) -> Result:
    return _list_masters(ctx, inp, "supplier")


def list_items(ctx: Ctx, inp: ListMasters) -> Result:
    return _list_masters(ctx, inp, "item")


def resolution_field(kind: str, **how) -> dict:
    """How the assistant resolves a field from the owner's words (kept out of the tool schema)."""
    return {"erpclaw": {"kind": kind, **how}}


# Keep existing core declarations compatible; plugins use the public name.
_mark = resolution_field


def _unquoted(v: str | None) -> str | None:
    """A name the owner wrote inside quotation marks is the name within them."""
    if v and len(v) >= 2 and QUOTES.get(v[0]) == v[-1]:
        v = v[1:-1].strip()
    if v is not None and not v.strip():
        raise ValueError("a name must not be blank")
    return v


def _no_float(v):
    if isinstance(v, (float, bool)):
        raise ValueError("a price must be exact (text or integer), never floating point")
    return v


Price = Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                  WithJsonSchema({"type": "string"})]


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed setup or master by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


class SetUpCompany(Input):
    name: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=120, description="The business name.")
    currency: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=40, description="The 3-letter currency code for the books, e.g. EUR.")
    country: Annotated[str | None, _mark("text")] = Field(
        default=None, description="The 2-letter country code, only if the owner said it, e.g. US.")
    fiscal_year_start_month: int | None = Field(
        default=None, ge=1, le=12, description="The month the financial year starts, 1 to 12.")
    date_order: Literal["DMY", "MDY"] | None = Field(
        default=None, description="How dates are written: MDY or DMY.")
    time_zone: str | None = Field(
        default=None, max_length=64, description="The IANA time zone name for the books, e.g. UTC.")
    books_start: dt.date | None = Field(
        default=None, description="The first date the books cover, YYYY-MM-DD.")

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str | None) -> str | None:
        return _unquoted(v)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting up the books posts nothing, so it takes no date."""
        return True


def _default_time_zone() -> str:
    """The computer's zone when it can be read, else UTC. No new dependency."""
    tz = (os.environ.get("TZ") or "").strip()
    if tz:
        try:
            return validate_time_zone(tz)
        except Refusal:
            pass
    try:
        target = os.readlink("/etc/localtime")
        marker = "zoneinfo/"
        if marker in target:
            try:
                return validate_time_zone(target.split(marker, 1)[1])
            except Refusal:
                pass
    except OSError:
        pass
    return "UTC"


def _setup_currencies(ctx: Ctx) -> list[str]:
    """Every supported book currency, sorted A to Z, from the currency table."""
    return sorted(ctx.conn.execute(select(m.currency.c.code)).scalars())


def _setup_plan(ctx: Ctx, inp: SetUpCompany) -> tuple[str, str, int, str, str, dt.date, list[int], str | None]:
    """Resolve the set-up choices: missing values become defaults, then checks run. A field that was not sent
    stays None on the input; the resolved values, the years to open and the country (uppercased, or None) come
    back here for preview and commit."""
    status = ctx.conn.execute(select(m.company.c.status).where(m.company.c.id == ctx.company_id)).scalar_one()
    if status != "pending":
        raise Refusal(SET_UP_ALREADY, "books_ready")
    if not inp.name:
        raise Refusal(say("setup_name_missing"), "setup_name_missing", field="name")
    if not inp.currency:
        codes = _setup_currencies(ctx)
        currency_choices = [{"label": code, "ref": code} for code in codes]
        raise Refusal(say("setup_currency_missing"), "setup_currency_missing", field="currency",
                      options=codes, choices=currency_choices)
    code = inp.currency.strip().upper()
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == code)).first()
    if known is None:
        codes = _setup_currencies(ctx)
        currency_choices = [{"label": c, "ref": c} for c in codes]
        raise Refusal(say("currency_not_supported", currency=code), "currency_not_supported",
                      field="currency", options=codes, choices=currency_choices)
    country = None
    if inp.country is not None and inp.country.strip():
        country = inp.country.strip().upper()
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            raise Refusal("Give the country as a 2-letter code, e.g. US.", "country_bad", field="country")
    month = inp.fiscal_year_start_month if inp.fiscal_year_start_month is not None else 1
    order = inp.date_order if inp.date_order is not None else "MDY"
    zone = inp.time_zone if inp.time_zone is not None else _default_time_zone()
    zone = validate_time_zone(zone)
    setup_dates = ctx.extra.setdefault("setup_dates", {})
    if zone not in setup_dates:
        setup_dates[zone] = company_today(zone)
    today = setup_dates[zone]
    books_start = inp.books_start if inp.books_start is not None else today
    if books_start > today:
        raise Refusal("The books cannot start in the future.", "future_date", field="books_start")
    first = fiscal_year_of(books_start, month)
    last = fiscal_year_of(today, month) + 1
    years = list(range(first, last + 1))
    return inp.name, code, month, order, zone, books_start, years, country


def _year_text(start_month: int) -> str:
    """"1 April to 31 March": the year's first and last day, by month (February's last day changes with the year)."""
    last = start_month - 1 or 12
    end = "the end of February" if last == 2 else f"{calendar.monthrange(2001, last)[1]} {calendar.month_name[last]}"
    return f"1 {calendar.month_name[start_month]} to {end}"


def preview_set_up(ctx: Ctx, inp: SetUpCompany) -> Preview:
    name, code, month, order, zone, books_start, years, country = _setup_plan(ctx, inp)
    if country == "US":
        _check_can_enable(ctx.conn, "usa")
    account_count = ctx.conn.execute(select(func.count()).select_from(m.account).where(
        m.account.c.company_id == ctx.company_id)).scalar_one()
    # the card's Company line and currency are the books being set up (approvals._preview reads them from ctx)
    ctx.company_name, ctx.currency = name, code
    opened = " and ".join(f"FY {fy} ({s.day} {s:%b %Y} to {e.day} {e:%b %Y})"
                          for fy, (s, e) in ((fy, fiscal_year_bounds(fy, month)) for fy in years))
    sh = Shown(code)
    currency_name = ctx.conn.execute(select(m.currency.c.name).where(m.currency.c.code == code)).scalar_one()
    sh.line("Currency", f"{currency_name} ({code}). This can't be changed after your first posting.")
    sh.line("Country", country or "not given")
    if country == "US":
        sh.line("Chart", "US chart: about 60 accounts")
        sh.line("Tax", "Checked state rates are seeded; unchecked rates wait for a hand check")
    sh.line("Financial year", _year_text(month))
    sh.line("Years opened", f"{opened}, twelve monthly periods each. Earlier years open only when you add opening "
                            "balances.")
    sh.line("Dates", DATE_ORDER_LINE[order])
    sh.line("Time zone", zone)
    # the chart the commit will lay, not the 6 pending groups: 28 for the standard chart, about 60 for the US one
    chart_count = "about 60" if country == "US" else "28"
    sh.book(f"Your chart of accounts: {chart_count} accounts for a small business (bank, receivables, sales, cost of "
            "goods, and the rest); more are added when you need them.")
    sh.book(NOTHING_POSTED)
    if inp.fiscal_year_start_month is None:
        sh.filled("fiscal_year_start_month", str(month), "standard",
                  f"{month}: you did not send fiscal_year_start_month, and the standard value is {month}.")
    if inp.date_order is None:
        sh.filled("date_order", order, "standard",
                  f"{order}: you did not send date_order, and the standard value is {order}.")
    if inp.time_zone is None:
        sh.filled("time_zone", zone, "computer",
                  f"{zone}: you did not send time_zone, so {zone} is used.")
    if inp.books_start is None:
        sh.filled("books_start", books_start.isoformat(), "today",
                  f"{books_start.isoformat()}: you did not send books_start, so today is used.")
    sh.title("Set up your books")
    return Preview(sh.card(), _token(ctx.company_id, name, code, month, order, zone, books_start.isoformat(),
                                     *years, "account_count", account_count, "country", country or "none"))


def read_set_set_up(ctx: Ctx, inp: SetUpCompany) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_set_up(ctx: Ctx, inp: SetUpCompany, key: str) -> Result:
    """A compare-and-set on `pending`: one setup commits, a second finds the books ready and changes nothing."""
    name, code, month, order, zone, books_start, years, country = _setup_plan(ctx, inp)
    c = m.company
    done = ctx.conn.execute(c.update().where(c.c.id == ctx.company_id, c.c.status == "pending").values(
        name=name, functional_currency=code, fiscal_year_start_month=month, date_order=order, time_zone=zone, status="ready"))
    if done.rowcount != 1:
        raise Refusal(SET_UP_ALREADY, "books_ready")
    for fy in years:
        open_year(ctx.conn, ctx.company_id, fy, month)
    if country == "US":
        enable_plugin(ctx.conn, "usa")
        call_service(ctx, "core", "usa.seed_us_books", {})
    else:
        insert_standard_leaves(ctx.conn, ctx.company_id)
    audit(ctx, SETUP, "company", ctx.company_id, detail={"name": name, "currency": code, "fiscal_year_start_month": month,
                                                          "date_order": order, "time_zone": zone, "fiscal_years": years,
                                                          "books_start": books_start.isoformat(),
                                                          "country": country})
    return Result(READY, {"name": name})


class AddCustomer(Input):
    name: Annotated[str, _mark("text")] = Field(
        min_length=1, max_length=200, description="The customer's name.")
    email: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=200, description="The customer's email address.")
    city: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=100, description="The customer's city.")
    new_customer: bool | None = Field(
        default=None, description="True adds as a new customer when a similar name exists; false refuses if one exists.")

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str | None) -> str | None:
        return _unquoted(v)

    @field_validator("email")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        if v is not None and not EMAIL.match(v):
            raise ValueError("an email address is like name@example.com")
        return v

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding a customer posts nothing, so it takes no date."""
        return True


def _customer_plan(ctx: Ctx, inp: AddCustomer) -> dict | None:
    """An exact duplicate (the same name once normalised) refused; a near one is shown on the card. Returns the near
    customer, if any."""
    rows = customers(ctx)
    same = [r for r in rows if _same_name(inp.name, r["name"], False)]
    if same:
        raise Refusal(say("customer_exists", name=same[0]["name"]), "customer_exists")
    near = _near(rows, inp.name)
    if not near:
        return None
    r = near[0]
    if inp.new_customer is False:
        raise Refusal(say("customer_exists", name=r["name"]), "customer_exists")
    return r


def preview_add_customer(ctx: Ctx, inp: AddCustomer) -> Preview:
    near = _customer_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Name", inp.name)
    sh.line("Email", inp.email or "none given")
    sh.line("City", inp.city or "none given")
    if near is not None:
        sh.warning(f"{near['name']} is already a customer; this adds {inp.name} as another one.")
    sh.book(NOTHING_POSTED)
    sh.title("Add a customer")
    return Preview(sh.card(), _token(inp.name, inp.email, inp.city, near and near["id"]))


def read_set_add_customer(ctx: Ctx, inp: AddCustomer) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_add_customer(ctx: Ctx, inp: AddCustomer, key: str) -> Result:
    _customer_plan(ctx, inp)
    pid = create_party(ctx, "customer", inp.name, inp.email, inp.city)
    audit(ctx, "add_customer", "party", pid, detail={"name": inp.name, "email": inp.email, "city": inp.city})
    return Result(f"Added {inp.name} as a customer.", {"name": inp.name})


class AddSupplier(Input):
    name: Annotated[str, _mark("text")] = Field(
        min_length=1, max_length=200, description="The supplier's name.")
    email: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=200, description="The supplier's email address.")
    city: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=100, description="The supplier's city.")
    new_supplier: bool | None = Field(
        default=None, description="True adds as a new supplier when a similar name exists; false refuses if one exists.")

    @model_validator(mode="before")
    @classmethod
    def _required_name(cls, data):
        if isinstance(data, dict):
            name = data.get("name")
            if isinstance(name, str):
                name = name.strip()
                if len(name) >= 2 and QUOTES.get(name[0]) == name[-1]:
                    name = name[1:-1].strip()
            if name is None or name == "":
                raise Refusal("Which supplier?", "supplier_missing")
        return data

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str) -> str:
        return _unquoted(v)

    @field_validator("email")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        return AddCustomer._address(v)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding a supplier posts nothing, so it takes no date."""
        return True


def _supplier_plan(ctx: Ctx, inp: AddSupplier) -> dict | None:
    """Refuse an exact duplicate; a near name is shown on the card."""
    rows = suppliers(ctx)
    same = [r for r in rows if _same_name(inp.name, r["name"], False)]
    if same:
        raise Refusal(say("supplier_exists", name=same[0]["name"]), "supplier_exists")
    near = _near(rows, inp.name)
    if not near:
        return None
    r = near[0]
    if inp.new_supplier is False:
        raise Refusal(say("supplier_exists", name=r["name"]), "supplier_exists")
    return r


def preview_add_supplier(ctx: Ctx, inp: AddSupplier) -> Preview:
    near = _supplier_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Name", inp.name)
    sh.line("Email", inp.email or "none given")
    sh.line("City", inp.city or "none given")
    if near is not None:
        sh.warning(f"{near['name']} is already a supplier; this adds {inp.name} as another one.")
    sh.book("Nothing in the books changes.")
    sh.title("Add a supplier")
    return Preview(sh.card(), _token(inp.name, inp.email, inp.city, near and near["id"]))


def read_set_add_supplier(ctx: Ctx, inp: AddSupplier) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_add_supplier(ctx: Ctx, inp: AddSupplier, key: str) -> Result:
    _supplier_plan(ctx, inp)
    pid = create_party(ctx, "supplier", inp.name, inp.email, inp.city)
    audit(ctx, "add_supplier", "party", pid, detail={"name": inp.name, "email": inp.email, "city": inp.city})
    return Result(f"Added {inp.name} as a supplier.", {"name": inp.name})


class SetCompanyProfile(Input):
    """The company's own address and contact for the documents: every
    field left out keeps its stored value, so the card shows the profile the
    books will hold."""
    address_line1: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=200, description="The first line of the company's address.")
    address_line2: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=200, description="The second line of the company's address.")
    city: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=100, description="The company's city.")
    postcode: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=20, description="The company's postcode.")
    country: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1,
        description="The 2-letter country code, e.g. US. The invoice PDF is US Letter for US, A4 elsewhere.")
    email: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=200, description="The company's email address.")
    phone: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=40, description="The company's phone number.")
    tax_number: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=60, description="The company's tax number.")

    @field_validator("email")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        if v is not None and not EMAIL.match(v):
            raise ValueError("an email address is like name@example.com")
        return v

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting the company profile posts nothing, so it takes no date."""
        return True


PROFILE_COLUMNS = ("address_line1", "address_line2", "city", "postcode", "country", "email", "phone",
                   "tax_number")


def _profile_plan(ctx: Ctx, inp: SetCompanyProfile) -> dict:
    """The profile the books will hold: each sent field stripped (the country
    uppercased to its 2-letter code, as at setup), each missing field kept."""
    current = dict(ctx.conn.execute(select(m.company).where(
        m.company.c.id == ctx.company_id)).mappings().one())
    resolved = {column: current[column] for column in PROFILE_COLUMNS}
    for column in PROFILE_COLUMNS:
        sent = getattr(inp, column)
        if sent is None:
            continue
        sent = sent.strip()
        if not sent:
            raise Refusal(f"The company {column.replace('_', ' ')} must not be blank.",
                          "invalid_field", field=column)
        resolved[column] = sent
    if resolved["country"] is not None:
        country = resolved["country"].strip().upper()
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            raise Refusal("Give the country as a 2-letter code, e.g. US.", "country_bad", field="country")
        resolved["country"] = country
    return resolved


def preview_company_profile(ctx: Ctx, inp: SetCompanyProfile) -> Preview:
    resolved = _profile_plan(ctx, inp)
    sh = Shown(ctx.currency)
    address = "; ".join(part for part in (resolved["address_line1"], resolved["address_line2"]) if part)
    sh.line("Address", address or "not given")
    sh.line("City", resolved["city"] or "not given")
    sh.line("Postcode", resolved["postcode"] or "not given")
    sh.line("Country", resolved["country"] or "not given")
    sh.line("Email", resolved["email"] or "not given")
    sh.line("Phone", resolved["phone"] or "not given")
    sh.line("Tax number", resolved["tax_number"] or "not given")
    sh.book(NOTHING_POSTED)
    sh.title("Set the company profile")
    return Preview(sh.card(), _token(ctx.company_id, *(resolved[column] for column in PROFILE_COLUMNS)))


def read_set_company_profile(ctx: Ctx, inp: SetCompanyProfile) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_company_profile(ctx: Ctx, inp: SetCompanyProfile, key: str) -> Result:
    resolved = _profile_plan(ctx, inp)
    c = m.company
    ctx.conn.execute(c.update().where(c.c.id == ctx.company_id).values(
        address_line1=resolved["address_line1"], address_line2=resolved["address_line2"],
        city=resolved["city"], postcode=resolved["postcode"], country=resolved["country"],
        email=resolved["email"], phone=resolved["phone"], tax_number=resolved["tax_number"]))
    audit(ctx, "set_company_profile", "company", ctx.company_id, detail=dict(resolved))
    return Result(f"Saved the company profile of {ctx.company_name}.", {"name": ctx.company_name})



class ChangeParty(Input):
    name: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=200,
        description="The new name, if changed.")
    email: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=200,
        description="The new email, if changed.")
    city: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=100,
        description="The new city, if changed.")

    @field_validator("name")
    @classmethod
    def _name(cls, value):
        return _unquoted(value) if value is not None else None

    @field_validator("email")
    @classmethod
    def _email(cls, value):
        return AddCustomer._address(value)

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ChangeCustomer(ChangeParty):
    customer: Annotated[str, _mark("text")] = Field(min_length=1, max_length=200,
        description="The name of the customer to change.")
    new_customer: bool | None = Field(
        default=None, description="True renames to a new customer when a similar name exists; false refuses if one exists.")


class ChangeSupplier(ChangeParty):
    supplier: Annotated[str, _mark("text")] = Field(min_length=1, max_length=200,
        description="The name of the supplier to change.")
    new_supplier: bool | None = Field(
        default=None, description="True renames to a new supplier when a similar name exists; false refuses if one exists.")


class ChangeItem(Input):
    item: Annotated[str, _mark("text")] = Field(min_length=1, max_length=200,
        description="The name of the item to change.")
    name: Annotated[str, _mark("text")] = Field(min_length=1, max_length=200,
        description="The new name.")
    new_item: bool | None = Field(
        default=None, description="True renames to a new item when a similar name exists; false refuses if one exists.")

    @field_validator("name")
    @classmethod
    def _name(cls, value):
        return _unquoted(value)

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _change_plan(ctx, inp, what):
    row = {"customer": find_customer, "supplier": find_supplier, "item": find_item}[what](ctx, getattr(inp, what))
    fields = ("name",) if what == "item" else ("name", "email", "city")
    changes = {field: getattr(inp, field) for field in fields
               if getattr(inp, field) is not None and getattr(inp, field) != row[field]}
    if not any(getattr(inp, field) is not None for field in fields):
        raise Refusal(say("change_missing"), "change_missing")
    near_record = None
    if "name" in changes:
        rows = (customers(ctx) if what == "customer" else suppliers(ctx) if what == "supplier" else
                [dict(r) for r in ctx.conn.execute(select(m.item).where(
                    m.item.c.company_id == ctx.company_id)).mappings()])
        rows = [r for r in rows if r["id"] != row["id"]]
        plural = what == "item"
        same = [r for r in rows if _same_name(inp.name, r["name"], plural)]
        if same:
            raise Refusal(say(what + "_exists", name=same[0]["name"]), what + "_exists")
        near = _near(rows, inp.name, plural=plural)
        if near:
            r = near[0]
            answer = getattr(inp, "new_" + what)
            if answer is False:
                raise Refusal(say(what + "_exists", name=r["name"]), what + "_exists")
            near_record = r
    return row, changes, near_record


def _preview_change(ctx, inp, what):
    row, changes, near = _change_plan(ctx, inp, what)
    sh = Shown(ctx.currency)
    sh.title(say("change_title", what=what))
    label = row["name"]
    if what == "customer":
        label = customer_label(ctx, row)
    elif what == "supplier":
        words, name = _core_words(row["name"]), _norm(row["name"])
        if any(other["id"] != row["id"] and
               (words & _core_words(other["name"]) or _distance(name, _norm(other["name"])) <= 2)
               for other in suppliers(ctx)):
            location = row.get("city") or row.get("email") or say("change_no_location")
            label = f"{label} ({location})"
    sh.line(say("change_" + what + "_label"), label)
    for field, value in changes.items():
        sh.line(field.title(), f"{row[field] or say('change_none')} → {value}")
    if "name" in changes and what != "item":
        sh.warning(say("change_name_warning"))
    if "email" in changes:
        sh.warning(say("change_email_warning"))
    if near is not None:
        article = "an" if what == "item" else "a"
        sh.warning(f"{near['name']} is already {article} {what}; this renames {row['name']} to {inp.name} as another one.")
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), _token(row["id"], json.dumps(changes, sort_keys=True),
                                     *(row[field] for field in changes)))


def _read_set_change(ctx, inp, what):
    row, _, _ = _change_plan(ctx, inp, what)
    return [("item" if what == "item" else "party", row["id"])]


def _commit_change(ctx, inp, key, what):
    row, changes, _ = _change_plan(ctx, inp, what)
    if what == "item":
        if changes:
            ctx.conn.execute(m.item.update().where(m.item.c.company_id == ctx.company_id,
                m.item.c.id == row["id"]).values(name=changes["name"]))
        table = "item"
    else:
        values = dict(changes)
        if "city" in values:
            values["city_key"] = text_key(values["city"])
        if values:
            ctx.conn.execute(m.party.update().where(m.party.c.company_id == ctx.company_id,
                m.party.c.id == row["id"]).values(name=values.get("name", row["name"]), email=values.get("email", row["email"]),
                         city=values.get("city", row["city"]), city_key=values.get("city_key", row["city_key"])))
        table = "party"
    detail = {field: {"old": row[field], "new": value} for field, value in changes.items()}
    if "city" in changes:
        detail["city_key"] = {"old": row["city_key"], "new": text_key(changes["city"])}
    audit(ctx, "change_" + what, table, row["id"], detail=detail)
    return Result(say("change_done", what=what), {"name": changes.get("name", row["name"])})


# These three are offered to the model only when the owner's words name a change.
OFFERED_WHEN_NAMED = frozenset({"change_customer", "change_supplier", "change_item"})


def _change_contract(what, model):
    return WriteContract("change_" + what, "core", "write",
        f"Change the {what}.", model,
        preview=lambda ctx, inp: _preview_change(ctx, inp, what),
        commit=lambda ctx, inp, key: _commit_change(ctx, inp, key, what),
        read_set=lambda ctx, inp: _read_set_change(ctx, inp, what), find_by_operation_key=_committed,
        plain=f"change {what}s",
        planned_name=f"changing a {what}", moves_money=False,
        no_date_reason={"en": f"changing a {what} posts nothing."})


class AddCashAccount(Input):
    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding an account posts nothing, so it takes no date."""
        return True


def _cash_account_plan(ctx: Ctx, inp: AddCashAccount) -> tuple[str, dict]:
    try:
        existing = cash_account(ctx)
    except Refusal as r:
        if r.code != "no_cash_account":
            raise
    else:
        raise Refusal(f"{existing['number']} {existing['name']} already exists.", "cash_account_exists")
    used = set(ctx.conn.execute(select(m.account.c.number).where(
        m.account.c.company_id == ctx.company_id)).scalars())
    number = 1110
    while str(number) in used:
        number += 10
    return str(number), account_by_number(ctx, "1000")


def preview_add_cash_account(ctx: Ctx, inp: AddCashAccount) -> Preview:
    number, parent = _cash_account_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Account", f"{number} Cash on Hand (cash you hold)")
    sh.line("Parent", "1000 Assets")
    sh.book("Nothing in the books changes; this only adds the place the money will be paid from.")
    sh.title("Add Cash on Hand")
    return Preview(sh.card(), _token(number, parent["id"]))


def read_set_add_cash_account(ctx: Ctx, inp: AddCashAccount) -> list[tuple[str, str]]:
    # The whole company chart supplies both the occupied numbers and the possible cash names, including inserts.
    return [("company", ctx.company_id)] + [("account", aid) for aid in ctx.conn.execute(
        select(m.account.c.id).where(m.account.c.company_id == ctx.company_id)).scalars()]


def commit_add_cash_account(ctx: Ctx, inp: AddCashAccount, key: str) -> Result:
    number, parent = _cash_account_plan(ctx, inp)
    aid = new_id()
    ctx.conn.execute(m.account.insert().values(
        id=aid, company_id=ctx.company_id, number=number, name="Cash on Hand", root_type="asset",
        account_type="bank", parent_id=parent["id"], normal_side="debit", is_group=False, frozen=False))
    detail = {"name": "Cash on Hand", "number": number}
    audit(ctx, "add_cash_account", "account", aid, detail=detail)
    return Result(f"Added {number} Cash on Hand.", detail)


def _price_question(ctx: Ctx, args: dict) -> tuple[str, list[str]]:
    return say("item_price_missing", name=args.get("name") or "it"), []


class AddItem(Input):
    name: Annotated[str, _mark("text")] = Field(
        min_length=1, max_length=200, description="The item's name.")
    unit: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=20,
        description="The unit it is sold in, e.g. each, hour, meter.")
    price: Annotated[Price | None, _mark("figure", ask=_price_question)] = Field(
        default=None, description="The selling price as exact decimal text, e.g. 25.00.")
    kind: Literal["service", "stock"] | None = Field(
        default=None, description="service or stock.")
    valuation_method: Literal["fifo", "moving_average"] | None = Field(
        default=None, description="fifo or moving_average, required for stock.")
    warehouse: str | None = Field(
        default=None, max_length=200, description="The warehouse name as stored.")
    inventory_account: str | None = Field(
        default=None, max_length=20, description="The inventory account number.")
    new_item: bool | None = Field(
        default=None, description="True adds as a new item when a similar name exists; false refuses if one exists.")

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str | None) -> str | None:
        return _unquoted(v)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding an item posts nothing, so it takes no date."""
        return True


def _item_kind_unit(inp: AddItem) -> tuple[str, str]:
    """The resolved kind and unit: missing values become their standard defaults. The input stays None when not
    sent; the preview and the commit both call this."""
    kind = inp.kind if inp.kind is not None else "service"
    unit = inp.unit if inp.unit is not None else "each"
    return kind, unit


def _item_plan(ctx: Ctx, inp: AddItem) -> dict | None:
    """An exact duplicate refused; a near name is shown on the card. Missing kind and unit default."""
    rows = [dict(r) for r in ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id)).mappings()]
    same = [r for r in rows if _same_name(inp.name, r["name"], True)]
    if same:
        raise Refusal(say("item_exists", name=same[0]["name"]), "item_exists")
    near = (_near(rows, inp.name, plural=True) or [None])[0]
    if near is not None and inp.new_item is False:
        raise Refusal(say("item_exists", name=near["name"]), "item_exists")
    kind, _unit = _item_kind_unit(inp)
    if kind == "service" and any(v is not None for v in
                                 (inp.valuation_method, inp.warehouse, inp.inventory_account)):
        raise Refusal("A valuation method and warehouse apply only to goods kept in stock.",
                      "stock_fields_for_service")
    if inp.price is None:
        raise Refusal(say("item_price_missing", name=inp.name), "item_price_missing", field="price")
    return near


def _stock_setup_call(ctx: Ctx, name: str, args: dict) -> dict:
    """Stock owns its tables and authority; core consumes only its declared setup services."""
    try:
        return call_service(ctx, "core", "stock." + name, args)
    except Refusal as rf:
        if rf.code == "plugin_not_enabled":
            raise Refusal("Keeping stock isn't switched on in these books.", rf.code) from None
        if name == "preview_create_warehouse" and rf.code == "account_ambiguous":
            # Stock's refs are account numbers. Bind the consumer field, then
            # resolve its number to a company-scoped core id before the next call.
            data = {**rf.data, "field": "inventory_account"}
            raise Refusal(rf.message, rf.code, rf.options, rf.capability, **data) from None
        raise


def _item_stock_plan(ctx: Ctx, inp: AddItem) -> dict | None:
    kind, _unit = _item_kind_unit(inp)
    if kind != "stock":
        return None
    warehouses = _stock_setup_call(ctx, "list_warehouses", {})["warehouses"]
    if inp.valuation_method is None:
        raise Refusal("How should these goods be valued? FIFO uses the oldest stock's cost first; moving average "
                      "uses the average cost of the stock on hand.", "valuation_method_missing",
                      options=["FIFO", "Moving average"], field="valuation_method",
                      choices=[{"label": "FIFO", "ref": "fifo"},
                               {"label": "Moving average", "ref": "moving_average"}])
    chosen = None
    if inp.warehouse is not None:
        chosen = next((row for row in warehouses if _norm(row["name"]) == _norm(inp.warehouse)), None)
        if chosen is None and (warehouses or _norm(inp.warehouse) != _norm("Main Warehouse")):
            choices = [{"label": row["name"], "ref": row["name"]} for row in warehouses] or [
                {"label": "Create Main Warehouse", "ref": "Main Warehouse"}]
            raise Refusal("Which warehouse should this item use?", "warehouse_unknown",
                          options=[c["label"] for c in choices], field="warehouse", choices=choices)
    elif len(warehouses) == 1:
        chosen = warehouses[0]
    elif len(warehouses) > 1:
        choices = [{"label": row["name"], "ref": row["name"]} for row in warehouses]
        raise Refusal("Which warehouse should this item use?", "warehouse_ambiguous",
                      options=[c["label"] for c in choices], field="warehouse", choices=choices)
    create = None
    read_set = []
    if chosen is None:
        args = {"name": "Main Warehouse", "company_default": True}
        if inp.inventory_account is not None:
            account = ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id,
                m.account.c.number == inp.inventory_account)).mappings().first()
            if account is None:
                # Reuse the producer's current account choices. Even if just one
                # remains, ask it explicitly rather than replacing the stale choice.
                available = _stock_setup_call(ctx, "preview_create_warehouse", args)["account"]
                label = f"{available['number']} {available['name']}"
                raise Refusal("Choose an inventory account from these books.", "account_unknown",
                              options=[label], field="inventory_account",
                              choices=[{"label": label, "ref": available["number"]}])
            args["account"] = account["id"]
        create = _stock_setup_call(ctx, "preview_create_warehouse", args)
        read_set.extend(create["read_set"])
    elif inp.inventory_account is not None:
        raise Refusal("An existing warehouse already has its inventory account.", "warehouse_account_fixed")
    stock_args = {"method": inp.valuation_method}
    if chosen is not None:
        stock_args["default_warehouse"] = chosen["warehouse"]
    checked = _stock_setup_call(ctx, "preview_make_stock_item", stock_args)
    read_set.extend(checked["read_set"])
    return {"warehouse": chosen, "create": create, "method": checked["method"], "read_set": read_set}


def preview_add_item(ctx: Ctx, inp: AddItem) -> Preview:
    near = _item_plan(ctx, inp)
    stock = _item_stock_plan(ctx, inp)
    kind, unit = _item_kind_unit(inp)
    sh = Shown(ctx.currency)
    sh.line("Item", inp.name)
    sh.line("Kind", "goods kept in stock" if stock else "a service, not kept in stock")
    sh.line("Unit", unit)
    sh.line("Selling price", f"{sh.unit_price(inp.price)} {ctx.currency} per {unit}")
    if stock:
        sh.line("Valuation method", "FIFO" if stock["method"] == "fifo" else "Moving average")
        if stock["create"]:
            new = stock["create"]
            sh.line("Warehouse", f"Create {new['name']} as the company's default warehouse")
            sh.line("Inventory account", f"{new['account']['number']} {new['account']['name']}")
        else:
            sh.line("Warehouse", stock["warehouse"]["name"])
        sh.book("Stock: none yet. Receive or count stock to add some.")
    if near is not None:
        sh.warning(f"{near['name']} is already an item; this adds {inp.name} as another one.")
    if inp.unit is None:
        sh.filled("unit", unit, "standard",
                  f"{unit}: you did not send unit, and the standard value is {unit}.")
    if inp.kind is None:
        sh.filled("kind", kind, "standard",
                  f"{kind}: you did not send kind, and the standard value is {kind}.")
    if stock is not None and inp.warehouse is None:
        name = stock["create"]["name"] if stock["create"] else stock["warehouse"]["name"]
        sh.filled("warehouse", name, "only_one",
                  f"{name}: you did not name a warehouse, and it is the only one.")
    sh.book(NOTHING_POSTED)
    sh.title("Add an item")
    return Preview(sh.card(), _token(inp.name, unit, inp.price, near and near["id"], kind,
                                    json.dumps(stock, sort_keys=True)))


def read_set_add_item(ctx: Ctx, inp: AddItem) -> list[tuple[str, str]]:
    stock = _item_stock_plan(ctx, inp)
    return [("company", ctx.company_id)] + ([tuple(row) for row in stock["read_set"]] if stock else [])


def commit_add_item(ctx: Ctx, inp: AddItem, key: str) -> Result:
    _item_plan(ctx, inp)
    stock = _item_stock_plan(ctx, inp)  # approval already recomputed the same plan/token under the company lock
    kind, unit = _item_kind_unit(inp)
    iid = create_item(ctx, inp.name, inp.price, unit)
    if stock:
        if stock["create"]:
            new = stock["create"]
            warehouse = _stock_setup_call(ctx, "create_warehouse", {
                "name": new["name"], "account": new["account"]["account"],
                "company_default": new["company_default"]})["warehouse"]
        else:
            warehouse = stock["warehouse"]["warehouse"]
        _stock_setup_call(ctx, "make_stock_item", {
            "item": iid, "method": stock["method"], "default_warehouse": warehouse})
    audit(ctx, "add_item", "item", iid, detail={"name": inp.name, "unit": unit, "price": str(inp.price),
                                              "kind": kind})
    suffix = " Stock: none yet. Receive or count stock to add some." if stock else ""
    sh = Shown(ctx.currency)
    price = sh.unit_price(inp.price, "rate", inp.name)
    return Result(f"I added {inp.name} at {price} {ctx.currency} per {unit}." + suffix,
                  {"name": inp.name}, figures=[price], amounts=sh.amounts)


def _supplier_payment_number(ctx: Ctx, said: str) -> str:
    from .payable_tables import supplier_payment

    return _reversal_document(ctx, supplier_payment, said, "payment")["number"]


class ReverseSupplierPaymentInput(Input):
    payment: Annotated[str, _mark("document", what="payment", prefix="SPAY", nouns=("payment",),
                                  resolve=_supplier_payment_number)] = Field(min_length=1, max_length=40,
                         description="The supplier payment number, or its trailing digits.")
    date: Annotated[dt.date | None, _mark("date", presence="optional")] = Field(
        default=None, description="The reversal date, YYYY-MM-DD.")
    reason: Annotated[str | None, StringConstraints(strip_whitespace=False),
                      _mark("text", presence="optional")] = Field(
        default=None, description="The reason, at most 140 characters; stored as audit text.")


def reversal_document(ctx: Ctx, table, said: str, kind: str, *conditions) -> dict:
    """Resolve a company document by its exact number or a unique numeric suffix, never by id."""
    query = select(table).where(table.c.company_id == ctx.company_id, *conditions)
    # commit_payment and commit_goods_received issue SPAY/GR via next_number:
    # an uppercase prefix, integer fiscal year and zero-padded sequence. Only
    # the owner's input needs normalising; compare the stored number unchanged.
    number = said.upper()
    exact = ctx.conn.execute(query.where(table.c.number == number)).mappings().first()
    if exact is not None:
        return dict(exact)
    matches = []
    if number.isascii() and number.isdigit():
        matches = list(ctx.conn.execute(query.where(table.c.number.endswith(f"-{int(number):05d}"))
                                       .order_by(table.c.number)).mappings())
    if len(matches) == 1:
        return dict(matches[0])
    if matches:
        options = [row["number"] for row in matches]
        raise Refusal(f"More than one {kind} ends in {said}: {', '.join(options)}. Which one?",
                      f"{kind}_ambiguous", options=options, field=kind,
                      choices=[{"label": n, "ref": {kind: n}} for n in options])
    raise Refusal(f"There is no such {kind} in these books.", f"{kind}_unknown")


# Existing core callers retain the same resolver; plugins use its public name.
_reversal_document = reversal_document


def _supplier_reversal_request(ctx: Ctx, inp: ReverseSupplierPaymentInput):
    from .payable_tables import supplier_payment

    pay = _reversal_document(ctx, supplier_payment, inp.payment, "payment")
    filled = []
    if inp.date is None:
        iso = ctx.today.isoformat()
        filled.append({"field": "date", "value": iso, "why": "today",
                       "text": f"{iso}: you did not send date, so today is used."})
    return supplier_reversal.ReverseSupplierPayment(pay["id"], inp.date or ctx.today, inp.reason, tuple(filled))


def preview_supplier_reversal(ctx: Ctx, inp: ReverseSupplierPaymentInput) -> Preview:
    return supplier_reversal.preview_reversal(ctx, _supplier_reversal_request(ctx, inp))


def read_set_supplier_reversal(ctx: Ctx, inp: ReverseSupplierPaymentInput):
    return supplier_reversal.reversal_read_set(ctx, _supplier_reversal_request(ctx, inp))


def commit_supplier_reversal(ctx: Ctx, inp: ReverseSupplierPaymentInput, key: str) -> Result:
    supplier_reversal._approval(ctx, key)
    return supplier_reversal.commit_reversal(ctx, _supplier_reversal_request(ctx, inp), key)


class ResendMessage(Input):
    message: str = Field(min_length=1, max_length=36,
                         description="The stored message reference from the delivery being sent again.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _resend_message(ctx: Ctx, inp: ResendMessage) -> dict:
    if outbox.PLANNED:
        from .contracts import planned_text

        raise Refusal(planned_text("sending a message again", outbox.PLANNED), "planned",
                      capability="planned.messaging")
    row = ctx.conn.execute(select(m.outbox).where(
        m.outbox.c.id == inp.message, m.outbox.c.company_id == ctx.company_id)).mappings().first()
    if row is None:
        raise Refusal("There is no such message.", "no_message")
    if row["status"] not in ("unknown", "failed"):
        raise Refusal("Only a message whose sending is unknown, or that failed, can be sent again.", "not_resendable")
    return dict(row)


def preview_resend_message(ctx: Ctx, inp: ResendMessage) -> Preview:
    row = _resend_message(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Send this message again")
    sh.line("To", row["recipient"])
    sh.line("Subject", row["subject"])
    sh.line("From address", row["from_address"] or "Not recorded")
    sh.line("From name", row["from_name"] or "Not set")
    sh.line("Reply-To", row["reply_to"] or "Not set")
    sh.line("Message-ID", row["message_id"] or "Not recorded")
    sh.line("Status", outbox.owner_text(row))
    if row["status"] == "unknown":
        sh.warning("Sending again may mean the recipient gets this message twice.")
    sh.book("The same message will be queued again. Nothing is posted to your books.")
    return Preview(sh.card(), _token(json.dumps(row, sort_keys=True, default=str)))


def read_set_resend_message(ctx: Ctx, inp: ResendMessage) -> list[tuple[str, str]]:
    return [("outbox", _resend_message(ctx, inp)["id"])]


def commit_resend_message(ctx: Ctx, inp: ResendMessage, key: str) -> Result:
    from . import approvals, principals

    aid = approvals.committing(ctx)
    card = ctx.conn.execute(select(m.approval).where(
        m.approval.c.id == aid, m.approval.c.company_id == ctx.company_id,
        m.approval.c.contract == "resend_message", m.approval.c.operation_key == key,
        m.approval.c.status == "consumed",
    )).mappings().first() if aid else None
    if card is None or json.loads(card["args_json"]) != inp.model_dump(mode="json"):
        raise Refusal("Sending again needs an approved message card.", "not_approved")
    # The approval path already holds the principals' locks and requires approve/post.
    # Actor text and a helper's grants cannot stand in for the owner's decision.
    owner = principals.owner(ctx.conn)
    if owner["disabled"] or card["principal_id"] != owner["id"] or card["approved_by"] != owner["id"]:
        raise Refusal("Only the owner may send a message again.", "forbidden")
    outbox.send_again(ctx, inp.message)
    # Approval stores this outcome in the same transaction as send_again's update.
    return Result("The message is queued to send again.", {"message": inp.message, "status": "queued"})


def find_resend_message(ctx: Ctx, key: str) -> Result | None:
    outcome, card = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(card, card.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        card.c.contract == "resend_message")).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}))


def _plain_payment_amount(value):
    from .money import PLAIN

    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("The amount must be an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("The amount must be an exact plain number.")
    return value


def _upper_currency(value):
    return value.upper() if isinstance(value, str) else value


class PaySupplierInput(Input):
    supplier: Annotated[str, _mark("supplier")] = Field(max_length=200,
        description="The supplier's name as stored.")
    amount: Annotated[Decimal, BeforeValidator(_plain_payment_amount), WithJsonSchema({"type": "string"}),
                      _mark("figure")] = Field(
        description="The amount to pay as exact decimal text, e.g. 100.00.")
    date: Annotated[dt.date | None, _mark("date", presence="optional")] = Field(
        default=None, description="The payment date, YYYY-MM-DD.")
    pay_from: Annotated[str | None, _mark("account", outgoing=True)] = Field(
        default=None, max_length=200, description="The bank account to pay from, e.g. 1100 Bank.")
    currency: Annotated[str | None, BeforeValidator(_upper_currency)] = Field(
        default=None, max_length=16, description="The payment currency. It must match the bills.")
    rate: str | None = Field(default=None, max_length=40,
                             description="Custom rate for this payment only.")


def _supplier_payment_request(ctx: Ctx, inp: PaySupplierInput) -> supplier_payments.PaySupplier:
    try:
        supplier = find_supplier(ctx, inp.supplier)
    except Refusal as refusal:
        if refusal.code == "supplier_unknown" and not refusal.options:
            raise Refusal(say("supplier_missing_for_payment", name=inp.supplier), "supplier_unknown") from None
        raise
    bank = paying_account(ctx, inp.pay_from, use_default=True)
    filled = []
    if inp.date is None:
        iso = ctx.today.isoformat()
        filled.append({"field": "date", "value": iso, "why": "today",
                       "text": f"{iso}: you did not send date, so today is used."})
    if inp.pay_from is None:
        label = f"{bank['number']} {bank['name']}"
        if "Detail" in bank:
            filled.append({"field": "pay_from", "value": label, "why": "default_account",
                           "text": f"{label}: you did not name an account, and it is the default bank account."})
        else:
            filled.append({"field": "pay_from", "value": label, "why": "only_one",
                           "text": f"{label}: you did not name an account, and it is the only bank account."})
    elif "Read_as" in bank:
        label = f"{bank['number']} {bank['name']}"
        filled.append({"field": "pay_from", "value": label, "why": "read_as", "text": bank["Read_as"]})
    return supplier_payments.PaySupplier(supplier["id"], bank["id"], inp.amount, inp.date or ctx.today,
                                         tuple(filled), inp.currency, inp.rate)


def preview_pay_supplier(ctx: Ctx, inp: PaySupplierInput) -> Preview:
    return supplier_payments.preview_payment(ctx, _supplier_payment_request(ctx, inp))


def read_set_pay_supplier(ctx: Ctx, inp: PaySupplierInput):
    # The payment's own commit rechecks its read set from the supplier plan
    # alone; the default is bound through the card's filled_in (its why), so a
    # flipped default still makes the card stale without an extra row here.
    return supplier_payments.payment_read_set(ctx, _supplier_payment_request(ctx, inp))


def commit_pay_supplier(ctx: Ctx, inp: PaySupplierInput, key: str) -> Result:
    return supplier_payments.commit_supplier_payment_card_effect(ctx, _supplier_payment_request(ctx, inp), key)


class ConsentHostedModel(Input):
    profile_name: str
    provider: str
    model_id: str
    endpoint_host: str
    route_digest: str | None = None  # the engine computes it from the route fields; a sent one must equal it
    route_version: str
    retention_version: str
    wording_version: str

    @model_validator(mode="after")
    def _engine_route_digest(self) -> "ConsentHostedModel":
        from .hosted_consent import route_fields

        computed = route_fields(self.profile_name, self.provider, self.model_id, self.endpoint_host,
                                route_version=self.route_version, retention_version=self.retention_version,
                                wording_version=self.wording_version)["route_digest"]
        if self.route_digest is not None and self.route_digest != computed:
            raise ValueError("route_digest does not match the route fields; the engine computes it, so leave it out")
        self.route_digest = computed
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def preview_consent_card(ctx: Ctx, inp: ConsentHostedModel) -> Preview:
    from .hosted_consent import HOSTED_ENDPOINT_HOST, TEXT, card_words, is_muse_provider
    if inp.endpoint_host == "":
        if is_muse_provider(inp.provider):
            raise Refusal(TEXT["invalid_host"], "consent_unavailable")
    elif not re.fullmatch(r"[a-zA-Z0-9.-]+", inp.endpoint_host) or inp.endpoint_host.lower() == "localhost":
        raise Refusal(TEXT["invalid_host"], "consent_unavailable")
    sh = Shown(ctx.currency)
    sh.title(TEXT["title"])
    if inp.endpoint_host in ("", HOSTED_ENDPOINT_HOST):
        sh.line(TEXT["details"], f"{inp.model_id}, {inp.provider}")
    else:
        sh.line(TEXT["details"], f"{inp.endpoint_host}, {inp.model_id}, {inp.provider}")
    for word in card_words(inp.model_dump()):
        sh.book(word)
    return Preview(sh.card(), _token(*inp.model_dump().values()))


def commit_consent_card(ctx: Ctx, inp: ConsentHostedModel, key: str) -> Result:
    from .hosted_consent import TEXT

    return Result(TEXT["recorded"])


MANIFEST = Manifest(
    name="core", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-core", licence="GPL-3.0-only",
    source=Source(repository="workspace", commit="workspace"), engine=">=0.0.2", after_core_revision="0001",
    depends={}, conflicts=[], owned_tables=[],  # core's tables carry the "core" owner mark (models.py)
    contracts={"get_metric": "read", "list_customers": "read", "list_suppliers": "read", "list_items": "read",
               "set_up_company": "write", "consent_hosted_model": "write", "set_company_profile": "write",
               "add_customer": "write", "add_supplier": "write",
               "add_cash_account": "write", "add_item": "write", "change_customer": "write",
               "change_supplier": "write", "change_item": "write", "resend_message": "write", "add_person": "write",
               supplier_reversal.NAME: "write", opening_position.NAME: "write", "pay_supplier": "write",
               "switch_on_plugin": "write", "list_plugins": "read", "add_dimension_kind": "write",
               "add_dimension_value": "write", "freeze_dimension_value": "write", "list_dimensions": "read",
               "list_tagged_lines": "read"},
    calls=[], events=Events(emits=[], consumes=[]), slots={},
    voucher_types=["journal", "opening", "year_end_close", "supplier_payment"], capabilities=Capabilities(network=[], files=[]),
    metrics=["receivables", "payables", "profit", "unpaid_bill_count"],
    uses=["stock.plan_position_stock?", "stock.write_position_stock?", "stock.list_warehouses?", "stock.preview_create_warehouse?", "stock.create_warehouse?",
          "stock.preview_make_stock_item?", "stock.make_stock_item?",
          "currency.lookup_rate?", "currency.convert?", "usa.seed_us_books?", "bank.default_account?",
          "bank.unlink_voucher?"],
)

PLUGIN = Plugin(
    manifest=MANIFEST, kind="core",
    contracts=[_change_contract("customer", ChangeCustomer), _change_contract("supplier", ChangeSupplier),
               _change_contract("item", ChangeItem), Contract("get_metric", "core", "read",
                        "Get a business figure (money owed, sales, top customers, invoice counts) for a period. "
                        "Use this for every figure; never calculate figures yourself.",
                        GetMetric, run=_run_metric, schema_hook=_metric_hook, amounts=("value", "row"), planned=None,
                        plain="give figures and reports", planned_name=FIGURES),
               WriteContract("consent_hosted_model", "core", "write", "Approve a hosted model route.",
                             ConsentHostedModel, preview=preview_consent_card, commit=commit_consent_card,
                             find_by_operation_key=_committed, read_set=lambda ctx, inp: [],
                             plain="choose a hosted model", moves_money=False,
                             no_date_reason={"en": "Choosing a hosted model posts nothing."}),
               WriteContract(SETUP, "core", "write",
                             "Set up the owner's new books: the business name and the 3-letter currency code. "
                             "Missing values use standard defaults shown on the card.",
                             SetUpCompany, preview=preview_set_up, commit=commit_set_up,
                             find_by_operation_key=_committed, read_set=read_set_set_up,
                             plain="set up your books", planned_name="setting up your books", moves_money=False,
                             no_date_reason={"en": "setting up your books posts nothing."}),
               WriteContract("set_company_profile", "core", "write",
                             "Set the company's own address, contact and tax number for the documents. "
                             "A field left out keeps its stored value.",
                             SetCompanyProfile, preview=preview_company_profile, commit=commit_company_profile,
                             find_by_operation_key=_committed, read_set=read_set_company_profile,
                             plain="set the company profile", planned_name="setting the company profile",
                             moves_money=False,
                             no_date_reason={"en": "setting the company profile posts nothing."}),
               WriteContract("add_customer", "core", "write",
                             "Add a new customer with a name, email and city.",
                             AddCustomer, preview=preview_add_customer, commit=commit_add_customer,
                             find_by_operation_key=_committed, read_set=read_set_add_customer,
                             plain="add customers", planned_name="adding a customer", moves_money=False,
                             no_date_reason={"en": "adding a customer posts nothing."}),
               WriteContract("add_supplier", "core", "write",
                             "Add a new supplier with a name, email and city.",
                             AddSupplier, preview=preview_add_supplier, commit=commit_add_supplier,
                             find_by_operation_key=_committed, read_set=read_set_add_supplier,
                             plain="add suppliers", planned_name="adding a supplier", moves_money=False,
                             no_date_reason={"en": "adding a supplier posts nothing."}),
               WriteContract("add_cash_account", "core", "write",
                             "Add Cash on Hand for cash you hold. The engine chooses its account number.",
                             AddCashAccount, preview=preview_add_cash_account, commit=commit_add_cash_account,
                             find_by_operation_key=_committed, read_set=read_set_add_cash_account,
                             plain="add cash accounts", planned_name="adding a cash account", moves_money=False,
                             no_date_reason={"en": "adding an account posts nothing."}),
               # its selling price is a money figure the books keep, shown on its card
               WriteContract("add_item", "core", "write",
                             "Add a new item with a name, unit and selling price.",
                             AddItem, preview=preview_add_item, commit=commit_add_item,
                             find_by_operation_key=_committed, read_set=read_set_add_item,
                             plain="add items", planned_name="adding an item", moves_money=True,
                             amounts=("rate",),
                             no_date_reason={"en": "adding an item posts nothing."}),
               Contract("list_customers", "core", "read", "List customers, or find one by name. Request a page to see more.",
                        ListMasters, run=list_customers,
                        plain="list customers", planned_name="listing customers"),
               Contract("list_suppliers", "core", "read", "List suppliers, or find one by name. Request a page to see more.",
                        ListMasters, run=list_suppliers,
                        plain="list suppliers", planned_name="listing suppliers"),
               Contract("list_items", "core", "read", "List items and their stored prices, or find one by name. Request a page to see more.",
                        ListMasters, run=list_items, amounts=("rate",),
                        plain="list items", planned_name="listing items"),
               WriteContract("resend_message", "core", "write",
                             "Queue the same failed or uncertain message again, only after the owner's approval.",
                             ResendMessage, preview=preview_resend_message, commit=commit_resend_message,
                             find_by_operation_key=find_resend_message, read_set=read_set_resend_message,
                             planned=outbox.PLANNED,
                             plain="send a message again", planned_name="sending a message again", moves_money=False,
                             no_date_reason={"en": "Sending a message again posts nothing to the books."}),
               WriteContract(supplier_reversal.NAME, "core", "write",
                             "Reverse a stored supplier payment by its number, reopening its settled deliveries.",
                             ReverseSupplierPaymentInput, preview=preview_supplier_reversal,
                             commit=commit_supplier_reversal, read_set=read_set_supplier_reversal,
                             find_by_operation_key=supplier_reversal.find_reversal_by_key,
                             planned=None,
                             plain="reverse supplier payments", moves_money=True, amounts=("amount", "reopened")),
               opening_position.CONTRACT,
               administration.ADD_PERSON, SWITCH_ON_PLUGIN, LIST_PLUGINS,
               WriteContract("pay_supplier", "core", "write",
                             "Pay a supplier from an account, with the owner's approval before saving.",
                             PaySupplierInput, preview=preview_pay_supplier, commit=commit_pay_supplier,
                             read_set=read_set_pay_supplier, find_by_operation_key=supplier_payments.find_payment_by_key,
                             plain="pay suppliers", planned_name="paying a supplier", moves_money=True,
                             amounts=("amount", "outstanding")),
               ADD_DIMENSION_KIND, ADD_DIMENSION_VALUE, FREEZE_DIMENSION_VALUE, LIST_DIMENSIONS,
               LIST_TAGGED_LINES],
    metrics=[RECEIVABLES, PAYABLES, PROFIT, UNPAID_BILLS],
)
