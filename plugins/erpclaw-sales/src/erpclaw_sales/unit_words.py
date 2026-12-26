"""The other units of an item on the item row of a sales card: how many whole cases a quantity is, and what is left.

The quantity of a sale line is in the stock unit of the item. When the item also has a buying or a selling unit
that holds more than one stock unit, the row ends with the quantity in those units: "(7 crate 6)", "(7 crate 6
and 3 each)", "(less than one crate 6)". The cases and the rest come from the exact factors of the two units, never
from a rounded one. A rest that has no exact decimal in the stock unit is told in the base unit of the category;
when that is not exact either, the words of that unit are left out. A row is never added, only a bracket at the end
of the row, and only when the row still fits the card.
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import CARD_VALUE_MAX, Shown
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.units import company_units, own_units

_ZERO = Decimal(0)


def _exact(value: Fraction) -> Decimal | None:
    """The fraction as a decimal when it has one that ends (only 2 and 5 divide its bottom), else None."""
    bottom, twos, fives = value.denominator, 0, 0
    while bottom % 2 == 0:
        bottom //= 2
        twos += 1
    while bottom % 5 == 0:
        bottom //= 5
        fives += 1
    if bottom != 1:
        return None
    places = max(twos, fives)
    return Decimal(value.numerator * 10 ** places // value.denominator).scaleb(-places)


def _words(stock: dict, quantity: Decimal, other: dict,
           base: dict | None) -> tuple[str, list[str]] | None:
    """The words for one unit and the figures in them, in the order of the words; None when the rest cannot be
    told exactly. The cases are whole, the rest is what is not a whole case."""
    held = Fraction(other["factor"]) / Fraction(stock["factor"])  # stock units in one of this unit, exact
    name = other["name"]
    cases = int(Fraction(quantity) / held)  # the quantity is above zero, so this rounds down
    if cases == 0:
        return f"(less than one {name})", []
    rest = Fraction(quantity) - cases * held
    if rest == 0:
        return f"({cases} {name})", [str(cases)]
    shown, unit = _exact(rest), stock["name"]
    if shown is None and base is not None and base["name"] != stock["name"]:
        shown, unit = _exact(rest * Fraction(stock["factor"]) / Fraction(base["factor"])), base["name"]
    if shown is None:
        return None
    return f"({cases} {name} and {fmt_qty(shown)} {unit})", [str(cases), fmt_qty(shown)]


def with_unit_words(ctx: Ctx, sh: Shown, value: str, item: dict | None, quantity,
                    units: list[dict] | None = None) -> str:
    """The row `value` of a card, ended with the quantity of its item in the item's other units. An item with no
    other unit, a quantity of zero or less, or a row that would be too long for the card gets the row back as it
    was. The figures of the words are recorded in `sh`, after those of the row. `units` are the units of the books
    when the caller has them already."""
    if item is None or not (item.get("purchase_unit") or item.get("sales_unit")):
        return value
    quantity = to_decimal(quantity)
    if quantity <= 0:
        return value
    units = units if units is not None else company_units(ctx)
    stock = next((u for u in units if u["name"] == item["unit"]), None)
    if stock is None:
        return value
    base = next((u for u in units if u["category"] == stock["category"] and u["factor"] == 1), None)
    rows: dict[str, dict] = {}
    for u in units:
        rows.setdefault(u["name"], u)
    others = [rows[u["name"]] for u in own_units(ctx, item, units)
              if Fraction(rows[u["name"]]["factor"]) > Fraction(stock["factor"])]
    parts = [w for w in (_words(stock, quantity, u, base) for u in others) if w is not None]
    if not parts:
        return value
    text = " ".join(words for words, _ in parts)
    if len(value) + 1 + len(text) > CARD_VALUE_MAX:
        return value
    for _, figures in parts:
        for figure in figures:
            sh.quantity(figure)
    return f"{value} {text}"


def books_units(ctx: Ctx, items) -> list[dict] | None:
    """The units of the books, read once for a card, when one of its items has another unit; else None."""
    if any(i is not None and (i.get("purchase_unit") or i.get("sales_unit")) for i in items):
        return company_units(ctx)
    return None
