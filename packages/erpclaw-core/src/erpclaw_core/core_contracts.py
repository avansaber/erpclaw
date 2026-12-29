"""Contracts and metrics the core itself provides: get_metric and receivables; and the owner's own books by chat
(set_up_company, add_customer, add_supplier, add_cash_account, add_item)."""
from __future__ import annotations

import calendar
import datetime as dt
import inspect
import json
import os
import re
from decimal import Decimal, Inexact, Rounded, localcontext
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, StringConstraints, field_validator, model_validator
from sqlalchemy import exists, func, select, union_all

from . import administration, feedback, models as m, opening_position, outbox, people, supplier_payments, supplier_payment_reversals as supplier_reversal
from . import dimension_service, dimensions, earlier_books, policy, supplier_payment_service
from .payables import paying_account
from .catalogue import stock_item_creation_on
from .common import Ctx, Refusal, audit, company_today, validate_time_zone
from .contracts import FIGURES, Amount, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from .accounts import create_account
from .ledger import account_by_number, cash_account
from .masters import (_core_words, _distance, _near, _norm, _same_name, create_item, create_party, customer_label, customers, find_customer, find_item,
                      find_supplier, master_page, suppliers)
from .metrics import Metric, MetricResult, MetricRow, render
from .periods import Period, fiscal_year_bounds, fiscal_year_of, period_for
from .manifest import PUBLISHER, Capabilities, Manifest, Source
from .core_declarations import ACCOUNT_ROLES, AREAS, OWED_SOURCES, POSTING_TYPES, RIGHTS, SERIES, SERVICES, TOOL_AREAS
from .plugin_switch import ADD_APP, LIST_PLUGINS, SWITCH_OFF_PLUGIN, SWITCH_ON_PLUGIN, _check_can_enable
from .plugins import REGISTRY, Plugin, call_service, enable_plugin, enabled_plugins
from .textkey import text_key
from .profit import PROFIT
from .dimension_contracts import (ADD_DIMENSION_KIND, ADD_DIMENSION_VALUE, FREEZE_DIMENSION_VALUE, LIST_DIMENSIONS,
                                  LIST_TAGGED_LINES)
from .units import ADD_UNIT, SET_ITEM_UNITS
# The company, item and party actions live in their own modules; core re-exports every moved
# name here, so no import elsewhere changes.
from .company_contracts import (GET_COMPANY_PROFILE, SET_UP_COMPANY, SET_COMPANY_PROFILE, SETUP, SET_UP_ALREADY, READY,
                                DATE_ORDER_CHOICES, DATE_ORDER_LINE, SetUpCompany, _default_time_zone,
                                _setup_currencies, _setup_plan, _year_text, preview_set_up, read_set_set_up,
                                commit_set_up, SetCompanyProfile, PROFILE_COLUMNS, _profile_plan,
                                preview_company_profile, read_set_company_profile, commit_company_profile)
from .company_logo import SET_COMPANY_LOGO
from .consent_withdrawal import CONTRACT as WITHDRAW_HOSTED_CONSENT
from .item_contracts import (ADD_ITEM, LIST_ITEMS, CHANGE_ITEM, Price, _no_float, _price_question, AddItem,
                             _item_kind_unit, _item_plan, _stock_setup_call, _item_stock_plan, preview_add_item,
                             read_set_add_item, commit_add_item, ChangeItem, list_items)
from .party_contracts import (ADD_CUSTOMER, ADD_SUPPLIER, LIST_CUSTOMERS, LIST_SUPPLIERS, CHANGE_CUSTOMER,
                              CHANGE_SUPPLIER, MASTER_PAGE_SIZE, ListMasters, _list_masters, list_customers,
                              list_suppliers, AddCustomer, _customer_plan, preview_add_customer,
                              read_set_add_customer, commit_add_customer, AddSupplier, _supplier_plan,
                              preview_add_supplier, read_set_add_supplier, commit_add_supplier, ChangeParty,
                              ChangeCustomer, ChangeSupplier, _change_plan, _preview_change, _read_set_change,
                              _commit_change, _change_contract)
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
    from .payables import BILL, CREDITS_READ, DELIVERY, OPENING, REVERSAL, item_sources
    from .plugins import owed_sources

    end = min(period.end, ctx.today)
    period = Period(period.start, end, period.phrase)
    party, posting = m.party, m.posting
    original = posting.alias("payable_original")
    reverse = posting.alias("payable_reverse")
    reversed_item = exists(select(reverse.c.id).where(reverse.c.company_id == ctx.company_id,
        reverse.c.reverses_posting_id == original.c.id, reverse.c.posting_date <= end))
    supplier_id = find_supplier(ctx, supplier)["id"] if supplier else None

    def items_of(source_type, its_posting):
        q = (select(item.c.id, item.c.functional_amount, party.c.id.label("supplier_id"), party.c.name)
             .join(party, (party.c.id == item.c.supplier_id) & (party.c.company_id == item.c.company_id))
             .join(original, (original.c.company_id == item.c.company_id) & its_posting)
             .where(item.c.company_id == ctx.company_id, item.c.source_type == source_type,
                    item.c.posting_date <= end, ~reversed_item))
        return q.where(party.c.id == supplier_id) if supplier_id else q

    def voucher(source_type):
        return (original.c.voucher_type == source_type) & (original.c.voucher_id == item.c.source_id)

    # One equality join for each kind of item, so each posting is looked up by its key. One join holding all three
    # kinds with OR reads every posting of the company for each item on file books. Every item is read: a part of
    # them would state a part of the balance.
    items = ctx.conn.execute(union_all(items_of(OPENING, original.c.id == item.c.posting_id),
                                       items_of(DELIVERY, voucher(DELIVERY)),
                                       items_of(BILL, voucher(BILL)))).all()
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
        .where(alloc.c.company_id == ctx.company_id, payment.c.posting_date <= end, ~reversed_payment))
    # Matched here, not joined to the items or sent as one parameter for each: of these allocations, those on the
    # counted items (the named supplier's, when one is named).
    by_item = {r.id: (r.supplier_id, r.name) for r in items}
    for row in ctx.conn.execute(payments):
        if row.payable_id in by_item:
            balances[by_item[row.payable_id]] -= minor(row.functional_amount)
    # A supplier credit lowers only the item's outstanding, which the sums above do not read: take the credit
    # postings off too. A credit source is a declared payable source of a plugin that offers the payable credits
    # read, that opens no item and is no payment; a reversal is left out, since reversed postings are already left
    # out above. A source of another plugin (an exchange revaluation) moves the books value of what is owed, not
    # the items, so it stays out. Core tables only.
    credit_types = [d.voucher_type for owner, d in owed_sources("payable")
                    if f"{owner}.{CREDITS_READ}" in REGISTRY.services and d.voucher_type not in item_sources()
                    and d.voucher_type != "supplier_payment" and not d.voucher_type.endswith(REVERSAL)]
    if credit_types:
        entry, account = m.ledger_entry, m.account
        credit_post = posting.alias("supplier_credit_posting")
        credit_reverse = posting.alias("supplier_credit_reverse")
        reversed_credit = exists(select(credit_reverse.c.id).where(
            credit_reverse.c.company_id == ctx.company_id,
            credit_reverse.c.reverses_posting_id == credit_post.c.id,
            credit_reverse.c.posting_date <= end))
        credits = (select(party.c.id.label("supplier_id"), party.c.name.label("supplier_name"),
                          entry.c.functional_debit)
                   .select_from(entry)
                   .join(account, account.c.id == entry.c.account_id)
                   .join(credit_post, credit_post.c.id == entry.c.posting_id)
                   .join(party, (party.c.id == entry.c.party_id)
                         & (party.c.company_id == entry.c.company_id))
                   .where(entry.c.company_id == ctx.company_id, account.c.account_type == "payable",
                          entry.c.party_id.is_not(None),
                          credit_post.c.company_id == ctx.company_id,
                          credit_post.c.voucher_type.in_(credit_types),
                          credit_post.c.posting_date <= end, ~reversed_credit))
        if supplier:
            credits = credits.where(party.c.id == find_supplier(ctx, supplier)["id"])
        for row in ctx.conn.execute(credits):
            balances[(row.supplier_id, row.supplier_name)] = \
                balances.get((row.supplier_id, row.supplier_name), 0) - minor(row.functional_debit)
            basis = "opening supplier items and deliveries less supplier payments and supplier credits"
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
                      f"If no report holds it, an app that is switched off may add it "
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
    if inp.metric == "payables" and res.supplier_count > len(res.rows):
        text += "\n" + say("payables_more", date=f"{res.period.end:%d %b %Y}")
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

# The owner-facing wording that core says itself. Core keeps it here, by key, and reads no other
# package's table.

TEXT = {"en": {
    "customer_count_reply": "Customer counts are not in ERPClaw yet.",
    "receivables_more": "{total} customers with balances; {omitted} not shown.",
    "payables_more": "For the open bills behind these figures, ask for aged payables as of {date}.",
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
    "tag_not_master": "{tag} is a tag ({kind}), not {article} {what}: list_tagged_lines shows its lines.",
    "tags_not_master": "{tags} are tags, not {plural}: list_tagged_lines shows their lines.",
    "tag_near_master": "A tag has a name like this: {tag} ({kind}). list_tagged_lines shows its lines.",
    "tags_near_master": "Two tags have names like this: {tags}. list_tagged_lines shows their lines.",
    "untagged_row": "None. These books tag lines with {kinds}.",
    "untagged_after": "It has no {missing}.",
    "untagged_last": "The last {document} for {party} had {tags}. This one has no {missing}.",
    "supplier_amount_one": "How much was paid to {name}? {bill} is open with {owed} {currency}.",
    "supplier_amount_many": ("How much was paid to {name}? {count} bills are open, {total} {currency} in all. "
                             "The oldest is {bill} with {owed}."),
    "supplier_amount_none": ("How much was paid to {name}? No bill of theirs can take a payment in {currency} on "
                             "{date}; the bills that can are in {others}."),
    "supplier_amount_others": "Bills in {others} are open too; pay them in a payment of their own.",
    "amount_all": "All of it: {owed} {currency}",
    "amount_oldest": "The oldest: {bill}, {owed} {currency}",
}}
LANGUAGE = "en"
NOTHING_POSTED = "Nothing is posted."
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
QUOTES = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}


def say(key: str, **kw) -> str:
    return TEXT[LANGUAGE][key].format(**kw)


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



def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed setup or master by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


# These three are offered to the model only when the owner's words name a change.
OFFERED_WHEN_NAMED = frozenset({"change_customer", "change_supplier", "change_item"})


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
    return Preview(sh.card(), state_token(number, parent["id"]))


def read_set_add_cash_account(ctx: Ctx, inp: AddCashAccount) -> list[tuple[str, str]]:
    # The whole company chart supplies both the occupied numbers and the possible cash names, including inserts.
    return [("company", ctx.company_id)] + [("account", aid) for aid in ctx.conn.execute(
        select(m.account.c.id).where(m.account.c.company_id == ctx.company_id)).scalars()]


def commit_add_cash_account(ctx: Ctx, inp: AddCashAccount, key: str) -> Result:
    number, parent = _cash_account_plan(ctx, inp)
    aid = create_account(ctx, number=number, name="Cash on Hand", root="asset", parent=parent["number"],
                         account_type="bank", normal_side="debit")["id"]
    detail = {"name": "Cash on Hand", "number": number}
    audit(ctx, "add_cash_account", "account", aid, detail=detail)
    return Result(f"Added {number} Cash on Hand.", detail)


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
    return Preview(sh.card(), state_token(json.dumps(row, sort_keys=True, default=str)))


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


class ListMessages(Input):
    page: int = Field(default=1, ge=1, le=1000000,
                      description="Page number requested by the owner; the first page is 1.")


MESSAGE_PAGE_SIZE = 25


def list_messages(ctx: Ctx, inp: ListMessages) -> Result:
    """Recent messages of these books, newest first: the recipient, the subject, the state and the
    owner words for the row. No message body is read out; sending again stays the resend card's alone."""
    total = ctx.conn.execute(select(func.count()).select_from(m.outbox).where(
        m.outbox.c.company_id == ctx.company_id)).scalar_one()
    # Only the listed columns are read: the body stays in its row.
    rows = [dict(r) for r in ctx.conn.execute(select(
        m.outbox.c.id, m.outbox.c.recipient, m.outbox.c.subject, m.outbox.c.status,
        m.outbox.c.detail, m.outbox.c.accepted_at).where(
        m.outbox.c.company_id == ctx.company_id).order_by(m.outbox.c.created_at.desc(),
        m.outbox.c.id.desc()).offset((inp.page - 1) * MESSAGE_PAGE_SIZE)
        .limit(MESSAGE_PAGE_SIZE)).mappings()]
    messages = [{"id": r["id"], "recipient": r["recipient"], "subject": r["subject"],
                 "status": r["status"], "state": r["status"], "text": outbox.owner_text(r)}
                for r in rows]
    lines = []
    if total == 0:
        lines.append("There are no messages yet.")
    elif not rows:
        lines.append(f"There are no messages on page {inp.page}.")
    else:
        lines.append(f"Messages, page {inp.page}:")
    lines.append(f"Total messages: {total}.")
    for message in messages:
        lines.append(f"{message['recipient']}: {message['subject']} — {message['text']}")
    if inp.page * MESSAGE_PAGE_SIZE < total:
        lines.append(f"Ask for page {inp.page + 1} to see more.")
    return Result("\n".join(lines), {"count": total, "page": inp.page, "messages": messages})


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
    amount: Annotated[Decimal | None, BeforeValidator(_plain_payment_amount), WithJsonSchema({"type": "string"}),
                      _mark("figure")] = Field(
        default=None,
        description=("The amount as the person said it. Leave it out when the person said none: the answer then "
                     "asks. Exact decimal text, e.g. 100.00."))
    bills: list[Annotated[str, StringConstraints(min_length=1, max_length=200)]] | None = Field(
        default=None, max_length=1000,
        description=("The numbers of the bills to pay, only if bills were named. The oldest of them is paid first. "
                     "Leave it out to pay the oldest open bills."))
    date: Annotated[dt.date | None, _mark("date", presence="optional")] = Field(
        default=None, description="The payment date, YYYY-MM-DD.")
    pay_from: Annotated[str | None, _mark("account", outgoing=True)] = Field(
        default=None, max_length=200, description="The bank account to pay from, e.g. 1100 Bank.")
    currency: Annotated[str | None, BeforeValidator(_upper_currency)] = Field(
        default=None, max_length=16, description="The payment currency. It must match the bills.")
    rate: str | None = Field(default=None, max_length=40,
                             description="Custom rate for this payment only.")


def _ask_payment_amount(ctx: Ctx, supplier: dict, inp: PaySupplierInput) -> None:
    """No amount was said: the question names the open bills, so the person can say it. Never a filled value."""
    from .money import fmt, quantize

    ccy, bills, others, name_currency = supplier_payments.bills_to_pay(
        ctx, supplier["id"], inp.date or ctx.today, inp.currency, tuple(inp.bills or ()))
    name = supplier["name"]
    if not bills:  # bills in another currency can take it: the person may name that currency
        raise Refusal(say("supplier_amount_none", name=name, currency=ccy, date=(inp.date or ctx.today).isoformat(),
                          others=" and ".join(others)), "amount_missing", field="amount")

    def plain(value: Decimal) -> str:
        return format(quantize(value, ccy), "f")

    # a payment pays one currency: when bills in another currency could make its check refuse, each choice names it
    also = " " + say("supplier_amount_others", others=" and ".join(others)) if others else ""
    paid_in = {"currency": ccy} if name_currency else {}
    label, pick, owed = bills[0]
    if len(bills) == 1:
        whole = say("amount_all", owed=fmt(owed, ccy), currency=ccy)
        raise Refusal(say("supplier_amount_one", name=name, bill=label, owed=fmt(owed, ccy), currency=ccy) + also,
                      "amount_missing", field="amount", options=[whole],
                      choices=[{"label": whole, "ref": {"amount": plain(owed), "bills": [pick], **paid_in}}])
    total = sum((value for _, _, value in bills), Decimal(0))
    oldest = say("amount_oldest", bill=label, owed=fmt(owed, ccy), currency=ccy)
    whole = say("amount_all", owed=fmt(total, ccy), currency=ccy)
    every = {"bills": list(inp.bills)} if inp.bills else {}
    raise Refusal(say("supplier_amount_many", name=name, count=len(bills), total=fmt(total, ccy), currency=ccy,
                      bill=label, owed=fmt(owed, ccy)) + also, "amount_missing", field="amount",
                  options=[oldest, whole],
                  choices=[{"label": oldest, "ref": {"amount": plain(owed), "bills": [pick], **paid_in}},
                           {"label": whole, "ref": {"amount": plain(total), **every, **paid_in}}])


def _supplier_payment_request(ctx: Ctx, inp: PaySupplierInput) -> supplier_payments.PaySupplier:
    try:
        supplier = find_supplier(ctx, inp.supplier)
    except Refusal as refusal:
        if refusal.code == "supplier_unknown" and not refusal.options:
            text = say("supplier_missing_for_payment", name=inp.supplier)
            tag = dimensions.not_a_master(ctx, inp.supplier, "supplier")
            raise Refusal(f"{text} {tag}" if tag else text, "supplier_unknown") from None
        raise
    if inp.amount is None:
        _ask_payment_amount(ctx, supplier, inp)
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
                                         tuple(filled), inp.currency, inp.rate, tuple(inp.bills or ()))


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


def _check_consent_host(inp: ConsentHostedModel) -> None:
    """A consent names where the data goes: the `host:port` the chat program sent, or the bare host name of a model
    whose address is fixed here. Never nothing."""
    from .hosted_consent import ENDPOINT_HOST_MAX, TEXT, endpoint_address

    host = inp.endpoint_host
    fixed = (len(host) <= ENDPOINT_HOST_MAX and re.fullmatch(r"[a-zA-Z0-9.-]+", host) is not None
             and host.lower() != "localhost")
    if not fixed and (not host or endpoint_address(host) != host):
        raise Refusal(TEXT["invalid_host"], "consent_unavailable")


def preview_consent_card(ctx: Ctx, inp: ConsentHostedModel) -> Preview:
    from .hosted_consent import HOSTED_ENDPOINT_HOST, TEXT, card_words
    _check_consent_host(inp)
    sh = Shown(ctx.currency)
    sh.title(TEXT["title"])
    if inp.endpoint_host == HOSTED_ENDPOINT_HOST:
        sh.line(TEXT["details"], f"{inp.model_id}, {inp.provider}")
    else:
        sh.line(TEXT["details"], f"{inp.endpoint_host}, {inp.model_id}, {inp.provider}")
    for word in card_words(inp.model_dump()):
        sh.book(word)
    return Preview(sh.card(), state_token(*inp.model_dump().values()))


def commit_consent_card(ctx: Ctx, inp: ConsentHostedModel, key: str) -> Result:
    from .hosted_consent import TEXT

    return Result(TEXT["recorded"])


MANIFEST = Manifest(
    name="core", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-core", licence="GPL-3.0-only",
    source=Source(repository="workspace", commit="workspace"), engine=">=0.0.2", after_core_revision="0001",
    depends={}, conflicts=[], owned_tables=[],  # core's tables carry the "core" owner mark (models.py)
    contracts={"get_metric": "read", "list_customers": "read", "list_suppliers": "read", "list_items": "read",
               "set_up_company": "write", "consent_hosted_model": "write", "withdraw_hosted_consent": "write",
               "set_company_profile": "write",
               "get_company_profile": "read",
               "set_company_logo": "write",
               "add_customer": "write", "add_supplier": "write",
               "add_cash_account": "write", "add_item": "write", "change_customer": "write",
               "change_supplier": "write", "change_item": "write", "resend_message": "write",
               "list_messages": "read", "add_person": "write", "list_persons": "read", "list_audit": "read",
               "change_person": "write", "remove_person": "write",
               supplier_reversal.NAME: "write", opening_position.NAME: "write", "pay_supplier": "write",
               "switch_on_plugin": "write", "switch_off_plugin": "write", "list_plugins": "read",
               "add_app": "write",
               "add_dimension_kind": "write",
               "add_dimension_value": "write", "freeze_dimension_value": "write", "list_dimensions": "read",
               "list_tagged_lines": "read", "add_unit": "write", "set_item_units": "write",
               feedback.CONSENT: "write", feedback.GIVE: "write", feedback.FILE: "read", feedback.WITHDRAW: "write",
               policy.SET: "write", policy.LIST: "read", earlier_books.SET: "write"},
    calls=[], slots={},
    voucher_types=["journal", "opening", "year_end_close", "supplier_payment"], capabilities=Capabilities(network=[], files=[]),
    metrics=["receivables", "payables", "profit", "unpaid_bill_count"],
    uses=["stock.plan_position_stock?", "stock.write_position_stock?", "stock.list_warehouses?", "stock.preview_create_warehouse?", "stock.create_warehouse?",
          "stock.preview_make_stock_item?", "stock.make_stock_item?", "stock.stock_on_hand?",
          "currency.lookup_rate?", "currency.convert?", "bank.default_account?",
          "bank.unlink_voucher?", "sales.old_invoices?", "payroll_import.map_accounts?"],
    plugin_contract="plugin/6", areas=AREAS, tool_areas={**TOOL_AREAS, **feedback.TOOL_AREAS}, series=SERIES,
    posting_types=POSTING_TYPES, rights={**RIGHTS, **feedback.RIGHTS}, account_roles=ACCOUNT_ROLES,
    owed_sources=OWED_SOURCES, services=SERVICES,
    approval_amounts=["pay_supplier", supplier_reversal.NAME, opening_position.NAME],
)

PLUGIN = Plugin(
    manifest=MANIFEST, kind="core",
    contracts=[CHANGE_CUSTOMER, CHANGE_SUPPLIER,
               CHANGE_ITEM, Contract("get_metric", "core", "read",
                        "Get a business figure (money owed, sales, top customers, invoice counts) for a period. "
                        "Use this for every figure; never calculate figures yourself.",
                        GetMetric, run=_run_metric, schema_hook=_metric_hook, amounts=("value", "row"), planned=None,
                        plain="give figures and reports", planned_name=FIGURES),
               WriteContract("consent_hosted_model", "core", "write", "Approve a hosted model route.",
                             ConsentHostedModel, preview=preview_consent_card, commit=commit_consent_card,
                             find_by_operation_key=_committed, read_set=lambda ctx, inp: [],
                             plain="choose a hosted model", moves_money=False,
                             no_date_reason={"en": "Choosing a hosted model posts nothing."}, policy_class="ask"),
               WITHDRAW_HOSTED_CONSENT,
               SET_UP_COMPANY,
               SET_COMPANY_PROFILE,
               GET_COMPANY_PROFILE,
               SET_COMPANY_LOGO,
               ADD_CUSTOMER,
               ADD_SUPPLIER,
               WriteContract("add_cash_account", "core", "write",
                             "Add Cash on Hand for cash you hold. The engine chooses its account number.",
                             AddCashAccount, preview=preview_add_cash_account, commit=commit_add_cash_account,
                             find_by_operation_key=_committed, read_set=read_set_add_cash_account,
                             plain="add cash accounts", planned_name="adding a cash account", moves_money=False,
                             no_date_reason={"en": "adding an account posts nothing."}, policy_class="ask"),
               # its selling price is a money figure the books keep, shown on its card
               ADD_ITEM,
               LIST_CUSTOMERS,
               LIST_SUPPLIERS,
               LIST_ITEMS,
               WriteContract("resend_message", "core", "write",
                             "Queue the same failed or uncertain message again, only after the owner's approval.",
                             ResendMessage, preview=preview_resend_message, commit=commit_resend_message,
                             find_by_operation_key=find_resend_message, read_set=read_set_resend_message,
                             planned=outbox.PLANNED,
                             plain="send a message again", planned_name="sending a message again", moves_money=False,
                             no_date_reason={"en": "Sending a message again posts nothing to the books."},
                             policy_class="mails"),
               Contract("list_messages", "core", "read",
                        "List recent messages from these books with their state: waiting to send, "
                        "sending, written to the mail folder, handed to the mail server, unknown, or "
                        "not sent, with the reason where there is one. No message body is shown.",
                        ListMessages, run=list_messages,
                        plain="list messages", planned_name="listing messages"),
               WriteContract(supplier_reversal.NAME, "core", "write",
                             "Reverse a stored supplier payment by its number, reopening its settled deliveries.",
                             ReverseSupplierPaymentInput, preview=preview_supplier_reversal,
                             commit=commit_supplier_reversal, read_set=read_set_supplier_reversal,
                             find_by_operation_key=supplier_reversal.find_reversal_by_key,
                             planned=None,
                             plain="reverse supplier payments", moves_money=True, amounts=("amount", "reopened"),
                             policy_class="money_out"),
               opening_position.CONTRACT,
               administration.ADD_PERSON, *people.CONTRACTS, SWITCH_ON_PLUGIN, SWITCH_OFF_PLUGIN, LIST_PLUGINS, ADD_APP,
               WriteContract("pay_supplier", "core", "write",
                             "Pay a supplier from an account, with the owner's approval before saving.",
                             PaySupplierInput, preview=preview_pay_supplier, commit=commit_pay_supplier,
                             read_set=read_set_pay_supplier, find_by_operation_key=supplier_payments.find_payment_by_key,
                             plain="pay suppliers", planned_name="paying a supplier", moves_money=True,
                             amounts=("amount", "outstanding"), policy_class="money_out"),
               ADD_DIMENSION_KIND, ADD_DIMENSION_VALUE, FREEZE_DIMENSION_VALUE, LIST_DIMENSIONS,
               LIST_TAGGED_LINES, ADD_UNIT, SET_ITEM_UNITS, *feedback.CONTRACTS, policy.SET_POLICY_LIMIT, policy.LIST_POLICY_LIMITS,
               earlier_books.SET_EARLIER_BOOKS],
    metrics=[RECEIVABLES, PAYABLES, PROFIT, UNPAID_BILLS],
    services=[*dimension_service.SERVICES, *supplier_payment_service.SERVICES, *opening_position.SERVICES,
              *earlier_books.SERVICES],
)
