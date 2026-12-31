"""Sales orders and deliveries.

Moved out of `__init__.py`; a move only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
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
from erpclaw_core.contracts import (ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract,
                                    inline_refs, planned_text, state_token)
from erpclaw_core.items import item_allows
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.periods import Period
from erpclaw_core.plugins import call_service
from erpclaw_core.textkey import text_key

from . import addresses as ad
from . import attachments as at
from . import discounts as d
from . import price_lists
from . import tax_words
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import unit_doubts as ud
from . import unit_words as uw

from .invoices import (InvoiceItem, NO_TAX_NOTICE, Number, StockLineFields, _label, _money, _period,
                       _stock_books, _stock_lines, refuse_excessive_rate)


# ---------- create_sales_order ----------

class OrderItem(InvoiceItem):
    rate: Number | None = Field(
        default=None, exclude_if=ss.not_named,
        description="Only when the owner said a price: that price for one of the line's unit, as decimal text, "
                    "e.g. 120.00. Else leave it out; the customer's price list or the item's own price is used.")

    @field_validator("rate")
    @classmethod
    def _rate_scale(cls, value):
        if value is not None and value.as_tuple().exponent < -4:
            raise ValueError("a stated rate can have at most four decimal places")
        return value


class CreateSalesOrder(Input):
    customer: str = Field(description="Customer name exactly as the owner said it.",
                          max_length=200)
    items: list[OrderItem] = Field(min_length=1, max_length=20)
    delivery_date: dt.date | None = Field(
        default=None, description="When the customer wants it (ISO). Leave this out unless the person names it; "
                                  "the books use the order date.")
    discount_percent: d.Percent | None = Field(
        default=None, description="Percent off the order total, e.g. 10.")
    discount_amount: d.DiscountText | None = Field(
        default=None, description="Fixed amount off the order total, e.g. 25.00.")


def _order_in_stock_units(ctx: Ctx, inp: CreateSalesOrder) -> tuple[CreateSalesOrder, list]:
    """The order as every later step reads it: each line said in a unit put into the item's stock unit, once, here;
    and beside it what each line said, for the card only. An order is in the books currency."""
    if not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items)
    lines, said = uw.in_stock_units(ctx, inp.items, ctx.currency)
    return inp.model_copy(update={"items": lines}), said


def _order_plan(ctx: Ctx, inp: CreateSalesOrder, said: list | None = None):
    cust = find_customer(ctx, inp.customer)
    lines = []
    for n, li in enumerate(inp.items):
        item = find_item(ctx, li.item)
        item_allows(ctx, item, "sell", field=f"items.{n}.item")
        lines.append((item, li.quantity))
    ss.guard(ctx, [item for item, _ in lines])
    for k, (li, (item, _)) in enumerate(zip(inp.items, lines)):
        if li.rate is not None:
            named = said is not None and said[k] is not None  # a line said in a unit gets no case words
            refuse_excessive_rate(ctx, li.rate, price_lists.list_rate(ctx, cust["id"], item["id"])[0],
                                  None if named else item)
    # each line at the rate said, else at the customer's list rate when its list prices it, else at the item's
    # rate (the rule of `price_lines`, the same for every sales document); the discount lowers the total only
    priced, net = s.price_lines(ctx, lines, [li.rate for li in inp.items], customer_id=cust["id"])
    dpct, damt, total = d.creation_discount(ctx, net, inp.discount_percent, inp.discount_amount)
    avail = [ss.available(ctx, p.item) if ss.is_stock(p.item) else None for p in priced]
    return cust, priced, net, dpct, damt, total, avail, ad.shipping_row(ctx, cust["id"])


def _delivery_date(ctx: Ctx, inp: CreateSalesOrder) -> dt.date:
    """When the customer wants the order: the date sent, else the order date, the day the order is saved. The
    books keep no rule of their own for it."""
    return inp.delivery_date if inp.delivery_date is not None else ctx.today


def preview_sales_order(ctx: Ctx, inp: CreateSalesOrder) -> Preview:
    inp, said = _order_in_stock_units(ctx, inp)
    cust, priced, net, dpct, damt, total, avail, ship = _order_plan(ctx, inp, said)
    delivery = _delivery_date(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    if ship is not None:
        sh.line("Ship to", ad.address_text(ship))
    book_units = uw.books_units(ctx, [p.item for p in priced], said)
    for k, (p, a) in enumerate(zip(priced, avail)):
        sh.line("Item", uw.with_unit_words(
            ctx, sh, f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}",
            p.item, p.quantity, book_units, said[k], p.rate, amount=p.amount))
        price_lists.card_list_filled(sh, k, p.price_list, cust["name"])  # a line at the standard rate names none
        if a is not None:  # the shortfall is stated before approval; the order keeps the full quantity
            gap = p.quantity - a
            sh.line("Stock", f"{fmt_qty(a)} available, {fmt_qty(gap)} short" if gap > 0 else f"{fmt_qty(a)} available")
    # a line with no unit whose count or price looks like cases: a warning for each case line, and the card asks
    doubts = ud.find(ctx, cust["id"], [ud.Line(p.item, p.quantity, li.rate, said[k])
                                       for k, (p, li) in enumerate(zip(priced, inp.items))], ctx.currency)
    ud.show(sh, doubts)
    if damt:
        d.card_net_discount(sh, net, dpct, damt)
    sh.line("Total", _money(sh, total))
    sh.line("Delivery date", f"{delivery:%d %b %Y}")
    if inp.delivery_date is None:
        sh.filled("delivery_date", delivery.isoformat(), "order_date",
                  f"{delivery.isoformat()}: you did not send delivery_date, so the order date is used.")
    sh.line("Tax", s.NO_LINE_TAX if s.tax_on(ctx) else NO_TAX_NOTICE)
    words = tax_words.kept_tax_words(ctx, cust["id"], [_kept_line(p) for p in priced])
    for word in words:
        sh.line("Tax note", word)
    sh.book("Nothing posts to the books: an order moves no stock and reserves none.")
    sh.title("Create a sales order")
    return Preview(sh.card(), state_token(cust["id"], delivery, s.tax_on(ctx), dpct, damt,
                                     ship["id"] if ship is not None else None, *words,
                                     *[(p.item["id"], p.rate, p.quantity, a) for p, a in zip(priced, avail)]),
                  needs=ApprovalNeeds(amount=total), policy_class=ss.card_class(doubts.ask))


def _kept_line(p) -> dict:
    """A priced line of a new order as the tax words read it: its item, its rate and where the rate came from."""
    return {"item_id": p.item["id"], "rate": format(p.rate, "f"), "listed": ss.listed_flag(p.price_list)}


def read_set_sales_order(ctx: Ctx, inp: CreateSalesOrder) -> list[tuple[str, str]]:
    inp, _ = _order_in_stock_units(ctx, inp)
    cust, priced, _, _, _, _, _, ship = _order_plan(ctx, inp)
    rows = [("company", ctx.company_id), ("party", cust["id"]), _period(ctx, ctx.today),
            *[("item", p.item["id"]) for p in priced], *tax_words.read_rows(ctx, cust["id"], [p.item["id"] for p in priced])]
    if ship is not None:
        rows.append(("sales_customer_address", ship["id"]))
    return rows + price_lists.price_read_rows(ctx, cust["id"], [p.item["id"] for p in priced])


def _order_result(ctx: Ctx, order: dict) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, to_decimal(order["total"]), "total", order["number"])
    return Result(f"Saved sales order {order['number']} for {s.customer_name(ctx, order['customer_id'])}: {shown}, "
                  f"for delivery by {order['delivery_date']:%d %b %Y}.", {"number": order["number"],
                                                                          "total": str(order["total"])},
                  [shown], sh.amounts)


def commit_sales_order(ctx: Ctx, inp: CreateSalesOrder, key: str) -> Result:
    inp, _ = _order_in_stock_units(ctx, inp)
    cust, priced, _net, dpct, damt, total, _, ship = _order_plan(ctx, inp)
    r = ss.create_order(ctx, cust, priced, total, _delivery_date(ctx, inp), key, dpct, damt,
                        ship["id"] if ship is not None else None)
    return _order_result(ctx, dict(ctx.conn.execute(select(t.order).where(t.order.c.id == r["id"])).mappings().one()))


def sales_order_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.order).where(t.order.c.operation_key == key)).mappings().first()
    return None if r is None else _order_result(ctx, dict(r))


# ---------- deliver_order ----------

class DeliveryItemBase(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description=uw.QUANTITY_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=ss.not_named, description=uw.UNIT_FIELD_COUNT)
    warehouse: str | None = Field(
        default=None, max_length=140, description="The warehouse it ships from, in the owner's words.")


# A delivery line: what ships from where, with the lot, serial, tick and reservation it names. No docstring:
# it would become the schema's description.
class DeliveryItem(StockLineFields, DeliveryItemBase):
    pass


class DeliverOrder(Input):
    order: str = Field(
        description="The sales order's number as the owner named it, e.g. SO-2026-00002.", max_length=30)
    pick: str | None = Field(
        default=None, max_length=40,
        description="The pick list number, only if the owner said the goods go out against a confirmed pick list, "
                    "e.g. PK-2026-00001; the delivery is then what was picked.")
    items: list[DeliveryItem] | None = Field(
        default=None, max_length=20, description="Only if the owner named what to deliver; otherwise the rest.")
    date: dt.date | None = Field(
        default=None, description="The delivery date, only if the owner said one (ISO).")


def _delivery_in_stock_units(ctx: Ctx, inp: DeliverOrder) -> tuple[DeliverOrder, list]:
    """The delivery as every later step reads it: each line said in a unit put into the item's stock unit, once,
    here; and beside it what each line said, for the card only."""
    if not inp.items or not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items or [])
    lines, said = uw.in_stock_units(ctx, inp.items, ctx.currency, priced=False)
    return inp.model_copy(update={"items": lines}), said


def _delivery_plan(ctx: Ctx, inp: DeliverOrder) -> ss.DeliveryPlan:
    order = ss.find_order(ctx, inp.order)
    asked = None if not inp.items else [(find_item(ctx, li.item), to_decimal(li.quantity), li.warehouse,
                                              ss.named_fields(lot=li.lot, serial=li.serial,
                                                              use_expired_lot=li.use_expired_lot,
                                                              reservation=li.reservation))
                                        for li in inp.items]
    if inp.pick is not None:
        return ss.plan_picked_delivery(ctx, order, inp.pick, asked, inp.date or ctx.today)
    return ss.plan_delivery(ctx, order, asked, inp.date or ctx.today)


def _picked_places(sh: Shown, places: list[dict]) -> str:
    """Where one part of a delivery was picked: each bin (or no bin), lot and serial with its quantity."""
    out = []
    for p in places:
        where = f"from bin {p['code']}" if p["code"] else "from no bin"
        lot = f", lot {p['lot']}" if p["lot"] else ""
        serial = f", serial {p['serial']}" if p["serial"] else ""
        out.append(f"{sh.quantity(fmt_qty(p['qty']))} {where}{lot}{serial}")
    return "; ".join(out)


def preview_delivery(ctx: Ctx, inp: DeliverOrder) -> Preview:
    inp, said = _delivery_in_stock_units(ctx, inp)
    plan = _delivery_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Order", plan.order["number"])
    sh.line("Customer", _label(ctx, plan.order["customer_id"]))
    if plan.pick is not None:
        sh.line("Pick list", f"{plan.pick.number}, picked in {plan.pick.warehouse_name}")
    by_part = {i.key: i for i in plan.stock.issued}
    said = said if plan.pick is None else [None] * len(plan.lines)  # a pick's parts are not the lines said
    book_units = uw.books_units(ctx, [], said)
    for n, (oline, item, qty) in enumerate(plan.lines):
        row = f"{fmt_qty(qty)} x {item['name']} (of {fmt_qty(to_decimal(oline['quantity']))} ordered)"
        if n < len(said) and said[n] is not None:  # a line said in a unit ends with its count as said
            row = uw.with_unit_words(ctx, sh, row, item, qty, book_units, said[n])
        sh.line("Deliver", row)
        if n in by_part:
            _stock_lines(sh, ss.StockPlan([by_part[n]]))
        if plan.pick is not None:
            sh.line("Picked", _picked_places(sh, plan.pick.places[n]))
    # a line with no unit whose count looks like cases of a line of whole cases: a warning, and the card asks; the
    # rest names no count, and a pick's count must already be the pick's
    doubts = ud.Doubts()
    if inp.items and plan.pick is None:  # an empty list is the rest too
        doubts = ud.find(ctx, plan.order["customer_id"],
                         [ud.Line(item, qty, None, said[k], to_decimal(oline["quantity"]), plan.left[k], plan.together[k])
                          for k, (oline, item, qty) in enumerate(plan.lines)], ctx.currency)
        ud.show(sh, doubts)
    sh.line("Date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if inp.items is not None and plan.pick is not None:  # a pick's goods go out of the warehouse it was picked in
        wh = plan.pick.warehouse_name
        for k, li in enumerate(inp.items):
            if li.warehouse is None:
                sh.filled(f"items.{k}.warehouse", wh, "pick",
                          f"{wh}: you did not name a warehouse, and pick list {plan.pick.number} was picked there.")
    elif inp.items is not None:  # delivering the rest names no input line, so it lists no warehouse
        for k, li in enumerate(inp.items):
            if li.warehouse is None and k in by_part:  # the warehouse stock chose, with the reason it gave
                chosen = by_part[k].source
                sh.filled(f"items.{k}.warehouse", chosen.name, chosen.why or "only_one",
                          ss.chosen_words(chosen, li.serial))
    if plan.stock.lines:  # no card for a posting the books would refuse
        ledger.check_post(ctx, plan.when, "sales_delivery", None, plan.stock.lines)
    _stock_books(sh, ctx, plan.stock.lines)
    if not plan.stock.lines:
        sh.book("Nothing posts to the books: the goods delivered cost nothing.")
    sh.title("Deliver a sales order")
    picked = [] if plan.pick is None else [(plan.pick.pick, plan.pick.bins, plan.pick.places)]
    # the approval amount: the goods value the delivery posts, as its books lines show it
    value = sum((line.debit for line in plan.stock.lines), Decimal(0))
    return Preview(sh.card(), state_token(plan.order["id"], plan.order["status"], plan.when,
                                     *[(ol["id"], q) for ol, _, q in plan.lines],
                                     *[(i.key, i.source.warehouse, i.cost) for i in plan.stock.issued], *picked),
                   needs=ApprovalNeeds(amount=value), policy_class=ss.card_class(doubts.ask))


def read_set_delivery(ctx: Ctx, inp: DeliverOrder) -> list[tuple[str, str]]:
    inp, _ = _delivery_in_stock_units(ctx, inp)
    plan = _delivery_plan(ctx, inp)
    picked = [] if plan.pick is None else plan.pick.read_set
    return [("company", ctx.company_id), _period(ctx, plan.when), ("sales_order", plan.order["id"]),
            *[("sales_order_line", ol["id"]) for ol, _, _ in plan.lines], *plan.stock.read_set, *picked]


def _delivery_result(ctx: Ctx, delivery: dict) -> Result:
    """A delivery's result from its stored rows: its goods at the cost they left at, and the order's status."""
    order = ctx.conn.execute(select(t.order).where(t.order.c.id == delivery["order_id"])).mappings().one()
    cost = sum((to_decimal(c) for c in ctx.conn.execute(select(t.delivery_line.c.cost).where(
        t.delivery_line.c.delivery_id == delivery["id"])).scalars()), Decimal(0))
    sh = Shown(ctx.currency)
    shown = _money(sh, cost, "value", delivery["number"])
    status = order["status"].replace("_", " ")
    numbers = _serial_numbers(ctx, delivery["id"])
    words = f" Serial numbers: {', '.join(numbers)}." if numbers else ""
    data = {"number": delivery["number"], "order": order["number"], "status": order["status"]}
    if numbers:
        data["serials"] = numbers
    return Result(f"Delivered {delivery['number']} against {order['number']} on {delivery['posting_date']:%d %b %Y}: "
                  f"goods at a cost of {shown}; the order is now {status}.{words}", data, [shown], sh.amounts)


def _serial_numbers(ctx: Ctx, delivery_id: str) -> list[str]:
    """The serial numbers a delivery moved, from stock; none when stock is off or the goods carry none."""
    try:
        return call_service(ctx, "sales", "stock.voucher_serials",
                            {"voucher_type": "sales_delivery", "voucher_id": delivery_id})["numbers"]
    except Refusal as refusal:
        if refusal.code != "plugin_not_enabled":
            raise
        return []


def commit_delivery(ctx: Ctx, inp: DeliverOrder, key: str) -> Result:
    inp, _ = _delivery_in_stock_units(ctx, inp)
    r = ss.deliver(ctx, _delivery_plan(ctx, inp), key)
    return _delivery_result(ctx, dict(ctx.conn.execute(select(t.delivery).where(
        t.delivery.c.id == r["id"])).mappings().one()))


def delivery_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.delivery).where(t.delivery.c.operation_key == key)).mappings().first()
    return None if r is None else _delivery_result(ctx, dict(r))


# ---------- contracts (moved with the actions; registration finds this module) ----------

CREATE_SALES_ORDER = WriteContract(
    "create_sales_order", "sales", "write",
    "Take a customer's sales order for items, delivered later.",
    CreateSalesOrder, preview=preview_sales_order, commit=commit_sales_order,
    find_by_operation_key=sales_order_by_key, read_set=read_set_sales_order, amounts=("total",),
    planned=None, moves_money=False, policy_class="routine")

DELIVER_ORDER = WriteContract(
    "deliver_order", "sales", "write",
    "Deliver a sales order, in full or in part, from stock; or deliver what a confirmed pick list picked.",
    DeliverOrder, preview=preview_delivery, commit=commit_delivery, find_by_operation_key=delivery_by_key,
    read_set=read_set_delivery, amounts=("value",),
    planned=None, moves_money=True, policy_class="routine")

CONTRACTS = [CREATE_SALES_ORDER, DELIVER_ORDER]

DECLARES = {"approval_amounts": ["create_sales_order"]}
