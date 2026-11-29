"""Sales plugin: invoices, payments, cancellation, and sales measures."""
from __future__ import annotations

import hashlib
import datetime as dt
import json
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, field_validator, model_serializer, model_validator
from sqlalchemy import select

from erpclaw_core import ledger, outbox
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, _inline_refs, planned_text
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.periods import Period
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin, call_service
from erpclaw_core.textkey import text_key

from . import attachments as at
from . import discounts as d
from . import quote_convert as qc
from . import recurring as rec
from . import refunds as rf
from . import reminders as rem
from . import send as em
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import writeoff as wo
from .numbers import SERVICE as VOUCHER_NUMBERS
from .open_count import OPEN_INVOICE_COUNT
from .report_reads import SERVICES as REPORT_SERVICES


STATED_RATE_MAX_LIST_FACTOR = Decimal("10")
STATED_RATE_CEILING = Decimal("1000000.00")
RATE_TEXT = {"en": "The stated rate {stated} exceeds the permitted limit for the list rate {list_rate}.",
             "ceiling": "The stated rate {stated} exceeds the permitted ceiling of {ceiling}; the list rate is {list_rate}."}

NO_TAX_NOTICE = "No tax calculated: no tax template is set. That is not a statement that no tax is owed."
TAX_IGNORED_NOTICE = ("Tax ignored as you asked: no tax calculated. "
                      "That is not a statement that no tax is owed.")


def _label(ctx: Ctx, customer_id: str) -> str:
    """The card's customer line for a stored invoice's customer (core's rule for telling close names apart)."""
    cust = ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                  m.party.c.id == customer_id)).mappings().one()
    return customer_label(ctx, dict(cust))

def _no_float(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


def _upper(value):
    return value.strip().upper() if isinstance(value, str) else value


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display(day) -> str:
    day = dt.date.fromisoformat(day) if isinstance(day, str) else day
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


_RATE_SHAPE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]{1,8})?$")


def _normalize_sent_rate(raw: object) -> str:
    """A sent rate in its stored spelling: Decimal-normalized (no trailing zeros, which the ledger refuses),
    positive, at most 8 places."""
    if isinstance(raw, (float, bool)):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    try:
        text = raw.strip() if isinstance(raw, str) else raw
        number = text if isinstance(text, Decimal) else Decimal(text)
    except (InvalidOperation, ValueError, AttributeError, TypeError):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate") from None
    if not number.is_finite():
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    spelling = format(number.normalize(), "f")
    if not _RATE_SHAPE.match(spelling) or not re.search(r"[1-9]", spelling):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    return spelling


def _rate_row_id(ctx: Ctx, currency: str, rate_date) -> str | None:
    """The stored rate row an invoice used, for the read set (a custom rate names no row)."""
    from erpclaw_core.db import metadata as _metadata

    table = _metadata.tables.get("currency_rate")
    if table is None:
        return None
    return ctx.conn.execute(select(table.c.id).where(
        table.c.company_id == ctx.company_id, table.c.currency == currency,
        table.c.rate_date == rate_date)).scalar_one_or_none()


def _rate_label(ctx: Ctx, day, inv_ccy: str, rate_spelling: str, stored_rate: Decimal) -> str:
    """A draft's Rate row: the stored spelling with "(stored <date>)" when the stored rate at the invoice date
    is the draft's rate, else "(custom)". The draft's rate is the rate."""
    try:
        found = call_service(ctx, "sales", "currency.lookup_rate",
                             {"currency": inv_ccy, "date": day.isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            return f"1 {inv_ccy} = {rate_spelling} {ctx.currency} (custom)"
        raise
    if Decimal(found["rate"]) == stored_rate:
        return f"1 {inv_ccy} = {rate_spelling} {ctx.currency} (stored {_display(found['rate_date'])})"
    return f"1 {inv_ccy} = {rate_spelling} {ctx.currency} (custom)"


Number = Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                   WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _card_net_discount_ccy(sh: Shown, net: Decimal, percent: Decimal | None, money: Decimal, currency: str,
                           net_books: Decimal, money_books: Decimal) -> None:
    """Net and Discount rows for a foreign invoice: each in the invoice currency with its converted books
    figure (the books-currency `discounts.card_net_discount` keeps its shape; the foreign spelling lives
    here, since no discounts file changes here)."""
    sh.line("Net", f"{fmt(net, currency)} {currency} = {sh.amount(net_books)} {sh.currency}")
    text = f"{fmt(money, currency)} {currency} = {sh.amount(money_books)} {sh.currency}"
    if percent is not None:
        text += f" ({fmt_qty(percent)}%)"
    sh.line("Discount", text)


PLANNED = "Core"
EMAIL_PLANNED = ""


# ---------- create_invoice ----------

class InvoiceItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description="How many, exactly as the owner said.")
    taxes: list[str] | None = Field(
        default=None, max_length=5,
        description=("The taxes on this line, each exactly as the owner said it, e.g. VAT. "
                     "Leave out when the owner named no tax."))

    @field_validator("taxes", mode="before")
    @classmethod
    def _clean_taxes(cls, value):
        if value is None:
            return None
        kept = [n.strip() for n in value if isinstance(n, str) and n.strip()]
        return kept or None

    @model_serializer(mode="wrap")
    def _omit_empty_taxes(self, handler):
        data = handler(self)
        if not data.get("taxes"):
            data.pop("taxes", None)
        return data


# create_invoice as the model is offered it (no docstring: it would become the schema's description). A line
# offers rate and warehouse as text: the owner states a price ("at 120 each") and the warehouse a stock item
# ships from. The door-only order field is not offered: an API caller billing a sales order gives it.
class OfferedInvoice(Input):
    class Line(InvoiceItem):
        rate: str | None = Field(
            default=None, max_length=32,
            description="The stated unit rate in company currency as decimal text, for example 120.00; "
                        "leave out when the owner named no price.")
        warehouse: str | None = Field(
            default=None, max_length=140,
            description="The warehouse a stock item ships from, in the owner's words.")

    customer: str = Field(description="Customer name exactly as the owner said it.",
                          max_length=200)
    items: list[Line] = Field(min_length=1, max_length=20)
    discount_percent: d.Percent | None = Field(
        default=None, description="Percent off the invoice total, e.g. 10.")
    discount_amount: d.DiscountText | None = Field(
        default=None, description="Fixed amount off the total, e.g. 25.00.")
    submit: bool = Field(default=True, description="false only if the owner asked for a draft.")
    email: bool = Field(default=False, description=(
        "true when the owner says to email, send or mail the invoice to the customer "
        "(for example 'send Wayne an invoice'); false otherwise."))
    no_tax: bool = Field(default=False, description="true only when the owner said to ignore the tax.")
    currency: Annotated[str | None, BeforeValidator(_upper)] = Field(
        default=None, min_length=3, max_length=3,
        description="The invoice currency, e.g. EUR. Leave empty for books currency.")
    rate: str | None = Field(
        default=None, max_length=40,
        description=("A custom exchange rate for this invoice only, e.g. 1.09, only if the owner named one; "
                     "not the item price."))


class StockInvoiceItem(InvoiceItem):
    rate: Number | None = Field(default=None, description="Stated unit rate in company currency.")

    @field_validator("rate")
    @classmethod
    def _rate_scale(cls, value):
        if value is not None and value.as_tuple().exponent < -4:
            raise ValueError("a stated rate can have at most four decimal places")
        return value

    warehouse: str | None = Field(
        default=None, max_length=140, description="The warehouse a stock item ships from, in the owner's words.")


class CreateInvoice(OfferedInvoice):
    items: list[StockInvoiceItem] = Field(default_factory=list, max_length=20)
    order: str | None = Field(default=None, max_length=30,
                              description="A sales order whose delivered, uninvoiced lines this invoice bills.")

    @model_validator(mode="after")
    def _lines_or_order(self):
        if bool(self.items) == bool(self.order):
            raise ValueError("an invoice names its items, or the sales order it bills, not both")
        return self


def _offered_invoice(_: dict) -> dict:
    """The tool schema the model sees: create_invoice without the door-only order field."""
    return {k: v for k, v in _inline_refs(OfferedInvoice.model_json_schema()).items() if k != "title"}


@dataclass
class InvoicePlan:
    customer: dict
    lines: list[tuple[dict, Decimal]]
    priced: list
    total: Decimal
    order: dict | None
    named: list[dict | None]  # each line's named warehouse (stock_on_hand's row), or none
    stock: ss.StockPlan
    net: Decimal              # the lines' net; total is net less the creation discount
    discount_percent: Decimal | None = None  # the percent stored, or null
    discount_amount: Decimal | None = None   # the money off stored, or null
    tax: s.InvoiceTax | None = None  # the lines' tax (never none: untaxed is an empty plan)
    currency: str = ""        # the invoice currency (the books currency when home)
    rate: Decimal | None = None  # units of books currency for one of the invoice's (none when home)
    rate_spelling: str | None = None  # the rate as stored and shown
    rate_date: dt.date | None = None  # the stored rate's first date (none when custom or home)
    custom_rate: bool = False
    discounted: list | None = None  # each line's net less its discount share, in invoice money


def _invoice_warehouse(index: int, read):
    """A stock service's warehouse question belongs to this invoice line, including a default-source question."""
    try:
        return read()
    except Refusal as refusal:
        if refusal.code.startswith("warehouse_"):
            refusal.data["field"] = f"items.{index}.warehouse"
        raise


def _line_tax_names(inp: CreateInvoice, order: dict | None, count: int) -> list[list[str]]:
    """Each invoice line's tax names, cleaned: an order's lines and an ignored tax carry none."""
    if order is not None or inp.no_tax:
        return [[] for _ in range(count)]
    return [[n.strip() for n in (li.taxes or []) if n.strip()] for li in inp.items]


def _resolve_currency_rate(ctx: Ctx, inp: CreateInvoice) -> tuple[str, Decimal | None, str | None,
                                                                 dt.date | None, bool]:
    """The invoice's currency and rate: the books currency with no rate when home; a foreign invoice carries its
    sent rate or the stored rate at the invoice date. An invoice for a sales order takes neither (orders stay in
    books currency)."""
    sent_currency = inp.currency.strip().upper() if isinstance(inp.currency, str) and inp.currency.strip() else None
    sent_rate = inp.rate.strip() if isinstance(inp.rate, str) and inp.rate.strip() else None
    if inp.order and (sent_currency is not None or sent_rate is not None):
        raise Refusal("An invoice for a sales order is in books currency.", "order_foreign")
    inv_ccy = sent_currency or ctx.currency
    if sent_currency is not None:
        known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == inv_ccy)).first()
        if known is None:
            raise Refusal(f"ERPClaw knows no currency {inv_ccy}.", "unknown_currency", field="currency")
    normalized = _normalize_sent_rate(sent_rate) if sent_rate is not None else None
    if inv_ccy == ctx.currency:
        if normalized is not None and Decimal(normalized) != 1:
            raise Refusal(f"The invoice is in {ctx.currency}, so its rate is 1.", "same_currency_rate",
                          field="rate")
        return inv_ccy, None, None, None, False
    if normalized is not None:
        return inv_ccy, Decimal(normalized), normalized, None, True
    try:
        found = call_service(ctx, "sales", "currency.lookup_rate",
                             {"currency": inv_ccy, "date": ctx.today.isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            raise Refusal(exc.message, "no_rate", next_action="set_exchange_rate") from None
        raise
    return inv_ccy, Decimal(found["rate"]), found["rate"], dt.date.fromisoformat(found["rate_date"]), False


def _resolve_invoice(ctx: Ctx, inp: CreateInvoice) -> InvoicePlan:
    """Everything the invoice will write, worked out from the books: the card shows it, the read set names its rows
    and the commit writes it again under its locks (so a change refuses or supersedes the card)."""
    inv_ccy, rate, spelling, rate_date, custom = _resolve_currency_rate(ctx, inp)
    home = inv_ccy == ctx.currency
    cust = find_customer(ctx, inp.customer)
    order = None
    if inp.order:
        order = ss.find_order(ctx, inp.order)
        if order["customer_id"] != cust["id"]:
            raise Refusal(f"{order['number']} is {s.customer_name(ctx, order['customer_id'])}'s order, not "
                          f"{cust['name']}'s.", "customer_ambiguous", options=[s.customer_name(ctx, order["customer_id"])])
        if not inp.submit:
            raise Refusal("An invoice for a sales order is submitted at once; it can't be saved as a draft.",
                          "order_draft")
        cover = ss.plan_order_invoice(ctx, order)
        lines = [(b.item, b.qty) for b in cover.lines]
        ss.guard(ctx, [item for item, _ in lines])  # every sales write that takes a stock item, at preview and commit
        priced, net = s.price_lines(ctx, lines, [b.order_line["rate"] for b in cover.lines], inv_ccy)
        if home:
            dpct, damt, total = d.creation_discount(ctx, net, inp.discount_percent, inp.discount_amount)
        else:
            dpct, damt, total = s.creation_discount_ccy(ctx, net, inp.discount_percent, inp.discount_amount,
                                                        inv_ccy)
        discounted = [p.amount - share for p, share in zip(
            priced, s.split_discount(ctx, [p.amount for p in priced], damt or Decimal(0), inv_ccy))]
        tax = s.plan_invoice_tax(ctx, cust["id"], priced, ctx.today, discounted,
                                 _line_tax_names(inp, order, len(priced)), inv_ccy)
        if tax.by_tax:
            total = tax.total
        return InvoicePlan(cust, lines, priced, total, order, [None] * len(lines), ss.StockPlan(), net, dpct, damt,
                           tax, inv_ccy, rate, spelling, rate_date, custom, discounted)
    lines = [(find_item(ctx, li.item), li.quantity) for li in inp.items]
    ss.guard(ctx, [item for item, _ in lines])
    if not home:
        for k, ((item, _), li) in enumerate(zip(lines, inp.items)):
            if li.rate is None:  # no list price in foreign money: every line names its rate
                raise Refusal(f"Name the rate for {item['name']} in {inv_ccy}.", "rate_missing",
                              field=f"items.{k}.rate")
    shown = Shown(ctx.currency)
    if home:
        for (item, _), li in zip(lines, inp.items):
            list_rate = to_decimal(item["standard_rate"])
            if li.rate is not None and li.rate > STATED_RATE_CEILING:
                raise Refusal(RATE_TEXT["ceiling"].format(stated=shown.unit_price(li.rate),
                                                           ceiling=shown.unit_price(STATED_RATE_CEILING),
                                                           list_rate=shown.unit_price(list_rate)), "rate_excessive")
            if li.rate is not None and li.rate > list_rate * STATED_RATE_MAX_LIST_FACTOR:
                raise Refusal(RATE_TEXT["en"].format(stated=shown.unit_price(li.rate),
                                                     list_rate=shown.unit_price(list_rate)), "rate_excessive")
    priced, net = s.price_lines(ctx, lines, [li.rate for li in inp.items], inv_ccy)
    if home:
        dpct, damt, total = d.creation_discount(ctx, net, inp.discount_percent, inp.discount_amount)
    else:
        dpct, damt, total = s.creation_discount_ccy(ctx, net, inp.discount_percent, inp.discount_amount, inv_ccy)
    named = [_invoice_warehouse(k, lambda: ss.named_warehouse(ctx, item, li.warehouse))
             if ss.is_stock(item) and li.warehouse else None
             for k, ((item, _), li) in enumerate(zip(lines, inp.items))]
    stock = ss.StockPlan()
    if inp.submit:
        wanted = [ss.Issued(k, item, to_decimal(qty), _invoice_warehouse(k, lambda: ss.source(
            ctx, item, to_decimal(qty), warehouse_id=named[k]["warehouse"] if named[k] else None)), ss.ZERO)
            for k, (item, qty) in enumerate(lines) if ss.is_stock(item)]
        stock = ss.preview_issue(ctx, "sales_invoice", ctx.today, wanted)
    discounted = [p.amount - share for p, share in zip(
        priced, s.split_discount(ctx, [p.amount for p in priced], damt or Decimal(0), inv_ccy))]
    tax = s.plan_invoice_tax(ctx, cust["id"], priced, ctx.today, discounted,
                             _line_tax_names(inp, order, len(priced)), inv_ccy)
    if tax.by_tax:
        total = tax.total
    return InvoicePlan(cust, lines, priced, total, None, named, stock, net, dpct, damt, tax, inv_ccy, rate, spelling,
                       rate_date, custom, discounted)


def _stock_books(sh: Shown, ctx: Ctx, lines: list) -> None:
    """The stock lines of a posting as the card shows them: each account by name, up or down by its normal side."""
    for ln in lines:
        acc = ctx.conn.execute(select(m.account).where(m.account.c.id == ln.account_id)).mappings().one()
        debit = ln.debit > 0
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        sh.book(f"{acc['name']} ({acc['number']}) {sign}{sh.amount(ln.debit if debit else ln.credit)}")


def _stock_lines(sh: Shown, plan: ss.StockPlan) -> None:
    for i in plan.issued:
        sh.line("From", f"{i.source.name} ({fmt_qty(i.source.held)} on hand)")
        cost = f"Cost of goods sold {_money(sh, i.cost)}"
        sh.line("Cost", f"{cost} ({i.note})" if i.note else cost)


def _invoice_email_state(ctx: Ctx) -> tuple[bool, outbox.SenderSnapshot | None]:
    """Resolve through core only; a missing sender switches off email, not the invoice."""
    available = outbox.slot_available(ctx.conn, "send_message")
    try:
        sender = outbox.sender(ctx)
    except Refusal as refusal:
        if refusal.code != "no_email_sender":
            raise
        sender = None
    return available, sender


def preview_invoice(ctx: Ctx, inp: CreateInvoice) -> Preview:
    if inp.email and EMAIL_PLANNED:  # the whole request is refused, nothing saved
        raise Refusal(planned_text("emailing an invoice", EMAIL_PLANNED), "planned", capability="planned.messaging")
    plan = _resolve_invoice(ctx, inp)
    cust, priced, total = plan.customer, plan.priced, plan.total
    inv_ccy, home = plan.currency, plan.currency == ctx.currency
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    if plan.order:
        sh.line("Order", f"{plan.order['number']}: what has been delivered and not yet invoiced")
    if not home:
        sh.line("Currency", inv_ccy)
        if plan.custom_rate:
            sh.line("Rate", f"1 {inv_ccy} = {plan.rate_spelling} {ctx.currency} (custom)")
        else:
            sh.line("Rate", f"1 {inv_ccy} = {plan.rate_spelling} {ctx.currency} (stored {_display(plan.rate_date)})")
    by_line = {i.key: i for i in plan.stock.issued}
    for k, p in enumerate(priced):
        if home:
            value = f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}"
            slot = plan.tax.by_no.get(k + 1)
            for item in slot.taxes if slot is not None else []:
                value += f" plus {item['name']} {sh.amount(item['amount'])}"
        else:
            func = s.convert_to_books(ctx, p.amount, inv_ccy, plan.rate_spelling or "")
            value = (f"{fmt_qty(p.quantity)} x {p.item['name']} @ {fmt_rate(p.rate, inv_ccy)} = "
                     f"{fmt(p.amount, inv_ccy)} {inv_ccy} = {sh.amount(func)} {ctx.currency}")
            slot = plan.tax.by_no.get(k + 1)
            for item in slot.taxes if slot is not None else []:
                value += f" plus {item['name']} {fmt(item['amount'], inv_ccy)}"
        sh.line("Item", value)
        if home and not plan.order and inp.items[k].rate is not None:
            list_rate = to_decimal(p.item["standard_rate"])
            difference = p.amount - quantize(p.quantity * list_rate, ctx.currency)
            sh.line("List price", f"{sh.unit_price(list_rate)} each; difference {sh.amount(difference)}")
            if p.rate < list_rate * Decimal("0.5") or p.rate > list_rate * Decimal("1.5"):
                sh.warning("The stated rate is below 50% or above 150% of the list price.")
        if k in by_line:
            _stock_lines(sh, ss.StockPlan([by_line[k]]))
        elif plan.named[k]:
            sh.line("From", f"{plan.named[k]['name']}, when the draft is submitted")
        if not plan.order:
            if inp.items[k].rate is None:
                rate = fmt_rate(p.rate, ctx.currency).replace(",", "")
                sh.filled(f"items.{k}.rate", rate, "list_price",
                          f"{rate}: you did not send items.{k}.rate, and the list price is {rate}.")
            if ss.is_stock(p.item) and not inp.items[k].warehouse:
                wh = (by_line[k].source.name if k in by_line
                      else plan.named[k]["name"] if plan.named[k] else None)
                if wh is not None:
                    sh.filled(f"items.{k}.warehouse", wh, "only_one",
                              f"{wh}: you did not name a warehouse, and it is the only one.")
    if plan.discount_amount:
        if home:
            d.card_net_discount(sh, plan.net, plan.discount_percent, plan.discount_amount)
        else:
            func_net = s.convert_to_books(ctx, plan.net, inv_ccy, plan.rate_spelling or "")
            func_money = s.convert_to_books(ctx, plan.discount_amount, inv_ccy, plan.rate_spelling or "")
            _card_net_discount_ccy(sh, plan.net, plan.discount_percent, plan.discount_amount, inv_ccy,
                                     func_net, func_money)
    if home:
        sh.line("Total", _money(sh, total))
    else:
        func_total = s.convert_to_books(ctx, total, inv_ccy, plan.rate_spelling or "")
        sh.line("Total", f"{fmt(total, inv_ccy)} {inv_ccy} = {sh.amount(func_total)} {ctx.currency}")
    sh.line("Date", f"{ctx.today:%d %b %Y}")
    sh.line("Due", f"{ctx.today + timedelta(days=s.PAYMENT_TERMS_DAYS):%d %b %Y}")
    if inp.no_tax:
        sh.line("Tax", TAX_IGNORED_NOTICE)
    elif plan.tax.by_tax:
        if home:
            sh.line("Untaxed", f"{sh.amount(plan.tax.untaxed)} {sh.currency}")
            for item in plan.tax.by_tax:
                sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
        else:
            func_untaxed = s.convert_to_books(ctx, plan.tax.untaxed, inv_ccy, plan.rate_spelling or "")
            sh.line("Untaxed", f"{fmt(plan.tax.untaxed, inv_ccy)} {inv_ccy} = {sh.amount(func_untaxed)} {ctx.currency}")
            for item in plan.tax.by_tax:
                func = s.convert_to_books(ctx, item["amount"], inv_ccy, plan.rate_spelling or "")
                sh.line("Tax", f"{item['name']} on {fmt(item['base'], inv_ccy)} {inv_ccy} = "
                               f"{sh.amount(func)} {ctx.currency}")
    elif plan.tax.on:
        sh.line("Tax", s.NO_LINE_TAX)
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    email_state = _invoice_email_state(ctx) if inp.email else (False, None)
    email_ok, sender = email_state
    # Approval recomputes this preview under its chain/read-set locks and compares
    # the card digest before commit. Keep that snapshot for the final re-read.
    ctx.extra["sales_invoice_email"] = email_state
    if inp.email:
        if not inp.submit:
            sh.line("Email", "A draft is not emailed. Submit it, then email it.")
        elif not cust["email"]:
            sh.warning(f"{cust['name']} has no email address on file, so it can't be emailed.")
        elif not email_ok or sender is None:
            sh.warning("Email isn't set up, so it won't be sent. You can download it instead.")
        else:
            sh.line("Email to", cust["email"])
            sh.line("Email from address", sender.from_address)
            sh.line("Email from name", sender.from_name)
            sh.line("Email reply-to", sender.reply_to or "None")
            s.invoice_email(cust, "[invoice number]", priced, total,
                            ctx.today + timedelta(days=s.PAYMENT_TERMS_DAYS), ctx, shown=sh,
                            currency=inv_ccy)
            sh.line("Email text", "The sent email will use this exact text with the invoice number filled in "
                    "when the invoice is approved.")
    if inp.submit:
        untaxed = plan.tax.untaxed if plan.tax.by_tax else None
        taxes = plan.tax.by_tax if plan.tax.by_tax else None
        sale_bases = None
        if not home:
            taxed_by_no = plan.tax.by_no if plan.tax.by_tax else None
            sale_bases = s.sale_leg_bases(plan.discounted, taxed_by_no,
                                          list(range(1, len(priced) + 1)))
        if home:
            posting = s.invoice_posting_lines(ctx, cust["id"], total, untaxed, taxes)
        else:
            posting = s.invoice_posting_lines(ctx, cust["id"], total, untaxed, taxes, currency=inv_ccy,
                                             rate=plan.rate, rate_spelling=plan.rate_spelling,
                                             lines=plan.discounted, sale_bases=sale_bases)
        # no card for a posting the books would refuse; the invoice does not exist yet, so no voucher id
        ledger.check_post(ctx, ctx.today, "sales_invoice", None, posting + plan.stock.lines)
        if home:
            sh.book(f"Accounts Receivable ({cust['name']}) +{sh.amount(total)}")
            sh.book(f"Sales +{sh.amount(plan.tax.untaxed if plan.tax.by_tax else total)}")
            for item in plan.tax.by_tax:
                sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
        else:
            func_total = s.convert_to_books(ctx, total, inv_ccy, plan.rate_spelling or "")
            sh.book(f"Accounts Receivable ({cust['name']}) +{fmt(total, inv_ccy)} {inv_ccy} = "
                    f"{sh.amount(func_total)} {ctx.currency}")
            credits = sale_bases if sale_bases is not None else (plan.discounted or [])
            line_functionals = [s.convert_to_books(ctx, amt, inv_ccy, plan.rate_spelling or "")
                                for amt in credits]
            for amt, func in zip(credits, line_functionals):
                sh.book(f"Sales +{fmt(amt, inv_ccy)} {inv_ccy} = {sh.amount(func)} {ctx.currency}")
            tax_functionals = []
            for item in plan.tax.by_tax:
                func = s.convert_to_books(ctx, item["amount"], inv_ccy, plan.rate_spelling or "")
                tax_functionals.append(func)
                sh.book(f"{item['name']} +{fmt(item['amount'], inv_ccy)} {inv_ccy} = {sh.amount(func)} "
                        f"{ctx.currency}")
            remainder = (sum(line_functionals, Decimal(0)) + sum(tax_functionals, Decimal(0)) - func_total)
            if remainder != 0:
                exchange = ledger.account_by_type(ctx, "exchange_gain_loss_realised")
                if remainder > 0:
                    sh.book(f"{exchange['name']} ({exchange['number']}) +{sh.amount(remainder)}")
                else:
                    sh.book(f"{exchange['name']} ({exchange['number']}) +{sh.amount(-remainder)}")
        _stock_books(sh, ctx, plan.stock.lines)
        if plan.order:
            sh.book("No cost of goods sold: the deliveries posted it.")
        sh.title("Create and submit a sales invoice")
    else:
        sh.book("Nothing posts to the books until the draft is submitted.")
        sh.title("Save a draft sales invoice")
    token = _token(cust["id"], cust["email"], ctx.today, "send_message", email_ok,
                   sender and (sender.from_address, sender.from_name, sender.reply_to),
                   plan.order and plan.order["id"], plan.net, plan.discount_percent, plan.discount_amount,
                   plan.tax.on, plan.currency, plan.rate_spelling, plan.rate_date, plan.custom_rate,
                   *[(p.item["id"], p.rate, p.quantity) for p in priced],
                   *[(n, item["tax_id"], item["base"], item["amount"])
                     for n, slot in sorted(plan.tax.by_no.items()) for item in slot.taxes],
                   *[(i.key, i.source.warehouse, i.cost) for i in plan.stock.issued],
                   *[n and n["warehouse"] for n in plan.named])
    return Preview(sh.card(), token)


def commit_invoice(ctx: Ctx, inp: CreateInvoice, key: str) -> Result:
    plan = _resolve_invoice(ctx, inp)
    cust = plan.customer
    approved = ctx.extra["sales_invoice_email"] if inp.email else (False, None)

    def check_email() -> None:
        if inp.email and _invoice_email_state(ctx) != approved:
            # Core rolls back the entire approval and makes a fresh card for
            # this exception, including drift after its initial digest check.
            from erpclaw_core.approvals import _Changed
            raise _Changed()

    check_email()
    email_ok, sender = approved
    send = inp.email and inp.submit and bool(cust["email"]) and email_ok and sender is not None
    r = s.create_invoice(ctx, cust, plan.lines, ctx.today, submit=inp.submit, email=send, operation_key=key,
                         warehouses=[n and n["warehouse"] for n in plan.named], order=plan.order,
                         sender=sender, email_check=check_email, rates=[li.rate for li in inp.items] if not plan.order else None,
                         discount_percent=inp.discount_percent, discount_amount=inp.discount_amount,
                         line_taxes=_line_tax_names(inp, plan.order, len(plan.priced)),
                         currency=plan.currency, rate_spelling=plan.rate_spelling)
    return _invoice_result(ctx, r["number"], cust["name"], r["total"], r["due"], r["submitted"], r["email_to"],
                           r["currency"], r["rate"], r["functional_total"])


def _invoice_result(ctx, number, customer, total, due, submitted, email_to, currency=None, rate_spelling=None,
                    functional_total=None) -> Result:
    what = "Saved and submitted" if submitted else "Saved draft"
    sh = Shown(ctx.currency)
    if currency is None or currency == ctx.currency:
        shown = _money(sh, total, "total", number)
        text = f"{what} invoice {number} for {customer}: {shown}, due {due:%d %b %Y}."
        if email_to:
            text += f" Email to {email_to} queued."
        return Result(text, {"number": number, "total": str(total)}, [shown], sh.amounts)
    foreign_text = fmt(to_decimal(total), currency)
    functional_text = sh.amount(to_decimal(functional_total), "total", number)
    shown = f"{foreign_text} {currency} = {functional_text} {ctx.currency}"
    text = f"{what} invoice {number} for {customer}: {shown}, due {due:%d %b %Y}."
    if email_to:
        text += f" Email to {email_to} queued."
    data = {"number": number, "total": str(total), "currency": currency, "rate": rate_spelling}
    return Result(text, data, [shown], sh.amounts)


def invoice_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.invoice).where(t.invoice.c.operation_key == key)).mappings().first()
    if r is None:
        return None
    rate = format(to_decimal(r["rate"]), "f") if r["rate"] is not None else None
    return _invoice_result(ctx, r["number"], s.customer_name(ctx, r["customer_id"]), r["total"], r["due_date"],
                           r["status"] != "draft", None, r["currency"], rate, r["functional_total"])


# ---------- read sets ----------

def _period(ctx: Ctx, d) -> tuple[str, str]:
    return ("fiscal_period", ledger.find_period(ctx, d)["id"])


def read_set_invoice(ctx: Ctx, inp: CreateInvoice) -> list[tuple[str, str]]:
    plan = _resolve_invoice(ctx, inp)
    order = [("sales_order", plan.order["id"])] if plan.order else []
    email_rows = []
    if inp.email:
        email_rows.append(("plugin_install", "email"))  # absence is bound too
        _, sender = _invoice_email_state(ctx)
        if sender is not None and sender.read_entry is not None:
            email_rows.append(sender.read_entry)
    tax_rows = [("tax_rate", tid) for tid in plan.tax.rate_ids]
    if any(_line_tax_names(inp, plan.order, len(plan.priced))):
        exempt = s.exempt_row_id(ctx, plan.customer["id"])
        if exempt is not None:
            tax_rows.append(("tax_exempt_party", exempt))
    rate_rows = []
    if plan.currency != ctx.currency and not plan.custom_rate and plan.rate_date is not None:
        rate_id = _rate_row_id(ctx, plan.currency, plan.rate_date)
        if rate_id is not None:
            rate_rows.append(("currency_rate", rate_id))
    return [("company", ctx.company_id), ("party", plan.customer["id"]), _period(ctx, ctx.today), *order, *email_rows,
            *[("item", item["id"]) for item, _ in plan.lines], *plan.stock.read_set, *tax_rows, *rate_rows]


def _invoice_rows(ctx: Ctx, inv: dict) -> list[tuple[str, str]]:
    """The invoice, its customer (the card shows the name) and its lines."""
    return [("sales_invoice", inv["id"]), ("party", inv["customer_id"]),
            *[("sales_invoice_line", ln["id"]) for ln in s.invoice_lines(ctx, inv["id"])]]


def _submit_stock(ctx: Ctx, inv: dict, lines: list[dict]) -> ss.StockPlan:
    """A draft's stock lines as its submission would issue them now."""
    return ss.preview_issue(ctx, "sales_invoice", inv["posting_date"], ss.draft_issues(ctx, lines))


def read_set_submit(ctx: Ctx, inp) -> list[tuple[str, str]]:
    inv = s.find_invoice(ctx, inp.invoice)
    stored = s.read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
    lines = s.check_draft(ctx, inv, stored)
    tax_rows = ([("tax_line", i) for i in stored.stored_ids] + [("tax_rate", i) for i in stored.rate_ids]
                if stored is not None else [])
    return [("company", ctx.company_id), _period(ctx, inv["posting_date"]), *_invoice_rows(ctx, inv),
            *[("item", ln["item_id"]) for ln in lines], *_submit_stock(ctx, inv, lines).read_set, *tax_rows]




# ---------- submit_invoice ----------

class SubmitInvoice(Input):
    invoice: str = Field(description="The draft invoice's number as the owner named it, e.g. INV-2026-00003.",
                         max_length=30)


def preview_submit(ctx: Ctx, inp: SubmitInvoice) -> Preview:
    inv = s.find_invoice(ctx, inp.invoice)
    stored = s.read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
    lines = s.check_draft(ctx, inv, stored)  # a draft of this company, in an open period, its lines adding up
    stock = _submit_stock(ctx, inv, lines)
    untaxed = stored.untaxed if stored is not None and stored.by_tax else None
    taxes = stored.by_tax if stored is not None and stored.by_tax else None
    inv_ccy, home = inv["currency"] or ctx.currency, (inv["currency"] or ctx.currency) == ctx.currency
    spelling = format(to_decimal(inv["rate"]), "f") if inv["rate"] is not None else None
    if home:
        posting = s.invoice_posting_lines(ctx, inv["customer_id"], inv["total"], untaxed, taxes)
    else:
        discounted = [ln["amount"] - share for ln, share in zip(
            lines, s.split_discount(ctx, [ln["amount"] for ln in lines],
                                    inv["discount_amount"] or Decimal(0), inv_ccy))]
        taxed_by_no = stored.by_no if stored is not None and stored.by_tax else None
        numbers = [ln["line_no"] if ln["line_no"] is not None else pos
                   for pos, ln in enumerate(lines, 1)]
        sale_bases = s.sale_leg_bases(discounted, taxed_by_no, numbers)
        posting = s.invoice_posting_lines(ctx, inv["customer_id"], inv["total"], untaxed, taxes, currency=inv_ccy,
                                          rate=to_decimal(inv["rate"]), rate_spelling=spelling, lines=discounted,
                                          sale_bases=sale_bases)
    ledger.check_post(ctx, inv["posting_date"], "sales_invoice", inv["id"],  # the posting it will make
                      posting + stock.lines)
    name = s.customer_name(ctx, inv["customer_id"])
    items = dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_([ln["item_id"] for ln in lines]))).all())
    sh = Shown(ctx.currency)
    sh.line("Invoice", inv["number"])
    sh.line("Customer", _label(ctx, inv["customer_id"]))
    if not home:
        assert spelling is not None
        sh.line("Currency", inv_ccy)
        sh.line("Rate", _rate_label(ctx, inv["posting_date"], inv_ccy, spelling, to_decimal(inv["rate"])))
    by_line = {i.key: i for i in stock.issued}
    for pos, ln in enumerate(lines, 1):
        if home:
            value = (f"{fmt_qty(ln['quantity'])} x {items[ln['item_id']]} @ {sh.unit_price(ln['rate'])} = "
                     f"{sh.amount(ln['amount'])}")
            slot = stored.by_no.get(ln["line_no"] if ln["line_no"] is not None else pos) \
                if stored is not None else None
            for item in slot.taxes if slot is not None else []:
                value += f" plus {item['name']} {sh.amount(item['amount'])}"
        else:
            func = s.convert_to_books(ctx, ln["amount"], inv_ccy, spelling or "")
            value = (f"{fmt_qty(ln['quantity'])} x {items[ln['item_id']]} @ {fmt_rate(ln['rate'], inv_ccy)} = "
                     f"{fmt(ln['amount'], inv_ccy)} {inv_ccy} = {sh.amount(func)} {ctx.currency}")
            slot = stored.by_no.get(ln["line_no"] if ln["line_no"] is not None else pos) \
                if stored is not None else None
            for item in slot.taxes if slot is not None else []:
                value += f" plus {item['name']} {fmt(item['amount'], inv_ccy)}"
        sh.line("Item", value)
        if ln["id"] in by_line:
            _stock_lines(sh, ss.StockPlan([by_line[ln["id"]]]))
    if inv["discount_amount"]:
        net = sum((ln["amount"] for ln in lines), Decimal(0))
        if home:
            d.card_net_discount(sh, net, inv["discount_percent"], inv["discount_amount"])
        else:
            func_net = s.convert_to_books(ctx, net, inv_ccy, spelling or "")
            func_money = s.convert_to_books(ctx, inv["discount_amount"], inv_ccy, spelling or "")
            _card_net_discount_ccy(sh, net, inv["discount_percent"], inv["discount_amount"], inv_ccy,
                                 func_net, func_money)
    if home:
        sh.line("Total", _money(sh, inv["total"]))
    else:
        sh.line("Total", f"{fmt(inv['total'], inv_ccy)} {inv_ccy} = "
                         f"{sh.amount(inv['functional_total'])} {ctx.currency}")
    sh.line("Date", f"{inv['posting_date']:%d %b %Y}")
    sh.line("Due", f"{inv['due_date']:%d %b %Y}")
    if stored is not None and stored.by_tax:
        if home:
            sh.line("Untaxed", f"{sh.amount(stored.untaxed)} {sh.currency}")
            for item in stored.by_tax:
                sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
        else:
            func_untaxed = s.convert_to_books(ctx, stored.untaxed, inv_ccy, spelling or "")
            sh.line("Untaxed", f"{fmt(stored.untaxed, inv_ccy)} {inv_ccy} = {sh.amount(func_untaxed)} {ctx.currency}")
            for item in stored.by_tax:
                func = s.convert_to_books(ctx, item["amount"], inv_ccy, spelling or "")
                sh.line("Tax", f"{item['name']} on {fmt(item['base'], inv_ccy)} {inv_ccy} = "
                               f"{sh.amount(func)} {ctx.currency}")
    elif s.tax_on(ctx):
        sh.line("Tax", s.NO_LINE_TAX)
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    if home:
        sh.book(f"Accounts Receivable ({name}) +{sh.amount(inv['total'])}")
        sh.book(f"Sales +{sh.amount(stored.untaxed if stored is not None and stored.by_tax else inv['total'])}")
        for item in stored.by_tax if stored is not None else []:
            sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
    else:
        sh.book(f"Accounts Receivable ({name}) +{fmt(inv['total'], inv_ccy)} {inv_ccy} = "
                f"{sh.amount(inv['functional_total'])} {ctx.currency}")
        credits = sale_bases if sale_bases is not None else discounted
        line_functionals = [s.convert_to_books(ctx, amt, inv_ccy, spelling or "") for amt in credits]
        for amt, func in zip(credits, line_functionals):
            sh.book(f"Sales +{fmt(amt, inv_ccy)} {inv_ccy} = {sh.amount(func)} {ctx.currency}")
        tax_functionals = []
        for item in stored.by_tax if stored is not None else []:
            func = s.convert_to_books(ctx, item["amount"], inv_ccy, spelling or "")
            tax_functionals.append(func)
            sh.book(f"{item['name']} +{fmt(item['amount'], inv_ccy)} {inv_ccy} = {sh.amount(func)} {ctx.currency}")
        remainder = (sum(line_functionals, Decimal(0)) + sum(tax_functionals, Decimal(0))
                     - to_decimal(inv["functional_total"]))
        if remainder != 0:
            exchange = ledger.account_by_type(ctx, "exchange_gain_loss_realised")
            if remainder > 0:
                sh.book(f"{exchange['name']} ({exchange['number']}) +{sh.amount(remainder)}")
            else:
                sh.book(f"{exchange['name']} ({exchange['number']}) +{sh.amount(-remainder)}")
    _stock_books(sh, ctx, stock.lines)
    sh.title("Submit a draft sales invoice")
    kept = ([(n, item["tax_id"], item["base"], item["amount"])
             for n, slot in sorted(stored.by_no.items()) for item in slot.taxes]
            if stored is not None else [])
    token = _token(inv["id"], inv["status"], inv["total"], inv["discount_percent"], inv["discount_amount"],
                   inv["posting_date"], inv["customer_id"], s.tax_on(ctx), inv["currency"], spelling,
                   inv["functional_total"],
                   *[(ln["id"], ln["item_id"], ln["quantity"], ln["rate"], ln["amount"]) for ln in lines],
                   *kept, *[(i.key, i.source.warehouse, i.cost) for i in stock.issued])
    return Preview(sh.card(), token)


def commit_submit(ctx: Ctx, inp: SubmitInvoice, key: str) -> Result:
    inv = s.find_invoice(ctx, inp.invoice)
    r = s.submit_draft(ctx, inv["id"], key)
    return _submit_result(ctx, r, r["posting"].seq)


def _submit_result(ctx: Ctx, inv: dict, seq: int) -> Result:
    sh = Shown(ctx.currency)
    if (inv.get("currency") or ctx.currency) == ctx.currency:
        shown = _money(sh, inv["total"], "total", inv["number"])
    else:
        foreign_text = fmt(to_decimal(inv["total"]), inv["currency"])
        functional_text = sh.amount(to_decimal(inv["functional_total"]), "total", inv["number"])
        shown = f"{foreign_text} {inv['currency']} = {functional_text} {ctx.currency}"
    text = (f"Submitted invoice {inv['number']} for {s.customer_name(ctx, inv['customer_id'])}: "
            f"{shown}, due {inv['due_date']:%d %b %Y}.")
    return Result(text, {"number": inv["number"], "total": str(inv["total"]), "posting_seq": seq}, [shown],
                  sh.amounts)


def submit_by_key(ctx: Ctx, key: str) -> Result | None:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.submit_operation_key == key)).mappings().first()
    if inv is None:
        return None
    return _submit_result(ctx, dict(inv), ledger.posting_for_voucher(ctx, "sales_invoice", inv["id"])["seq"])


# ---------- record_payment ----------

class RecordPayment(Input):
    customer: str | None = Field(
        default=None, max_length=200,
        description=("Leave this out when the owner named an invoice. "
                     "Else the customer name exactly as the owner said it."))
    amount: Number = Field(
        description=("Amount received, exactly as the owner said. An amount above what is owed is allowed; "
                     "the rest stays as the customer's credit."))
    invoice: str | None = Field(
        default=None, max_length=30,
        description=("Invoice number, only if the owner named one. Never look one up to fill this. When the "
                     "owner said oldest, set oldest_first and leave this out."))
    oldest_first: bool = Field(default=False, description=(
        "true when the owner wants the money put on the oldest unpaid invoice, in any words; "
        "then leave invoice out."))
    date: dt.date | None = Field(
        default=None, description="The date received, only if the owner said one (ISO).")
    account: str | None = Field(
        default=None, max_length=200, description="The bank account the money went into, only if the owner named one.")
    method: str | None = Field(
        default=None, max_length=60, description="How it was paid if the owner said, e.g. 'bank transfer', 'check'.")
    reference: str | None = Field(
        default=None, max_length=140, description="A reference the owner gave, e.g. a cheque or transfer number.")
    currency: Annotated[str | None, BeforeValidator(_upper)] = Field(
        default=None, min_length=3, max_length=3,
        description="The payment currency. It must match the invoice currency.")
    rate: str | None = Field(
        default=None, max_length=40,
        description="Custom rate for this payment only. Leave empty for the stored rate.")


def _payment_plan(ctx: Ctx, inp: RecordPayment) -> s.PaymentPlan:
    invoice = s.find_invoice(ctx, inp.invoice) if inp.invoice else None
    sent_currency = inp.currency.strip().upper() if isinstance(inp.currency, str) and inp.currency.strip() else None
    if isinstance(inp.rate, str):
        sent_rate = inp.rate.strip() or None
    else:
        sent_rate = inp.rate
    if invoice is None and (sent_currency is not None or sent_rate is not None):
        raise Refusal("Name the invoice to pay it in another currency.", "foreign_needs_invoice")
    if invoice is not None:
        cust = dict(ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                           m.party.c.id == invoice["customer_id"])).mappings().one())
        if inp.customer:
            said = find_customer(ctx, inp.customer)
            if said["id"] != cust["id"]:
                raise Refusal(f"{invoice['number']} is {cust['name']}'s invoice, not {said['name']}'s. Is the payment "
                              f"from {cust['name']}?", "customer_ambiguous", options=[cust["name"]])
    elif inp.customer:
        cust = find_customer(ctx, inp.customer)
    else:
        raise Refusal("Which customer paid?", "customer_missing")
    return s.plan_payment(ctx, cust, inp.amount, inp.date or ctx.today, invoice=invoice,
                          oldest_first=inp.oldest_first, account=inp.account, method=inp.method,
                          reference=inp.reference, currency=inp.currency, rate=inp.rate)


def _opening_label(item: dict, customer: str) -> str:
    return "opening balance " + (item["old_reference"] or f"{customer}, position {item['opening_sequence']}")


def preview_payment(ctx: Ctx, inp: RecordPayment) -> Preview:
    plan = _payment_plan(ctx, inp)
    name, sh = plan.customer["name"], Shown(ctx.currency)
    foreign = plan.rate is not None
    pay_ccy = plan.currency or ctx.currency
    sh.line("Customer", customer_label(ctx, plan.customer))
    if foreign:
        assert plan.rate_spelling is not None and plan.functional_amount is not None
        sh.line("Currency", pay_ccy)
        if plan.custom_rate:
            sh.line("Rate", f"1 {pay_ccy} = {plan.rate_spelling} {ctx.currency} (custom)")
        else:
            sh.line("Rate", f"1 {pay_ccy} = {plan.rate_spelling} {ctx.currency} (stored {_display(plan.rate_date)})")
        sh.line("Amount received",
                f"{fmt(plan.amount, pay_ccy)} {pay_ccy} = {sh.amount(plan.functional_amount)} {ctx.currency}")
    else:
        sh.line("Amount received", _money(sh, plan.amount))
    sh.line("Date", f"Received {plan.received:%d %b %Y}")
    sh.line("Account", f"{plan.bank['number']} {plan.bank['name']}")
    sh.line("Method", plan.method or "not stated (will be saved as not recorded)")
    if plan.reference:
        sh.line("Reference", plan.reference)
    if foreign:
        for pos, (inv, amt) in enumerate(plan.allocations):
            after = "paid" if amt == to_decimal(inv["outstanding"]) else "partly paid"
            bloc = plan.allocation_bs[pos] if pos < len(plan.allocation_bs) else amt
            gain = plan.allocation_gains[pos] if pos < len(plan.allocation_gains) else Decimal(0)
            floc = bloc + gain
            sh.line("Applied to",
                    f"{inv['number']} ({fmt(amt, pay_ccy)} {pay_ccy} = {sh.amount(floc)} {ctx.currency} of "
                    f"{fmt(inv['outstanding'], pay_ccy)} {pay_ccy} = "
                    f"{sh.amount(inv['functional_outstanding'])} {ctx.currency} outstanding), now {after}")
            if gain > 0:
                sh.line("Exchange gain", f"{sh.amount(gain)} {ctx.currency}")
            elif gain < 0:
                sh.line("Exchange loss", f"{sh.amount(-gain)} {ctx.currency}")
    else:
        for inv, amt in plan.allocations:
            after = "paid" if amt == to_decimal(inv["outstanding"]) else "partly paid"
            sh.line("Applied to", f"{inv['number']} ({sh.amount(amt)} of {sh.amount(inv['outstanding'])} outstanding), "
                                  f"now {after}")
    for item, amt in plan.opening_allocations:
        after = "paid" if amt == to_decimal(item["outstanding"]) else "partly paid"
        sh.line("Applied to", f"{_opening_label(item, name)} ({sh.amount(amt)} of "
                f"{sh.amount(item['outstanding'])} outstanding), now {after}")
    if plan.unallocated > 0:
        if foreign:
            assert plan.rate_spelling is not None
            func_left = s.convert_to_books(ctx, plan.unallocated, pay_ccy, plan.rate_spelling)
            sh.line("Credit left",
                    f"{fmt(plan.unallocated, pay_ccy)} {pay_ccy} = {sh.amount(func_left)} {ctx.currency}")
        else:
            sh.line("Credit left", _money(sh, plan.unallocated))
    if inp.invoice and not inp.customer:
        cust_name = plan.customer["name"]
        inv_number = plan.allocations[0][0]["number"] if plan.allocations else inp.invoice.strip()
        sh.filled("customer", cust_name, "from_invoice",
                  f"{cust_name}: you did not send customer, and {inv_number} is {cust_name}'s invoice.")
    if inp.invoice is None and plan.allocations:
        number = plan.allocations[0][0]["number"]
        sh.filled("invoice", number, "oldest_open",
                  f"{number}: you did not send invoice, and it is the oldest open one.")
    if inp.account is None:
        label = f"{plan.bank['number']} {plan.bank['name']}"
        if "Detail" in plan.bank:
            sh.filled("account", label, "default_account",
                      f"{label}: you did not name an account, and it is the default bank account.")
        else:
            sh.filled("account", label, "only_one",
                      f"{label}: you did not name an account, and it is the only bank account.")
    if inp.date is None:
        iso = plan.received.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if inp.method is None:
        sh.filled("method", "not recorded", "standard",
                  "not recorded: you did not send method, so not recorded is saved.")
    sh.line("Tax", "A payment carries no tax of its own.")
    if foreign:
        assert plan.functional_amount is not None and plan.rate_spelling is not None
        sh.book(f"{plan.bank['name']} ({plan.bank['number']} {plan.bank['name']}) "
                f"+{sh.amount(plan.functional_amount)}")
        sh.book(f"{plan.receivable['name']} ({name}) -{fmt(plan.amount, pay_ccy)} {pay_ccy} = "
                f"{sh.amount(plan.functional_amount)} {ctx.currency}")
        for gain in plan.allocation_gains:
            if gain == 0:
                continue
            assert plan.exchange is not None
            if gain > 0:
                sh.book(f"{plan.receivable['name']} ({name}) +{sh.amount(gain)}")
                sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) -{sh.amount(gain)}")
            else:
                sh.book(f"{plan.receivable['name']} ({name}) -{sh.amount(-gain)}")
                sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) +{sh.amount(-gain)}")
    else:
        sh.book(f"{plan.bank['name']} ({plan.bank['number']} {plan.bank['name']}) +{sh.amount(plan.amount)}")
        sh.book(f"{plan.receivable['name']} ({name}) -{sh.amount(plan.amount)}")
    if plan.unallocated > 0:
        where = (f"more than {name} owes on {plan.allocations[0][0]['number']}" if inp.invoice and plan.allocations
                 else f"more than {name} owes on open invoices and opening balances" if plan.opening_allocations
                 else f"more than {name} owes on open invoices" if plan.allocations
                 else f"not applied to any invoice ({name} has none open on that date)")
        if foreign:
            assert plan.functional_amount is not None and plan.rate_spelling is not None
            func_left = s.convert_to_books(ctx, plan.unallocated, pay_ccy, plan.rate_spelling)
            sh.warning(f"{fmt(plan.amount, pay_ccy)} {pay_ccy} = {sh.amount(plan.functional_amount)} {ctx.currency} "
                       f"is {where}; {fmt(plan.unallocated, pay_ccy)} {pay_ccy} = {sh.amount(func_left)} "
                       f"{ctx.currency} stays as credit in {name}'s favour.")
        else:
            sh.warning(f"{_money(sh, plan.amount)} is {where}; {_money(sh, plan.unallocated)} stays as credit in "
                       f"{name}'s favour.")
    for inv in plan.skipped:
        sh.warning(f"{inv['number']} is dated {inv['posting_date']:%d %b %Y}, after this payment, so it was left out.")
    for item in plan.skipped_opening:
        sh.warning(f"{_opening_label(item, name)} is dated {item['posting_date']:%d %b %Y}, after this payment, so it was left out.")
    for d in plan.duplicates:
        if foreign:
            dup_amt = to_decimal(d["amount"])
            if d["rate"] is not None:
                dup_func = s.convert_to_books(ctx, dup_amt, pay_ccy, format(to_decimal(d["rate"]), "f"))
            else:
                dup_func = dup_amt
            sh.warning(f"{name} already has a {fmt(dup_amt, pay_ccy)} {pay_ccy} = {sh.amount(dup_func)} "
                       f"{ctx.currency} payment on {d['posting_date']:%d %b %Y} ({d['number']}). "
                       "Is this a second payment?")
        else:
            sh.warning(f"{name} already has a {_money(sh, to_decimal(d['amount']))} payment on "
                       f"{d['posting_date']:%d %b %Y} ({d['number']}). Is this a second payment?")
    sh.title("Record a customer payment")
    token = _token(plan.customer["id"], plan.received, plan.bank["id"], plan.amount,
                   *[(i["id"], i["status"], i["outstanding"]) for i, _ in plan.allocations + plan.opening_allocations],
                   *[d["id"] for d in plan.duplicates])
    return Preview(sh.card(), token)


def read_set_payment(ctx: Ctx, inp) -> list[tuple[str, str]]:
    plan = _payment_plan(ctx, inp)
    rate_rows: list[tuple[str, str]] = []
    pay_ccy = plan.currency or ctx.currency
    if pay_ccy != ctx.currency and not plan.custom_rate and plan.rate_date is not None:
        rate_id = _rate_row_id(ctx, pay_ccy, plan.rate_date)
        if rate_id is not None:
            rate_rows.append(("currency_rate", rate_id))
    rows: list[tuple[str, str]] = [
        ("company", ctx.company_id), ("party", plan.customer["id"]), _period(ctx, plan.received),
        ("account", plan.bank["id"]), ("account", plan.receivable["id"]),
        *[("sales_invoice", inv["id"]) for inv, _ in plan.allocations],
        *plan.opening_read_set, *rate_rows]
    if inp.account is None and "Detail" in plan.bank:
        rows.append(("bank_account_detail", plan.bank["Detail"]))
    return rows


def _payment_text(ctx: Ctx, pay: dict) -> Result:
    """The result of a payment, rendered from its stored rows: the commit and the read-back say the same."""
    pay_ccy = pay.get("currency") or ctx.currency
    if pay_ccy == ctx.currency:
        allocs = ctx.conn.execute(select(t.allocation.c.amount, t.allocation.c.invoice_id, t.invoice.c.number,
                                         t.invoice.c.total).join(
            t.invoice, t.invoice.c.id == t.allocation.c.invoice_id).where(
            t.allocation.c.payment_id == pay["id"]).order_by(t.invoice.c.posting_date, t.invoice.c.number)).all()

        def seq_of(payment_id):
            return select(m.posting.c.seq).where(m.posting.c.company_id == ctx.company_id,
                                                 m.posting.c.voucher_type == "sales_payment",
                                                 m.posting.c.voucher_id == payment_id).scalar_subquery()

        def status_then(a) -> str:
            """The invoice's status just after this payment, from the allocations of payments posted up to it, in the
            ledger's own order (its sequence, taken under the chain head: never tied, never out of order), so a later
            payment never changes this text."""
            reversal = m.posting.alias("payment_reversal")
            upto = ctx.conn.execute(select(t.allocation.c.amount).join(
                t.payment, t.payment.c.id == t.allocation.c.payment_id).join(
                m.posting, (m.posting.c.voucher_type == "sales_payment") & (m.posting.c.voucher_id == t.payment.c.id)
                & (m.posting.c.company_id == t.payment.c.company_id)).where(
                t.allocation.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
                ~select(reversal.c.id).where(reversal.c.reverses_posting_id == m.posting.c.id,
                                             reversal.c.seq <= seq_of(pay["id"])).exists())).scalars()
            credits = ctx.conn.execute(select(t.credit_note.c.total).join(
                m.posting, (m.posting.c.voucher_type == "sales_credit_note") &
                (m.posting.c.voucher_id == t.credit_note.c.id) &
                (m.posting.c.company_id == t.credit_note.c.company_id)).where(
                t.credit_note.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]))).scalars()
            given = ctx.conn.execute(select(t.discount.c.amount).join(
                m.posting, (m.posting.c.voucher_type == d.VOUCHER) &
                (m.posting.c.voucher_id == t.discount.c.id) &
                (m.posting.c.company_id == t.discount.c.company_id)).where(
                t.discount.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]))).scalars()
            written = ctx.conn.execute(select(t.writeoff.c.amount).join(
                m.posting, (m.posting.c.voucher_type == wo.VOUCHER) &
                (m.posting.c.voucher_id == t.writeoff.c.id) &
                (m.posting.c.company_id == t.writeoff.c.company_id)).where(
                t.writeoff.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]))).scalars()
            left = to_decimal(a.total) - sum((to_decimal(x) for x in upto), Decimal(0)) - \
                sum((to_decimal(x) for x in credits), Decimal(0)) - \
                sum((to_decimal(x) for x in given), Decimal(0)) - \
                sum((to_decimal(x) for x in written), Decimal(0))
            return "paid" if left == 0 else "partly paid"
        name, amount = s.customer_name(ctx, pay["customer_id"]), to_decimal(pay["amount"])
        sh = Shown(ctx.currency)
        received = _money(sh, amount, "amount", pay["number"])
        text = f"Recorded {pay['number']}: {received} from {name}, received {pay['posting_date']:%d %b %Y}"
        text += f" by {pay['method']}." if pay["method"] else "."
        figures = [received]
        if allocs:
            applied = [_money(sh, to_decimal(a.amount), "applied", a.number) for a in allocs]
            text += " Applied to " + "; ".join(f"{a.number} {x} (now {status_then(a)})" for a, x in zip(allocs, applied)) + "."
            figures += applied
        opening = ctx.conn.execute(select(t.opening_allocation.c.amount.label("applied"), m.customer_opening_receivable)
            .join(m.customer_opening_receivable, m.customer_opening_receivable.c.id == t.opening_allocation.c.receivable_id)
            .where(t.opening_allocation.c.company_id == ctx.company_id, t.opening_allocation.c.payment_id == pay["id"])
            .order_by(m.customer_opening_receivable.c.opening_sequence)).mappings().all()
        if opening:
            parts = []
            for row in opening:
                label = _opening_label(row, name)
                value = _money(sh, to_decimal(row["applied"]), "applied", label)
                reversal = m.posting.alias("opening_payment_reversal")
                upto = ctx.conn.execute(select(t.opening_allocation.c.amount).join(
                    t.payment, t.payment.c.id == t.opening_allocation.c.payment_id).join(
                    m.posting, (m.posting.c.voucher_type == "sales_payment") &
                    (m.posting.c.voucher_id == t.payment.c.id) &
                    (m.posting.c.company_id == t.payment.c.company_id)).where(
                    t.opening_allocation.c.receivable_id == row["id"], m.posting.c.seq <= seq_of(pay["id"]),
                    ~select(reversal.c.id).where(reversal.c.reverses_posting_id == m.posting.c.id,
                        reversal.c.seq <= seq_of(pay["id"])).exists())).scalars()
                remaining = to_decimal(row["amount"]) - sum((to_decimal(x) for x in upto), Decimal(0))
                status = "paid" if remaining == 0 else "partly paid"
                parts.append(f"{label} {value} (now {status})")
                figures.append(value)
            text += " Applied to " + "; ".join(parts) + "."
        left = to_decimal(pay["unallocated"])
        if left > 0:
            credit = _money(sh, left, "credit", pay["number"])
            text += f" {credit} stays as credit in {name}'s favour."
            figures.append(credit)
        return Result(text, {"number": pay["number"], "amount": str(amount)}, figures, sh.amounts)
    allocs = ctx.conn.execute(select(t.allocation.c.amount, t.allocation.c.functional_amount,
                                     t.allocation.c.invoice_id, t.invoice.c.number, t.invoice.c.total).join(
        t.invoice, t.invoice.c.id == t.allocation.c.invoice_id).where(
        t.allocation.c.payment_id == pay["id"]).order_by(t.invoice.c.posting_date, t.invoice.c.number)).all()

    def seq_of(payment_id):
        return select(m.posting.c.seq).where(m.posting.c.company_id == ctx.company_id,
                                             m.posting.c.voucher_type == "sales_payment",
                                             m.posting.c.voucher_id == payment_id).scalar_subquery()

    def status_then(a) -> str:
        reversal = m.posting.alias("payment_reversal")
        upto = ctx.conn.execute(select(t.allocation.c.amount).join(
            t.payment, t.payment.c.id == t.allocation.c.payment_id).join(
            m.posting, (m.posting.c.voucher_type == "sales_payment") & (m.posting.c.voucher_id == t.payment.c.id)
            & (m.posting.c.company_id == t.payment.c.company_id)).where(
            t.allocation.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]),
            ~select(reversal.c.id).where(reversal.c.reverses_posting_id == m.posting.c.id,
                                         reversal.c.seq <= seq_of(pay["id"])).exists())).scalars()
        credits = ctx.conn.execute(select(t.credit_note.c.total).join(
            m.posting, (m.posting.c.voucher_type == "sales_credit_note") &
            (m.posting.c.voucher_id == t.credit_note.c.id) &
            (m.posting.c.company_id == t.credit_note.c.company_id)).where(
            t.credit_note.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]))).scalars()
        given = ctx.conn.execute(select(t.discount.c.amount).join(
            m.posting, (m.posting.c.voucher_type == d.VOUCHER) &
            (m.posting.c.voucher_id == t.discount.c.id) &
            (m.posting.c.company_id == t.discount.c.company_id)).where(
            t.discount.c.invoice_id == a.invoice_id, m.posting.c.seq <= seq_of(pay["id"]))).scalars()
        left = to_decimal(a.total) - sum((to_decimal(x) for x in upto), Decimal(0)) - \
            sum((to_decimal(x) for x in credits), Decimal(0)) - \
            sum((to_decimal(x) for x in given), Decimal(0))
        return "paid" if left == 0 else "partly paid"
    name = s.customer_name(ctx, pay["customer_id"])
    amount_foreign = to_decimal(pay["amount"])
    rate_spelling = format(to_decimal(pay["rate"]), "f")
    func_total = s.convert_to_books(ctx, amount_foreign, pay_ccy, rate_spelling)
    sh = Shown(ctx.currency)
    received = f"{fmt(amount_foreign, pay_ccy)} {pay_ccy} = {sh.amount(func_total, 'amount', pay['number'])} {ctx.currency}"
    text = f"Recorded {pay['number']}: {received} from {name}, received {pay['posting_date']:%d %b %Y}"
    text += f" by {pay['method']}." if pay["method"] else "."
    figures = [received]
    total_gain = Decimal(0)
    if allocs:
        pairs = []
        for a in allocs:
            foreign_a = to_decimal(a.amount)
            bloc = to_decimal(a.functional_amount)
            floc = s.convert_to_books(ctx, foreign_a, pay_ccy, rate_spelling)
            total_gain += floc - bloc
            applied = (f"{fmt(foreign_a, pay_ccy)} {pay_ccy} = "
                       f"{sh.amount(floc, 'applied', a.number)} {ctx.currency}")
            pairs.append((a, applied))
        text += " Applied to " + "; ".join(f"{a.number} {x} (now {status_then(a)})" for a, x in pairs) + "."
        figures += [x for _, x in pairs]
        if total_gain != 0:
            assert text.endswith(".")
            if total_gain > 0:
                text = text[:-1] + f", with an exchange gain of {fmt(total_gain, ctx.currency)} {ctx.currency}."
            else:
                text = text[:-1] + f", with an exchange loss of {fmt(-total_gain, ctx.currency)} {ctx.currency}."
    left = to_decimal(pay["unallocated"])
    if left > 0:
        func_left = s.convert_to_books(ctx, left, pay_ccy, rate_spelling)
        credit = (f"{fmt(left, pay_ccy)} {pay_ccy} = "
                  f"{sh.amount(func_left, 'credit', pay['number'])} {ctx.currency}")
        text += f" {credit} stays as credit in {name}'s favour."
        figures.append(credit)
    data: dict = {"number": pay["number"], "amount": str(amount_foreign),
                  "currency": pay_ccy, "rate": rate_spelling}
    if total_gain > 0:
        data["exchange_gain"] = format(total_gain, "f")
    elif total_gain < 0:
        data["exchange_loss"] = format(-total_gain, "f")
    return Result(text, data, figures, sh.amounts)


def commit_payment(ctx: Ctx, inp: RecordPayment, key: str) -> Result:
    r = s.record_payment(ctx, _payment_plan(ctx, inp), key)
    pay = ctx.conn.execute(select(t.payment).where(t.payment.c.id == r["id"])).mappings().one()
    return _payment_text(ctx, dict(pay))


def payment_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.payment).where(t.payment.c.operation_key == key)).mappings().first()
    return None if r is None else _payment_text(ctx, dict(r))


# ---------- cancel_invoice ----------

class CancelInvoice(Input):
    invoice: str = Field(
        description="The invoice number the owner named, e.g. INV-2026-00003.", max_length=30)
    date: dt.date | None = Field(
        default=None, description="The reversal date, only if the owner said one (ISO).")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Cancelling a draft changes no books, so it takes no date."""
        return s.find_invoice(ctx, self.invoice)["status"] == "draft"


def _books(sh: Shown, ctx: Ctx, mirror: list) -> None:
    """Each mirrored line as the card shows it: the account by name, the customer for a receivable line, the sign."""
    for ln in mirror:
        acc = ctx.conn.execute(select(m.account).where(m.account.c.id == ln.account_id)).mappings().one()
        who = s.customer_name(ctx, ln.party_id) if ln.party_id else f"{acc['number']} {acc['name']}"
        sign, amount = ("+", ln.debit) if ln.debit > 0 else ("-", ln.credit)
        sh.book(f"{acc['name']} ({who}) {sign}{sh.amount(amount)}")


def _period_warning(ctx: Ctx, number: str, original: dict, when) -> list[str]:
    if ledger.find_period(ctx, original["posting_date"])["id"] == ledger.find_period(ctx, when)["id"]:
        return []
    return [f"{number} stays in the figures of {original['posting_date']:%B %Y}; the reversal is dated "
            f"{when:%d %b %Y}. To take it out of {original['posting_date']:%B %Y} instead, give a date in that month."]


def _cancel_plan(ctx: Ctx, inp: CancelInvoice) -> s.Reversal:
    return s.plan_cancel(ctx, s.find_invoice(ctx, inp.invoice), inp.date or ctx.today)


def preview_cancel(ctx: Ctx, inp: CancelInvoice) -> Preview:
    plan = _cancel_plan(ctx, inp)
    inv, sh = plan.document, Shown(ctx.currency)
    sh.line("Invoice", inv["number"])
    sh.line("Customer", _label(ctx, inv["customer_id"]))
    sh.line("Total", _money(sh, inv["total"]))
    sh.line("Dated", f"{inv['posting_date']:%d %b %Y}")
    sh.line("Status now", inv["status"])
    if plan.original is None:
        sh.book("Nothing in the books changes; it was a draft.")
    else:
        sh.line("Reversal date", f"{plan.reversal_date:%d %b %Y}")
        if inp.date is None:
            iso = plan.reversal_date.isoformat()
            sh.filled("date", iso, "today",
                      f"{iso}: you did not send date, so today is used.")
        _books(sh, ctx, plan.mirror)
        for mv in plan.stock["mirror_entries"]:
            item = ss.items_by_id(ctx, [mv["item"]])[mv["item"]]
            warehouse = next(w for w in ss.holdings(ctx, item) if w["warehouse"] == mv["warehouse"])
            action = "restore" if mv["direction"] == "in" else "remove"
            sh.line(item["name"], f"{warehouse['name']}: {action} {fmt_qty(to_decimal(mv['qty']))} {item['unit']}, "
                    f"value {sh.amount(to_decimal(mv['value']))} {ctx.currency}; afterward "
                    f"{fmt_qty(to_decimal(mv['qty_after']))} {item['unit']}, "
                    f"value {sh.amount(to_decimal(mv['value_after']))} {ctx.currency}")
        if plan.stock["delivery_backed"]:
            sh.book("The stock left through the delivery and stays there; this card reverses only the invoice's books.")
        sh.book(f"The original entries stay; reversing entries are added on {plan.reversal_date:%d %b %Y}.")
        for w in _period_warning(ctx, inv["number"], plan.original, plan.reversal_date):
            sh.warning(w)
    sh.title("Cancel a sales invoice")
    return Preview(sh.card(), _token(inv["id"], inv["status"], inv["outstanding"], plan.reversal_date))


def read_set_cancel(ctx: Ctx, inp) -> list[tuple[str, str]]:
    plan = _cancel_plan(ctx, inp)
    period = [] if plan.original is None else [_period(ctx, plan.reversal_date)]  # a draft posts nothing: no date
    stock_rows = [] if plan.stock is None else [*plan.stock["read_set"],
        *[("item", mv["item"]) for mv in plan.stock["mirror_entries"]],
        *[("stock_warehouse", mv["warehouse"]) for mv in plan.stock["mirror_entries"]]]
    return [("company", ctx.company_id), *period, *_invoice_rows(ctx, plan.document), *stock_rows]


def _reversal_posting(ctx: Ctx, voucher_type: str, voucher_id: str) -> dict | None:
    orig = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == voucher_type,
        m.posting.c.voucher_id == voucher_id)).scalar()
    return None if orig is None else ctx.conn.execute(select(m.posting).where(
        m.posting.c.reverses_posting_id == orig)).mappings().first()


def _cancel_text(ctx: Ctx, inv: dict) -> Result:
    """A cancellation's result from the stored rows: the commit and the read-back say the same."""
    sh = Shown(ctx.currency)
    total = _money(sh, to_decimal(inv["total"]), "total", inv["number"])
    rev = _reversal_posting(ctx, "sales_invoice", inv["id"])
    if rev is None:
        return Result(f"Cancelled draft {inv['number']} ({total}); the books did not change.",
                      {"number": inv["number"]}, [total], sh.amounts)
    return Result(f"Cancelled {inv['number']} ({total}), reversed on {rev['posting_date']:%d %b %Y}; the original "
                  "entries are kept.", {"number": inv["number"]}, [total], sh.amounts)


def commit_cancel(ctx: Ctx, inp: CancelInvoice, key: str) -> Result:
    plan = _cancel_plan(ctx, inp)
    s.cancel_invoice(ctx, plan, key)
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == plan.document["id"])).mappings().one()
    return _cancel_text(ctx, dict(inv))


def cancel_by_key(ctx: Ctx, key: str) -> Result | None:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.cancel_operation_key == key)).mappings().first()
    return None if inv is None else _cancel_text(ctx, dict(inv))


# ---------- reverse_payment ----------

class ReversePayment(Input):
    payment: str | None = Field(
        default=None, max_length=30, description="The payment number, e.g. PAY-2026-00012.")
    customer: str | None = Field(
        default=None, max_length=200, description="The customer, when the owner named no payment number.")
    latest: bool = Field(default=False, description="true only if the owner said the latest payment.")
    date: dt.date | None = Field(
        default=None, description="The reversal date, only if the owner said one (ISO).")
    reason: str | None = Field(default=None, max_length=140, description="Why, if the owner said.")


def _reverse_plan(ctx: Ctx, inp: ReversePayment) -> s.Reversal:
    if inp.payment:
        pay = s.find_payment(ctx, inp.payment)
        if inp.customer:  # a customer the owner named is checked against the payment's, never ignored
            said = find_customer(ctx, inp.customer)
            if said["id"] != pay["customer_id"]:
                whose = s.customer_name(ctx, pay["customer_id"])
                raise Refusal(f"{pay['number']} is {whose}'s payment, not {said['name']}'s. Is it {whose}'s payment "
                              "you want to reverse?", "customer_ambiguous", options=[whose])
    elif inp.customer:
        cust = find_customer(ctx, inp.customer)
        rows = [dict(r) for r in ctx.conn.execute(select(t.payment).where(
            t.payment.c.company_id == ctx.company_id, t.payment.c.customer_id == cust["id"],
            t.payment.c.status == "submitted").order_by(t.payment.c.posting_date.desc(),
                                                        t.payment.c.number.desc()).limit(10)).mappings()]
        if not rows:
            raise Refusal(f"{cust['name']} has no payments to reverse.", "no_payments")
        if inp.latest:  # the newest submitted payment, already first (posting date, then number)
            pay = rows[0]
        else:
            def paid(r) -> str:
                nums = ctx.conn.execute(select(t.invoice.c.number).join(
                    t.allocation, t.allocation.c.invoice_id == t.invoice.c.id).where(
                    t.allocation.c.payment_id == r["id"]).order_by(t.invoice.c.number)).scalars().all()
                return f", paid {', '.join(nums)}" if nums else ", not applied to an invoice"
            options = [s.payment_option(ctx, r, paid(r)) for r in rows]  # the question's words, not a card's
            raise Refusal(f"Which payment from {cust['name']}: {'; '.join(options)}?", "payment_ambiguous", options=options,
                          field="payment", choices=[{"label": o, "ref": {"payment": r["number"]}} for o, r in zip(options, rows)])
    else:
        raise Refusal("Which payment should be reversed?", "payment_missing")
    return s.plan_reverse_payment(ctx, pay, inp.date or ctx.today)


def preview_reverse_payment(ctx: Ctx, inp: ReversePayment) -> Preview:
    plan = _reverse_plan(ctx, inp)
    pay, sh = plan.document, Shown(ctx.currency)
    sh.line("Payment", pay["number"])
    sh.line("Customer", _label(ctx, pay["customer_id"]))
    sh.line("Amount received", _money(sh, to_decimal(pay["amount"])))
    sh.line("Dated", f"{pay['posting_date']:%d %b %Y}")
    sh.line("Reversal date", f"{plan.reversal_date:%d %b %Y}")
    if pay["method"]:
        sh.line("Method", pay["method"])
    if pay["reference"]:
        sh.line("Reference", pay["reference"])
    if inp.reason:
        sh.line("Reason", inp.reason)
    if inp.payment is None:
        sh.filled("payment", pay["number"], "latest",
                  f"{pay['number']}: you did not send payment, and it is the latest one.")
    if inp.date is None:
        iso = plan.reversal_date.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    for inv, amt in plan.invoices:
        before = to_decimal(inv["outstanding"])
        sh.line("Owes again", f"{inv['number']} ({sh.amount(amt)} of {sh.amount(before + amt)} outstanding)")
    for item, amt in plan.opening_items:
        sh.line("Owes again", f"{_opening_label(item, s.customer_name(ctx, pay['customer_id']))} "
                f"({sh.amount(amt)} of {sh.amount(to_decimal(item['outstanding']) + amt)} outstanding)")
    if to_decimal(pay["unallocated"]) > 0:
        sh.line("Credit removed", _money(sh, to_decimal(pay["unallocated"])))
    _books(sh, ctx, plan.mirror)
    for w in _period_warning(ctx, pay["number"], plan.original, plan.reversal_date):
        sh.warning(w)
    sh.warning("Use this when the money did not arrive or was recorded by mistake: it takes the money out of the "
               "bank account in the books.")
    sh.title("Reverse a customer payment")
    return Preview(sh.card(), _token(pay["id"], pay["status"], plan.reversal_date,
                                     *[(i["id"], i["outstanding"]) for i, _ in plan.invoices + plan.opening_items]))


def read_set_reverse_payment(ctx: Ctx, inp) -> list[tuple[str, str]]:
    plan = _reverse_plan(ctx, inp)
    pay = plan.document
    return [("company", ctx.company_id), ("party", pay["customer_id"]), _period(ctx, plan.reversal_date),
            ("sales_payment", pay["id"]), *[("sales_invoice", inv["id"]) for inv, _ in plan.invoices],
            *[dep for item, _ in plan.opening_items for dep in s.opening_dependencies(ctx, item, s.receivable_account(ctx))]]


def _reverse_text(ctx: Ctx, pay: dict) -> Result:
    sh = Shown(ctx.currency)
    amount = _money(sh, to_decimal(pay["amount"]), "amount", pay["number"])
    rev = _reversal_posting(ctx, "sales_payment", pay["id"])
    allocs = ctx.conn.execute(select(t.allocation.c.amount, t.invoice.c.number).join(
        t.invoice, t.invoice.c.id == t.allocation.c.invoice_id).where(
        t.allocation.c.payment_id == pay["id"]).order_by(t.invoice.c.posting_date, t.invoice.c.number)).all()
    text = f"Reversed {pay['number']} ({amount}) on {rev['posting_date']:%d %b %Y}"
    figures = [amount]
    if allocs:
        owes = [_money(sh, to_decimal(a.amount), "reopened", a.number) for a in allocs]
        text += ": " + "; ".join(f"{a.number} owes {x} again" for a, x in zip(allocs, owes))
        figures += owes
    opening = ctx.conn.execute(select(t.opening_allocation.c.amount.label("applied"), m.customer_opening_receivable)
        .join(m.customer_opening_receivable, m.customer_opening_receivable.c.id == t.opening_allocation.c.receivable_id)
        .where(t.opening_allocation.c.company_id == ctx.company_id, t.opening_allocation.c.payment_id == pay["id"])
        .order_by(m.customer_opening_receivable.c.opening_sequence)).mappings().all()
    for row in opening:
        label = _opening_label(row, s.customer_name(ctx, pay["customer_id"]))
        amount = _money(sh, to_decimal(row["applied"]), "reopened", label)
        text += f"; {label} owes {amount} again"
        figures.append(amount)
    if to_decimal(pay["unallocated"]) > 0:
        credit = _money(sh, to_decimal(pay["unallocated"]), "credit_removed", pay["number"])
        text += f"; the {credit} credit is removed"
        figures.append(credit)
    return Result(text + ".", {"number": pay["number"]}, figures, sh.amounts)


def commit_reverse_payment(ctx: Ctx, inp: ReversePayment, key: str) -> Result:
    plan = _reverse_plan(ctx, inp)
    s.reverse_payment(ctx, plan, key, inp.reason)
    pay = ctx.conn.execute(select(t.payment).where(t.payment.c.id == plan.document["id"])).mappings().one()
    return _reverse_text(ctx, dict(pay))


def reverse_by_key(ctx: Ctx, key: str) -> Result | None:
    pay = ctx.conn.execute(select(t.payment).where(t.payment.c.cancel_operation_key == key)).mappings().first()
    return None if pay is None else _reverse_text(ctx, dict(pay))


# ---------- create_sales_order ----------

class CreateSalesOrder(Input):
    customer: str = Field(description="Customer name exactly as the owner said it.",
                          max_length=200)
    items: list[InvoiceItem] = Field(min_length=1, max_length=20)
    delivery_date: dt.date = Field(description="When the customer wants it (ISO).")


def _order_plan(ctx: Ctx, inp: CreateSalesOrder):
    cust = find_customer(ctx, inp.customer)
    lines = [(find_item(ctx, li.item), li.quantity) for li in inp.items]
    ss.guard(ctx, [item for item, _ in lines])
    priced, total = s.price_lines(ctx, lines)
    return cust, priced, total, [ss.available(ctx, p.item) if ss.is_stock(p.item) else None for p in priced]


def preview_sales_order(ctx: Ctx, inp: CreateSalesOrder) -> Preview:
    cust, priced, total, avail = _order_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    for p, a in zip(priced, avail):
        sh.line("Item", f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}")
        if a is not None:  # the shortfall is stated before approval; the order keeps the full quantity
            gap = p.quantity - a
            sh.line("Stock", f"{fmt_qty(a)} available, {fmt_qty(gap)} short" if gap > 0 else f"{fmt_qty(a)} available")
    sh.line("Total", _money(sh, total))
    sh.line("Delivery date", f"{inp.delivery_date:%d %b %Y}")
    sh.line("Tax", s.NO_LINE_TAX if s.tax_on(ctx) else NO_TAX_NOTICE)
    sh.book("Nothing posts to the books: an order moves no stock and reserves none.")
    sh.title("Create a sales order")
    return Preview(sh.card(), _token(cust["id"], inp.delivery_date, s.tax_on(ctx),
                                     *[(p.item["id"], p.rate, p.quantity, a) for p, a in zip(priced, avail)]))


def read_set_sales_order(ctx: Ctx, inp: CreateSalesOrder) -> list[tuple[str, str]]:
    cust, priced, _, _ = _order_plan(ctx, inp)
    return [("company", ctx.company_id), ("party", cust["id"]), _period(ctx, ctx.today),
            *[("item", p.item["id"]) for p in priced]]


def _order_result(ctx: Ctx, order: dict) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, to_decimal(order["total"]), "total", order["number"])
    return Result(f"Saved sales order {order['number']} for {s.customer_name(ctx, order['customer_id'])}: {shown}, "
                  f"for delivery by {order['delivery_date']:%d %b %Y}.", {"number": order["number"],
                                                                          "total": str(order["total"])},
                  [shown], sh.amounts)


def commit_sales_order(ctx: Ctx, inp: CreateSalesOrder, key: str) -> Result:
    cust, priced, total, _ = _order_plan(ctx, inp)
    r = ss.create_order(ctx, cust, priced, total, inp.delivery_date, key)
    return _order_result(ctx, dict(ctx.conn.execute(select(t.order).where(t.order.c.id == r["id"])).mappings().one()))


def sales_order_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.order).where(t.order.c.operation_key == key)).mappings().first()
    return None if r is None else _order_result(ctx, dict(r))


# ---------- deliver_order ----------

class DeliveryItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description="How many, exactly as the owner said.")
    warehouse: str | None = Field(
        default=None, max_length=140, description="The warehouse it ships from, in the owner's words.")


class DeliverOrder(Input):
    order: str = Field(
        description="The sales order's number as the owner named it, e.g. SO-2026-00002.", max_length=30)
    items: list[DeliveryItem] | None = Field(
        default=None, max_length=20, description="Only if the owner named what to deliver; otherwise the rest.")
    date: dt.date | None = Field(
        default=None, description="The delivery date, only if the owner said one (ISO).")


def _delivery_plan(ctx: Ctx, inp: DeliverOrder) -> ss.DeliveryPlan:
    order = ss.find_order(ctx, inp.order)
    asked = None if not inp.items else [(find_item(ctx, li.item), to_decimal(li.quantity), li.warehouse)
                                        for li in inp.items]
    return ss.plan_delivery(ctx, order, asked, inp.date or ctx.today)


def preview_delivery(ctx: Ctx, inp: DeliverOrder) -> Preview:
    plan = _delivery_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Order", plan.order["number"])
    sh.line("Customer", _label(ctx, plan.order["customer_id"]))
    by_part = {i.key: i for i in plan.stock.issued}
    for n, (oline, item, qty) in enumerate(plan.lines):
        sh.line("Deliver", f"{fmt_qty(qty)} x {item['name']} (of {fmt_qty(to_decimal(oline['quantity']))} ordered)")
        if n in by_part:
            _stock_lines(sh, ss.StockPlan([by_part[n]]))
    sh.line("Date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if inp.items is not None:  # delivering the rest names no input line, so it lists no warehouse
        for k, li in enumerate(inp.items):
            if li.warehouse is None and k in by_part:
                wh = by_part[k].source.name
                sh.filled(f"items.{k}.warehouse", wh, "only_one",
                          f"{wh}: you did not name a warehouse, and it is the only one.")
    if plan.stock.lines:  # no card for a posting the books would refuse
        ledger.check_post(ctx, plan.when, "sales_delivery", None, plan.stock.lines)
    _stock_books(sh, ctx, plan.stock.lines)
    if not plan.stock.lines:
        sh.book("Nothing posts to the books: the goods delivered cost nothing.")
    sh.title("Deliver a sales order")
    return Preview(sh.card(), _token(plan.order["id"], plan.order["status"], plan.when,
                                     *[(ol["id"], q) for ol, _, q in plan.lines],
                                     *[(i.key, i.source.warehouse, i.cost) for i in plan.stock.issued]))


def read_set_delivery(ctx: Ctx, inp: DeliverOrder) -> list[tuple[str, str]]:
    plan = _delivery_plan(ctx, inp)
    return [("company", ctx.company_id), _period(ctx, plan.when), ("sales_order", plan.order["id"]),
            *[("sales_order_line", ol["id"]) for ol, _, _ in plan.lines], *plan.stock.read_set]


def _delivery_result(ctx: Ctx, delivery: dict) -> Result:
    """A delivery's result from its stored rows: its goods at the cost they left at, and the order's status."""
    order = ctx.conn.execute(select(t.order).where(t.order.c.id == delivery["order_id"])).mappings().one()
    cost = sum((to_decimal(c) for c in ctx.conn.execute(select(t.delivery_line.c.cost).where(
        t.delivery_line.c.delivery_id == delivery["id"])).scalars()), Decimal(0))
    sh = Shown(ctx.currency)
    shown = _money(sh, cost, "value", delivery["number"])
    status = order["status"].replace("_", " ")
    return Result(f"Delivered {delivery['number']} against {order['number']} on {delivery['posting_date']:%d %b %Y}: "
                  f"goods at a cost of {shown}; the order is now {status}.",
                  {"number": delivery["number"], "order": order["number"], "status": order["status"]}, [shown],
                  sh.amounts)


def commit_delivery(ctx: Ctx, inp: DeliverOrder, key: str) -> Result:
    r = ss.deliver(ctx, _delivery_plan(ctx, inp), key)
    return _delivery_result(ctx, dict(ctx.conn.execute(select(t.delivery).where(
        t.delivery.c.id == r["id"])).mappings().one()))


def delivery_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.delivery).where(t.delivery.c.operation_key == key)).mappings().first()
    return None if r is None else _delivery_result(ctx, dict(r))


# ---------- create_credit_note ----------

class CreditItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description="How many come back, as the owner said.")
    line: int | None = Field(
        default=None, ge=1, le=99, description="The invoice line's number, only when the owner named one.")


class CreateCreditNote(Input):
    invoice: str = Field(
        description="The invoice it credits, e.g. INV-2026-00003.", max_length=30)
    items: list[CreditItem] | None = Field(
        default=None, max_length=20, description="What comes back, unless the owner credits everything.")
    everything: bool = Field(
        default=False, description="true only if the owner credits the whole invoice.")
    date: dt.date | None = Field(
        default=None, description="The credit note's date, only if the owner said one (ISO).")

    @model_validator(mode="after")
    def _items_or_everything(self):
        if bool(self.items) == self.everything:
            raise ValueError("a credit note names what comes back, or credits everything, not both")
        return self


def _credit_plan(ctx: Ctx, inp: CreateCreditNote) -> ss.CreditPlan:
    """A credit note's plan with its tax overlaid: the stock plan, then each credited line's stored invoice
    taxes pro-rated (never recomputed). Untaxed stays the stock plan with empty tax; taxed carries the
    untaxed credit, the per-line and per-tax totals, the sales leg and the tax reads, checked as posted."""
    inv = s.find_invoice(ctx, inp.invoice)
    if inv["rate"] is not None:  # a foreign invoice keeps both figures; crediting it is not in 3.0
        raise Refusal("A credit note on a foreign invoice is not in ERPClaw yet.", "foreign_credit_unsupported")
    asked = None if inp.everything else [(find_item(ctx, li.item), to_decimal(li.quantity), li.line)
                                         for li in inp.items]
    plan = ss.plan_credit(ctx, inv, asked, inp.date or ctx.today)
    numbered = ss.invoice_lines_numbered(ctx, inv)
    so_far = ss.credited(ctx, [ln["id"] for _, ln in numbered])
    picked = [(cl.number, cl.invoice_line, cl.qty) for cl in plan.lines]
    overlay = s.plan_credit_tax(ctx, inv, picked, so_far)
    plan.untaxed = plan.total  # type: ignore[attr-defined]  # the net credit, before its tax
    plan.line_taxes = overlay.lines  # type: ignore[attr-defined]  # per credit line, in pick order
    plan.by_tax = overlay.by_tax  # type: ignore[attr-defined]  # per tax, ordered by name
    if not overlay.by_tax:
        return plan
    taxed_total = plan.total + overlay.total
    owed = to_decimal(inv["outstanding"])
    if taxed_total > owed:
        raise Refusal(f"{inv['number']} owes {owed} now; a credit of {taxed_total} would leave money owed to "
                      "the customer, and a refund is not available.", "refund_not_available")
    plan.total = taxed_total
    plan.outstanding = owed - taxed_total
    plan.status = "credited" if plan.outstanding == 0 else inv["status"]
    # a taxed credit mirrors the invoice's posting, whose income leg is sales
    plan.returns_account = ledger.account_by_number(ctx, s.SALES)
    plan.read_set = sorted(set([*plan.read_set, *[("tax_line", i) for i in overlay.stored_ids],
                                *[("tax_rate", i) for i in overlay.rate_ids]]))
    ledger.check_post(ctx, plan.when, "sales_credit_note", None,  # the posting it will make
                      [ledger.Line(plan.returns_account["id"], debit=plan.untaxed),
                       *s.credit_tax_lines(ctx, plan.by_tax),
                       ledger.Line(ledger.account_by_number(ctx, s.AR)["id"], credit=plan.total,
                                   party_id=plan.customer["id"]),
                       *plan.stock_lines])
    return plan


def preview_credit_note(ctx: Ctx, inp: CreateCreditNote) -> Preview:
    plan = _credit_plan(ctx, inp)
    inv, sh = plan.invoice, Shown(ctx.currency)
    status = inv["status"].replace("_", " ")
    owed = sh.amount(to_decimal(inv["outstanding"]))  # each figure recorded in the order the line reads it
    paid = f"{sh.amount(plan.paid)} paid" if plan.paid else "nothing paid"
    sh.line("Invoice", f"{inv['number']}: {status}, {owed} outstanding, {paid}")
    sh.line("Customer", _label(ctx, inv["customer_id"]))
    for cl, slot in zip(plan.lines, plan.line_taxes):
        value = (f"line {cl.number}: {fmt_qty(cl.qty)} x {cl.item['name']} @ "
                 f"{sh.unit_price(cl.invoice_line['rate'])} = {sh.amount(cl.amount)}")
        for item in slot.taxes:
            value += f" plus {item['name']} {sh.amount(item['amount'])}"
        sh.line("Credit", value)
        for p in cl.parts:  # where each quantity goes back against, and at what cost: inside the digest
            sh.line("Back into stock", f"{fmt_qty(p.qty)} into {p.warehouse_name} against {p.against} at "
                                       f"{sh.amount(p.cost)}")
    sh.line("Total credit", _money(sh, plan.total))
    sh.line("Outstanding after", _money(sh, plan.outstanding))
    sh.line("Date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if plan.by_tax:
        sh.line("Untaxed", f"{sh.amount(plan.untaxed)} {sh.currency}")
        for item in plan.by_tax:
            sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
    elif s.tax_on(ctx):
        sh.line("Tax", s.NO_LINE_TAX)
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    sh.book(f"{plan.returns_account['name']} +{sh.amount(plan.untaxed if plan.by_tax else plan.total)}")
    for item in plan.by_tax:
        sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
    sh.book(f"Accounts Receivable ({plan.customer['name']}) -{sh.amount(plan.total)}")
    _stock_books(sh, ctx, plan.stock_lines)
    sh.book("The invoice is credited, not paid: no payment or refund is recorded.")
    sh.title("Create a credit note")
    return Preview(sh.card(), _token(inv["id"], inv["status"], inv["outstanding"], plan.when, plan.total,
                                     s.tax_on(ctx),
                                     *[(c.invoice_line["id"], c.qty, c.amount,
                                        *[(p.voucher_id, p.stock_line, p.qty, p.cost) for p in c.parts])
                                       for c in plan.lines],
                                     *[(item["tax_id"], item["base"], item["amount"])
                                       for slot in plan.line_taxes for item in slot.taxes]))


def read_set_credit_note(ctx: Ctx, inp: CreateCreditNote) -> list[tuple[str, str]]:
    plan = _credit_plan(ctx, inp)
    return [("company", ctx.company_id), _period(ctx, plan.when), *_invoice_rows(ctx, plan.invoice),
            *plan.read_set]


def _credit_result(ctx: Ctx, cn: dict) -> Result:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == cn["invoice_id"])).mappings().one()
    sh = Shown(ctx.currency)
    total = _money(sh, to_decimal(cn["total"]), "total", cn["number"])
    left = _money(sh, to_decimal(inv["outstanding"]), "outstanding", inv["number"])
    return Result(f"Saved credit note {cn['number']} against {inv['number']}: {total}; {inv['number']} now has "
                  f"{left} outstanding.", {"number": cn["number"], "total": str(cn["total"])}, [total, left],
                  sh.amounts)


def commit_credit_note(ctx: Ctx, inp: CreateCreditNote, key: str) -> Result:
    plan = _credit_plan(ctx, inp)
    r = s.credit_taxed(ctx, plan, key) if plan.by_tax else ss.credit(ctx, plan, key)
    return _credit_result(ctx, dict(ctx.conn.execute(select(t.credit_note).where(
        t.credit_note.c.id == r["id"])).mappings().one()))


def credit_note_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.credit_note).where(t.credit_note.c.operation_key == key)).mappings().first()
    return None if r is None else _credit_result(ctx, dict(r))


# ---------- list_invoices ----------

class ListInvoices(Input):
    customer: str | None = Field(default=None, max_length=200, description="Customer name, if the owner named one.")
    status: Literal["open", "paid", "draft", "cancelled", "all"] = Field(
        default="open", description="open = submitted and not fully paid.")


STATUS_SETS = {"open": ("submitted", "partly_paid"), "paid": ("paid",), "draft": ("draft",),
               "cancelled": ("cancelled",),
               "all": ("draft", "submitted", "partly_paid", "paid", "cancelled", "credited", "written_off")}


def list_invoices(ctx: Ctx, inp: ListInvoices) -> Result:
    q = select(t.invoice, m.party.c.name.label("customer")).join(m.party, m.party.c.id == t.invoice.c.customer_id) \
        .where(t.invoice.c.company_id == ctx.company_id, t.invoice.c.status.in_(STATUS_SETS[inp.status])) \
        .order_by(t.invoice.c.posting_date, t.invoice.c.number)
    who, customer_name = "", None
    if inp.customer is not None:
        cust = find_customer(ctx, inp.customer)
        q = q.where(t.invoice.c.customer_id == cust["id"])
        customer_name = cust["name"]
        who = f" for {cust['name']}"
    rows = ctx.conn.execute(q).mappings().all()
    label = {"open": "Open invoices", "paid": "Paid invoices", "draft": "Draft invoices",
             "cancelled": "Cancelled invoices", "all": "All invoices"}[inp.status]
    if not rows:
        return Result(f"{label}{who}: none.", {"count": 0, "customer_name": customer_name})
    shown = rows[:50]
    counted = [r for r in rows if r["status"] not in ("draft", "cancelled")]
    groups: dict[str, dict[str, Decimal]] = {}
    for r in counted:
        g = groups.setdefault(r["currency"] or ctx.currency, {"total": Decimal("0"), "owed": Decimal("0")})
        g["total"] += r["total"]
        g["owed"] += r["outstanding"]
    left_out = len(rows) - len(counted)
    home_only = len(groups) == 1 and next(iter(groups)) == ctx.currency
    more = f"{' (first 50 shown; ask for one customer to narrow it)' if len(rows) > 50 else ''}"
    tail = (f" ({left_out} draft or cancelled invoice{'s' if left_out != 1 else ''} not counted)."
            if left_out else ".")
    if not counted:
        lines = [f"{label}{who}: {len(shown)}{more}. None of them is submitted, so nothing is owed on them{tail}"]
        sh = Shown(ctx.currency)
        for r in shown:
            lines.append(f"  {r['number']}  {r['posting_date']:%d %b %Y}  {r['customer']:<18}  "
                         f"{sh.amount(r['total'], 'invoice_total', r['number']):>12}  "
                         f"outstanding {sh.amount(r['outstanding'], 'invoice_outstanding', r['number']):>10}  "
                         f"{r['status']}")
        return Result("\n".join(lines), {"count": len(shown), "customer_name": customer_name}, [], sh.amounts)
    if home_only:  # exactly today's head line and figures
        total, outstanding = groups[ctx.currency]["total"], groups[ctx.currency]["owed"]
        sh, figures = Shown(ctx.currency), []
        figures = [_money(sh, total, "total"), _money(sh, outstanding, "outstanding")]
        lines = [f"{label}{who}: {len(shown)}{more}. "
                 f"Submitted invoices total {figures[0]}, still to collect {figures[1]}{tail}"]
        for r in shown:
            lines.append(f"  {r['number']}  {r['posting_date']:%d %b %Y}  {r['customer']:<18}  "
                         f"{sh.amount(r['total'], 'invoice_total', r['number']):>12}  "
                         f"outstanding {sh.amount(r['outstanding'], 'invoice_outstanding', r['number']):>10}  "
                         f"{r['status']}")
        return Result("\n".join(lines), {"count": len(shown), "customer_name": customer_name}, figures, sh.amounts)
    figures, head_amounts = [], []
    sentences = []
    for ccy in sorted(groups):
        s = Shown(ccy)
        g = groups[ccy]
        total_text = _money(s, g["total"], "total")
        owed_text = _money(s, g["owed"], "outstanding")
        figures += [total_text, owed_text]
        sentences.append(f"Submitted invoices total {total_text}, still to collect {owed_text}")
        head_amounts.extend(s.amounts)
    first = f"{label}{who}: {len(shown)}{more}. " + sentences[0]
    lines = [first, *sentences[1:]]
    lines[-1] += tail
    lines[:-1] = [h + "." for h in lines[:-1]]
    row_amounts: list = []
    for r in shown:
        rs = Shown(r["currency"] or ctx.currency)
        shown_total = rs.amount(r["total"], "invoice_total", r["number"])
        shown_owed = rs.amount(r["outstanding"], "invoice_outstanding", r["number"])
        row_amounts.extend(rs.amounts)
        lines.append(f"  {r['number']}  {r['posting_date']:%d %b %Y}  {r['customer']:<18}  "
                     f"{shown_total:>12}  outstanding {shown_owed:>10}  {r['status']}")
    return Result("\n".join(lines), {"count": len(shown), "customer_name": customer_name}, figures,
                  head_amounts + row_amounts)


# ---------- metrics ----------

@dataclass(frozen=True)
class _Sale:
    """One document in the sales figures: its customer and its figure before tax in books money (a credit note
    negative)."""
    name: str
    value: Decimal
    credit: bool


SOLD = ("submitted", "partly_paid", "paid", "credited", "written_off")  # every status a submitted invoice reaches


def _stored_tax(ctx: Ctx, voucher_type: str, ids: list[str]) -> dict[str, Decimal]:
    """Each voucher's stored tax in its own money, read from the tax plugin's rows through core's table registry
    (none when the plugin is off). Credit notes store negated rows, so theirs is negative."""
    from erpclaw_core.db import metadata

    table = metadata.tables.get("tax_line")
    if table is None or not ids:
        return {}
    out: dict[str, Decimal] = {}
    for vid, amount in ctx.conn.execute(select(table.c.voucher_id, table.c.amount).where(
            table.c.company_id == ctx.company_id, table.c.voucher_type == voucher_type,
            table.c.kind == "tax", table.c.voucher_id.in_(ids))):
        out[vid] = out.get(vid, Decimal(0)) + to_decimal(amount)
    return out


def _books_money(ctx: Ctx, value: Decimal, currency: str | None, rate) -> Decimal:
    """A document figure in books money: as is at home, else at the document's own rate, as its card showed it."""
    if (currency or ctx.currency) == ctx.currency or rate is None:
        return value
    return s.convert_to_books(ctx, value, currency, format(to_decimal(rate), "f"))


def _submitted_in(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> list[_Sale]:
    """The sales of a period, as ERPNext's sales register takes them: every submitted invoice dated in it,
    whatever its payment status (paid, written off or credited: the sale stands), drafts and cancelled
    invoices excluded; and every credit note dated in it, which subtracts. Each figure is before tax, in books
    money: the stored total less the stored tax (an included tax as well as an added one)."""
    who = find_customer(ctx, customer)["id"] if customer else None
    inv, note = t.invoice, t.credit_note
    q = select(inv.c.id, inv.c.total, inv.c.currency, inv.c.rate, m.party.c.name).join(
        m.party, m.party.c.id == inv.c.customer_id).where(
        inv.c.company_id == ctx.company_id, inv.c.status.in_(SOLD),
        inv.c.posting_date >= period.start, inv.c.posting_date <= period.end)
    c = select(note.c.id, note.c.total, note.c.currency, inv.c.rate, m.party.c.name).join(
        inv, (inv.c.company_id == note.c.company_id) & (inv.c.id == note.c.invoice_id)).join(
        m.party, m.party.c.id == note.c.customer_id).where(
        note.c.company_id == ctx.company_id,
        note.c.posting_date >= period.start, note.c.posting_date <= period.end)
    if who:
        q, c = q.where(inv.c.customer_id == who), c.where(note.c.customer_id == who)
    if city:
        q, c = q.where(m.party.c.city_key == text_key(city)), c.where(m.party.c.city_key == text_key(city))
    invoices, notes = ctx.conn.execute(q).all(), ctx.conn.execute(c).all()
    taxed = _stored_tax(ctx, "sales_invoice", [r.id for r in invoices])
    credited = _stored_tax(ctx, "sales_credit_note", [r.id for r in notes])
    out = [_Sale(r.name, _books_money(ctx, to_decimal(r.total) - taxed.get(r.id, Decimal(0)), r.currency, r.rate),
                 False) for r in invoices]
    out += [_Sale(r.name, -_books_money(ctx, to_decimal(r.total) + credited.get(r.id, Decimal(0)), r.currency,
                                        r.rate), True) for r in notes]
    return out


BASIS = "submitted invoices dated in the period, before tax; drafts and cancelled invoices excluded"
SALES_BASIS = ("submitted invoices dated in the period whatever their payment status, less the credit notes dated "
               "in it, before tax; drafts and cancelled invoices excluded")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _sales_method(rows: list[_Sale]) -> str:
    notes = sum(1 for r in rows if r.credit)
    method = f"sum of {_plural(len(rows) - notes, 'invoice')}"
    return method + (f" less {_plural(notes, 'credit note')}" if notes else "")


def sales_metric(ctx, period, customer, city) -> MetricResult:
    rows = _submitted_in(ctx, period, customer, city)
    if not rows:
        return MetricResult("sales", "Sales", period, SALES_BASIS, None)
    return MetricResult("sales", "Sales", period, SALES_BASIS, sum((r.value for r in rows), Decimal("0")),
                        row_count=len(rows), method=_sales_method(rows))


def top_customers_metric(ctx, period, customer, city) -> MetricResult:
    rows = _submitted_in(ctx, period, customer, city)
    if not rows:
        return MetricResult("top_customers", "Top customers by sales", period, SALES_BASIS, None)
    by: dict[str, Decimal] = {}
    for r in rows:
        by[r.name] = by.get(r.name, Decimal("0")) + r.value
    ranked = sorted(by.items(), key=lambda kv: (-kv[1], kv[0]))
    return MetricResult("top_customers", "Top customers by sales", period, SALES_BASIS,
                        sum(by.values(), Decimal("0")), rows=[MetricRow(n, v) for n, v in ranked[:5]],
                        row_count=len(rows),
                        method="invoice totals before tax less credit notes, per customer, highest first; "
                               "headline is the total")


def invoice_count_metric(ctx, period, customer, city) -> MetricResult:
    rows = [r for r in _submitted_in(ctx, period, customer, city) if not r.credit]
    if not rows:
        return MetricResult("invoice_count", "Invoices", period, BASIS, None, unit="count")
    return MetricResult("invoice_count", "Invoices", period, BASIS, Decimal(len(rows)), unit="count",
                        row_count=len(rows))


# ---------------------------------------------------------------- billing address (the migration makes it)
# The table lives in send.py: the grants scanner re-imports this `__init__`
# under its dotted name, which would define a table here twice, and only a
# module attribute resolves there (`em.customer_address` below).
BILLING_COLUMNS = ("address_line1", "address_line2", "city", "postcode", "country")


class SetBillingAddress(Input):
    """A customer's billing address for the documents: the customer
    actions have no place for it (core never writes a sales table), so it is
    an action of its own. Each field left out keeps its stored value."""
    customer: str = Field(description="Customer name exactly as the owner said it.", max_length=200)
    address_line1: str | None = Field(
        default=None, min_length=1, max_length=200, description="The first line of the billing address.")
    address_line2: str | None = Field(
        default=None, min_length=1, max_length=200, description="The second line of the billing address.")
    city: str | None = Field(
        default=None, min_length=1, max_length=100, description="The city of the billing address.")
    postcode: str | None = Field(
        default=None, min_length=1, max_length=20, description="The postcode of the billing address.")
    country: str | None = Field(
        default=None, min_length=1,
        description="The 2-letter country code of the billing address, e.g. US.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting a billing address posts nothing, so it takes no date."""
        return True


def _billing_plan(ctx: Ctx, inp: SetBillingAddress) -> tuple[dict, dict | None, dict]:
    """The customer (matched by name, with choices when nothing fits), its
    stored address row if any, and the address the books will hold: each sent
    field stripped (the country uppercased to its 2-letter code), each missing
    field kept."""
    cust = find_customer(ctx, inp.customer)
    row = ctx.conn.execute(select(em.customer_address).where(
        em.customer_address.c.company_id == ctx.company_id,
        em.customer_address.c.customer_id == cust["id"])).mappings().first()
    stored = dict(row) if row is not None else None
    resolved = {column: (stored[column] if stored is not None else None) for column in BILLING_COLUMNS}
    for column in BILLING_COLUMNS:
        sent = getattr(inp, column)
        if sent is None:
            continue
        sent = sent.strip()
        if not sent:
            raise Refusal(f"The billing {column.replace('_', ' ')} must not be blank.",
                          "invalid_field", field=column)
        resolved[column] = sent
    if resolved["country"] is not None:
        country = resolved["country"].strip().upper()
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            raise Refusal("Give the country as a 2-letter code, e.g. US.", "country_bad", field="country")
        resolved["country"] = country
    if resolved["address_line1"] is None:
        raise Refusal("Give the first line of the billing address.", "address_line1_missing",
                      field="address_line1")
    return cust, stored, resolved


def preview_billing_address(ctx: Ctx, inp: SetBillingAddress) -> Preview:
    cust, _stored, resolved = _billing_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    address = "; ".join(part for part in (resolved["address_line1"], resolved["address_line2"]) if part)
    sh.line("Address", address)
    sh.line("City", resolved["city"] or "not given")
    sh.line("Postcode", resolved["postcode"] or "not given")
    sh.line("Country", resolved["country"] or "not given")
    sh.book("Nothing is posted.")
    sh.title(f"Set the billing address of {cust['name']}")
    token = hashlib.sha256("|".join(
        str(part) for part in (ctx.company_id, cust["id"], *(resolved[column] for column in BILLING_COLUMNS))
    ).encode()).hexdigest()
    return Preview(sh.card(), token)


def read_set_billing_address(ctx: Ctx, inp: SetBillingAddress) -> list[tuple[str, str]]:
    cust, stored, _resolved = _billing_plan(ctx, inp)
    rows = [("company", ctx.company_id), ("party", cust["id"])]
    if stored is not None:
        rows.append(("sales_customer_address", stored["id"]))
    return rows


def _billing_result(name: str) -> Result:
    return Result(f"Saved the billing address of {name}.", {"customer": name})


def commit_billing_address(ctx: Ctx, inp: SetBillingAddress, key: str) -> Result:
    cust, stored, resolved = _billing_plan(ctx, inp)
    if stored is None:
        bid = new_id()
        ctx.conn.execute(em.customer_address.insert().values(
            id=bid, company_id=ctx.company_id, customer_id=cust["id"],
            address_line1=resolved["address_line1"], address_line2=resolved["address_line2"],
            city=resolved["city"], postcode=resolved["postcode"], country=resolved["country"]))
        audit(ctx, "set_billing_address", "sales_customer_address", bid,
              detail={"customer": cust["name"], **resolved})
    else:
        ctx.conn.execute(em.customer_address.update().where(
            em.customer_address.c.id == stored["id"]).values(
                address_line1=resolved["address_line1"], address_line2=resolved["address_line2"],
                city=resolved["city"], postcode=resolved["postcode"], country=resolved["country"]))
        audit(ctx, "set_billing_address", "sales_customer_address", stored["id"],
              detail={"customer": cust["name"], **resolved})
    return _billing_result(cust["name"])


def billing_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed billing address by its operation key, from its outcome row (address rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


MANIFEST = Manifest(
    name="sales", version="0.0.6", publisher=PUBLISHER, distribution="erpclaw-sales", licence="GPL-3.0-only",
    source=Source(repository="workspace", commit="workspace"), engine=">=0.0.2", after_core_revision="0019",
    depends={"sales_quotes": ">=0.0.1"}, conflicts=[],
    owned_tables=["customer_opening_allocation", "sales_invoice", "sales_invoice_line", "sales_payment", "sales_payment_allocation",
                  "sales_invoice_discount", "sales_write_off", "sales_refund", "sales_refund_allocation",
                  "sales_recurring", "sales_recurring_line", "sales_recurring_run",
                  "sales_reminder_plan", "sales_reminder_stop", "sales_reminder",
                  "sales_customer_address",
                  *[tbl.name for tbl in t.STOCK_TABLES]],
    contracts={"create_invoice": "write", "submit_invoice": "write", "record_payment": "write",
               "cancel_invoice": "write", "reverse_payment": "write", "create_sales_order": "write",
               "deliver_order": "write", "create_credit_note": "write", "apply_invoice_discount": "write",
               "write_off_invoice": "write", "refund_customer": "write", "email_invoice": "write",
               "convert_estimate": "write", "list_invoices": "read",
               "attach_files": "write", "remove_attachment": "write", "list_attachments": "read",
               "email_estimate": "write", "set_billing_address": "write",
               "create_recurring_invoice": "write", "change_recurring_invoice": "write",
               "pause_recurring_invoice": "write", "resume_recurring_invoice": "write",
               "end_recurring_invoice": "write", "skip_recurring_run": "write",
               "list_recurring_invoices": "read", "list_due_invoices": "read",
               "make_due_invoices": "write",
               "set_reminder_plan": "write", "stop_reminders": "write", "resume_reminders": "write",
               "list_due_reminders": "read", "send_due_reminders": "write",
               "send_payment_reminder": "write"},
    calls=[], events=Events(emits=[], consumes=[]), slots={},
    voucher_types=["sales_invoice", "sales_payment", "sales_delivery", "sales_credit_note", "sales_discount",
                   "sales_write_off", "sales_refund"],
    capabilities=Capabilities(network=[], files=[]),
    metrics=["sales", "top_customers", "invoice_count", "open_invoice_count"],
    # optional: sales loads, and sells services, without the stock plugin (a stock item then gets the planned reply)
    uses=["sales_quotes.get_estimate", "sales_quotes.mark_ordered", "sales_quotes.invoice_estimate",
          "sales_quotes.reopen_estimate", "sales_documents.render_pdf?"]
    + [f"stock.{name}?" for name in ("stock_on_hand", "choose_warehouse", "preview_issue", "issue", "preview_return",
                                      "return_in", "preview_reverse", "reverse_movements")]
    + ["tax.compute?", "tax.store?", "tax.remove_unposted?", "currency.lookup_rate?", "currency.convert?",
       "bank.default_account?", "bank.unlink_voucher?"],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in REPORT_SERVICES]
    + [ServiceDecl(name=s.INVOICE_TAX.name, effect=s.INVOICE_TAX.effect)]
    # the daily timer's one read: recurring runs and payment reminders under the same name (the
    # combined due_work service; with no reminder due it answers exactly the recurring runs)
    + [ServiceDecl(name=sv.name, effect=sv.effect) for sv in rem.SERVICES]
    + [ServiceDecl(name=VOUCHER_NUMBERS.name, effect=VOUCHER_NUMBERS.effect)],
)

PLUGIN = Plugin(
    manifest=MANIFEST, kind="business-module",
    contracts=[
        WriteContract("create_invoice", "sales", "write",
                 "Invoice a customer for items. To bill a customer is to invoice them. "
                 "Do not ask for confirmation yourself.", CreateInvoice,
                 preview=preview_invoice, commit=commit_invoice, find_by_operation_key=invoice_by_key,
                 read_set=read_set_invoice, amounts=("total",), schema_hook=_offered_invoice,
                 moves_money=True),
        WriteContract("submit_invoice", "sales", "write",
                 "Submit a draft invoice by its number, so it posts to the books.",
                 SubmitInvoice, preview=preview_submit, commit=commit_submit, find_by_operation_key=submit_by_key,
                 read_set=read_set_submit, amounts=("total",),
                 moves_money=True),
        WriteContract("record_payment", "sales", "write",
                 "Record money received from a customer.",
                 RecordPayment, preview=preview_payment, commit=commit_payment, find_by_operation_key=payment_by_key,
                 read_set=read_set_payment, amounts=("amount", "applied", "credit"),
                 moves_money=True),
        WriteContract("cancel_invoice", "sales", "write",
                 "Cancel an invoice by its number.", CancelInvoice,
                 preview=preview_cancel, commit=commit_cancel, find_by_operation_key=cancel_by_key,
                 read_set=read_set_cancel, amounts=("total",),
                 moves_money=True, no_date_reason={"en": "cancelling a draft changes no books."}),
        WriteContract("reverse_payment", "sales", "write",
                 "Reverse a customer payment that did not arrive or was recorded by mistake.", ReversePayment,
                 preview=preview_reverse_payment, commit=commit_reverse_payment, find_by_operation_key=reverse_by_key,
                 read_set=read_set_reverse_payment, amounts=("amount", "reopened", "credit_removed"),
                 moves_money=True),
        WriteContract("create_sales_order", "sales", "write",
                 "Take a customer's sales order for items, delivered later.",
                 CreateSalesOrder, preview=preview_sales_order, commit=commit_sales_order,
                 find_by_operation_key=sales_order_by_key, read_set=read_set_sales_order, amounts=("total",),
                 planned=None, moves_money=True),
        WriteContract("deliver_order", "sales", "write",
                 "Deliver a sales order, in full or in part, from stock.",
                 DeliverOrder, preview=preview_delivery, commit=commit_delivery, find_by_operation_key=delivery_by_key,
                 read_set=read_set_delivery, amounts=("value",),
                 planned=None, moves_money=True),
        WriteContract("create_credit_note", "sales", "write",
                 "Credit an invoice for goods returned or billed in error.",
                 CreateCreditNote, preview=preview_credit_note, commit=commit_credit_note,
                 find_by_operation_key=credit_note_by_key, read_set=read_set_credit_note,
                 amounts=("total", "outstanding"),
                 planned=None, moves_money=True),
        d.CONTRACT,
        wo.CONTRACT,
        rf.CONTRACT,
        em.CONTRACT,
        em.ESTIMATE_CONTRACT,
        WriteContract("set_billing_address", "sales", "write",
                 "Set a customer's billing address for the documents.",
                 SetBillingAddress, preview=preview_billing_address, commit=commit_billing_address,
                 find_by_operation_key=billing_by_key, read_set=read_set_billing_address, amounts=(),
                 moves_money=False, no_date_reason={"en": "Setting a billing address posts nothing."}),
        qc.CONTRACT,
        *at.CONTRACTS,
        Contract("list_invoices", "sales", "read",
                 "List invoices with their numbers, totals and what is still to collect.", ListInvoices,
                 run=list_invoices, amounts=("total", "outstanding", "invoice_total", "invoice_outstanding")),
        *rec.CONTRACTS,
        *rem.CONTRACTS,
    ],
    metrics=[
        Metric("sales", "Sales",
               "all invoiced revenue in a period (submitted invoices, before tax); "
               "the books keep no separate recurring revenue", sales_metric,
               planned=None),
        Metric("top_customers", "Top customers by sales", "customers ranked by invoiced sales in a period",
               top_customers_metric, planned=None),
        Metric("invoice_count", "Invoices", "how many invoices were issued in a period", invoice_count_metric,
               planned=None),
        OPEN_INVOICE_COUNT,
    ],
    services=[*REPORT_SERVICES, s.INVOICE_TAX, *rem.SERVICES, VOUCHER_NUMBERS],
)
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Sales", "Invoices, payments, sales orders, deliveries and credit notes.", ""
