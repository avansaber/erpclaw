"""The other units of an item on the item row of a sales card: how many whole cases a quantity is, and what is left.

The quantity of a sale line is in the stock unit of the item. When the item also has a buying or a selling unit
that holds more than one stock unit, the row ends with the quantity in those units: "(7 crate 6)", "(7 crate 6
and 3 each)", "(less than one crate 6)". A line said in a unit ends with the count and the price as said: "(7 crate
6 at 15.00)". The words live in core (`units.with_unit_words`), so that every app that sells uses the same ones;
the sales cards call them through these names.
"""

from __future__ import annotations

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Shown
from erpclaw_core.units import LineUnits
from erpclaw_core.units import books_units as _books_units
from erpclaw_core.units import with_unit_words as _with_unit_words


def with_unit_words(ctx: Ctx, sh: Shown, value: str, item: dict | None, quantity,
                    units: list[dict] | None = None, said: LineUnits | None = None, rate=None,
                    currency: str | None = None, amount=None) -> str:
    """The row `value` of a card, ended with the quantity of its item in the item's other units, and for a line said
    in a unit with the count and the price as said (`rate` is the price of one stock unit, `currency` the price's
    when it is not the card's, `amount` the row's amount before any discount: a price worked back from `rate` is
    shown only when the said count times it is that amount). The figures of the words are recorded in `sh`, after
    those of the row."""
    return _with_unit_words(ctx, sh, value, item, quantity, units, said, rate, currency, amount)


def books_units(ctx: Ctx, items, said=()) -> list[dict] | None:
    """The units of the books, read once for a card, when one of its items has another unit or one of its lines was
    said in a unit; else None."""
    return _books_units(ctx, items, said)


# The words of the unit field of a sale line, and of the quantity and the price beside it. They never ask the model
# to work a count or a price out: the engine does that from the unit.
UNIT_FIELD = ("The unit that the quantity and the price are in, as the owner said it, e.g. case. "
              "Leave it out only when the owner named no unit.")
UNIT_FIELD_COUNT = ("The unit that the quantity is in, as the owner said it, e.g. case. "
                    "Leave it out only when the owner named no unit.")
QUANTITY_FIELD = "How many, exactly as the owner said, in the unit of the line."
QUANTITY_BACK_FIELD = "How many come back, exactly as the owner said, in the unit of the line."


def in_stock_units(ctx: Ctx, lines: list, currency: str, *, path: str = "items", priced: bool = True):
    """The lines of a sale input with each line said in a unit put into the item's stock unit, once, where the tool
    reads its input: its quantity in stock units, its price (when one was said and `priced`) for one stock unit, and
    no unit. Every later step reads these lines. Beside them, for each line, what was said (`LineUnits`), or None
    for a line with no unit."""
    from erpclaw_core.common import Refusal
    from erpclaw_core.masters import find_item
    from erpclaw_core.units import line_in_stock_units

    out, said = [], []
    for n, li in enumerate(lines):
        unit = getattr(li, "unit", None)
        if not unit or not unit.strip():
            out.append(li)
            said.append(None)
            continue
        try:
            item = find_item(ctx, li.item)
        except Refusal as refusal:
            refusal.data["field"] = f"{path}.{n}.item"
            raise
        rate = getattr(li, "rate", None) if priced else None
        found = line_in_stock_units(ctx, item, li.quantity, unit, rate, currency, path=f"{path}.{n}")
        update = {"quantity": found.quantity, "unit": None}
        if rate is not None:
            update["rate"] = found.rate
        out.append(li.model_copy(update=update))
        said.append(found)
    return out, said
