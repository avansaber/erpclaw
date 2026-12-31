"""Sales invoices: create, submit, cancel, list and the sales measures.

Moved out of `__init__.py`; a move only. Shared helpers for the sales
split live here; `payments`, `orders` and `credit_notes` import them from here.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, field_validator, model_serializer, model_validator
from sqlalchemy import select

from erpclaw_core import dimensions, ledger, outbox, setup
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import (ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract, inline_refs,
                                    planned_text, state_token)
from erpclaw_core.dates import display_day
from erpclaw_core.items import item_allows
from erpclaw_core.makers import ask_before_cancel
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import upper_code, fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.periods import Period
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_card_rows
from erpclaw_core.textkey import text_key

from . import attachments as at
from . import discounts as d
from . import pay_links as pl
from . import price_lists
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import unit_doubts as ud
from . import unit_words as uw
from .document_reads import ISSUED_ON


STATED_RATE_MAX_LIST_FACTOR = Decimal("10")
STATED_RATE_CEILING = Decimal("1000000.00")
RATE_TEXT = {"en": "The stated rate {stated} exceeds the permitted limit for the list rate {list_rate}.",
             "ceiling": "The stated rate {stated} exceeds the permitted ceiling of {ceiling}; the list rate is {list_rate}."}

NO_TAX_NOTICE = "No tax calculated: no tax template is set. That is not a statement that no tax is owed."
TAX_IGNORED_NOTICE = ("Tax ignored as you asked: no tax calculated. "
                      "That is not a statement that no tax is owed.")
# What the card of an order's invoice says when it names no tax, in books with a sales tax, whatever it bills.
ORDER_TAX_WARNING = s.NO_TAX_ON_INVOICE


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


_RATE_SHAPE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]{1,8})?$")




def _rate_row_id(ctx: Ctx, currency: str, rate_date) -> str | None:
    """The stored rate row an invoice used, for the read set (a custom rate names no row), through the
    currency plugin's declared read."""
    try:
        found = call_service(ctx, "sales", "currency.lookup_rate",
                             {"currency": currency, "date": rate_date.isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            return None
        raise
    return found.get("id")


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
        return f"1 {inv_ccy} = {rate_spelling} {ctx.currency} (stored {display_day(found['rate_date'])})"
    return f"1 {inv_ccy} = {rate_spelling} {ctx.currency} (custom)"


Number = Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                   WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _leg_account_name(ctx: Ctx, account_id: str, sales_id: str) -> str:
    """A sales leg's account as the books rows name it: sales income, or the line's own account."""
    if account_id == sales_id:
        return "Sales"
    return ctx.conn.execute(select(m.account.c.name).where(m.account.c.id == account_id)).scalar_one()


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


# ---------- create_invoice ----------

class InvoiceItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description=uw.QUANTITY_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=ss.not_named, description=uw.UNIT_FIELD)
    taxes: list[str] | None = Field(
        default=None, max_length=5,
        description=("The taxes on this line, each exactly as the owner said it, e.g. VAT. "
                     "Leave out when the owner named no tax."))

    @field_validator("taxes", mode="before")
    @classmethod
    def _clean_taxes(cls, value):
        return s.named_taxes(value)

    @model_serializer(mode="wrap")
    def _omit_empty_taxes(self, handler):
        data = handler(self)
        if not data.get("taxes"):
            data.pop("taxes", None)
        return data


# A sales line's lot, serial, expired-lot tick and reservation, shared by the invoice and delivery lines
# below (the credit-note line carries its own lot and serial words).
class StockLineFields(Input):
    """The lot, serial, expired-lot tick and reservation a sales line names, each left out when none was named.
    A field not named is left out of the dump too, so the card's fields carry the tick only when it is true."""

    lot: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The lot or batch number the owner named for this line; leave out when none was named.")
    serial: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The serial number the owner named for this line; leave out when none was named.")
    use_expired_lot: bool = Field(
        default=False, exclude_if=ss.not_named,
        description="true only when the owner says to sell from a lot past its expiry date.")
    reservation: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The stock reservation number this line uses, only when the owner named one.")


# One item of an order whose taxes are not the order's (no docstring, as below: the model would be offered it).
class OrderItemTaxes(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    taxes: list[str] = Field(max_length=5, description="This item's taxes, in place of the order's; empty for none.")

    @field_validator("taxes", mode="before")
    @classmethod
    def _no_blank_tax(cls, value):
        # only an empty list says that the item takes none: a blank name is never read as that
        if isinstance(value, list) and any(isinstance(n, str) and not n.strip() for n in value):
            raise ValueError("A tax name is blank. Name the tax, or give an empty list for none.")
        return value


# create_invoice as the model is offered it (no docstring: it would become the schema's description). A line
# offers rate and warehouse as text: the owner states a price ("at 120 each") and the warehouse a stock item
# ships from. An invoice takes its items or a sales order's number. Billing an order is this same action, not a tool
# of its own, so every approval rule, right, limit and audit record for an invoice covers it too.
class OfferedInvoice(Input):
    class Line(StockLineFields, InvoiceItem):
        rate: str | None = Field(
            default=None, max_length=32,
            description="Only when the owner said a price: that price for one of the line's unit, as decimal "
                        "text, e.g. 120.00. Else leave it out; the item's own price is used.")
        warehouse: str | None = Field(
            default=None, max_length=140,
            description="The warehouse a stock item ships from, in the owner's words.")
        dimensions: dict[str, str] | None = Field(
            default=None, description="The tags for this line, kind name to value name, at most 5.")
        no_tax: bool = Field(
            default=False, exclude_if=ss.not_named,
            description="true only when the owner said this line has no tax. An empty taxes list says nothing.")

    customer: str = Field(description="Customer name exactly as the owner said it.",
                          max_length=200)
    items: list[Line] = Field(default_factory=list, min_length=1, max_length=20,
                              description="The items to invoice. Leave out when order is given.")
    order: str | None = Field(
        default=None, max_length=30,
        description=("A sales order's number, e.g. SO-2026-00002, to bill what it has delivered and not yet "
                     "invoiced. Use it for goods delivered on an order: give the customer and leave items out. "
                     "Name any tax in taxes."))
    taxes: list[str] | None = Field(
        default=None, max_length=5, exclude_if=ss.not_named,
        description=("Only with order: the taxes on every item of the order, each exactly as the owner said it, "
                     "e.g. VAT. Leave out when the owner named no tax."))
    item_taxes: list[OrderItemTaxes] | None = Field(
        default=None, max_length=20, exclude_if=ss.not_named,
        description="Only with order: the items of the order whose taxes differ from taxes, each with its own.")
    discount_percent: d.Percent | None = Field(
        default=None, description="Percent off the invoice total, e.g. 10.")
    discount_amount: d.DiscountText | None = Field(
        default=None, description="Fixed amount off the total, e.g. 25.00.")
    submit: bool = Field(default=True, description="false only if the owner asked for a draft.")
    email: bool = Field(default=False, description=(
        "true when the owner says to email, send or mail the invoice to the customer "
        "(for example 'send Wayne an invoice'); false otherwise."))
    no_tax: bool = Field(default=False, description="true only when the owner said to ignore the tax.")
    currency: Annotated[str | None, BeforeValidator(upper_code)] = Field(
        default=None, min_length=3, max_length=3,
        description="The invoice currency, e.g. EUR. Leave empty for books currency.")
    rate: str | None = Field(
        default=None, max_length=40,
        description=("A custom exchange rate for this invoice only, e.g. 1.09, only if the owner named one; "
                     "not the item price."))
    date: dt.date | None = Field(
        default=None, description="The invoice date, only if the owner said one (ISO). Leave out for today.")
    due_date: dt.date | None = Field(
        default=None, description="The day payment is due, only if the owner said one (ISO).")

    @field_validator("taxes", mode="before")
    @classmethod
    def _clean_order_taxes(cls, value):
        return s.named_taxes(value)


class StockInvoiceItem(StockLineFields, InvoiceItem):
    rate: Number | None = Field(
        default=None,
        description="Only when the owner said a price: that price for one of the line's unit, as decimal text, "
                    "e.g. 120.00. Else leave it out; the item's own price is used.")

    @field_validator("rate")
    @classmethod
    def _rate_scale(cls, value):
        if value is not None and value.as_tuple().exponent < -4:
            raise ValueError("a stated rate can have at most four decimal places")
        return value

    warehouse: str | None = Field(
        default=None, max_length=140, description="The warehouse a stock item ships from, in the owner's words.")
    dimensions: dict[str, str] | None = Field(
        default=None, description="The tags for this line, kind name to value name, at most 5.")
    no_tax: bool = Field(
        default=False, exclude_if=ss.not_named,
        description="true only when the owner said this line has no tax. An empty taxes list says nothing.")


class CreateInvoice(OfferedInvoice):
    items: list[StockInvoiceItem] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _lines_or_order(self):
        if bool(self.items) == bool(self.order):
            raise ValueError("Give the items to invoice or the sales order to bill, one of the two.")
        if self.items and (self.taxes or self.item_taxes):
            raise ValueError("Name the taxes on each item. Taxes for the whole invoice are only for billing a sales "
                             "order.")
        return self


def _offered_invoice(_: dict) -> dict:
    """The tool schema the model sees: create_invoice with a price and a warehouse as text."""
    return {k: v for k, v in inline_refs(OfferedInvoice.model_json_schema()).items() if k != "title"}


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
    tax_names: list | None = None  # each line's tax names, in line order
    currency: str = ""        # the invoice currency (the books currency when home)
    rate: Decimal | None = None  # units of books currency for one of the invoice's (none when home)
    rate_spelling: str | None = None  # the rate as stored and shown
    rate_date: dt.date | None = None  # the stored rate's first date (none when custom or home)
    custom_rate: bool = False
    discounted: list | None = None  # each line's net less its discount share, in invoice money
    tags: list | None = None  # each line's tags, kind name to value row, in line order
    order_invoices: tuple = ()  # the order's earlier live invoices, when its discount gives this one a share
    unbilled_orders: tuple = ()  # by item: the sales orders whose delivered goods it issues again (ss.Unbilled)
    order_tax_warning: str | None = None  # an order's invoice that names no tax, in books that hold one for sales
    day: dt.date | None = None  # the invoice date: the day the person gave, else today
    due: dt.date | None = None  # the day payment is due: the day the person gave, else the customer's terms
    tax_facts: s.TaxFacts | None = None  # what the tax app is told of each line besides its names


def _invoice_warehouse(index: int, read):
    """A stock service's warehouse question belongs to this invoice line, including a default-source question."""
    try:
        return read()
    except Refusal as refusal:
        if refusal.code.startswith("warehouse_"):
            refusal.data["field"] = f"items.{index}.warehouse"
        raise


def _order_item_taxes(ctx: Ctx, inp: CreateInvoice, order: dict) -> dict[str, list[str]]:
    """The taxes named for single items of the order, by item id. Each name is found as on an invoice by item and
    must be on the order, once."""
    if not inp.item_taxes:
        return {}
    on_order = {ln["item_id"] for ln in ss.order_lines(ctx, order["id"])}
    own: dict[str, list[str]] = {}
    for n, entry in enumerate(inp.item_taxes):
        field = f"item_taxes.{n}.item"
        try:
            item = find_item(ctx, entry.item)
        except Refusal as refusal:
            refusal.data["field"] = field
            raise
        if item["id"] not in on_order:
            raise Refusal(f"{item['name']} is not on {order['number']}.", "item_not_on_order", field=field)
        if item["id"] in own:
            raise Refusal(f"The taxes of {item['name']} are given twice. Name each item once.", "item_taxes_twice",
                          field=field)
        own[item["id"]] = entry.taxes
    return own


def _line_tax_names(ctx: Ctx, inp: CreateInvoice, order: dict | None, lines: list) -> list[list[str]]:
    """Each invoice line's tax names, cleaned. By item, each line names its own. From an order, every line takes the
    taxes named for the order, but the lines of an item named on its own take that item's. An ignored tax names
    none."""
    if order is None:
        named = [li.taxes or [] for li in inp.items]
    else:
        own = _order_item_taxes(ctx, inp, order)
        named = [own.get(item["id"], inp.taxes or []) for item, _ in lines]
    if inp.no_tax:
        return [[] for _ in lines]
    return [[n.strip() for n in names if n.strip()] for names in named]


def _line_tax_facts(ctx: Ctx, inp: CreateInvoice, order: dict | None, lines: list, priced: list,
                    cover=None) -> s.TaxFacts:
    """What each line tells the tax app besides its names: whether its words are "no tax" (the line's own field, the
    whole invoice's, or, from an order, an empty list for that item alone: a bare empty list on an invoice by item
    says nothing), and where its price came from: said, from the customer's list, or the item's own; an order's
    rate is kept, and a kept rate that the customer's list gave when the order was made is kept as a list price
    (an order from before the mark has none, and its rate is read as it was before)."""
    if order is None:
        no_tax = [inp.no_tax or li.no_tax for li in inp.items]
        price_from = ["said" if li.rate is not None else ("listed" if p.price_list else "own")
                      for li, p in zip(inp.items, priced)]
        return s.TaxFacts(no_tax, price_from)
    own = _order_item_taxes(ctx, inp, order)
    kept = [s.kept_price_from(b.order_line.get("listed")) for b in cover.lines]
    return s.TaxFacts([inp.no_tax or own.get(item["id"]) == [] for item, _ in lines], kept, "order")


def _check_unused_tax_names(ctx: Ctx, customer_id: str, inp: CreateInvoice, used: list[list[str]],
                            day: dt.date) -> None:
    """The names sent with an order's invoice that none of its lines takes: each must still name a tax."""
    sent = [*(inp.taxes or []), *(name for entry in inp.item_taxes or [] for name in entry.taxes)]
    taken = {name for names in used for name in names}
    s.check_tax_names(ctx, customer_id, day, [n for n in dict.fromkeys(x.strip() for x in sent)
                                                    if n and n not in taken])


def _stock_fields(inp: CreateInvoice) -> list[dict]:
    """Each invoice line's lot, serial, expired-lot tick and reservation, as named: the card shows them, and the
    commit issues each line with the same ones."""
    return [ss.named_fields(lot=li.lot, serial=li.serial, use_expired_lot=li.use_expired_lot,
                            reservation=li.reservation) for li in inp.items]


def _resolve_currency_rate(ctx: Ctx, inp: CreateInvoice, day: dt.date) -> tuple[str, Decimal | None, str | None,
                                                                              dt.date | None, bool]:
    """The invoice's currency and rate: the books currency with no rate when home; a foreign invoice carries its
    sent rate or the stored rate at the invoice date `day`. An invoice for a sales order takes neither (orders stay in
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
    normalized = s._normalize_sent_rate(sent_rate) if sent_rate is not None else None
    if inv_ccy == ctx.currency:
        if normalized is not None and Decimal(normalized) != 1:
            raise Refusal(f"The invoice is in {ctx.currency}, so its rate is 1.", "same_currency_rate",
                          field="rate")
        return inv_ccy, None, None, None, False
    if normalized is not None:
        taken = s.take_named_rate(ctx, inv_ccy, day, normalized)
        return inv_ccy, Decimal(taken), taken, None, True
    try:
        found = call_service(ctx, "sales", "currency.lookup_rate",
                             {"currency": inv_ccy, "date": day.isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            raise Refusal(exc.message, "no_rate", next_action="set_exchange_rate") from None
        raise
    return inv_ccy, Decimal(found["rate"]), found["rate"], dt.date.fromisoformat(found["rate_date"]), False


def refuse_excessive_rate(ctx: Ctx, stated: Decimal, list_rate: Decimal, item: dict | None = None) -> None:
    """A said rate far above the rate the customer would pay (its list's, else the item's) is refused, as is one
    above the ceiling: a slipped decimal point is never posted. With the `item` of a line that named no unit, a rate
    that fits the price of one of its cases says so, so that the unit can be sent."""
    shown = Shown(ctx.currency)
    if stated > STATED_RATE_CEILING:
        raise Refusal(RATE_TEXT["ceiling"].format(stated=shown.unit_price(stated),
                                                   ceiling=shown.unit_price(STATED_RATE_CEILING),
                                                   list_rate=shown.unit_price(list_rate)), "rate_excessive")
    if stated > list_rate * STATED_RATE_MAX_LIST_FACTOR:
        words = ud.case_price_words(ctx, item, stated, list_rate) if item is not None else ""
        raise Refusal(RATE_TEXT["en"].format(stated=shown.unit_price(stated),
                                             list_rate=shown.unit_price(list_rate)) + words, "rate_excessive")


def _check_day(ctx: Ctx, day: dt.date) -> None:
    """The invoice date, in this order: not after today, not before the books start, in an open month."""
    if day > ctx.today:
        raise Refusal("An invoice can't be dated in the future.", "future_date", field="date")
    start = setup.books_start(ctx)
    if day < start:
        raise Refusal(f"The books start on {start:%d %b %Y}; an invoice can't be dated before that day. "
                      f"The first day that works is {start:%d %b %Y}.", "before_books_start", field="date",
                      first_day=start.isoformat())
    ledger.open_period(ctx, day)


def _check_due(day: dt.date, due: dt.date) -> None:
    if due < day:
        raise Refusal("The due date can't be before the invoice date.", "due_before_invoice", field="due_date")


def _check_stock_day(ctx: Ctx, day: dt.date, wanted: list[ss.Issued]) -> ss.StockPlan:
    """The stock plan of an invoice dated `day`. Stock that moved after `day` refuses it; the words name the item
    and the first day that works."""
    try:
        return ss.preview_issue(ctx, "sales_invoice", day, wanted)
    except Refusal as refusal:
        if refusal.code != "backdated":
            raise
        latest: tuple[dt.date, str] | None = None  # the item that moved last: its day is the first that works
        for line in wanted:
            try:
                ss.preview_issue(ctx, "sales_invoice", day, [line])
            except Refusal as own:
                if own.code != "backdated":
                    raise
                moved = dt.date.fromisoformat(own.data["last_movement"])
                if latest is None or moved > latest[0]:
                    latest = (moved, line.item["name"])
        if latest is None:
            raise
        first, name = latest
        raise Refusal(f"{name} last moved in stock on {first:%d %b %Y}. The first day that "
                      f"works for this invoice is {first:%d %b %Y}.", "backdated", field="date",
                      item=name, first_day=first.isoformat()) from None


def _check_delivery_day(ctx: Ctx, day: dt.date, order: dict, cover: ss.OrderInvoice) -> None:
    """An invoice for an order is not dated before the last delivery that it bills."""
    ids = {d["delivery_id"] for bill in cover.lines for d, _ in bill.covers}
    if not ids:
        return
    last = ctx.conn.execute(select(t.delivery.c.posting_date).where(
        t.delivery.c.company_id == ctx.company_id, t.delivery.c.id.in_(ids)
    ).order_by(t.delivery.c.posting_date.desc()).limit(1)).scalar_one()
    if day < last:
        raise Refusal(f"{order['number']} was last delivered on {last:%d %b %Y}, and an invoice for it can't be "
                      f"dated before that. The first day that works is {last:%d %b %Y}.", "before_delivery",
                      field="date", first_day=last.isoformat())


def _in_stock_units(ctx: Ctx, inp: CreateInvoice) -> tuple[CreateInvoice, list]:
    """The invoice as every later step reads it: each line said in a unit put into the item's stock unit (its count
    and its price), once, here; and beside it what each line said, for the card only (None for a line with no
    unit). An invoice for an order has no lines of its own."""
    if not inp.items or not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items)
    currency = inp.currency.strip().upper() if isinstance(inp.currency, str) and inp.currency.strip() else ctx.currency
    lines, said = uw.in_stock_units(ctx, inp.items, currency)
    return inp.model_copy(update={"items": lines}), said


def _resolve_invoice(ctx: Ctx, inp: CreateInvoice, said: list | None = None) -> InvoicePlan:
    """Everything the invoice will write, worked out from the books: the card shows it, the read set names its rows
    and the commit writes it again under its locks (so a change refuses or supersedes the card)."""
    day = inp.date or ctx.today
    _check_day(ctx, day)
    inv_ccy, rate, spelling, rate_date, custom = _resolve_currency_rate(ctx, inp, day)
    home = inv_ccy == ctx.currency
    cust = find_customer(ctx, inp.customer)
    due = inp.due_date or s.invoice_due_date(cust, day)
    _check_due(day, due)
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
        _check_delivery_day(ctx, day, order, cover)
        lines = [(b.item, b.qty) for b in cover.lines]
        ss.guard(ctx, [item for item, _ in lines])  # every sales write that takes a stock item, at preview and commit
        priced, net = s.price_lines(ctx, lines, [b.order_line["rate"] for b in cover.lines], inv_ccy)
        billed: tuple = ()
        if home:
            dpct, damt, total = ss.order_invoice_discount(ctx, order, inp.discount_percent, inp.discount_amount,
                                                          net)
            if ss.order_discount(order, ss.order_lines(ctx, order["id"])) > 0:
                billed = tuple(ss.order_billed_so_far(ctx, order).invoices)
        else:
            dpct, damt, total = s.creation_discount_ccy(ctx, net, inp.discount_percent, inp.discount_amount,
                                                        inv_ccy)
        discounted = [p.amount - share for p, share in zip(
            priced, s.split_discount(ctx, [p.amount for p in priced], damt or Decimal(0), inv_ccy))]
        names = _line_tax_names(ctx, inp, order, lines)
        facts = _line_tax_facts(ctx, inp, order, lines, priced, cover)
        tax = s.plan_invoice_tax(ctx, cust["id"], priced, day, discounted, names, inv_ccy, facts)
        if tax.by_tax:
            total = tax.total
        if not inp.no_tax:
            _check_unused_tax_names(ctx, cust["id"], inp, names, day)
        # the tax app asks for an invoice that has no tax; a sales tax that it does not count (one at 0%) is the
        # one case it leaves to the warning of an order's invoice
        left_out = (not any(names) and not s.has_tax_rows(tax)
                    and all(src in (None, "none") for src in (tax.notes.sources if tax.notes else []))
                    and ss.sales_tax_left_out(ctx, cust["id"]))
        return InvoicePlan(cust, lines, priced, total, order, [None] * len(lines), ss.StockPlan(), net, dpct, damt,
                           tax, names, inv_ccy, rate, spelling, rate_date, custom, discounted,
                           [{} for _ in priced], billed,
                           order_tax_warning=ORDER_TAX_WARNING if left_out else None, day=day, due=due, tax_facts=facts)
    lines = []
    for n, li in enumerate(inp.items):
        item = find_item(ctx, li.item)
        item_allows(ctx, item, "sell", field=f"items.{n}.item")
        lines.append((item, li.quantity))
    ss.guard(ctx, [item for item, _ in lines])
    tags = []
    for i, li in enumerate(inp.items):
        try:
            tags.append(dimensions.validate(ctx, li.dimensions))
        except Refusal as refusal:
            refusal.data["field"] = f"items.{i}.dimensions"
            raise
    field_sets = _stock_fields(inp)
    if not inp.submit and any(field_sets):
        raise Refusal("A draft invoice cannot keep a lot, a serial number, the expired-lot tick or a reservation. "
                      "Send the invoice submitted, or leave the field out.", "stock_fields_draft")
    for k, ((item, _), fields) in enumerate(zip(lines, field_sets)):
        ss.refuse_non_stock_fields(item, fields, k)
    if not home:
        for k, ((item, _), li) in enumerate(zip(lines, inp.items)):
            if li.rate is None:  # no list price in foreign money: every line names its rate
                raise Refusal(f"Name the rate for {item['name']} in {inv_ccy}.", "rate_missing",
                              field=f"items.{k}.rate")
    if home:
        for k, ((item, _), li) in enumerate(zip(lines, inp.items)):
            if li.rate is not None:
                named = said is not None and said[k] is not None  # a line said in a unit gets no case words
                refuse_excessive_rate(ctx, li.rate, price_lists.list_rate(ctx, cust["id"], item["id"])[0],
                                      None if named else item)
    # said rate, else the customer's list, else the item's rate: the one rule of `price_lines` (foreign money has
    # no list: every line names its rate, as checked above)
    priced, net = s.price_lines(ctx, lines, [li.rate for li in inp.items], inv_ccy,
                                customer_id=cust["id"] if home else None)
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
            ctx, item, to_decimal(qty), warehouse_id=named[k]["warehouse"] if named[k] else None,
            lot=li.lot, serial=li.serial)), ss.ZERO, **field_sets[k])
            for k, ((item, qty), li) in enumerate(zip(lines, inp.items)) if ss.is_stock(item)]
        stock = _check_stock_day(ctx, day, wanted)
    discounted = [p.amount - share for p, share in zip(
        priced, s.split_discount(ctx, [p.amount for p in priced], damt or Decimal(0), inv_ccy))]
    names = _line_tax_names(ctx, inp, order, lines)
    facts = _line_tax_facts(ctx, inp, order, lines, priced)
    tax = s.plan_invoice_tax(ctx, cust["id"], priced, day, discounted, names, inv_ccy, facts)
    if tax.by_tax:
        total = tax.total
    unbilled = ss.unbilled_orders(ctx, cust["id"], {item["id"]: item["name"] for item, _ in lines if ss.is_stock(item)})
    return InvoicePlan(cust, lines, priced, total, None, named, stock, net, dpct, damt, tax, names, inv_ccy, rate,
                       spelling, rate_date, custom, discounted, tags, unbilled_orders=unbilled, day=day, due=due, tax_facts=facts)


def _open_job_line(sh: Shown, ctx: Ctx, cust: dict, tags: list) -> bool:
    """One line when the customer has an open job and no line of the invoice is tagged with it; whether it came."""
    try:
        jobs = call_service(ctx, "sales", "projects.open_jobs", {"customer_id": cust["id"]})["jobs"]
    except Refusal as refusal:
        if refusal.code != "plugin_not_enabled":
            raise
        return False
    used = {row["id"] for tag in tags for row in tag.values()}
    left = [j for j in jobs if j["tag_value_id"] not in used]
    if not left or len(left) < len(jobs):
        return False
    names = sh.listed(left, lambda j: f"{j['number']} {j['name']}")
    kind = "job" if len(left) == 1 else "jobs"
    sh.line("Job", f"{cust['name']} has the open {kind} {names}; no line of this invoice is tagged with "
                   f"{'it' if len(left) == 1 else 'them'}.")
    return True


def _tax_word_texts(tax: s.InvoiceTax | None) -> list[str]:
    """The words about the choice of the tax, for the state a card was made from."""
    notes = tax.notes if tax is not None else None
    return [] if notes is None else [w["text"] for w in (*notes.ask, *notes.tell)] + [r[1] for r in notes.rows]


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
        show_card_rows(sh, i.card_rows)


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


FOREIGN_GOODS_WARNING = (
    "This invoice is in {currency} and has goods. ERPClaw cannot yet give a credit note, a discount or a write-off "
    "for an invoice in a foreign currency. You can cancel it only until the stock of one of its items moves "
    "again. Check the lines before you click Yes, go ahead.")


def preview_invoice(ctx: Ctx, inp: CreateInvoice) -> Preview:
    inp, said = _in_stock_units(ctx, inp)
    plan = _resolve_invoice(ctx, inp, said)
    if plan.order:
        said = [None] * len(plan.priced)
    cust, priced, total = plan.customer, plan.priced, plan.total
    inv_ccy, home = plan.currency, plan.currency == ctx.currency
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    if plan.order:
        sh.line("Order", f"{plan.order['number']}: what has been delivered and not yet invoiced")
        if any(ss.is_stock(item) for item, _ in plan.lines):
            sh.line("Stock", "These goods were already delivered; they are not issued from stock again.")
    if plan.order_tax_warning:
        sh.warning(plan.order_tax_warning)
    s.show_tax_asks(sh, plan.tax.notes, home=home, known=(plan.order_tax_warning,), currency=inv_ccy)
    ss.warn_second_issue(sh, ctx, cust["id"], plan.unbilled_orders)
    job = _open_job_line(sh, ctx, cust, plan.tags)
    if not home:
        sh.line("Currency", inv_ccy)
        if plan.custom_rate:
            sh.line("Rate", f"1 {inv_ccy} = {plan.rate_spelling} {ctx.currency} (custom)")
        else:
            sh.line("Rate", f"1 {inv_ccy} = {plan.rate_spelling} {ctx.currency} (stored {display_day(plan.rate_date)})")
    by_line = {i.key: i for i in plan.stock.issued}
    book_units = uw.books_units(ctx, [p.item for p in priced], said)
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
        tag = plan.tags[k]
        if tag:
            value += f"; tags {dimensions.card_tags({name: row['name'] for name, row in tag.items()})}"
        value = uw.with_unit_words(ctx, sh, value, p.item, p.quantity, book_units, said[k], p.rate, inv_ccy,
                                   p.amount)
        sh.line("Item", value)
        if home and not plan.order and inp.items[k].rate is not None:
            list_rate = price_lists.list_rate(ctx, cust["id"], p.item["id"])[0]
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
                _filled_rate(sh, k, p, said[k], ctx.currency)
                price_lists.card_list_filled(sh, k, p.price_list, cust["name"])
            if ss.is_stock(p.item) and not inp.items[k].warehouse and k in by_line:
                # the warehouse stock chose, with the reason it gave
                chosen = by_line[k].source
                sh.filled(f"items.{k}.warehouse", chosen.name, chosen.why or "only_one",
                          ss.chosen_words(chosen, inp.items[k].serial))
    # a line with no unit whose count or price looks like cases: a warning for each case line, and the card asks
    doubts = ud.Doubts() if plan.order else ud.find(
        ctx, cust["id"], [ud.Line(p.item, p.quantity, li.rate, said[k])
                          for k, (p, li) in enumerate(zip(priced, inp.items))], inv_ccy)
    ud.show(sh, doubts)
    if home and not plan.order:
        # a line the list prices takes the rate of today: say so when that rate was set after the date the person gave
        price_lists.card_price_changes(sh, ctx, cust["id"], [p for p, li in zip(priced, inp.items)
                                                             if li.rate is None], inp.date)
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
    sh.line("Date", f"{plan.day:%d %b %Y}")
    sh.line("Due", f"{plan.due:%d %b %Y}")
    if plan.day < ctx.today:
        sh.warning(f"Date {plan.day.day} {plan.day:%b %Y}, due {plan.due.day} {plan.due:%b %Y}.")
    if plan.due < ctx.today:
        sh.warning("The due date is already past.")
    if not home and not plan.order and any(ss.is_stock(p.item) for p in priced):
        sh.warning(FOREIGN_GOODS_WARNING.format(currency=inv_ccy))
    if inp.no_tax and not s.has_tax_rows(plan.tax):
        sh.line("Tax", TAX_IGNORED_NOTICE)
    elif s.has_tax_rows(plan.tax):
        shown_taxes = s.by_tax_rows(plan.tax)  # a tax at 0% is a row of the card too, never of the books
        if home:
            if plan.tax.by_tax:
                sh.line("Untaxed", f"{sh.amount(plan.tax.untaxed)} {sh.currency}")
            for item in shown_taxes:
                sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
        else:
            if plan.tax.by_tax:
                func_untaxed = s.convert_to_books(ctx, plan.tax.untaxed, inv_ccy, plan.rate_spelling or "")
                sh.line("Untaxed", f"{fmt(plan.tax.untaxed, inv_ccy)} {inv_ccy} = "
                                   f"{sh.amount(func_untaxed)} {ctx.currency}")
            for item in shown_taxes:
                func = s.convert_to_books(ctx, item["amount"], inv_ccy, plan.rate_spelling or "")
                sh.line("Tax", f"{item['name']} on {fmt(item['base'], inv_ccy)} {inv_ccy} = "
                               f"{sh.amount(func)} {ctx.currency}")
    elif plan.tax.on:
        sh.line("Tax", s.NO_LINE_TAX)
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    s.show_tax_notes(sh, plan.tax.notes, home=home, currency=inv_ccy)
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
                            plan.due, ctx, shown=sh,
                            currency=inv_ccy)
            sh.line("Email text", "The sent email will use this exact text with the invoice number filled in "
                    "when the invoice is approved.")
    if inp.submit:
        untaxed = plan.tax.untaxed if plan.tax.by_tax else None
        taxes = plan.tax.by_tax if plan.tax.by_tax else None
        taxed_by_no = plan.tax.by_no if plan.tax.by_tax else None
        numbers = list(range(1, len(priced) + 1))
        bases = s.sale_leg_bases(plan.discounted, taxed_by_no, numbers) or plan.discounted
        maps = [{name: row["name"] for name, row in tag.items()} or None for tag in plan.tags]
        accounts = [None] * len(priced)
        if home:
            posting = s.invoice_posting_lines(ctx, cust["id"], total, untaxed, taxes,
                                              line_bases=bases, line_tags=maps, line_accounts=accounts)
        else:
            posting = s.invoice_posting_lines(ctx, cust["id"], total, untaxed, taxes, currency=inv_ccy,
                                             rate=plan.rate, rate_spelling=plan.rate_spelling,
                                             lines=plan.discounted,
                                             sale_bases=s.sale_leg_bases(plan.discounted, taxed_by_no, numbers),
                                             line_bases=bases, line_tags=maps, line_accounts=accounts)
        # no card for a posting the books would refuse; the invoice does not exist yet, so no voucher id
        ledger.check_post(ctx, plan.day, "sales_invoice", None, posting + plan.stock.lines)
        sales_id = ledger.account_by_number(ctx, s.SALES)["id"]
        if home:
            sh.book(f"Accounts Receivable ({cust['name']}) +{sh.amount(total)}")
            for aid, amount, mapping in s.sale_legs(plan.tax.untaxed if plan.tax.by_tax else total,
                                                   bases, maps, accounts, sales_id):
                row = f"{_leg_account_name(ctx, aid, sales_id)} +{sh.amount(amount)}"
                if mapping:
                    row += f"; tags {dimensions.card_tags(mapping)}"
                sh.book(row)
            for item in plan.tax.by_tax:
                sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
        else:
            func_total = s.convert_to_books(ctx, total, inv_ccy, plan.rate_spelling or "")
            sh.book(f"Accounts Receivable ({cust['name']}) +{fmt(total, inv_ccy)} {inv_ccy} = "
                    f"{sh.amount(func_total)} {ctx.currency}")
            credits = bases
            line_functionals = [s.convert_to_books(ctx, amt, inv_ccy, plan.rate_spelling or "")
                                for amt in credits]
            aids = [aid or sales_id for aid in accounts]
            for amt, func, aid, mapping in zip(credits, line_functionals, aids, maps):
                row = (f"{_leg_account_name(ctx, aid, sales_id)} +{fmt(amt, inv_ccy)} {inv_ccy} = "
                       f"{sh.amount(func)} {ctx.currency}")
                if mapping:
                    row += f"; tags {dimensions.card_tags(mapping)}"
                sh.book(row)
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
    token = state_token(cust["id"], cust["email"], plan.day, plan.due, "send_message", email_ok,
                   sender and (sender.from_address, sender.from_name, sender.reply_to),
                   plan.order and plan.order["id"], plan.order_tax_warning, plan.net, plan.discount_percent, plan.discount_amount,
                   plan.tax.on, plan.currency, plan.rate_spelling, plan.rate_date, plan.custom_rate,
                   *[(p.item["id"], p.rate, p.quantity) for p in priced],
                   *[(n, item["tax_id"], item["base"], item["amount"])
                     for n, slot in sorted(plan.tax.by_no.items()) for item in slot.taxes],
                   *_tax_word_texts(plan.tax),
                   *[(i.key, i.source.warehouse, i.cost) for i in plan.stock.issued],
                   *[n and n["warehouse"] for n in plan.named],
                   *[f"{name}={row['id']}" for tag in plan.tags for name, row in sorted(tag.items())])
    # the approval amount: the books total, never the invoice's own money; a draft states the total it would post
    books_total = total if home else s.convert_to_books(ctx, total, inv_ccy, plan.rate_spelling or "")
    # a mail asked for makes this card ask, whatever the owner's posting limit
    card = sh.card() if plan.order else dimensions.untagged(
        ctx, sh.card(), [(None, tag) for tag in plan.tags], party=cust, last="sales_invoice", quiet=job)
    return Preview(card, token, needs=ApprovalNeeds(amount=books_total),
                   policy_class="mails" if inp.email else ss.card_class(
                       plan.unbilled_orders, plan.order_tax_warning, plan.tax.notes and plan.tax.notes.ask,
                       doubts.ask))


def _filled_rate(sh: Shown, k: int, p, said, currency: str) -> None:
    """The filled-in price of a line the person gave no price for, in the unit of the line, as the field `rate` reads
    it: for a line said in a unit, the list price of one of that unit (none when it has no exact form)."""
    price = p.rate if said is None else said.unit_price(p.rate)
    if price is None:
        return
    rate = fmt_rate(price, currency).replace(",", "")
    if said is None:
        sh.filled(f"items.{k}.rate", rate, "list_price",
                  f"{rate}: you did not send items.{k}.rate, and the {p.price_list or 'list'} price is {rate}.")
    else:
        sh.filled(f"items.{k}.rate", rate, "list_price",
                  f"{rate}: you did not send items.{k}.rate, and the {p.price_list or 'list'} price of one "
                  f"{said.unit} is {rate}.")


def commit_invoice(ctx: Ctx, inp: CreateInvoice, key: str) -> Result:
    inp, _ = _in_stock_units(ctx, inp)
    plan = _resolve_invoice(ctx, inp)
    cust = plan.customer
    approved = ctx.extra["sales_invoice_email"] if inp.email else (False, None)

    def check_email() -> None:
        if inp.email and _invoice_email_state(ctx) != approved:
            # Core rolls back the entire approval and makes a fresh card for
            # this exception, including drift after its initial digest check.
            from erpclaw_core.approvals import Changed
            raise Changed()

    check_email()
    email_ok, sender = approved
    send = inp.email and inp.submit and bool(cust["email"]) and email_ok and sender is not None
    r = s.create_invoice(ctx, cust, plan.lines, plan.day, submit=inp.submit, email=send, operation_key=key,
                         due=plan.due,
                         warehouses=[n and n["warehouse"] for n in plan.named], order=plan.order,
                         sender=sender, email_check=check_email,
                         rates=[p.rate for p in plan.priced] if not plan.order else None,
                         discount_percent=inp.discount_percent, discount_amount=inp.discount_amount,
                         line_taxes=plan.tax_names, tax_facts=plan.tax_facts,
                         currency=plan.currency, rate_spelling=plan.rate_spelling,
                         tags=[li.dimensions for li in inp.items] if not plan.order else None,
                         stock_fields=_stock_fields(inp) if not plan.order else None)
    if plan.day != ctx.today:  # the paper says when it was made
        audit(ctx, ISSUED_ON, "sales_invoice", r["id"], detail={"issued": ctx.today.isoformat()})
    return _invoice_result(ctx, r["number"], cust["name"], r["total"], r["due"], r["submitted"], r["email_to"],
                           r["currency"], r["rate"], r["functional_total"], r["tax_notes"])


def _invoice_result(ctx, number, customer, total, due, submitted, email_to, currency=None, rate_spelling=None,
                    functional_total=None, notes: s.TaxNotes | None = None) -> Result:
    """The answer of a made invoice. The commit works out the words of the choice of the tax again, and the ones
    that are told stand in the answer after the sentence of the invoice."""
    what = "Saved and submitted" if submitted else "Saved draft"
    sh = Shown(ctx.currency)
    if currency is None or currency == ctx.currency:
        shown = _money(sh, total, "total", number)
        text = f"{what} invoice {number} for {customer}: {shown}, due {due:%d %b %Y}."
        if email_to:
            text += f" Email to {email_to} queued."
        words, figures = s.answer_tax_words(sh, notes, ctx.currency, number)
        data = {"number": number, "total": str(total)}
        if words:
            text += f" {words}"
            data["tax_notes"] = [w["text"] for w in notes.tell]
        return Result(text, data, [shown, *figures], sh.amounts)
    foreign_text = fmt(to_decimal(total), currency)
    functional_text = sh.amount(to_decimal(functional_total), "total", number)
    shown = f"{foreign_text} {currency} = {functional_text} {ctx.currency}"
    text = f"{what} invoice {number} for {customer}: {shown}, due {due:%d %b %Y}."
    if email_to:
        text += f" Email to {email_to} queued."
    data = {"number": number, "total": str(total), "currency": currency, "rate": rate_spelling}
    words, figures = s.answer_tax_words(sh, notes, currency, number)
    if words:
        text += f" {words}"
        data["tax_notes"] = [w["text"] for w in notes.tell]
    return Result(text, data, [shown, *figures], sh.amounts)


def invoice_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.invoice).where(t.invoice.c.operation_key == key)).mappings().first()
    if r is None:
        return None
    rate = format(to_decimal(r["rate"]), "f") if r["rate"] is not None else None
    return _invoice_result(ctx, r["number"], s.customer_name(ctx, r["customer_id"]), r["total"], r["due_date"],
                           r["status"] != "draft", None, r["currency"], rate, r["functional_total"],
                           _stored_notes(ctx, dict(r)))


# ---------- read sets ----------

def _period(ctx: Ctx, d) -> tuple[str, str]:
    return ("fiscal_period", ledger.find_period(ctx, d)["id"])


def read_set_invoice(ctx: Ctx, inp: CreateInvoice) -> list[tuple[str, str]]:
    inp, _ = _in_stock_units(ctx, inp)
    plan = _resolve_invoice(ctx, inp)
    order = [("sales_order", plan.order["id"])] if plan.order else []
    order += [("sales_order", found.order_id) for found in plan.unbilled_orders]
    billed = [("sales_invoice", iid) for iid in plan.order_invoices]
    email_rows = []
    if inp.email:
        email_rows.append(("plugin_install", "email"))  # absence is bound too
        _, sender = _invoice_email_state(ctx)
        if sender is not None and sender.read_entry is not None:
            email_rows.append(sender.read_entry)
    tax_rows = [("tax_rate", tid) for tid in plan.tax.rate_ids]
    if plan.order or any(plan.tax_names) or plan.tax.on:  # an exemption decides the card
        exempt = s.exempt_row_id(ctx, plan.customer["id"])
        if exempt is not None:
            tax_rows.append(("tax_exempt_party", exempt))
    if plan.tax.on:  # what the items and the books hold decides the tax of a line that names none
        tax_rows += s.item_tax_row_ids(ctx, [item["id"] for item, _ in plan.lines])
    rate_rows = []
    if plan.currency != ctx.currency and not plan.custom_rate and plan.rate_date is not None:
        rate_id = _rate_row_id(ctx, plan.currency, plan.rate_date)
        if rate_id is not None:
            rate_rows.append(("currency_rate", rate_id))
    price_rows = [] if plan.order or plan.currency != ctx.currency else price_lists.price_read_rows(
        ctx, plan.customer["id"], [item["id"] for item, _ in plan.lines])
    return [("company", ctx.company_id), ("party", plan.customer["id"]), _period(ctx, plan.day), *order, *billed,
            *email_rows, *[("item", item["id"]) for item, _ in plan.lines], *plan.stock.read_set, *tax_rows,
            *rate_rows, *price_rows, *[("dimension_value", row["id"]) for tag in plan.tags for row in tag.values()]]


def _invoice_rows(ctx: Ctx, inv: dict) -> list[tuple[str, str]]:
    """The invoice, its customer (the card shows the name) and its lines."""
    return [("sales_invoice", inv["id"]), ("party", inv["customer_id"]),
            *[("sales_invoice_line", ln["id"]) for ln in s.invoice_lines(ctx, inv["id"])]]


def _submit_stock(ctx: Ctx, inv: dict, lines: list[dict]) -> ss.StockPlan:
    """A draft's stock lines as its submission would issue them now."""
    return ss.preview_issue(ctx, "sales_invoice", inv["posting_date"], ss.draft_issues(ctx, lines))


def _draft_unbilled_orders(ctx: Ctx, inv: dict, stock: ss.StockPlan) -> tuple[ss.Unbilled, ...]:
    """The sales orders whose delivered goods a draft's submission issues again."""
    return ss.unbilled_orders(ctx, inv["customer_id"], {i.item["id"]: i.item["name"] for i in stock.issued})


def read_set_submit(ctx: Ctx, inp) -> list[tuple[str, str]]:
    inv = s.find_invoice(ctx, inp.invoice)
    stored = s.read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
    lines = s.check_draft(ctx, inv, stored)
    tax_rows = ([("tax_line", i) for i in stored.stored_ids] + [("tax_rate", i) for i in stored.rate_ids]
                if stored is not None else [])
    named = dimensions.names_of(ctx, [ln["dimension_set_id"] for ln in lines])
    tag_rows = [dimensions.validate(ctx, named[ln["dimension_set_id"]]) if ln["dimension_set_id"] else {}
                for ln in lines]
    stock = _submit_stock(ctx, inv, lines)
    orders = [("sales_order", found.order_id) for found in _draft_unbilled_orders(ctx, inv, stock)]
    if s.tax_on(ctx):  # what the items, the books and the customer hold now decides the words of the card
        exempt = s.exempt_row_id(ctx, inv["customer_id"])
        if exempt is not None:
            tax_rows.append(("tax_exempt_party", exempt))
        tax_rows += s.item_tax_row_ids(ctx, [ln["item_id"] for ln in lines if ln["item_id"] is not None])
    return [("company", ctx.company_id), _period(ctx, inv["posting_date"]), *_invoice_rows(ctx, inv), *orders,
            *[("item", ln["item_id"]) for ln in lines], *stock.read_set, *tax_rows,
            *[("dimension_value", row["id"]) for tag in tag_rows for row in tag.values()]]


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
    named = dimensions.names_of(ctx, [ln["dimension_set_id"] for ln in lines])
    maps = [named[ln["dimension_set_id"]] if ln["dimension_set_id"] else None for ln in lines]
    tags = [dimensions.validate(ctx, mapping) for mapping in maps]
    discounted = [ln["amount"] - share for ln, share in zip(
        lines, s.split_discount(ctx, [ln["amount"] for ln in lines],
                                inv["discount_amount"] or Decimal(0), inv_ccy))]
    numbers = [ln["line_no"] if ln["line_no"] is not None else pos
               for pos, ln in enumerate(lines, 1)]
    taxed_by_no = stored.by_no if stored is not None and stored.by_tax else None
    bases = s.sale_leg_bases(discounted, taxed_by_no, numbers) or discounted
    accounts = [None] * len(lines)
    if home:
        posting = s.invoice_posting_lines(ctx, inv["customer_id"], inv["total"], untaxed, taxes,
                                          line_bases=bases, line_tags=maps, line_accounts=accounts)
    else:
        posting = s.invoice_posting_lines(ctx, inv["customer_id"], inv["total"], untaxed, taxes, currency=inv_ccy,
                                          rate=to_decimal(inv["rate"]), rate_spelling=spelling, lines=discounted,
                                          sale_bases=s.sale_leg_bases(discounted, taxed_by_no, numbers),
                                          line_bases=bases, line_tags=maps, line_accounts=accounts)
    ledger.check_post(ctx, inv["posting_date"], "sales_invoice", inv["id"],  # the posting it will make
                      posting + stock.lines)
    name = s.customer_name(ctx, inv["customer_id"])
    item_rows = {r["id"]: r for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_([ln["item_id"] for ln in lines]))).mappings()}
    items = {k: r["name"] for k, r in item_rows.items()}
    book_units = uw.books_units(ctx, item_rows.values())
    notes = _draft_notes(ctx, inv, lines, stored)
    sh = Shown(ctx.currency)
    sh.line("Invoice", inv["number"])
    sh.line("Customer", _label(ctx, inv["customer_id"]))
    s.show_tax_asks(sh, notes, home=home, currency=inv_ccy)
    if not home:
        assert spelling is not None
        sh.line("Currency", inv_ccy)
        sh.line("Rate", _rate_label(ctx, inv["posting_date"], inv_ccy, spelling, to_decimal(inv["rate"])))
    by_line = {i.key: i for i in stock.issued}
    unbilled = _draft_unbilled_orders(ctx, inv, stock)
    ss.warn_second_issue(sh, ctx, inv["customer_id"], unbilled)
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
        tag = tags[pos - 1]
        if tag:
            value += f"; tags {dimensions.card_tags({name: row['name'] for name, row in tag.items()})}"
        value = uw.with_unit_words(ctx, sh, value, item_rows.get(ln["item_id"]), ln["quantity"], book_units)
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
    if s.has_tax_rows(stored):
        shown_taxes = s.by_tax_rows(stored)  # a tax at 0% is a row of the card too, never of the books
        if home:
            if stored.by_tax:
                sh.line("Untaxed", f"{sh.amount(stored.untaxed)} {sh.currency}")
            for item in shown_taxes:
                sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
        else:
            if stored.by_tax:
                func_untaxed = s.convert_to_books(ctx, stored.untaxed, inv_ccy, spelling or "")
                sh.line("Untaxed", f"{fmt(stored.untaxed, inv_ccy)} {inv_ccy} = "
                                   f"{sh.amount(func_untaxed)} {ctx.currency}")
            for item in shown_taxes:
                func = s.convert_to_books(ctx, item["amount"], inv_ccy, spelling or "")
                sh.line("Tax", f"{item['name']} on {fmt(item['base'], inv_ccy)} {inv_ccy} = "
                               f"{sh.amount(func)} {ctx.currency}")
    elif s.tax_on(ctx):
        sh.line("Tax", s.NO_LINE_TAX)
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    s.show_tax_notes(sh, notes, home=home, currency=inv_ccy)
    sales_id = ledger.account_by_number(ctx, s.SALES)["id"]
    if home:
        sh.book(f"Accounts Receivable ({name}) +{sh.amount(inv['total'])}")
        for aid, amount, mapping in s.sale_legs(
                stored.untaxed if stored is not None and stored.by_tax else inv["total"],
                bases, maps, accounts, sales_id):
            row = f"{_leg_account_name(ctx, aid, sales_id)} +{sh.amount(amount)}"
            if mapping:
                row += f"; tags {dimensions.card_tags(mapping)}"
            sh.book(row)
        for item in stored.by_tax if stored is not None else []:
            sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
    else:
        sh.book(f"Accounts Receivable ({name}) +{fmt(inv['total'], inv_ccy)} {inv_ccy} = "
                f"{sh.amount(inv['functional_total'])} {ctx.currency}")
        credits = bases
        line_functionals = [s.convert_to_books(ctx, amt, inv_ccy, spelling or "") for amt in credits]
        aids = [aid or sales_id for aid in accounts]
        for amt, func, aid, mapping in zip(credits, line_functionals, aids, maps):
            row = (f"{_leg_account_name(ctx, aid, sales_id)} +{fmt(amt, inv_ccy)} {inv_ccy} = "
                   f"{sh.amount(func)} {ctx.currency}")
            if mapping:
                row += f"; tags {dimensions.card_tags(mapping)}"
            sh.book(row)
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
    token = state_token(inv["id"], inv["status"], inv["total"], inv["discount_percent"], inv["discount_amount"],
                   inv["posting_date"], inv["customer_id"], s.tax_on(ctx), inv["currency"], spelling,
                   inv["functional_total"],
                   *[(ln["id"], ln["item_id"], ln["quantity"], ln["rate"], ln["amount"]) for ln in lines],
                   *kept, *[(i.key, i.source.warehouse, i.cost) for i in stock.issued],
                   *[w["text"] for w in (*notes.ask, *notes.tell)] if notes is not None else [],
                   *[f"{name}={row['id']}" for tag in tags for name, row in sorted(tag.items())])
    books_total = _books_total(ctx, inv)
    if not home and spelling is not None:  # a draft's named rate: the amount for a rule at the stored rate too
        kept = s.keep_draft_rate(ctx, inv_ccy, inv["posting_date"], spelling)
        if kept != spelling:
            books_total = _books_money(ctx, to_decimal(inv["total"]), inv_ccy, kept)
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=books_total),
                   policy_class=ss.card_class(unbilled, notes and notes.ask))


def _draft_notes(ctx: Ctx, inv: dict, lines: list[dict], stored: s.InvoiceTax | None) -> s.TaxNotes | None:
    """The words about the tax of a draft that is submitted, worked out from its stored rows and what the books
    hold now."""
    inv_ccy = inv["currency"] or ctx.currency
    discounted = [ln["amount"] - share for ln, share in zip(
        lines, s.split_discount(ctx, [ln["amount"] for ln in lines], inv["discount_amount"] or Decimal(0), inv_ccy))]
    ids = [ln["item_id"] for ln in lines if ln["item_id"] is not None]
    names = dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(ids))).all()) if ids else {}
    labels = [names.get(ln["item_id"], "") for ln in lines]
    return s.draft_tax_notes(ctx, inv, lines, stored, discounted, labels)


def _stored_notes(ctx: Ctx, inv: dict) -> s.TaxNotes | None:
    """The words of an answer that is given again for a retried call: worked out again from the stored invoice, the
    same way as for a draft, so the retry names what the first answer named (what asks is not asked again)."""
    stored = s.read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
    notes = _draft_notes(ctx, inv, s.invoice_lines(ctx, inv["id"]), stored)
    return None if notes is None else s.TaxNotes([], notes.tell, [])


def commit_submit(ctx: Ctx, inp: SubmitInvoice, key: str) -> Result:
    inv = s.find_invoice(ctx, inp.invoice)
    stored = s.read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
    notes = _draft_notes(ctx, inv, s.invoice_lines(ctx, inv["id"]), stored)  # worked out again, as the card had it
    r = s.submit_draft(ctx, inv["id"], key)
    return _submit_result(ctx, r, r["posting"].seq, notes)


def _submit_result(ctx: Ctx, inv: dict, seq: int, notes: s.TaxNotes | None = None) -> Result:
    sh = Shown(ctx.currency)
    if (inv.get("currency") or ctx.currency) == ctx.currency:
        shown = _money(sh, inv["total"], "total", inv["number"])
    else:
        foreign_text = fmt(to_decimal(inv["total"]), inv["currency"])
        functional_text = sh.amount(to_decimal(inv["functional_total"]), "total", inv["number"])
        shown = f"{foreign_text} {inv['currency']} = {functional_text} {ctx.currency}"
    text = (f"Submitted invoice {inv['number']} for {s.customer_name(ctx, inv['customer_id'])}: "
            f"{shown}, due {inv['due_date']:%d %b %Y}.")
    data = {"number": inv["number"], "total": str(inv["total"]), "posting_seq": seq}
    words, figures = s.answer_tax_words(sh, notes, inv.get("currency") or ctx.currency, inv["number"])
    if words:
        text += f" {words}"
        data["tax_notes"] = [w["text"] for w in notes.tell]
    return Result(text, data, [shown, *figures], sh.amounts)


def submit_by_key(ctx: Ctx, key: str) -> Result | None:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.submit_operation_key == key)).mappings().first()
    if inv is None:
        return None
    return _submit_result(ctx, dict(inv), ledger.posting_for_voucher(ctx, "sales_invoice", inv["id"])["seq"],
                          _stored_notes(ctx, dict(inv)))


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


def _completed_orders(ctx: Ctx, invoice_id: str) -> list[str]:
    """The completed orders this invoice bills, by number: cancelling it takes each of them back to delivered."""
    return list(ctx.conn.execute(select(t.order.c.number).distinct().select_from(
            t.invoice_line.join(t.invoice_delivery,
                                t.invoice_delivery.c.invoice_line_id == t.invoice_line.c.id).join(
                t.delivery_line, t.delivery_line.c.id == t.invoice_delivery.c.delivery_line_id).join(
                t.order_line, t.order_line.c.id == t.delivery_line.c.order_line_id).join(
                t.order, t.order.c.id == t.order_line.c.order_id)).where(
            t.invoice_line.c.company_id == ctx.company_id, t.invoice_line.c.invoice_id == invoice_id,
            t.invoice_delivery.c.company_id == ctx.company_id, t.delivery_line.c.company_id == ctx.company_id,
            t.order_line.c.company_id == ctx.company_id, t.order.c.company_id == ctx.company_id,
            t.order.c.status == "completed").order_by(t.order.c.number)).scalars().all())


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
        show_card_rows(sh, plan.stock.get("card_rows"))
        if plan.stock["delivery_backed"]:
            sh.book("The stock left through the delivery and stays there; this card reverses only the invoice's books.")
        for number in _completed_orders(ctx, inv["id"]):
            sh.book(f"Order {number} goes back to delivered.")
        sh.book(f"The original entries stay; reversing entries are added on {plan.reversal_date:%d %b %Y}.")
        for w in _period_warning(ctx, inv["number"], plan.original, plan.reversal_date):
            sh.warning(w)
    for w in ask_before_cancel(ctx, "sales", inv.get("made_by"), "sales_invoice", inv["id"], inv["number"]):
        sh.warning(w)
    link_words = pl.note(ctx, sh, [inv["number"]], "cancelled")
    sh.title("Cancel a sales invoice")
    return Preview(sh.card(), state_token(inv["id"], inv["status"], inv["outstanding"], plan.reversal_date,
                                     *link_words), needs=ApprovalNeeds(amount=_books_total(ctx, inv)))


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
    inv = plan.document
    ask_before_cancel(ctx, "sales", inv.get("made_by"), "sales_invoice", inv["id"], inv["number"])
    s.cancel_invoice(ctx, plan, key)
    pl.switch_off(ctx, [inv["number"]], "cancelled")
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == plan.document["id"])).mappings().one()
    return _cancel_text(ctx, dict(inv))


def cancel_by_key(ctx: Ctx, key: str) -> Result | None:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.cancel_operation_key == key)).mappings().first()
    return None if inv is None else _cancel_text(ctx, dict(inv))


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
    deposit: bool = False  # a deposit invoice: counted as an invoice, never as a sale


SOLD = ("submitted", "partly_paid", "paid", "credited", "written_off")  # every status a submitted invoice reaches


def _stored_tax(ctx: Ctx, voucher_type: str, ids: list[str]) -> dict[str, Decimal]:
    """Each voucher's stored tax in its own money, through the tax plugin's declared stored-lines read
    (none when the plugin is off). Credit notes store negated rows, so theirs is negative."""
    if not ids:
        return {}
    try:
        rows = call_service(ctx, "sales", "tax.stored_lines_batch",
                            {"vouchers": [{"voucher_type": voucher_type, "voucher_id": vid} for vid in ids]})["rows"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return {}
        raise
    out: dict[str, Decimal] = {}
    for row in rows:
        if row["kind"] == "tax":
            out[row["voucher_id"]] = out.get(row["voucher_id"], Decimal(0)) + to_decimal(row["amount"])
    return out


def _books_total(ctx: Ctx, inv: dict) -> Decimal:
    """A stored invoice's total in books money, as it posted or would post: the approval amount of its cards."""
    if (inv["currency"] or ctx.currency) == ctx.currency:
        return to_decimal(inv["total"])
    if inv["functional_total"] is not None:
        return to_decimal(inv["functional_total"])
    return _books_money(ctx, to_decimal(inv["total"]), inv["currency"], inv["rate"])


def _books_money(ctx: Ctx, value: Decimal, currency: str | None, rate) -> Decimal:
    """A document figure in books money: as is at home, else at the document's own rate, as its card showed it."""
    if (currency or ctx.currency) == ctx.currency or rate is None:
        return value
    return s.convert_to_books(ctx, value, currency, format(to_decimal(rate), "f"))


def _submitted_in(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> list[_Sale]:
    """The sales of a period, as the sales register takes them: every submitted invoice dated in it,
    whatever its payment status (paid, written off or credited: the sale stands), drafts and cancelled
    invoices excluded; and every credit note dated in it, which subtracts. Each figure is before tax, in books
    money: the stored total less the stored tax (an included tax as well as an added one). An opening invoice
    is no sale of the period (it posts no income), so it and a credit note of one stay out. A credit note's
    reversal adds it back in the reversal's period; a period that holds both counts neither. A deposit invoice is
    marked (`deposit`): the sales figures leave it out, the invoice count keeps it. A final invoice that takes
    deposits off counts its goods: each deposit's figure before tax comes back on it. A credit note of a deposit is
    marked too; a whole credit note of a final takes its goods off, so the deposits' figure comes back on it as
    well."""
    who = find_customer(ctx, customer)["id"] if customer else None
    inv, note = t.invoice, t.credit_note
    reversal = m.posting.alias("note_reversal")
    q = select(inv.c.id, inv.c.total, inv.c.currency, inv.c.rate, m.party.c.name).join(
        m.party, m.party.c.id == inv.c.customer_id).where(
        inv.c.company_id == ctx.company_id, inv.c.status.in_(SOLD), inv.c.opening.is_(False),
        inv.c.posting_date >= period.start, inv.c.posting_date <= period.end)
    in_period = (note.c.posting_date >= period.start) & (note.c.posting_date <= period.end)
    undone_in = (reversal.c.posting_date >= period.start) & (reversal.c.posting_date <= period.end)
    c = select(note.c.id, note.c.total, note.c.currency, inv.c.rate, m.party.c.name, note.c.invoice_id,
               in_period.label("in_period"), undone_in.label("undone_in")).join(
        inv, (inv.c.company_id == note.c.company_id) & (inv.c.id == note.c.invoice_id)).join(
        m.party, m.party.c.id == note.c.customer_id).outerjoin(
        reversal, (reversal.c.company_id == note.c.company_id)
        & (reversal.c.voucher_type == "sales_credit_note:reversal") & (reversal.c.voucher_id == note.c.id)).where(
        note.c.company_id == ctx.company_id, inv.c.opening.is_(False), in_period | undone_in)
    if who:
        q, c = q.where(inv.c.customer_id == who), c.where(note.c.customer_id == who)
    if city:
        q, c = q.where(m.party.c.city_key == text_key(city)), c.where(m.party.c.city_key == text_key(city))
    invoices = ctx.conn.execute(q).all()
    notes = [r for r in ctx.conn.execute(c).all() if bool(r.in_period) != bool(r.undone_in)]
    taxed = _stored_tax(ctx, "sales_invoice", [r.id for r in invoices])
    credited = _stored_tax(ctx, "sales_credit_note", [r.id for r in notes])
    from . import deposits as dp

    ids = [r.id for r in invoices]
    deposits = dp.deposit_invoice_ids(ctx, ids)
    netted = dp.netted_deposits(ctx, ids)
    netted_tax = _stored_tax(ctx, "sales_invoice", [d["id"] for ds in netted.values() for d in ds])
    back = {fid: sum((to_decimal(d["total"]) - netted_tax.get(d["id"], Decimal(0)) for d in ds), Decimal(0))
            for fid, ds in netted.items()}
    out = [_Sale(r.name, _books_money(ctx, to_decimal(r.total) - taxed.get(r.id, Decimal(0))
                                      + back.get(r.id, Decimal(0)), r.currency, r.rate),
                 False, r.id in deposits) for r in invoices]
    # a note of a deposit is no sale; a whole note of a final puts its deposits back, so their figure goes too
    given_back = dp.deposit_invoice_ids(ctx, [r.invoice_id for r in notes])
    put_back = _put_back(ctx, [r.id for r in notes])
    out += [_Sale(r.name, (-1 if r.in_period else 1) * _books_money(
                ctx, to_decimal(r.total) + credited.get(r.id, Decimal(0)) + put_back.get(r.id, Decimal(0)),
                r.currency, r.rate), True, r.invoice_id in given_back) for r in notes]
    return out


def _put_back(ctx: Ctx, note_ids: list[str]) -> dict[str, Decimal]:
    """For each of these credit notes that puts deposits back (a whole credit of a final invoice), the deposits'
    figure before tax, as the final added it back."""
    if not note_ids:
        return {}
    line, dep = t.credit_note_line, t.invoice.alias("deposit")
    rows = ctx.conn.execute(select(line.c.credit_note_id, dep.c.id, dep.c.total).join(
        dep, (dep.c.company_id == line.c.company_id) & (dep.c.id == line.c.deposit_invoice_id)).where(
        line.c.company_id == ctx.company_id, line.c.credit_note_id.in_(note_ids))).all()
    taxed = _stored_tax(ctx, "sales_invoice", list({r[1] for r in rows}))
    out: dict[str, Decimal] = {}
    for note_id, deposit_id, total in rows:
        out[note_id] = out.get(note_id, Decimal(0)) + to_decimal(total) - taxed.get(deposit_id, Decimal(0))
    return out


BASIS = "submitted invoices dated in the period, before tax; drafts and cancelled invoices excluded"
SALES_BASIS = ("submitted invoices dated in the period whatever their payment status, less the credit notes dated "
               "in it, before tax; drafts, cancelled invoices and deposit invoices excluded")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _sales_method(rows: list[_Sale]) -> str:
    notes = sum(1 for r in rows if r.credit)
    method = f"sum of {_plural(len(rows) - notes, 'invoice')}"
    return method + (f" less {_plural(notes, 'credit note')}" if notes else "")


def sales_metric(ctx, period, customer, city) -> MetricResult:
    rows = [r for r in _submitted_in(ctx, period, customer, city) if not r.deposit]
    if not rows:
        return MetricResult("sales", "Sales", period, SALES_BASIS, None)
    return MetricResult("sales", "Sales", period, SALES_BASIS, sum((r.value for r in rows), Decimal("0")),
                        row_count=len(rows), method=_sales_method(rows))


def top_customers_metric(ctx, period, customer, city) -> MetricResult:
    rows = [r for r in _submitted_in(ctx, period, customer, city) if not r.deposit]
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


# ---------- contracts (moved with the actions; registration finds this module) ----------

CREATE_INVOICE = WriteContract(
    "create_invoice", "sales", "write",
    "Invoice a customer for items, or for what a sales order has delivered. To bill a customer is to invoice them. "
    "Do not ask for confirmation yourself.", CreateInvoice,
    preview=preview_invoice, commit=commit_invoice, find_by_operation_key=invoice_by_key,
    read_set=read_set_invoice, amounts=("total", "tax_note"), schema_hook=_offered_invoice,
    moves_money=True, policy_class="routine")

SUBMIT_INVOICE = WriteContract(
    "submit_invoice", "sales", "write",
    "Submit a draft invoice by its number, so it posts to the books.",
    SubmitInvoice, preview=preview_submit, commit=commit_submit, find_by_operation_key=submit_by_key,
    read_set=read_set_submit, amounts=("total", "tax_note"),
    moves_money=True, policy_class="routine")

CANCEL_INVOICE = WriteContract(
    "cancel_invoice", "sales", "write",
    "Cancel an invoice by its number.", CancelInvoice,
    preview=preview_cancel, commit=commit_cancel, find_by_operation_key=cancel_by_key,
    read_set=read_set_cancel, amounts=("total",),
    moves_money=True, policy_class="ask", no_date_reason={"en": "cancelling a draft changes no books."})

LIST_INVOICES_CONTRACT = Contract(
    "list_invoices", "sales", "read",
    "List invoices with their numbers, totals and what is still to collect.", ListInvoices,
    run=list_invoices, amounts=("total", "outstanding", "invoice_total", "invoice_outstanding"))

CONTRACTS = [CREATE_INVOICE, SUBMIT_INVOICE, CANCEL_INVOICE, LIST_INVOICES_CONTRACT]

SALES_METRIC = Metric(
    "sales", "Sales",
    "all invoiced revenue in a period (submitted invoices, before tax); "
    "the books keep no separate recurring revenue", sales_metric,
    planned=None)

TOP_CUSTOMERS_METRIC = Metric(
    "top_customers", "Top customers by sales", "customers ranked by invoiced sales in a period",
    top_customers_metric, planned=None)

INVOICE_COUNT_METRIC = Metric(
    "invoice_count", "Invoices", "how many invoices were issued in a period", invoice_count_metric,
    planned=None)

METRICS = [SALES_METRIC, TOP_CUSTOMERS_METRIC, INVOICE_COUNT_METRIC]
