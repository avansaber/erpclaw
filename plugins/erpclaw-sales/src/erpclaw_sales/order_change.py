"""A sales order changed before anything leaves: a new revision under one number.

The order keeps its number. Each change writes the live header aside and stores
the new lines under the next revision, so an old revision stays readable. A
change is refused once any delivery exists for the order, since an invoice of
an order always bills a delivery. Lines price at the kept order rate for an
item already on the order; a new one prices at the customer's price list rate
when its list prices the item, else at the item record. The person may give a
discount and the code works it out. An order moves no stock and posts nothing,
so the card posts nothing.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.db import Runtime
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.items import item_allows
from erpclaw_core.masters import customer_label, find_item
from erpclaw_core.money import fmt_qty, to_decimal

from .addresses import address_text, customer_address, shipping_row
from . import discounts as d
from . import price_lists
from . import tax_words
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import unit_doubts as ud
from . import unit_words as uw


# The runtime role updates the order row's revision, date, total, discount and
# ship-to when a change commits, beside the status it already updates. The
# database trigger on the order refuses any other change of these columns.
CHANGED_COLUMNS = ("revision", "delivery_date", "total", "discount_percent", "discount_amount",
                   "ship_to_address_id")
_current = t.order.info["runtime"]
t.order.info["runtime"] = Runtime(
    insert=_current.insert,
    update=_current.update + tuple(c for c in CHANGED_COLUMNS if c not in _current.update),
    delete=_current.delete, lock=_current.lock)

NO_TAX = "No tax calculated: no tax template is set. That is not a statement that no tax is owed."
BOOK_LINE = "Nothing posts to the books: an order moves no stock and reserves none."


def _no_float(v):
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


Number = Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                   WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


class ChangeItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description=uw.QUANTITY_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=ss.not_named, description=uw.UNIT_FIELD_COUNT)


class ChangeSalesOrder(Input):
    order: str = Field(description="The sales order's number as the owner named it.", max_length=30)
    items: list[ChangeItem] | None = Field(
        default=None, min_length=1, max_length=20,
        description="The full list of lines after the change. Left out means unchanged.")
    delivery_date: dt.date | None = Field(default=None, description="When the customer wants it (ISO).")
    discount_percent: d.Percent | None = Field(default=None, description="Percent off the order total, e.g. 10.")
    discount_amount: d.DiscountText | None = Field(
        default=None, description="Fixed amount off the total, e.g. 25.00.")
    clear_discount: bool = Field(default=False, description="True to remove the order's discount.")


@dataclass
class ChangePlan:
    order: dict
    customer: dict
    live: list[dict]
    revision: int
    priced: list
    net: Decimal
    percent: Decimal | None
    money: Decimal | None
    total: Decimal
    when: dt.date
    ship_id: str | None
    ship_text: str | None
    gone: list[dict]
    old_total: Decimal
    kept: list[dict | None]  # for each new line, the live line it keeps, else None for a line new to the order


def _pair_lines(live: list[dict], item_ids: list[str]) -> tuple[list[dict | None], list[dict]]:
    """Each new line's live line of the same item, each live line taken once and in line order, and the live
    lines no new line takes: those leave the order. The kept rate, the old → new rows and the leaving warnings
    all come from this one pairing, so a line the card keeps and a line it says leaves never disagree."""
    left = list(live)
    kept: list[dict | None] = []
    for item_id in item_ids:
        hit = next((ln for ln in left if ln["item_id"] == item_id), None)
        if hit is not None:
            left.remove(hit)
        kept.append(hit)
    return kept, left


def refuse_if_delivered(ctx: Ctx, order: dict, action: str = "change") -> None:
    """Refuse with `order_delivered` when the order counts as delivered by the one delivered rule, naming its
    first delivery: goods delivered before the move count first, with no delivery row. An invoice of an order
    always bills a delivery or goods delivered before the move, so this also covers invoices; an order whose every
    delivery came back in full, with nothing delivered before the move, passes."""
    first = ss.first_delivery(ctx, order["id"])
    if first is not None:
        raise Refusal(f"{order['number']} has delivery {first['number']}, so it can't {action}.",
                      "order_delivered")


def _kept_ship_text(ctx: Ctx, row_id: str | None) -> str | None:
    """The stored ship-to's text, None when the order holds none."""
    if row_id is None:
        return None
    row = ctx.conn.execute(select(customer_address).where(
        customer_address.c.id == row_id)).mappings().first()
    return None if row is None else address_text(dict(row))


def _in_stock_units(ctx: Ctx, inp: ChangeSalesOrder) -> tuple[ChangeSalesOrder, list]:
    """The change as every later step reads it: each line said in a unit put into the item's stock unit, once, here;
    and beside it what each line said, for the card only. An order is in the books currency."""
    if not inp.items or not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items or [])
    lines, said = uw.in_stock_units(ctx, inp.items, ctx.currency, priced=False)
    return inp.model_copy(update={"items": lines}), said


def _resolve_change(ctx: Ctx, inp: ChangeSalesOrder) -> ChangePlan:
    """The order as it will stand after the change, worked out from the books."""
    order = ss.find_order(ctx, inp.order)
    if order["status"] == "cancelled":
        raise Refusal(f"{order['number']} is cancelled; make a new order.", "order_cancelled")
    refuse_if_delivered(ctx, order)
    if inp.clear_discount and (inp.discount_percent is not None or inp.discount_amount is not None):
        raise Refusal("Give either a discount or clear_discount, not both.", "discount_both")
    if inp.discount_percent is not None and inp.discount_amount is not None:
        raise Refusal("Give either discount_percent or discount_amount, not both.", "discount_both")
    live = ss.order_lines(ctx, order["id"])
    cust = dict(ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                      m.party.c.id == order["customer_id"])).mappings().one())
    if inp.items is None:
        pairs = [(dict(ctx.conn.execute(select(m.item).where(
            m.item.c.id == ln["item_id"])).mappings().one()), to_decimal(ln["quantity"])) for ln in live]
        kept = [to_decimal(ln["rate"]) for ln in live]
        items = [it for it, _ in pairs]
        for n, it in enumerate(items):
            item_allows(ctx, it, "sell", field=f"items.{n}.item")
        ss.guard(ctx, items)
        priced, net = s.price_lines(ctx, pairs, rates=kept, currency=order["currency"],
                                      customer_id=cust["id"])
        kept_lines: list[dict | None] = list(live)
        gone: list[dict] = []
    else:
        found = [(find_item(ctx, li.item), to_decimal(li.quantity)) for li in inp.items]
        for n, (it, _) in enumerate(found):
            item_allows(ctx, it, "sell", field=f"items.{n}.item")
        ss.guard(ctx, [it for it, _ in found])
        kept_lines, gone = _pair_lines(live, [it["id"] for it, _ in found])
        rates = [None if ln is None else to_decimal(ln["rate"]) for ln in kept_lines]
        priced, net = s.price_lines(ctx, found, rates=rates, currency=order["currency"],
                                      customer_id=cust["id"])
    old_pct = order["discount_percent"]
    old_amt = order["discount_amount"]
    old_pct = None if old_pct is None else to_decimal(old_pct)
    old_amt = None if old_amt is None else to_decimal(old_amt)
    if inp.clear_discount:
        pct, money, total = None, None, net
    elif inp.discount_percent is not None or inp.discount_amount is not None:
        pct, money, total = d.creation_discount(ctx, net, inp.discount_percent, inp.discount_amount)
    elif old_pct is not None:
        pct, money, total = d.creation_discount(ctx, net, old_pct, None)
    elif old_amt is not None:
        pct, money, total = d.creation_discount(ctx, net, None, old_amt)
    else:
        pct, money, total = None, None, net
    when = inp.delivery_date or order["delivery_date"]
    ship_id = order["ship_to_address_id"]
    if ship_id is None:
        row = shipping_row(ctx, cust["id"])
        if row is not None:
            ship_id = row["id"]
    ship_text = _kept_ship_text(ctx, ship_id)
    rev = int(order["revision"])
    same_lines = (len(priced) == len(live) and all(
        p.item["id"] == ln["item_id"] and p.quantity == to_decimal(ln["quantity"])
        and p.rate == to_decimal(ln["rate"]) for p, ln in zip(priced, live)))
    same_disc = (pct, money) == (old_pct, old_amt)
    if same_lines and when == order["delivery_date"] and same_disc \
            and ship_id == order["ship_to_address_id"]:
        raise Refusal(f"{order['number']} is already as asked; nothing would change.", "nothing_to_change")
    return ChangePlan(order, cust, live, rev, priced, net, pct, money, total, when, ship_id, ship_text, gone,
                      to_decimal(order["total"]), kept_lines)


def _names(ctx: Ctx, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    return {r["id"]: r["name"] for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(ids))).mappings()}


def _line_marks(plan: ChangePlan) -> list[str | None]:
    """What each line of the changed order keeps of where its rate came from: a kept line what it held (an old line's
    empty mark too), a new line what the customer's list says now."""
    return [ss.listed_flag(p.price_list) if was is None else was["listed"] for p, was in zip(plan.priced, plan.kept)]


def _kept_lines(plan: ChangePlan) -> list[dict]:
    """The lines of the changed order as the tax words read them."""
    return [{"item_id": p.item["id"], "rate": format(p.rate, "f"), "listed": mark}
            for p, mark in zip(plan.priced, _line_marks(plan))]


def preview_change(ctx: Ctx, inp: ChangeSalesOrder) -> Preview:
    inp, said = _in_stock_units(ctx, inp)
    plan = _resolve_change(ctx, inp)
    said = said if inp.items is not None else [None] * len(plan.priced)
    sh = Shown(ctx.currency)
    sh.line("Order", f"{plan.order['number']} for {customer_label(ctx, plan.customer)}")
    book_units = uw.books_units(ctx, [p.item for p in plan.priced], said)
    for k, p in enumerate(plan.priced):
        sh.line("Item", uw.with_unit_words(
            ctx, sh, f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}",
            p.item, p.quantity, book_units, said[k], p.rate, amount=p.amount))
        # a new line its list prices names the list; a kept line names none
        price_lists.card_list_filled(sh, k, p.price_list, plan.customer["name"])
    # a line sent with no unit whose count looks like cases: a warning for each case line, and the card asks
    doubts = ud.Doubts() if inp.items is None else ud.find(
        ctx, plan.customer["id"], [ud.Line(p.item, p.quantity, None, said[k]) for k, p in enumerate(plan.priced)],
        ctx.currency)
    ud.show(sh, doubts)
    # A kept line whose quantity moves shows old → new. A kept line keeps its order rate, so its rate never moves.
    for p, was in zip(plan.priced, plan.kept):
        if was is not None and p.quantity != to_decimal(was["quantity"]):
            sh.line("Quantity", f"{p.item['name']}: {fmt_qty(to_decimal(was['quantity']))} → {fmt_qty(p.quantity)}")
    names = _names(ctx, [ln["item_id"] for ln in plan.gone])
    for ln in plan.gone:
        sh.warning(f"{names.get(ln['item_id'], 'An item')} x {fmt_qty(to_decimal(ln['quantity']))} "
                   "leaves the order.")
    if plan.money is not None:
        d.card_net_discount(sh, plan.net, plan.percent, plan.money)
    sh.line("Total", _money(sh, plan.total))
    sh.line("Old total", _money(sh, plan.old_total))
    day = f"{plan.when:%d %b %Y}"
    if plan.when != plan.order["delivery_date"]:
        day += f" (was {plan.order['delivery_date']:%d %b %Y})"
    sh.line("Delivery date", day)
    if plan.ship_text:
        sh.line("Ship to", plan.ship_text)
    sh.line("Revision", str(plan.revision + 1))
    sh.line("Tax", s.NO_LINE_TAX if s.tax_on(ctx) else NO_TAX)
    words = tax_words.kept_tax_words(ctx, plan.customer["id"], _kept_lines(plan))
    for word in words:
        sh.line("Tax note", word)
    sh.book(BOOK_LINE)
    sh.title("Change a sales order")
    token = state_token(plan.order["id"], plan.revision, plan.when, plan.total, plan.percent, plan.money,
                   plan.ship_id, *words, *[(p.item["id"], p.rate, p.quantity) for p in plan.priced])
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=plan.total), policy_class=ss.card_class(doubts.ask))


def read_set_change(ctx: Ctx, inp: ChangeSalesOrder) -> list[tuple[str, str]]:
    inp, _ = _in_stock_units(ctx, inp)
    plan = _resolve_change(ctx, inp)
    rows: list[tuple[str, str]] = [("company", ctx.company_id), ("party", plan.customer["id"]),
                                   ("sales_order", plan.order["id"]),
                                   *[("sales_order_line", ln["id"]) for ln in plan.live],
                                   *[("item", p.item["id"]) for p in plan.priced]]
    if plan.ship_id is not None:
        rows.append(("sales_customer_address", plan.ship_id))
    return rows + tax_words.read_rows(ctx, plan.customer["id"], [p.item["id"] for p in plan.priced]) \
        + price_lists.price_read_rows(ctx, plan.customer["id"], [p.item["id"] for p in plan.priced])


def _changed_result(ctx: Ctx, number: str, total: Decimal, revision: int, when) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, total, "total", number)
    return Result(f"Changed sales order {number} to revision {revision}: total {shown}, "
                  f"for delivery by {when:%d %b %Y}.",
                  {"number": number, "total": str(total), "revision": revision}, [shown], sh.amounts)


def commit_change(ctx: Ctx, inp: ChangeSalesOrder, key: str) -> Result:
    ss.lock_order(ctx, ss.find_order(ctx, inp.order)["id"])
    inp, _ = _in_stock_units(ctx, inp)
    plan = _resolve_change(ctx, inp)
    order, rev = plan.order, plan.revision
    ctx.conn.execute(t.order_revision.insert().values(
        id=new_id(), company_id=ctx.company_id, order_id=order["id"], currency=order["currency"],
        revision=rev, delivery_date=order["delivery_date"],
        discount_percent=order["discount_percent"], discount_amount=order["discount_amount"],
        total=order["total"], ship_to_address_id=order["ship_to_address_id"],
        operation_key=key, created_at=now()))
    for n, (p, listed) in enumerate(zip(plan.priced, _line_marks(plan)), 1):
        ctx.conn.execute(t.order_line.insert().values(
            id=new_id(), company_id=ctx.company_id, order_id=order["id"], currency=order["currency"],
            line_no=n, item_id=p.item["id"], quantity=p.quantity, rate=p.rate, amount=p.amount,
            revision=rev + 1, listed=listed))
    res = ctx.conn.execute(t.order.update().where(
        t.order.c.id == order["id"], t.order.c.revision == rev).values(
        revision=rev + 1, delivery_date=plan.when, total=plan.total,
        discount_percent=plan.percent, discount_amount=plan.money, ship_to_address_id=plan.ship_id))
    if res.rowcount != 1:
        raise Refusal("That order changed while the change was being saved; nothing was saved.", "conflict")
    audit(ctx, "change_sales_order", "sales_order", order["id"],
          detail={"number": order["number"], "revision": rev + 1, "total": str(plan.total)})
    return _changed_result(ctx, order["number"], plan.total, rev + 1, plan.when)


def change_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.order_revision).where(
        t.order_revision.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    order = dict(ctx.conn.execute(select(t.order).where(t.order.c.id == row["order_id"])).mappings().one())
    return _changed_result(ctx, order["number"], to_decimal(order["total"]),
                           int(row["revision"]) + 1, order["delivery_date"])


CHANGE_SALES_ORDER = WriteContract(
    "change_sales_order", "sales", "write",
    "Change a sales order before anything is delivered: its lines, date or discount.",
    ChangeSalesOrder, preview=preview_change, commit=commit_change,
    find_by_operation_key=change_by_key, read_set=read_set_change, amounts=("total",),
    moves_money=False, policy_class="routine")

CONTRACTS = [CHANGE_SALES_ORDER]

DECLARES = {"tool_areas": {"change_sales_order": ToolPlace(area="quotes_orders", place=110)},
            "approval_amounts": ["change_sales_order"]}
