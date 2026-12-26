"""Units of measure: the conversion service and the two unit cards.

A company's units are its `uom` rows plus, for each item whose stock-unit
text has no row, a base unit of a category of that same name (factor 1,
rounding 2). Items made after the core-schema revision carry no unit row,
so the cards treat such texts as base units and write the missing rows at
commit; `add_item` itself is unchanged.

Conversions stay inside one category. Factors are exact decimal text of at
most 6 places; a unit's factor and category never change once added. The
service is Python only, never offered to the model.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from pydantic import Field
from sqlalchemy import select

from . import dialect, models as m
from .common import Ctx, Refusal, audit, new_id
from .contracts import Input, Preview, Result, Shown, WriteContract, state_token
from .masters import _match, _same_name, _same_words, find_item



def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed unit card by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


# --- the units of the books ------------------------------------------------------------------------


def _company_units(ctx: Ctx) -> list[dict]:
    """Every unit of the company: its `uom` rows, then one base unit for each
    item stock-unit text with no row (factor 1, rounding 2, its own category)."""
    rows = ctx.conn.execute(select(m.uom).where(
        m.uom.c.company_id == ctx.company_id)).mappings()
    units = [{"id": r["id"], "name": r["name"], "category": r["category"],
              "factor": Decimal(r["factor"]), "rounding": r["rounding"], "virtual": False} for r in rows]
    have = {u["name"] for u in units}
    texts = sorted({t for (t,) in ctx.conn.execute(select(m.item.c.unit).where(
        m.item.c.company_id == ctx.company_id).distinct())})
    for text in texts:
        if text not in have:
            units.append({"id": None, "name": text, "category": text,
                          "factor": Decimal(1), "rounding": 2, "virtual": True})
            have.add(text)
    return units


def _base_of(units: list[dict], category: str) -> dict | None:
    """The base unit of a category (factor 1), or None when it has none."""
    bases = sorted((u for u in units if u["category"] == category and u["factor"] == 1),
                   key=lambda u: u["name"])
    return bases[0] if bases else None


def _category_names(units: list[dict], category: str) -> list[str]:
    """The names of a category's units, sorted, as refusal choices."""
    return sorted(u["name"] for u in units if u["category"] == category)


def _show_factor(value: Decimal) -> str:
    """A factor as canonical text: plain decimal notation, no exponent, no trailing zeros."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _cap(name: str) -> str:
    """A name at the start of a sentence."""
    return name[:1].upper() + name[1:]


def _choices(names: list[str]) -> list[dict]:
    return [{"label": n, "ref": n} for n in names]


def _parse_factor(text: str) -> Decimal:
    """Exact decimal text above zero with at most 6 places, else `bad_factor`."""
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError, AttributeError):
        raise Refusal("A factor is above zero, with at most 6 decimals.", "bad_factor",
                      field="factor") from None
    if not value.is_finite() or value <= 0 or -value.as_tuple().exponent > 6:
        raise Refusal("A factor is above zero, with at most 6 decimals.", "bad_factor",
                      field="factor")
    if len(format(value, "f")) > 40:  # the column holds 40 characters: refuse, never crash at commit
        raise Refusal("A factor is above zero, with at most 6 decimals.", "bad_factor",
                      field="factor")
    return value


def _backfill(ctx: Ctx, units: list[dict]) -> None:
    """Write rows for relied-upon units that have none: insert, on conflict do nothing."""
    for unit in units:
        if not unit["virtual"]:
            continue
        ctx.conn.execute(dialect.insert_on_conflict_do_nothing(
            ctx, m.uom, constraint="uq_uom_name").values(
            id=new_id(), company_id=ctx.company_id, name=unit["name"], category=unit["category"],
            factor="1", rounding=2))


def _quantize_half_up(exact: Fraction, places: int) -> Decimal:
    """An exact fraction at `places` decimal places, half up (away from zero on a half)."""
    sign = -1 if exact < 0 else 1
    scaled = abs(exact) * (10 ** places)
    whole, rest = divmod(scaled.numerator, scaled.denominator)
    if rest * 2 >= scaled.denominator:
        whole += 1
    return (Decimal(-whole) if sign < 0 else Decimal(whole)).scaleb(-places)


def _exact_decimal(value, what: str) -> Decimal:
    """An exact decimal argument of the service; integers convert, anything else is a programming error."""
    if isinstance(value, bool):
        raise ValueError(f"{what} needs an exact decimal value")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        return value
    raise ValueError(f"{what} needs an exact decimal value")


# --- the conversion service ------------------------------------------------------------------------


@dataclass(frozen=True)
class Converted:
    """A quantity converted into an item's stock unit: the stock quantity (4 places), the stock unit, and the
    factor used (unit factor over stock factor, 6 places, for a card only)."""
    stock_quantity: Decimal
    stock_unit: str
    factor: Decimal


def stock_quantity(ctx: Ctx, item: dict, quantity: Decimal, unit: str) -> Converted:
    """Convert `quantity` of `unit` into the item's stock unit, inside its category.

    Stock quantity = round(quantity x unit factor / stock factor, 4 places, half up), from the exact
    fraction. A result of zero is refused (`uom_rounds_to_zero`). The money of a line never changes: the
    caller keeps quantity x rate in the line's own unit; only the stock quantity converts.
    """
    quantity = _exact_decimal(quantity, "stock_quantity")
    units = _company_units(ctx)
    stock = next((u for u in units if u["name"] == item["unit"]), None)
    if stock is None:  # the item is not one of these books
        raise ValueError("stock_quantity needs an item of these books")
    try:
        found = _full_name_match(units, unit)
        if found is None:
            found = _own_match(units, stock, item, unit)
        if found is None:
            found = _match(units, unit, "unit", plural=True)
    except Refusal as refusal:
        if refusal.code != "unit_unknown":
            raise
        names = _category_names(units, stock["category"])
        raise Refusal(refusal.message, refusal.code, options=names, field="unit",
                      choices=_choices(names)) from None
    if found["category"] != stock["category"]:
        names = _category_names(units, stock["category"])
        raise Refusal(f"{_cap(found['name'])} is a {found['category']} unit. "
                      f"{_cap(stock['name'])} is the stock unit: both must share a category.",
                      "unit_wrong_category", options=names, field="unit", choices=_choices(names))
    exact = Fraction(quantity) * Fraction(found["factor"]) / Fraction(stock["factor"])
    rounded = _quantize_half_up(exact, 4)
    if rounded == 0:
        raise Refusal(f"{format(quantity, 'f')} {found['name']} is 0 {stock['name']} at 4 places, "
                      "so nothing would move.", "uom_rounds_to_zero")
    factor = _quantize_half_up(Fraction(found["factor"]) / Fraction(stock["factor"]), 6)
    return Converted(rounded, stock["name"], factor)


def _own_rows(units: list[dict], stock: dict, item: dict) -> list[dict]:
    """The unit rows of the item itself: its stock unit, then its buying and its selling unit, each once."""
    rows = [stock]
    for name in (item.get("purchase_unit"), item.get("sales_unit")):
        found = next((u for u in units if u["name"] == name), None) if name else None
        if found is not None and all(found["name"] != r["name"] for r in rows):
            rows.append(found)
    return rows


def _full_name_match(units: list[dict], said: str) -> dict | None:
    """The one unit of the books whose name is the said name, or the same words in the same order. The full name of
    a unit lands as it always did, before the units of the item are looked at."""
    for row in units:
        if row["name"] == said:
            return row
    named = [u for u in units if _same_words(said, u["name"], True)]
    return named[0] if len(named) == 1 else None


def _own_match(units: list[dict], stock: dict, item: dict, said: str) -> dict | None:
    """The unit the person said among the units of this item alone (stock, buying, selling). One match lands.
    Two ask, with these two only. None, or only a similar name, is None: the caller then looks among all units."""
    try:
        return _match(_own_rows(units, stock, item), said, "unit", plural=True)
    except Refusal as refusal:
        if refusal.code == "unit_unknown" or refusal.data.get("similar"):
            return None
        raise


def own_units(ctx: Ctx, item: dict, units: list[dict] | None = None) -> list[dict]:
    """The buying and the selling unit of the item, without its stock unit, each once: its name and how many
    stock units one of it holds (`per`, exact, at most 6 places). A unit that is not of the stock unit's category
    is left out. An item with no other unit gives an empty list."""
    units = units if units is not None else _company_units(ctx)
    stock = next((u for u in units if u["name"] == item["unit"]), None)
    if stock is None:
        return []
    out = []
    for row in _own_rows(units, stock, item)[1:]:
        if row["category"] != stock["category"]:
            continue
        per = _quantize_half_up(Fraction(row["factor"]) / Fraction(stock["factor"]), 6)
        out.append({"name": row["name"], "per": per})
    return out


def own_units_words(ctx: Ctx, item: dict, units: list[dict] | None = None) -> str:
    """The other units of an item as a read shows them after its price: " (case 12 = 12 each)", one bracket
    for each unit; empty for an item with none."""
    return "".join(f" ({u['name']} = {_show_factor(u['per'])} {item['unit']})"
                   for u in own_units(ctx, item, units))


def unit_cost(value: Decimal, stock_quantity: Decimal) -> Decimal:
    """The cost of one stock unit: value / stock quantity at 6 places, half up, from the exact fraction."""
    value = _exact_decimal(value, "unit_cost")
    stock_quantity = _exact_decimal(stock_quantity, "unit_cost")
    if stock_quantity == 0:
        raise ValueError("unit_cost needs a stock quantity that is not zero")
    return _quantize_half_up(Fraction(value) / Fraction(stock_quantity), 6)


def default_unit(item: dict, use: str) -> str:
    """The item's buying unit for `buy`, its selling unit for `sell`, else its stock unit (a null buying or
    selling unit means the stock unit)."""
    if use == "buy":
        return item.get("purchase_unit") or item["unit"]
    if use == "sell":
        return item.get("sales_unit") or item["unit"]
    return item["unit"]


# --- add_unit ------------------------------------------------------------------------------------------------


class AddUnit(Input):
    name: str = Field(min_length=1, max_length=20, description="Unit name, e.g. box.")
    category: str = Field(min_length=1, max_length=20,
                          description="Category, e.g. count. Conversions stay inside one category.")
    factor: str = Field(min_length=1, max_length=40,
                        description="Base units of the category in one of this unit, as exact text, e.g. 1000. "
                                    "1 for the base unit.")
    rounding: int | None = Field(default=None, ge=0, le=4,
                                 description="Display places, 0 to 4. Default 2.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding a unit posts nothing, so it takes no date."""
        return True


def _add_unit_plan(ctx: Ctx, inp: AddUnit) -> dict:
    """Resolve the typed name and category against the company's units. An unknown name is the new unit; an
    unknown category is a new one, whose first unit is its base. A name that exists (compared as item names
    are: stored, then normalised with plurals) is `unit_exists` with the same category and factor, else
    `category_locked`: a unit never changes. A merely fuzzy fit never blocks an add (Millimeter joins
    Kilometer); several same-named units refuse against the stored one, else the first by name."""
    factor = _parse_factor(inp.factor)
    units = _company_units(ctx)
    sames = [u for u in units if u["name"] == inp.name or _same_name(inp.name, u["name"], True)]
    found = None
    if sames:
        exact = [u for u in sames if u["name"] == inp.name]
        found = exact[0] if exact else sorted(sames, key=lambda u: u["name"])[0]
    try:
        category = _match(sorted(({"name": c} for c in {u["category"] for u in units}),
                                 key=lambda r: r["name"]),
                          inp.category, "category", plural=True)["name"]
        new_category = False
    except Refusal as refusal:
        if refusal.code != "category_unknown":
            raise
        category, new_category = inp.category, True
    if found is not None:
        base = _base_of(units, found["category"]) or found
        shown = f"1 {found['name']} = {_show_factor(found['factor'])} {base['name']}"
        if found["category"] == category and found["factor"] == factor:
            raise Refusal(f"{_cap(found['name'])} is already a unit: {shown}.", "unit_exists")
        raise Refusal(f"{_cap(found['name'])} is already a unit: {shown}. "
                      "A unit never changes; add one with a new name.", "category_locked")
    if new_category:
        if factor != 1:
            cats = sorted({u["category"] for u in units})
            raise Refusal(f"{_cap(category)} is a new category, so its first unit is its base, with factor 1.",
                          "bad_factor", options=cats, field="category", choices=_choices(cats))
        return {"category": category, "new_category": True, "base": inp.name, "backfill": None,
                "factor": _show_factor(factor)}
    base = _base_of(units, category)
    if factor == 1 and base is not None:
        raise Refusal(f"{_cap(base['name'])} is already the base unit of {category}.", "bad_factor",
                      field="factor")
    return {"category": category, "new_category": False,
            "base": base["name"] if base is not None else inp.name,
            "backfill": base if base is not None and base["virtual"] else None,
            "factor": _show_factor(factor)}


def preview_add_unit(ctx: Ctx, inp: AddUnit) -> Preview:
    from .core_contracts import NOTHING_POSTED

    plan = _add_unit_plan(ctx, inp)
    rounding = inp.rounding if inp.rounding is not None else 2
    category = plan["category"] + (" (new)" if plan["new_category"] else "")
    conversion = f"1 {inp.name} = {plan['factor']} {plan['base']}"
    sh = Shown(ctx.currency)
    sh.title("Add a unit")
    sh.line("Unit", inp.name)
    sh.line("Category", category)
    sh.line("Conversion", conversion)
    sh.line("Rounding", f"{rounding} place{'s' if rounding != 1 else ''}")
    if inp.rounding is None:
        sh.filled("rounding", "2", "standard",
                  "2: you did not send rounding, and the standard value is 2.")
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), state_token(inp.name, category, conversion, rounding))


def commit_add_unit(ctx: Ctx, inp: AddUnit, key: str) -> Result:
    plan = _add_unit_plan(ctx, inp)
    if plan["backfill"] is not None:
        _backfill(ctx, [plan["backfill"]])
    rounding = inp.rounding if inp.rounding is not None else 2
    uid = new_id()
    ctx.conn.execute(m.uom.insert().values(
        id=uid, company_id=ctx.company_id, name=inp.name, category=plan["category"],
        factor=plan["factor"], rounding=rounding))
    audit(ctx, "add_unit", "uom", uid, detail={"name": inp.name, "category": plan["category"],
                                              "factor": plan["factor"], "rounding": rounding})
    return Result(f"Added the unit {inp.name}: 1 {inp.name} = {plan['factor']} {plan['base']}.",
                  {"name": inp.name, "category": plan["category"], "factor": plan["factor"],
                   "rounding": rounding})


def read_set_add_unit(ctx: Ctx, inp: AddUnit) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


ADD_UNIT = WriteContract(
    "add_unit", "core", "write",
    "Add a unit of measure with its factor to the base unit of its category.",
    AddUnit, preview=preview_add_unit, commit=commit_add_unit,
    find_by_operation_key=_committed, read_set=read_set_add_unit,
    plain="add units", planned_name="adding a unit", moves_money=False,
    no_date_reason={"en": "adding a unit posts nothing."}, policy_class="routine")


# --- set_item_units ------------------------------------------------------------------------------------------


class SetItemUnits(Input):
    item: str = Field(min_length=1, max_length=200, description="The name of the item.")
    purchase_unit: str | None = Field(default=None, min_length=1, max_length=20,
                                      description="Buying unit. Leave out to keep it.")
    sales_unit: str | None = Field(default=None, min_length=1, max_length=20,
                                   description="Selling unit. Leave out to keep it.")
    unit: str | None = Field(default=None, min_length=1, max_length=20,
                             description="Stock unit, only for an item not kept in stock.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting the units of an item posts nothing, so it takes no date."""
        return True


def _find_unit(units: list[dict], said: str, field: str, category: str) -> dict:
    """The unit typed for a field, with the item's category units as choices when unknown."""
    try:
        return _match(units, said, "unit", plural=True)
    except Refusal as refusal:
        if refusal.code != "unit_unknown":
            raise
        names = _category_names(units, category)
        raise Refusal(refusal.message, refusal.code, options=names, field=field,
                      choices=_choices(names)) from None


def _set_item_units_plan(ctx: Ctx, inp: SetItemUnits) -> dict:
    """Resolve the sent units against the company's units. A field left out keeps its value; the stock unit's
    own name for a buying or selling unit stores null. After the change each buying and selling unit shares
    the stock unit's category. The stock unit of an item kept in stock never changes."""
    from .core_contracts import say

    row = find_item(ctx, inp.item)
    units = _company_units(ctx)
    stock = next((u for u in units if u["name"] == row["unit"]), None)
    if stock is None:  # the item is not one of these books
        raise ValueError("set_item_units needs an item of these books")
    if inp.unit is None:
        new_stock = stock
    else:
        new_stock = _find_unit(units, inp.unit, "unit", stock["category"])
        if new_stock["name"] != row["unit"] and row["kind"] == "stock":
            raise Refusal(f"{row['name']} is kept in stock, so its stock unit stays {row['unit']}. "
                          "Its buying and selling units can change.", "unit_change_after_stock",
                          field="unit")
    settled = {}
    for field in ("purchase_unit", "sales_unit"):
        said = getattr(inp, field)
        if said is None:
            settled[field] = None
            continue
        found = _find_unit(units, said, field, new_stock["category"])
        if found["category"] != new_stock["category"]:
            names = _category_names(units, new_stock["category"])
            raise Refusal(f"{_cap(found['name'])} is a {found['category']} unit. "
                          f"{_cap(new_stock['name'])} is the stock unit: both must share a category.",
                          "unit_wrong_category", options=names, field=field, choices=_choices(names))
        settled[field] = found
    new_unit = new_stock["name"]
    new_purchase = row.get("purchase_unit") if inp.purchase_unit is None else (
        None if settled["purchase_unit"]["name"] == new_unit else settled["purchase_unit"]["name"])
    new_sales = row.get("sales_unit") if inp.sales_unit is None else (
        None if settled["sales_unit"]["name"] == new_unit else settled["sales_unit"]["name"])
    if (new_unit == row["unit"] and new_purchase == row.get("purchase_unit")
            and new_sales == row.get("sales_unit")):
        raise Refusal(say("change_missing"), "change_missing")
    base = _base_of(units, new_stock["category"]) or new_stock

    def _line(old_name, new_name, effective):
        return (old_name, new_name, f"1 {new_name} = {_show_factor(effective['factor'])} {base['name']}")

    old_stock = row["unit"]
    lines = {}
    if inp.purchase_unit is not None:
        old = row.get("purchase_unit") or old_stock
        new = new_purchase or new_unit
        effective = settled["purchase_unit"] if settled["purchase_unit"]["name"] == new else new_stock
        lines["purchase_unit"] = _line(old, new, effective)
    if inp.sales_unit is not None:
        old = row.get("sales_unit") or old_stock
        new = new_sales or new_unit
        effective = settled["sales_unit"] if settled["sales_unit"]["name"] == new else new_stock
        lines["sales_unit"] = _line(old, new, effective)
    if inp.unit is not None:
        lines["unit"] = _line(old_stock, new_unit, new_stock)
    relied = [new_stock]
    for unit in (settled["purchase_unit"], settled["sales_unit"]):
        if unit is not None and all(u["name"] != unit["name"] for u in relied):
            relied.append(unit)
    return {"row": row, "units": units, "lines": lines, "relied": relied, "new_unit": new_unit,
            "new_purchase": new_purchase, "new_sales": new_sales}


def preview_set_item_units(ctx: Ctx, inp: SetItemUnits) -> Preview:
    from .core_contracts import NOTHING_POSTED

    plan = _set_item_units_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Set the units of an item")
    sh.line("Item", plan["row"]["name"])
    token_parts = [plan["row"]["id"]]
    for label, field in (("Buying unit", "purchase_unit"), ("Selling unit", "sales_unit"),
                         ("Stock unit", "unit")):
        if field not in plan["lines"]:
            continue
        old, new, conversion = plan["lines"][field]
        sh.line(label, f"{old} → {new} ({conversion})")
        token_parts.extend((label, old, new, conversion))
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), state_token(*token_parts))


def commit_set_item_units(ctx: Ctx, inp: SetItemUnits, key: str) -> Result:
    plan = _set_item_units_plan(ctx, inp)
    _backfill(ctx, plan["relied"])
    ctx.conn.execute(m.item.update().where(m.item.c.company_id == ctx.company_id,
                                          m.item.c.id == plan["row"]["id"]).values(
        unit=plan["new_unit"], purchase_unit=plan["new_purchase"], sales_unit=plan["new_sales"]))
    audit(ctx, "set_item_units", "item", plan["row"]["id"],
          detail={"unit": plan["new_unit"], "purchase_unit": plan["new_purchase"],
                  "sales_unit": plan["new_sales"]})
    return Result(f"Set the units of {plan['row']['name']}.",
                  {"item": plan["row"]["name"], "unit": plan["new_unit"],
                   "purchase_unit": plan["new_purchase"], "sales_unit": plan["new_sales"]})


def read_set_set_item_units(ctx: Ctx, inp: SetItemUnits) -> list[tuple[str, str]]:
    return [("company", ctx.company_id), ("item", find_item(ctx, inp.item)["id"])]


SET_ITEM_UNITS = WriteContract(
    "set_item_units", "core", "write",
    "Set the stock, buying and selling units of an item.",
    SetItemUnits, preview=preview_set_item_units, commit=commit_set_item_units,
    find_by_operation_key=_committed, read_set=read_set_set_item_units,
    plain="set item units", planned_name="setting the units of an item", moves_money=False,
    no_date_reason={"en": "setting the units of an item posts nothing."}, policy_class="routine")


company_units = _company_units
