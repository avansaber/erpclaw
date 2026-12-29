"""Goods lines on supplier bills: the order and receipt pick, the clearing.

A bill line is either the plain form (an account with an amount, posted as
today) or the goods form (an item with a quantity, billed against a purchase
order and, for stock, a goods receipt). A bill that takes over a delivery
without an order reads that delivery here: its goods, their value and the
stock account they went into. Code picks the order line and the
receipt line the person did not name, checks the match tolerances, clears
the received not billed account by the rule of the line balance, and posts
any price gap to the price variance account. Amounts here are before tax.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
import json

from sqlalchemy import select

from erpclaw_core import ledger, masters, payables
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.db import metadata
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.plugins import call_service, is_enabled

from . import line_balance
from . import match as matchbox
from . import order_tables as ot
from . import tables as t

from .progress import find_order, line_of, net_rate, receipt_line_totals, recompute_status

ORDER_TABLE = "purchase_order"
ORDER_LINE_TABLE = "purchase_order_line"
RECEIPT_TABLE = "purchase_receipt"
RECEIPT_LINE_TABLE = "purchase_receipt_line"
CREDIT_TABLE = "supplier_credit"
CREDIT_LINE_TABLE = "supplier_credit_line"

_RECHECK_TABLES = {table.name: table for table in (
    m.item, ot.purchase_order, ot.purchase_order_line, ot.purchase_receipt, ot.purchase_receipt_line,
)}

STOCK_RECEIVED_ROLE = "stock_received_not_billed"
VARIANCE_ROLE = "purchase_price_variance"

QTY_PLACES = 4
RATE_PLACES = 4


def settings_read_row(ctx: Ctx):
    """The match settings read row."""
    return (matchbox.TABLE, ctx.company_id)


def line_kind(line) -> str:
    """A bill line input as plain or goods, refused when it mixes both or has neither."""
    plain = line.account is not None or line.amount is not None
    goods = line.item is not None or line.quantity is not None
    if plain and goods:
        raise Refusal("A bill line is either an account with an amount, or an item with a quantity, "
                      "never both.", "bill_line_mixed")
    if not plain and not goods:
        raise Refusal("A bill line needs an account with an amount, or an item with a quantity.",
                      "bill_line_mixed")
    if goods and (line.item is None or line.quantity is None):
        raise Refusal("A goods line needs both the item and the quantity.", "bill_line_mixed")
    return "goods" if goods else "service"


def _plain_decimal(value, places: int) -> Decimal:
    number = to_decimal(value)
    if number <= 0:
        raise ValueError("not positive")
    words = format(number, "f")
    if "." in words and len(words.split(".")[1].rstrip("0")) > places:
        raise ValueError("too many places")
    return number


def parse_qty(value) -> Decimal:
    """A goods quantity: positive, at most four places."""
    try:
        return _plain_decimal(value, QTY_PLACES)
    except (ValueError, ArithmeticError):
        raise Refusal(f"The quantity {value!r} is not a positive number with at most four places.",
                      "bad_quantity", field="quantity") from None


def parse_rate(value) -> Decimal:
    """A goods rate: positive, at most four places."""
    try:
        return _plain_decimal(value, RATE_PLACES)
    except (ValueError, ArithmeticError):
        raise Refusal("A rate is positive with at most 4 decimals.", "bad_rate", field="rate") from None


def rate_spelling(rate: Decimal, currency: str) -> str:
    """A rate for a filled in value: every place it has, at least the money scale, no commas."""
    return fmt_rate(rate, currency).replace(",", "")


def _line_net(qty: Decimal, rate: Decimal, currency: str) -> Decimal:
    """A goods line amount: the order line's net with no discount.

    The shared rounding lives in orders; the import stays here because
    orders takes its notice from bills, which takes this module.
    """
    from .orders import line_amount
    _gross, net = line_amount(qty, rate, None, currency)
    return net


def _credit_qty(ctx: Ctx, column: str, line_id: str) -> Decimal:
    """What supplier credits took off one order line or receipt line."""
    lines = metadata.tables[CREDIT_LINE_TABLE]
    bill_line = t.purchase_bill_line
    query = select(lines.c.quantity).select_from(lines).join(
        bill_line, (bill_line.c.company_id == lines.c.company_id)
        & (bill_line.c.id == lines.c.bill_line_id)).where(
        lines.c.company_id == ctx.company_id, bill_line.c[column] == line_id)
    return sum((to_decimal(row[0]) for row in ctx.conn.execute(query).all()
                if row[0] is not None), Decimal(0))


def _bill_qty(ctx: Ctx, column: str, line_id: str) -> Decimal:
    """What submitted bills billed on one order line or receipt line."""
    query = select(t.purchase_bill_line.c.quantity).select_from(t.purchase_bill_line).join(
        t.purchase_bill, (t.purchase_bill.c.company_id == t.purchase_bill_line.c.company_id)
        & (t.purchase_bill.c.id == t.purchase_bill_line.c.bill_id)).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c[column] == line_id,
        t.purchase_bill.c.status == "submitted")
    return sum((to_decimal(row[0]) for row in ctx.conn.execute(query).all()
                if row[0] is not None), Decimal(0))


def billed_on_order_line(ctx: Ctx, order_line_id: str) -> Decimal:
    """Net billed quantity on one order line: submitted bills less credits."""
    return _bill_qty(ctx, "order_line_id", order_line_id) - _credit_qty(ctx, "order_line_id", order_line_id)


def _orders(ctx: Ctx, supplier_id: str | None = None):
    table = metadata.tables[ORDER_TABLE]
    query = select(table).where(table.c.company_id == ctx.company_id)
    if supplier_id is not None:
        query = query.where(table.c.supplier_id == supplier_id)
    query = query.where(table.c.status.notin_(("cancelled", "closed")))
    return [dict(row) for row in ctx.conn.execute(query).mappings()]


def _order_lines(ctx: Ctx, order_id: str, item_id: str | None = None):
    table = metadata.tables[ORDER_LINE_TABLE]
    query = select(table).where(table.c.company_id == ctx.company_id, table.c.order_id == order_id)
    if item_id is not None:
        query = query.where(table.c.item_id == item_id)
    query = query.order_by(table.c.line_no)
    return [dict(row) for row in ctx.conn.execute(query).mappings()]


def open_order_lines(ctx: Ctx, supplier_id: str, item_id: str) -> list[dict]:
    """The supplier open order lines of one item with something left to bill.

    Each row carries its order number with the line. An order line with
    something left to bill is one whose net billed quantity is below what
    was ordered; naming the order reaches the rest, and the tolerance
    check decides.
    """
    out = []
    for order in _orders(ctx, supplier_id):
        for line in _order_lines(ctx, order["id"], item_id):
            ordered = to_decimal(line.get("quantity") or 0)
            if ordered <= 0:
                continue
            if billed_on_order_line(ctx, line["id"]) >= ordered:
                continue
            out.append({**line, "order_number": order.get("number"), "order_id": order["id"]})
    return out


def receipt_by_number(ctx: Ctx, said: str) -> dict | None:
    """The company goods receipt with this number."""
    table = metadata.tables[RECEIPT_TABLE]
    want = said.strip().upper()
    rows = ctx.conn.execute(select(table).where(table.c.company_id == ctx.company_id)).mappings()
    for row in rows:
        if str(row["number"]).strip().upper() == want:
            return dict(row)
    return None


def receipt_lines_of(ctx: Ctx, order_line_id: str) -> list[dict]:
    """One order line receipt lines, oldest first, each with its receipt number."""
    table = metadata.tables[RECEIPT_LINE_TABLE]
    receipts = metadata.tables[RECEIPT_TABLE]
    query = select(table).where(table.c.company_id == ctx.company_id,
                                table.c.order_line_id == order_line_id)
    rows = [dict(row) for row in ctx.conn.execute(query).mappings()]
    by_id: dict[str, dict] = {}
    for row in ctx.conn.execute(select(receipts).where(
            receipts.c.company_id == ctx.company_id)).mappings():
        by_id[row["id"]] = dict(row)
    kept = []
    for row in rows:
        receipt = by_id.get(row.get("receipt_id"), {})
        if str(receipt.get("status") or "") == "cancelled":
            continue
        row["receipt_number"] = receipt.get("number", row.get("receipt_id"))
        row["receipt_date"] = receipt.get("receipt_date")
        kept.append(row)
    kept.sort(key=lambda row: (str(row.get("receipt_date") or ""),
                               str(row.get("receipt_number") or ""),
                               row.get("line_no") or 0))
    return kept


def is_service_order_line(ctx: Ctx, order_line: dict) -> bool:
    """Whether the order line is a service: it names its own expense account."""
    if order_line.get("account_id"):
        return True
    row = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == order_line.get("item_id"))
    ).mappings().first()
    return row is not None and dict(row).get("kind") == "service"


def line_path(line_no: int, name: str) -> str:
    """The path of one field of a bill line, as the call sent its lines.

    line_no is the 1-based bill line number the card shows ("line 1");
    the path names the call's lines list by its 0-based index, as every
    write's filled_in and refusal paths do: line 1 is lines.0.
    """
    return f"lines.{line_no - 1}.{name}"


def _filled(field: str, value: str, why: str, text: str) -> dict:
    return {"field": field, "value": value, "why": why, "text": text}


def pick_order_line(ctx: Ctx, *, line_no: int, item_name: str, item_id: str, supplier: dict,
                    said: str | None, item_said: str | None = None) -> tuple[dict, list[dict]]:
    """The order line one goods line bills, with its filled in pair when picked.

    A named order must be this supplier order with a line of the item.
    An unnamed order is picked when exactly one open line holds the item;
    several orders are a question, none is a refusal to name one.
    """
    field = line_path(line_no, "order")
    if said is not None and said.strip():
        order = find_order(ctx, said)
        if order.get("supplier_id") and order["supplier_id"] != supplier["id"]:
            raise Refusal(f"{order.get('number')} is not an order of {supplier['name']}.",
                          "order_other_supplier", field=field)
        if str(order.get("status") or "") == "cancelled":
            raise Refusal(f"{order.get('number')} is cancelled.", "order_cancelled", field=field)
        chosen = line_of(ctx, order, item_said if item_said is not None else item_name, line=None)
        return {**chosen, "order_number": order.get("number"), "order_id": order["id"]}, []
    found = open_order_lines(ctx, supplier["id"], item_id)
    if len(found) == 1:
        line = found[0]
        pair = _filled(field, str(line["order_number"]), "single_open_order",
                       f"{line['order_number']}: you did not send order, so the one open order of "
                       f"{supplier['name']} holding {item_name} is used.")
        return line, [pair]
    if len(found) > 1:
        numbers = sorted({str(ln["order_number"]) for ln in found})
        if len(numbers) == 1:
            with_rest = [ln for ln in found
                         if billed_on_order_line(ctx, ln["id"]) < to_decimal(ln.get("quantity") or 0)]
            return (with_rest or found)[0], []
        labels = numbers
        raise Refusal(f"More than one open order of {supplier['name']} holds {item_name}: "
                      f"{', '.join(labels)}. Which one?", "order_ambiguous",
                      options=labels, field=field,
                      choices=[{"label": label, "ref": label} for label in labels])
    head = f"{item_name} is on no open order of {supplier['name']}."
    waiting = open_deliveries(ctx, supplier["id"])
    if len(waiting) == 1:
        number = waiting[0]["source_number"]
        owed = fmt(to_decimal(waiting[0]["outstanding"]), waiting[0]["currency"])
        raise Refusal(f"{head} {number} brought goods, and {owed} is still owed on it. Send goods_received "
                      f"{number}.", "goods_line_no_order", field=field)
    ordered = f"{head} If the goods were ordered, name the order."
    if not is_enabled(ctx.conn, "stock"):
        raise Refusal(ordered, "goods_line_no_order", field=field)
    if not waiting:
        raise Refusal(f"{ordered} If they came without an order, record the delivery first with "
                      "record_goods_received, then send goods_received with its number.",
                      "goods_line_no_order", field=field, next_action="record_goods_received")
    numbers = [str(r["source_number"]) for r in waiting[:5]]
    named = numbers[0] if len(numbers) == 1 else ", ".join(numbers[:-1]) + " or " + numbers[-1]
    raise Refusal(f"{ordered} If they came without an order, send goods_received with the number of the "
                  f"delivery: {named}.", "goods_line_no_order", field=field)


def open_deliveries(ctx: Ctx, supplier_id: str) -> list[dict]:
    """The supplier's deliveries without an order that are still owed and that no bill took over, oldest first. A
    bill that takes one over gives the delivery's open item its own number."""
    rows = [r for r in payables.open_items(ctx, supplier_id) if r["source_type"] == payables.DELIVERY]
    if not rows:
        return []
    billed = set(ctx.conn.execute(select(t.purchase_bill.c.number).where(
        t.purchase_bill.c.company_id == ctx.company_id,
        t.purchase_bill.c.number.in_([r["source_number"] for r in rows]))).scalars())
    return [r for r in rows if r["source_number"] not in billed]


@dataclass(frozen=True)
class DeliveryLine:
    """One line of a delivery without an order: the item, the quantity and the value that came in, and the stock
    account the value went into."""

    item_id: str
    quantity: Decimal
    value: Decimal
    account_id: str


@dataclass(frozen=True)
class TakenGoods:
    """What one line of a bill that takes over a delivery names: the goods with their quantity and rate, or none
    for a line with an amount only. The line is stored on the stock account of the delivery, with `text` as its
    note, and posts nothing."""

    receipt: str
    text: str
    item: str | None = None
    quantity: Decimal | None = None
    rate: Decimal | None = None
    said: str | None = None  # the line's own note, as sent

    def stored(self) -> str:
        """The note the line keeps: the goods, then the line's own note."""
        return f"{self.text}, {self.said}" if self.said else self.text


def delivery_lines(ctx: Ctx, number: str) -> list[DeliveryLine]:
    """The lines of one delivery without an order, through the stock plugin's reads: each line's item, quantity
    and value, and the stock account of its warehouse."""
    found = call_service(ctx, "purchases", "stock.goods_receipts", {"number": number})["receipts"]
    if not found:
        return []
    accounts = {row["warehouse"]: row["account"] for row in
                call_service(ctx, "purchases", "stock.list_warehouses", {})["warehouses"]}
    return [DeliveryLine(ln["item"], to_decimal(ln["qty"]), to_decimal(ln["value"]), accounts[ln["warehouse"]])
            for ln in found[0]["lines"]]


def taken_goods_line(ctx: Ctx, receipt: str, lines: list[DeliveryLine], *, line_no: int, item_said: str,
                     quantity, rate, currency: str) -> tuple[str, Decimal, TakenGoods, list[dict]]:
    """One goods line of a bill that takes over the delivery `receipt`: the stock account its item went into, the
    amount (quantity times the sent rate; without a rate, the value of the delivery for that item, or its rate when
    the quantity differs), the goods, and the filled in pair of a rate that was not sent."""
    item = masters.find_item(ctx, item_said)
    qty = parse_qty(quantity)
    own = [ln for ln in lines if ln.item_id == item["id"]]
    if not own:
        raise Refusal(f"{item['name']} is not on {receipt}.", "goods_not_on_receipt",
                      field=line_path(line_no, "item"))
    pairs: list[dict] = []
    if rate is not None:
        each = parse_rate(rate)
        amount = _line_net(qty, each, currency)
    else:
        came = sum((ln.quantity for ln in own), Decimal(0))
        value = sum((ln.value for ln in own), Decimal(0))
        each = net_rate({"amount": value, "quantity": came})
        amount = quantize(value, currency) if qty == came else _line_net(qty, each, currency)
        said = rate_spelling(each, currency)
        pairs.append(_filled(line_path(line_no, "rate"), said, "receipt_rate",
                             f"{said}: you did not send rate, so the rate of {item['name']} on {receipt} is used."))
    text = f"{fmt_qty(qty)} x {item['name']} @ {rate_spelling(each, currency)}"
    return own[0].account_id, amount, TakenGoods(receipt, text, item["name"], qty, each), pairs


def delivery_account(receipt: str, lines: list[DeliveryLine], line_no: int) -> str:
    """The stock account of a line of a bill that takes over `receipt` with an amount and no account: the one
    account the delivery's goods went into."""
    held = sorted({ln.account_id for ln in lines})
    if len(held) != 1:
        raise Refusal(f"{receipt} brought goods into more than one stock account. Give each line of the bill with "
                      "its item and quantity.", "bill_line_mixed", field=line_path(line_no, "item"))
    return held[0]


def _taken_by(ctx: Ctx, order_line_id: str, earlier: tuple, this: "line_balance.BillRow") -> tuple[dict, dict]:
    """The units one bill line takes of each receipt line, by the count of the line balance before and after it
    (submitted bills, drafts and the earlier lines of the same bill), and each receipt line's accepted units."""
    rows = line_balance.read(ctx, [order_line_id]).get(order_line_id, line_balance.LineRows())
    if not rows.receipts:
        return {}, {}
    rows = line_balance.changed(rows, bills=_draft_rows(ctx, order_line_id) + tuple(earlier))
    before = line_balance.takes(rows)
    after = line_balance.takes(line_balance.changed(rows, bills=(this,)))
    took = {i: after[i] - before.get(i, Decimal(0)) for i in after if after[i] > before.get(i, Decimal(0))}
    return took, {r.id: r.accepted for r in rows.receipts}


def _mixed_old(ctx: Ctx, order_line_id: str, earlier: tuple,
               this: "line_balance.BillRow") -> tuple[Decimal, Decimal, tuple]:
    """Of the units one bill line takes: those of receipt lines that hold the tax in their value (from before it
    was left out, or with nothing left out on their day), when it also takes units of receipt lines that left it
    out, else 0; the share of the tax its receipt lines left out, each at its stored `tax_left_out` over its
    accepted units, not rounded; and the ids of the receipt lines it takes."""
    took, accepted = _taken_by(ctx, order_line_id, earlier, this)
    if not took:
        return Decimal(0), Decimal(0), ()
    held = dict(ctx.conn.execute(select(ot.purchase_receipt_line.c.id, ot.purchase_receipt_line.c.tax_left_out).where(
        ot.purchase_receipt_line.c.company_id == ctx.company_id,
        ot.purchase_receipt_line.c.id.in_(list(took)))).all())
    share = Decimal(0)
    with localcontext() as context:
        context.prec = 60
        for i, q in took.items():
            left = to_decimal(held[i]) if held.get(i) is not None else Decimal(0)
            if left > 0 and accepted.get(i, Decimal(0)) > 0:
                share += left if q == accepted[i] else left * q / accepted[i]
    new = sum((q for i, q in took.items() if held.get(i) is not None and to_decimal(held[i]) > 0), Decimal(0))
    old = sum(took.values(), Decimal(0)) - new
    return (old if old > 0 and new > 0 and len(took) > 1 else Decimal(0)), share, tuple(took)


def _draft_rows(ctx: Ctx, order_line_id: str) -> tuple:
    """The goods lines of draft bills on one order line, as bill rows that clear nothing: a draft counts for the
    pick of a receipt."""
    rows = ctx.conn.execute(select(t.purchase_bill_line.c.receipt_line_id, t.purchase_bill_line.c.quantity).join(
        t.purchase_bill, (t.purchase_bill.c.company_id == t.purchase_bill_line.c.company_id)
        & (t.purchase_bill.c.id == t.purchase_bill_line.c.bill_id)).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.order_line_id == order_line_id,
        t.purchase_bill.c.status == "draft")).all()
    return tuple(line_balance.BillRow(r[0], to_decimal(r[1]), Decimal(0)) for r in rows if r[1] is not None)


def pick_receipt_line(ctx: Ctx, *, line_no: int, order_line: dict, said: str | None,
                      needs_receipt: bool, earlier: tuple = ()) -> tuple[dict | None, list[dict]]:
    """The receipt line one stock goods line bills, with its filled in pairs.

    A named receipt must be a receipt of that order with a line of that
    order line, and it fills in no pair. An unnamed receipt is the oldest
    receipt line of that order line with units that no bill has taken, by the
    count of the line balance: submitted bills, drafts, and the `earlier`
    lines of the same bill. When no receipt line has free units, none is
    taken: the line bills as units not in yet. With nothing received, a bill
    that needs a receipt is refused; else the line bills on what was ordered.
    """
    order_number = str(order_line.get("order_number"))
    line_ref = order_line.get("line_no")
    lines = receipt_lines_of(ctx, order_line["id"])
    if said is not None and said.strip():
        receipt = receipt_by_number(ctx, said)
        if receipt is None:
            raise Refusal(f"I can't find a goods receipt called '{said}'.", "receipt_unknown",
                          field=line_path(line_no, "receipt"))
        if receipt.get("order_id") is not None and receipt["order_id"] != order_line.get("order_id"):
            raise Refusal(f"{receipt.get('number')} is not a receipt of {order_number}.",
                          "receipt_other_order", field=line_path(line_no, "receipt"))
        same = [ln for ln in lines if ln.get("receipt_id") == receipt["id"]]
        if not same:
            raise Refusal(f"{receipt.get('number')} holds no line of {order_number} line {line_ref}.",
                          "receipt_other_order", field=line_path(line_no, "receipt"))
        return same[0], []
    if not lines:
        if needs_receipt:
            raise Refusal(f"{order_number} line {line_ref} is not received yet. "
                          "Receive it first, or record the bill without a receipt.",
                          "receipt_required", field=line_path(line_no, "receipt"))
        return None, []
    rows = line_balance.read(ctx, [order_line["id"]]).get(order_line["id"], line_balance.LineRows())
    if rows.receipts:
        rows = line_balance.changed(rows, bills=_draft_rows(ctx, order_line["id"]) + tuple(earlier))
        free = line_balance.first_free(rows)
        if free is None:
            return None, []
        chosen = next(row for row in lines if row["id"] == free)
    else:
        open_lines = []
        for row in lines:
            totals = receipt_line_totals(ctx, row["id"])
            if to_decimal(totals["rest"]) > 0:
                open_lines.append(row)
        chosen = (open_lines or lines)[0]
    pairs = [_filled(line_path(line_no, "receipt"), str(chosen.get("receipt_number")),
                     "oldest_open_receipt",
                     f"{chosen.get('receipt_number')}: you did not send receipt, so the oldest open "
                     f"receipt line of {order_number} line {line_ref} is used."),
             _filled(line_path(line_no, "receipt_line"), str(chosen.get("line_no")),
                     "oldest_open_receipt",
                     f"{chosen.get('line_no')}: the receipt line billed on {chosen.get('receipt_number')}.")]
    return chosen, pairs


@dataclass(frozen=True)
class PickedLine:
    """One goods line resolved: what it bills, at what rate, with what verdict."""

    line_no: int
    item_id: str
    item_name: str
    quantity: Decimal
    rate: Decimal
    rate_sent: bool
    amount: Decimal
    order_id: str
    order_number: str
    order_line_id: str
    order_line_no: int | None
    ordered_qty: Decimal
    ordered_amount: Decimal
    service: bool
    service_account_id: str | None
    receipt_id: str | None
    receipt_number: str | None
    receipt_line_id: str | None
    receipt_line_no: int | None
    receipt_value: Decimal
    accepted: Decimal
    returned: Decimal
    billed_before: Decimal = Decimal(0)
    bill_qty: Decimal = Decimal(0)
    billed_after: Decimal = Decimal(0)
    tags: tuple = ()
    verdict: str = ""
    own_rate: Decimal | None = None
    mixed_old: Decimal = Decimal(0)  # units it takes of receipts that hold the tax, beside units of ones that left it out
    left_out_share: Decimal = Decimal(0)  # the tax its receipt lines left out, of the units it takes
    taken_lines: tuple = ()  # the receipt lines whose units it takes, when they left a tax out


def tags_for_set(ctx: Ctx, set_id: str | None) -> dict:
    """A stored tag set as kind name to value name, else empty."""
    if not set_id:
        return {}
    row = ctx.conn.execute(select(m.dimension_set).where(
        m.dimension_set.c.company_id == ctx.company_id,
        m.dimension_set.c.id == set_id)).mappings().first()
    if row is None:
        return {}
    try:
        content = json.loads(dict(row)["content"])
    except ValueError:
        return {}
    if not isinstance(content, dict) or not content:
        return {}
    names = dict(ctx.conn.execute(select(m.dimension_value.c.id, m.dimension_value.c.name).where(
        m.dimension_value.c.company_id == ctx.company_id,
        m.dimension_value.c.id.in_(list(content.values())))).all())
    return {kind: names[value_id] for kind, value_id in content.items() if value_id in names}


def line_tags(ctx: Ctx, order_line: dict, sent) -> tuple:
    """One goods line tags: what it sent, else its order line set, as sorted pairs."""
    from erpclaw_core import dimensions

    if sent:
        resolved = dimensions.validate(ctx, dict(sent))
        return tuple(sorted((kind, row["name"]) for kind, row in resolved.items()))
    return tuple(sorted(tags_for_set(ctx, order_line.get("dimension_set_id")).items()))


def tag_set_for(ctx: Ctx, pick: PickedLine) -> str | None:
    """The stored tag set id for one pick, made when the line carries tags."""
    from erpclaw_core import dimensions

    if not pick.tags:
        return None
    return dimensions.set_for(ctx, dict(pick.tags))


def _prelim(ctx: Ctx, *, line_no: int, item_id: str, item_name: str, quantity: Decimal,
            rate: Decimal | None, order_line: dict, receipt_line: dict | None,
            service: bool, dimensions_sent, currency: str) -> tuple[PickedLine, list[dict]]:
    ordered_qty = to_decimal(order_line.get("quantity") or 0)
    ordered_amount = to_decimal(order_line.get("amount") or 0)
    pairs: list[dict] = []
    if rate is None:
        rate = net_rate(order_line)
        pairs.append(_filled(line_path(line_no, "rate"), rate_spelling(rate, currency), "order_rate",
                             f"{rate_spelling(rate, currency)}: you did not send rate, so the order "
                             "line net rate is used."))
        sent = False
    else:
        sent = True
    if receipt_line is not None:
        totals = receipt_line_totals(ctx, receipt_line["id"])
        receipt_value = to_decimal(totals["value"])
        accepted = to_decimal(totals["accepted"])
        returned = to_decimal(totals["returned"])
    else:
        receipt_value = Decimal(0)
        accepted = Decimal(0)
        returned = Decimal(0)
    pick = PickedLine(
        line_no=line_no, item_id=item_id, item_name=item_name, quantity=to_decimal(quantity),
        rate=to_decimal(rate), rate_sent=sent,
        amount=_line_net(quantity, rate, currency),
        order_id=str(order_line.get("order_id")), order_number=str(order_line.get("order_number")),
        order_line_id=str(order_line.get("id") or order_line.get("order_line_id")),
        order_line_no=order_line.get("line_no"), ordered_qty=ordered_qty,
        ordered_amount=ordered_amount, service=service,
        service_account_id=order_line.get("account_id"),
        receipt_id=str(receipt_line.get("receipt_id")) if receipt_line else None,
        receipt_number=str(receipt_line.get("receipt_number")) if receipt_line else None,
        receipt_line_id=str(receipt_line.get("id")) if receipt_line else None,
        receipt_line_no=receipt_line.get("line_no") if receipt_line else None,
        receipt_value=receipt_value,
        accepted=accepted,
        returned=returned,
        tags=line_tags(ctx, order_line, dimensions_sent),
        own_rate=matchbox.own_rate(order_line))
    return pick, pairs


def _check_all(ctx: Ctx, picks: list[PickedLine], settings: dict, currency: str) -> list[PickedLine]:
    """The tolerance checks for one bill picks, with each line verdict."""
    totals: dict[str, Decimal] = {}
    for pick in picks:
        totals[pick.order_line_id] = totals.get(pick.order_line_id, Decimal(0)) + pick.quantity
    out = []
    for pick in picks:
        bill_qty = totals[pick.order_line_id]
        before = billed_on_order_line(ctx, pick.order_line_id)
        after = before + bill_qty
        if pick.service or not settings["needs_receipt"]:
            base = pick.ordered_qty
            received_word = False
        else:
            base = Decimal(0)
            for row in receipt_lines_of(ctx, pick.order_line_id):
                row_totals = receipt_line_totals(ctx, row["id"])
                base += to_decimal(row_totals["accepted"]) - to_decimal(row_totals["returned"])
            if base < 0:
                base = Decimal(0)
            received_word = True
        matchbox.check_quantity(item=pick.item_name, order=pick.order_number,
                                ordered=pick.ordered_qty, received=base, billed_before=before,
                                this_bill=bill_qty, pct=settings["qty_pct"])
        price_base = net_rate({"amount": pick.ordered_amount, "quantity": pick.ordered_qty})
        matchbox.check_price(item=pick.item_name, order=pick.order_number, bill_rate=pick.rate,
                             base_rate=price_base, pct=settings["price_pct"], currency=currency,
                             quantity=pick.quantity, own=pick.own_rate)
        out.append(replace(pick, billed_before=before, bill_qty=bill_qty, billed_after=after,
                           verdict=matchbox.verdict(billed_after=after, base=base,
                                                    received=received_word)))
    return out


def resolve_all(ctx: Ctx, supplier: dict, requests: list[dict], currency: str) -> tuple[list, list]:
    """Every goods line of a bill resolved: the picks with their filled in pairs."""
    settings = matchbox.read_settings(ctx)
    prelims: list[PickedLine] = []
    pairs: list[dict] = []
    earlier: dict[str, list] = {}
    for req in requests:
        item = masters.find_item(ctx, req["item"])
        qty = parse_qty(req["quantity"])
        order_line, order_pairs = pick_order_line(
            ctx, line_no=req["line_no"], item_name=item["name"], item_id=item["id"],
            supplier=supplier, said=req.get("order"), item_said=req.get("item"))
        pairs += order_pairs
        service = is_service_order_line(ctx, order_line)
        receipt_line: dict | None = None
        mixed = left_out = Decimal(0)
        taken: tuple = ()
        if service:
            if req.get("receipt") is not None and str(req["receipt"]).strip():
                raise Refusal(f"{item['name']} on {order_line['order_number']} is a service line, "
                              "so it takes no receipt.", "service_line_no_receipt",
                              field=line_path(req["line_no"], "receipt"))
        else:
            receipt_line, receipt_pairs = pick_receipt_line(
                ctx, line_no=req["line_no"], order_line=order_line, said=req.get("receipt"),
                needs_receipt=settings["needs_receipt"], earlier=tuple(earlier.get(order_line["id"], ())))
            pairs += receipt_pairs
            this_row = line_balance.BillRow(receipt_line["id"] if receipt_line else None, qty, Decimal(0))
            mixed, left_out, taken = _mixed_old(ctx, order_line["id"], tuple(earlier.get(order_line["id"], ())),
                                                this_row)
            earlier.setdefault(order_line["id"], []).append(this_row)
        sent_rate = parse_rate(req["rate"]) if req.get("rate") is not None else None
        pick, rate_pairs = _prelim(
            ctx, line_no=req["line_no"], item_id=item["id"], item_name=item["name"], quantity=qty,
            rate=sent_rate, order_line=order_line, receipt_line=receipt_line, service=service,
            dimensions_sent=req.get("dimensions"), currency=currency)
        if not service and mixed > 0:
            pick = replace(pick, mixed_old=mixed)
        if not service and left_out > 0:
            pick = replace(pick, left_out_share=quantize(left_out, ctx.currency), taken_lines=taken)
        pairs += rate_pairs
        prelims.append(pick)
    return _check_all(ctx, prelims, settings, currency), pairs


def _row_by_id(ctx: Ctx, table_name: str, row_id: str) -> dict | None:
    table = _RECHECK_TABLES[table_name]
    row = ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.id == row_id)).mappings().first()
    return dict(row) if row is not None else None


def recheck_all(ctx: Ctx, stored: list[dict], currency: str) -> list[PickedLine]:
    """Stored goods lines checked again at submit: the match checks on fresh figures.

    The stored links, quantity and rate stand; drafts count as nothing billed,
    so a receipt or a bill recorded since the draft can push the bill out.
    Each stored row carries its bill line number as line_no.
    """
    settings = matchbox.read_settings(ctx)
    prelims: list[PickedLine] = []
    for row in stored:
        order_line = _row_by_id(ctx, ORDER_LINE_TABLE, row["order_line_id"]) or {}
        order = _row_by_id(ctx, ORDER_TABLE, order_line.get("order_id") or "") or {}
        item = _row_by_id(ctx, "item", row["item_id"]) or {}
        receipt_line = None
        if row.get("receipt_line_id"):
            receipt_line = _row_by_id(ctx, RECEIPT_LINE_TABLE, row["receipt_line_id"]) or {}
            receipt = _row_by_id(ctx, RECEIPT_TABLE, receipt_line.get("receipt_id") or "") or {}
            receipt_line = {**receipt_line, "receipt_number": receipt.get("number")}
        service = is_service_order_line(ctx, order_line) if order_line else False
        tags = tuple(sorted(tags_for_set(ctx, row.get("dimension_set_id")).items()))
        qty = to_decimal(row["quantity"])
        rate = to_decimal(row["rate"])
        if row.get("receipt_line_id"):
            totals = receipt_line_totals(ctx, row["receipt_line_id"])
            receipt_value = to_decimal(totals["value"])
            accepted = to_decimal(totals["accepted"])
            returned = to_decimal(totals["returned"])
        else:
            receipt_value = Decimal(0)
            accepted = Decimal(0)
            returned = Decimal(0)
        prelims.append(PickedLine(
            line_no=row.get("line_no") or 0, item_id=row["item_id"],
            item_name=item.get("name") or row["item_id"], quantity=qty, rate=rate,
            rate_sent=True, amount=_line_net(qty, rate, currency),
            order_id=str(order.get("id") or ""), order_number=str(order.get("number") or ""),
            order_line_id=row["order_line_id"], order_line_no=order_line.get("line_no"),
            ordered_qty=to_decimal(order_line.get("quantity") or 0),
            ordered_amount=to_decimal(order_line.get("amount") or 0), service=service,
            service_account_id=order_line.get("account_id"),
            receipt_id=str(receipt_line.get("receipt_id")) if receipt_line else None,
            receipt_number=str(receipt_line.get("receipt_number")) if receipt_line else None,
            receipt_line_id=row.get("receipt_line_id"),
            receipt_line_no=receipt_line.get("line_no") if receipt_line else None,
            receipt_value=receipt_value,
            accepted=accepted,
            returned=returned,
            tags=tags, own_rate=matchbox.own_rate(order_line) if order_line else None))
    return _check_all(ctx, prelims, settings, currency)


def clear_lines(ctx: Ctx, picks: list[PickedLine], currency: str, claims=None,
                when=None) -> tuple[list[Decimal], dict]:
    """What each pick clears, in bill order, and the rows of each order line after the bill.

    The rule is the line balance's: two lines of one bill on one order line see each other, as each one is added
    to the rows before the next one clears. Units not in yet clear at the order's price less the taxes that the
    line claims (`claims`, one tuple of tax names for each pick, on the bill's day `when`).
    """
    from . import receipt_value

    after = line_balance.read(ctx, [pick.order_line_id for pick in picks if not pick.service])
    out: list[Decimal] = []
    for n, pick in enumerate(picks):
        if pick.service:
            out.append(quantize(Decimal(0), currency))
            continue
        rows = after.get(pick.order_line_id, line_balance.LineRows())
        rate = net_rate({"amount": pick.ordered_amount, "quantity": pick.ordered_qty})
        names = tuple(claims[n]) if claims is not None else ()
        worth = receipt_value.worth(ctx, rate, names, when, currency) if names and when is not None else None
        cleared = line_balance.clears(rows, pick.receipt_line_id, pick.quantity, rate, currency, worth)
        after[pick.order_line_id] = line_balance.changed(
            rows, bills=(line_balance.BillRow(pick.receipt_line_id, pick.quantity, cleared),))
        out.append(cleared)
    return out, after


@dataclass
class GoodsPosting:
    """The ledger legs of one bill goods lines with their card rows."""

    legs: list
    books: list
    account_ids: set


def goods_posting(ctx: Ctx, picks: list[PickedLine], clearings: list[Decimal],
                  bases: list[Decimal]) -> GoodsPosting:
    """One received not billed debit, the price gap legs and the service legs.

    The gap legs and the service legs are grouped by account and tag set;
    the received not billed leg carries no tags. An account is read only
    when a leg posts to it.
    """
    legs: list = []
    books: list = []
    account_ids: set = set()
    total_clearing = sum(clearings, Decimal(0))
    if total_clearing != 0:
        received = ledger.account_by_type(ctx, STOCK_RECEIVED_ROLE)
        legs.append(ledger.Line(received["id"], debit=total_clearing))
        books.append((received["name"], received["number"], total_clearing))
        account_ids.add(received["id"])
    gaps: dict[tuple, Decimal] = {}
    for pick, clearing, base in zip(picks, clearings, bases):
        if pick.service:
            continue
        gap = to_decimal(base) - to_decimal(clearing)
        if gap != 0:
            gaps[pick.tags] = gaps.get(pick.tags, Decimal(0)) + gap
    if any(value != 0 for value in gaps.values()):
        variance = ledger.account_by_type(ctx, VARIANCE_ROLE)
        account_ids.add(variance["id"])
        for tags in sorted(gaps, key=str):
            gap = gaps[tags]
            if gap == 0:
                continue
            mapping = dict(tags) or None
            if gap > 0:
                legs.append(ledger.Line(variance["id"], debit=gap, dimensions=mapping))
            else:
                legs.append(ledger.Line(variance["id"], credit=-gap, dimensions=mapping))
            books.append((variance["name"], variance["number"], abs(gap)))
    expenses: dict[tuple, Decimal] = {}
    for pick, _clearing, base in zip(picks, clearings, bases):
        if not pick.service:
            continue
        key = (pick.service_account_id, pick.tags)
        expenses[key] = expenses.get(key, Decimal(0)) + to_decimal(base)
    for (account_id, tags) in sorted(expenses, key=lambda key: (str(key[0]), str(key[1]))):
        expense = expenses[(account_id, tags)]
        if expense == 0:
            continue
        row = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)
        ).mappings().first()
        if row is None:
            raise Refusal(f"I can't find an account called '{account_id}'.", "account_unknown")
        account = dict(row)
        legs.append(ledger.Line(account["id"], debit=expense, dimensions=dict(tags) or None))
        books.append((account["name"], account["number"], expense))
        account_ids.add(account["id"])
    return GoodsPosting(legs, books, account_ids)


def goods_row(sh, pick: PickedLine, note: str | None = None) -> None:
    """One goods line card row: the item with its rate and amount, then where it bills, and the line's note."""
    rate_shown = sh.unit_price(pick.rate)
    amount_shown = sh.amount(pick.amount)
    where = f"on {pick.order_number} line {pick.order_line_no}"
    if pick.receipt_number is not None:
        where += f", receipt {pick.receipt_number} line {pick.receipt_line_no}"
    value = f"{rate_shown}, {amount_shown} {where}; {pick.verdict}"
    sh.line(pick.item_name, f"{value}, {note}" if note else value)


def recompute_orders(ctx: Ctx, order_ids) -> None:
    """Recompute each touched order status, once each."""
    table = metadata.tables[ORDER_TABLE]
    for order_id in dict.fromkeys(order_id for order_id in order_ids if order_id):
        row = ctx.conn.execute(select(table).where(
            table.c.company_id == ctx.company_id, table.c.id == order_id)).mappings().first()
        if row is None:
            continue
        recompute_status(ctx, dict(row))


def order_ids_of_bill(ctx: Ctx, bill_id: str) -> list[str]:
    """The distinct order ids one bill goods lines touch, else empty."""
    order_table = metadata.tables[ORDER_LINE_TABLE]
    rows = ctx.conn.execute(select(t.purchase_bill_line.c.order_line_id).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.bill_id == bill_id,
        t.purchase_bill_line.c.order_line_id.isnot(None))).all()
    line_ids = [row[0] for row in rows]
    if not line_ids:
        return []
    found = ctx.conn.execute(select(order_table.c.id, order_table.c.order_id).where(
        order_table.c.company_id == ctx.company_id,
        order_table.c.id.in_(line_ids))).all()
    return [order_id for _line_id, order_id in found]
