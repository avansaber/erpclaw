"""When a sale line names no unit and its count or price looks like cases: a warning for the owner, and the card asks.

The item's case is its selling unit, or else its buying unit, when that holds more than one stock unit. A line with no
unit is in doubt when one of these is true:

1. The count is not whole cases, and the item goes out in cases: the case is its selling unit, or at least 9 of 10 of
   its last 20 sales were whole cases, or at least 9 of 10 of the last 20 sales of it to this customer were (3 sales
   or more).
2. The count is more than one case and not whole cases, and the item was never sold before.
3. A price was said. It is outside 50% to 150% of the list price of one stock unit, and inside when it is taken for
   one case.
4. A credit note: the invoice line was whole cases, and the count that comes back is not.
5. A delivery of an order or a return of a delivery: the order line (for a return, what the delivery brought of the
   item) was whole cases, and the count read as cases either is all that is left to go out (or to come back), or is
   less than that and the count is not whole cases. A delivery reads this twice, for the order line it falls on, and
   for all the open lines of the item together (what they ordered and have left); either one is a doubt, so an order
   of several lines of one item is never read more loosely than its first line. This looks at those lines only,
   never at the sales. A delivery of the rest, a return of everything and a delivery against a pick name no count,
   so they never get the warning.

A line said in a unit is checked only the other way round of point 3: its price fits one stock unit, and as the
price of one of its unit it does not. When one line is in doubt, each line of the card that has a case and no unit
gets its sentence, the lines in doubt first, at most five, then how many more lines with no unit there are; and the
card asks, also within the owner's posting limit. A figure of a sentence with no exact form at 4 places is left out,
with its words. The card's row "Units" names the lines in doubt that have a sentence of their own. Sales are the lines of posted invoices without an order and of sales orders not
cancelled, the last 20 by posting date, then by number, newest first. Nothing reads the owner's words.

What the warning reads is not part of the card's read set: another sale of the item after the card never makes the
card stale. So that the Yes finds the same card, at the approval's recheck the lines in doubt are read back from the
card's own row (the approval hands the shown rows over), never worked out again from the sales.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import and_, exists, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel, Shown
from erpclaw_core.money import fmt_qty, fmt_rate
from erpclaw_core.units import LineUnits, company_units, own_units

from . import price_lists
from . import tables as t

LAST = 20            # how many earlier sales are read
HABIT = Fraction(9, 10)
LOW, HIGH = Fraction(1, 2), Fraction(3, 2)
MOST = 5             # sentences on one card
ROW = "Units"        # the card row that names the lines in doubt


@dataclass
class Line:
    """One line of a sale as the warning reads it: the item, the count in stock units, the price said for one stock
    unit (None when no price was said), what the line said when it named a unit, for a credit note the count of its
    invoice line (for a delivery the count of its order line, for a return what the delivery brought), and for a
    delivery or a return what was left to go out or to come back before this line (`room`). A delivery also names, in
    `together`, what all the open order lines of the item ordered and had left before this line."""
    item: dict
    quantity: Decimal
    rate: Decimal | None = None
    said: LineUnits | None = None
    basis: Decimal | None = None
    room: Decimal | None = None
    together: tuple[Decimal, Decimal] | None = None


@dataclass
class Doubts:
    """The sentences of a card, each with its figures in the order of its words, the numbers (from 1) of the lines in
    doubt, and whether the card asks."""
    sentences: list[tuple[str, list[tuple[str, str]]]] = field(default_factory=list)
    lines: list[int] = field(default_factory=list)

    @property
    def ask(self) -> bool:
        return bool(self.lines)


def _whole(quantity, per: Fraction) -> bool:
    return (Fraction(quantity) / per).denominator == 1


def _habit(history: list[Decimal], per: Fraction) -> bool:
    return bool(history) and Fraction(sum(_whole(q, per) for q in history), len(history)) >= HABIT


def _four(value: Fraction) -> Decimal | None:
    """The fraction as a decimal of at most 4 places when it is exactly one, else None."""
    scaled = value * 10 ** 4
    if scaled.denominator != 1:
        return None
    exact = Decimal(scaled.numerator).scaleb(-4)
    places = min(max(exact.normalize().as_tuple().exponent, -4), 0)
    return exact.quantize(Decimal(1).scaleb(places))


def _case_of(ctx: Ctx, item: dict, units: list[dict]) -> tuple[str, Fraction, bool] | None:
    """The item's case: its selling unit, or else its buying unit, that holds more than one stock unit; its name, how
    many stock units it holds, and whether it is the selling unit."""
    own = {u["name"]: Fraction(u["per"]) for u in own_units(ctx, item, units)}
    for name, selling in ((item.get("sales_unit"), True), (item.get("purchase_unit"), False)):
        if name and own.get(name, 0) > 1:
            return name, own[name], selling
    return None


def last_sales(ctx: Ctx, item_id: str, customer_id: str | None = None) -> list[Decimal]:
    """The counts of the last 20 sales of the item (to the customer, when one is named), newest first: the lines of
    posted invoices without an order and of sales orders not cancelled, by posting date, then by number."""
    inv, line, order, oline = t.invoice, t.invoice_line, t.order, t.order_line
    q = (select(line.c.quantity, inv.c.posting_date, inv.c.number, line.c.line_no)
         .join(inv, and_(inv.c.id == line.c.invoice_id, inv.c.company_id == line.c.company_id))
         .where(line.c.company_id == ctx.company_id, line.c.item_id == item_id,
                inv.c.status.not_in(("draft", "cancelled")),
                ~exists().where(t.invoice_delivery.c.company_id == line.c.company_id,
                                t.invoice_delivery.c.invoice_line_id == line.c.id)))
    o = (select(oline.c.quantity, order.c.posting_date, order.c.number, oline.c.line_no)
         .join(order, and_(order.c.id == oline.c.order_id, order.c.company_id == oline.c.company_id))
         .where(oline.c.company_id == ctx.company_id, oline.c.item_id == item_id,
                oline.c.revision == order.c.revision, order.c.status != "cancelled"))
    if customer_id is not None:
        q = q.where(inv.c.customer_id == customer_id)
        o = o.where(order.c.customer_id == customer_id)
    rows = []
    for query, number, day in ((q, inv.c.number, inv.c.posting_date), (o, order.c.number, order.c.posting_date)):
        rows += [tuple(r) for r in ctx.conn.execute(query.order_by(day.desc(), number.desc()).limit(LAST * 2))]
    rows.sort(key=lambda r: (r[1], r[2], r[3] or 0), reverse=True)
    return [Decimal(r[0]) for r in rows[:LAST]]


def _shown_doubts(ctx: Ctx) -> list[int] | None:
    """At the approval's recheck, the numbers of the lines in doubt that the card showed (none when it showed no such
    row); outside the recheck None."""
    if not ctx.extra.get("approval_recheck") or "shown_lines" not in ctx.extra:
        return None
    for line in ctx.extra.get("shown_lines") or []:
        if len(line) == 2 and line[0] == ROW and isinstance(line[1], str):
            return [int(n) for n in re.findall(r"\d+", line[1])]
    return []


def find(ctx: Ctx, customer_id: str | None, lines: list[Line], currency: str, *, credit: bool = False,
         numbers: list[int] | None = None) -> Doubts:
    """The warnings of a sale card (see the module's words). `currency` is the document's: in another currency than
    the books' there is no list price, so no price is checked. A credit note (`credit`) checks only point 4, and a
    line that carries `room` (a delivery or a return) only point 5.
    `numbers` are the lines' numbers on the input (from 1), when they are not 1, 2, 3 and so on."""
    numbers = numbers if numbers is not None else list(range(1, len(lines) + 1))
    if not any(ln.said is not None or (ln.item.get("purchase_unit") or ln.item.get("sales_unit")) for ln in lines):
        return Doubts()
    units = company_units(ctx)
    home = currency == ctx.currency
    cases = [None if ln.said is not None else _case_of(ctx, ln.item, units) for ln in lines]
    listed: dict[str, Decimal] = {}

    def list_price(item: dict) -> Decimal | None:
        if not home or customer_id is None:
            return None
        if item["id"] not in listed:
            listed[item["id"]] = price_lists.list_rate(ctx, customer_id, item["id"])[0]
        return listed[item["id"]] if listed[item["id"]] > 0 else None

    def price_doubt(k: int) -> bool:
        ln = lines[k]
        if credit or ln.rate is None:
            return False
        price = list_price(ln.item)
        if price is None:
            return False
        if ln.said is not None:  # said in a unit: a price of one stock unit taken for one of that unit
            if ln.said.per <= 1 or ln.said.said_rate is None:
                return False
            a = Fraction(ln.said.said_rate) / Fraction(price)
            return LOW <= a <= HIGH and not LOW <= a / ln.said.per <= HIGH
        if cases[k] is None:
            return False
        a = Fraction(ln.rate) / Fraction(price)
        return not LOW <= a <= HIGH and LOW <= a / cases[k][1] <= HIGH

    shown = _shown_doubts(ctx)
    if shown is not None:  # the approval's recheck: the lines the card named, never the sales of today
        doubted = [k for k in range(len(lines)) if numbers[k] in shown]
    else:
        doubted = []
        for k, ln in enumerate(lines):
            if price_doubt(k):
                doubted.append(k)
                continue
            if cases[k] is None:
                continue
            _, per, selling = cases[k]
            if ln.room is not None:  # a delivery or a return: against its order or delivery line, never the sales
                taken = Fraction(ln.quantity) * per
                # the line itself, and (a delivery) all the open lines of the item together: either one is a doubt
                for basis, room in ((ln.basis, ln.room), ln.together or (None, None)):
                    if basis is not None and _whole(basis, per) and (
                            taken == Fraction(room) or (taken < Fraction(room) and not _whole(ln.quantity, per))):
                        doubted.append(k)
                        break
                continue
            if credit:
                if ln.basis is not None and _whole(ln.basis, per) and not _whole(ln.quantity, per):
                    doubted.append(k)
                continue
            if _whole(ln.quantity, per):
                continue
            history = last_sales(ctx, ln.item["id"])
            own = last_sales(ctx, ln.item["id"], customer_id) if customer_id is not None else []
            if selling or _habit(history, per) or (len(own) >= 3 and _habit(own, per)):
                doubted.append(k)
            elif not history and Fraction(ln.quantity) > per:
                doubted.append(k)
    if not doubted:
        return Doubts()
    order = doubted + [k for k, case in enumerate(cases) if case is not None and k not in doubted]
    written = [(k, _sentence(lines[k], cases[k], price_doubt(k), list_price(lines[k].item), ctx.currency))
               for k in order]
    told = [(k, s) for k, s in written if s is not None][:MOST]
    sentences = [s for _, s in told]
    shown = {k for k, _ in told}
    # the other lines with no unit are counted after the sentences; a line said in a unit is never one of them
    more = sum(1 for k in order if k not in shown and lines[k].said is None)
    if more > 0:
        sentences.append((f"And {more} more line{'s' if more != 1 else ''} "
                          f"{'have' if more != 1 else 'has'} no unit.", []))
    # the card names the lines in doubt that have a sentence of their own: the first five, lines in doubt first
    return Doubts(sentences, [numbers[k] for k in doubted if k in shown])


def _sentence(ln: Line, case, priced: bool, price: Decimal | None, currency: str):
    """The sentence of one line with its figures; a figure with no exact form at 4 places is left out of it, with the
    words that need it. None only for a line said in a unit whose price is not in doubt. A price is in the books
    currency, written as a card writes the price of one unit."""
    def _rate(value) -> str:
        return fmt_rate(value, currency)

    stock = ln.item["unit"]
    if ln.said is not None:
        if not priced:
            return None
        of_unit = _four(Fraction(price) * ln.said.per)
        said = ln.said.said_rate
        if of_unit is None:
            return (f"Check the price of {ln.item['name']}: {_rate(said)} is taken for one {ln.said.unit}. The list "
                    f"price is {_rate(price)} for one {stock}, and {_rate(said)} may be the price of one {stock}.",
                    [("unit_price", said), ("unit_price", price), ("unit_price", said)])
        return (f"Check the price of {ln.item['name']}: {_rate(said)} is taken for one {ln.said.unit}. The list price "
                f"is {_rate(price)} for one {stock} and {_rate(of_unit)} for one {ln.said.unit}.",
                [("unit_price", said), ("unit_price", price), ("unit_price", of_unit)])
    name, per, _ = case
    if priced:
        of_case = _four(Fraction(price) * per)
        if of_case is None:
            return (f"Check the price of {ln.item['name']}: {_rate(ln.rate)} is taken for one {stock}. The list price "
                    f"is {_rate(price)} for one {stock}, and {_rate(ln.rate)} may be the price of one {name}.",
                    [("unit_price", ln.rate), ("unit_price", price), ("unit_price", ln.rate)])
        return (f"Check the price of {ln.item['name']}: {_rate(ln.rate)} is taken for one {stock}. The list price is "
                f"{_rate(price)} for one {stock} and {_rate(of_case)} for one {name}.",
                [("unit_price", ln.rate), ("unit_price", price), ("unit_price", of_case)])
    pieces = _four(Fraction(ln.quantity) * per)
    count = fmt_qty(ln.quantity)
    if pieces is None:
        return (f"Check the unit of {ln.item['name']}: no unit was sent, so this is {count} {stock}, not {count} "
                f"{name}.", [("quantity", count), ("quantity", count)])
    return (f"Check the unit of {ln.item['name']}: no unit was sent, so this is {count} {stock}. "
            f"{count} {name} is {fmt_qty(pieces)} {stock}.",
            [("quantity", count), ("quantity", count), ("quantity", fmt_qty(pieces))])


def show(sh: Shown, found: Doubts) -> None:
    """The row that names the lines in doubt, then one warning for each sentence, each with its figures."""
    if not found.ask:
        return
    nums = found.lines
    if len(nums) == 1:
        sh.line(ROW, f"Check the unit of line {nums[0]}: see the warnings.")
    else:
        which = ", ".join(str(n) for n in nums[:-1]) + f" and {nums[-1]}"
        sh.line(ROW, f"Check the units of lines {which}: see the warnings.")
    for text, figures in found.sentences:
        for kind, value in figures:
            if kind == "unit_price":
                sh.unit_price(value)
            else:
                sh.quantity(value)
        sh.warning(text)


# ---------- the read other apps ask: sales.unit_doubts ----------

class DoubtLineIn(ServiceModel):
    """One sale line as another app holds it: the item, the count in stock units (exact decimal text), the price said
    for one stock unit, and when the line named a unit, its name and the count and the price as said."""
    item_id: str
    quantity: str
    rate: str | None = None
    unit: str | None = None
    said_quantity: str | None = None
    said_rate: str | None = None


class UnitDoubtsIn(ServiceModel):
    customer_id: str | None = None
    lines: list[DoubtLineIn]
    currency: str


class DoubtFigure(ServiceModel):
    kind: str  # "quantity" or "unit_price"
    value: str


class DoubtSentence(ServiceModel):
    text: str
    figures: list[DoubtFigure]


class UnitDoubtsOut(ServiceModel):
    sentences: list[DoubtSentence]
    lines: list[int]  # the numbers (from 1) of the lines in doubt
    ask: bool
    row: str | None = None  # the card row that names the lines in doubt, as the sales cards show it


def unit_doubts_fn(ctx: Ctx, inp: UnitDoubtsIn) -> dict:
    """The warnings of a sale card of another app, as the sales cards make them: the sentences with their figures in
    the order of their words, the lines in doubt, whether the card asks, and the row to show before the warnings
    (at the approval's recheck it is read back from the card, as on the sales cards). It reads no row a card has to
    keep: what it reads never makes a card stale."""
    from erpclaw_core.units import line_in_stock_units

    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_({ln.item_id for ln in inp.lines}))).mappings()}
    lines = []
    for ln in inp.lines:
        item = items[ln.item_id]
        said = None
        if ln.unit:
            said = line_in_stock_units(ctx, item, Decimal(ln.said_quantity or ln.quantity), ln.unit,
                                       None if ln.said_rate is None else Decimal(ln.said_rate), inp.currency)
        lines.append(Line(item, Decimal(ln.quantity), None if ln.rate is None else Decimal(ln.rate), said))
    found = find(ctx, inp.customer_id, lines, inp.currency)
    sh = Shown(ctx.currency)
    show(sh, found)
    row = next((value for label, value in sh.card().lines if label == ROW), None)
    return {"sentences": [{"text": text, "figures": [{"kind": k, "value": format(Decimal(v), "f")}
                                                     for k, v in figures]} for text, figures in found.sentences],
            "lines": found.lines, "ask": found.ask, "row": row}

SERVICES = [Service("unit_doubts", "read", UnitDoubtsIn, UnitDoubtsOut, unit_doubts_fn)]


def case_price_words(ctx: Ctx, item: dict, stated: Decimal, list_rate: Decimal) -> str:
    """The sentence a refused price far above the list price of one stock unit gets when it fits the price of one case
    of the item (point 3), so that the unit can be sent; else nothing."""
    if list_rate <= 0:
        return ""
    case = _case_of(ctx, item, company_units(ctx))
    if case is None:
        return ""
    name, per, _ = case
    if not LOW <= Fraction(stated) / Fraction(list_rate) / per <= HIGH:
        return ""
    of_case = _four(Fraction(list_rate) * per)
    if of_case is None:
        return ""
    return (f" The list price of one {name} is {fmt_rate(of_case, ctx.currency)}: if the price is for a case, send "
            f"unit {name}.")
