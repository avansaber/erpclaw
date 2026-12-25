"""Reorder levels and proposals: when stock runs low, what to order, and the daily reminder.

A reorder level names the point at which an item in one warehouse needs reordering and how much to
order then, with an optional maximum, order multiple, demand window and preferred supplier. The read
lists the levels at or under their point with what is available and what to order; the daily line
counts them for the shared run. A read proposes and the run only reminds: no order is made here.

Stock is reached only through its declared services: the free figure, the past outflow, the
warehouse list, and the receipt warehouse. The open inflow comes from the order follow read's
`open_lines`: each line counts in its stored warehouse, or where the receipt warehouse puts it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, localcontext
import datetime as dt
import hashlib
import json
import re
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import dialect, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (Contract, Input, Preview, Result, Service, ServiceModel, Shown,
                                    WriteContract)
from erpclaw_core.declarations import AreaDecl, DueWork, ToolPlace
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from . import order_tables as ot
from . import reorder_tables as rt
from .follow import FINAL, open_lines

NAME = "set_reorder_level"
READ_NAME = "list_reorder_proposals"
DUE_NAME = "reorder_due_work"

ZERO = Decimal(0)
_FIGURE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]+)?$")
_WHOLE = re.compile(r"^[0-9]+$")


def _plain(value, field: str, *, zero: str) -> Decimal:
    """An exact quantity written plainly (digits, an optional point and decimals), of at most fourteen whole
    digits and four places. Anything else is refused with the field and the value; a zero follows `zero`:
    "ok" keeps it, "quantity" asks for a reorder quantity, "more" refuses it as too low."""
    shown = value if isinstance(value, str) else repr(value)

    def refuse(why: str) -> Refusal:
        return Refusal(f"The {field} {shown} {why}.", "bad_amount", field=field, value=shown)

    if isinstance(value, bool) or isinstance(value, float):
        raise refuse("is not an exact quantity")
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise refuse("is not a number")
        text = format(value, "f")
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise refuse("is not an exact quantity")
    match = _FIGURE.match(text)
    if match is None:
        raise refuse("is not a plain number of zero or more")
    whole, frac = match.group(1), (match.group(2) or "")[1:]
    if len(whole) > 14:
        raise refuse("has more than 14 whole digits")
    if len(frac) > 4:
        raise refuse("has more than 4 decimal places")
    qty = Decimal(f"{whole}.{frac}" if frac else whole)
    if qty == 0 and zero == "quantity":
        raise Refusal("Please set a reorder quantity.", "reorder_no_quantity", field=field)
    if qty == 0 and zero == "more":
        raise refuse("must be more than zero")
    return qty


def _level_in(value):
    return _plain(value, "level", zero="ok")


def _quantity_in(value):
    return _plain(value, "quantity", zero="quantity")


def _maximum_in(value):
    return None if value is None else _plain(value, "maximum", zero="ok")


def _multiple_in(value):
    return None if value is None else _plain(value, "multiple", zero="more")


def _whole_number(value, field: str, words: str, code: str, low: int, high: int | None) -> int | None:
    """A whole number as sent (an integer or a digit string), in range, or the refusal naming it."""
    if value is None:
        return None
    shown = value if isinstance(value, str) else repr(value)

    def refuse() -> Refusal:
        return Refusal(f"The {field} {shown} {words}.", code, field=field, value=shown)

    if isinstance(value, bool) or isinstance(value, float):
        raise refuse()
    if isinstance(value, int):
        number = value
    elif isinstance(value, Decimal) and value == int(value):
        number = int(value)
    elif isinstance(value, str) and _WHOLE.match(value.strip()):
        number = int(value.strip())
    else:
        raise refuse()
    if number < low or (high is not None and number > high):
        raise refuse()
    return number


def _days_in(value):
    return _whole_number(value, "demand window", "is not a whole number of days from 1 to 366",
                         "bad_period", 1, 366)


def _factor_in(value):
    return _whole_number(value, "factor", "is not a whole percent above zero", "bad_amount", 1, None)


Quantity = Annotated[Decimal, WithJsonSchema({"type": "string"})]


class SetReorderLevel(Input):
    item: str = Field(min_length=1, max_length=200,
                      description="The item name exactly as said.")
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="The warehouse only if named; otherwise the default warehouse.")
    level: Annotated[Quantity, BeforeValidator(_level_in)] = Field(
        description="Reorder when this many or fewer are left, as exact decimal text.")
    quantity: Annotated[Quantity, BeforeValidator(_quantity_in)] = Field(
        description="How many to order, as exact decimal text.")
    maximum: Annotated[Quantity, BeforeValidator(_maximum_in)] | None = Field(
        default=None, description="Order up to this many, as exact decimal text; leave out for no maximum.")
    multiple: Annotated[Quantity, BeforeValidator(_multiple_in)] | None = Field(
        default=None, description="Order in multiples of this many; leave out for any quantity.")
    demand_period: Annotated[int | None, BeforeValidator(_days_in)] = Field(
        default=None, description="Whole days of past sales the daily demand counts; leave out for no demand figures.")
    demand_factor: Annotated[int, BeforeValidator(_factor_in)] = Field(
        default=100, description="Demand as a percent of past sales, e.g. 100; leave out for 100.")
    supplier: str | None = Field(default=None, min_length=1, max_length=200,
                                 description="The preferred supplier name, only if named.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ListReorderProposals(Input):
    """No fields: every level at or under its point, as the books stand."""


def _lookup_warehouses(ctx: Ctx) -> list[dict]:
    """Every warehouse of the books, through stock's warehouse list."""
    return call_service(ctx, "purchases", "stock.list_warehouses", {}).get("warehouses", [])


def _resolve_warehouse(ctx: Ctx, rows: list[dict], said: str | None) -> tuple[dict, bool]:
    """The named warehouse, or the default when none was named, with whether it was filled in."""
    if said is not None:
        want = masters.normalise_name(said)
        hits = [w for w in rows if masters.normalise_name(w["name"]) == want]
        if len(hits) == 1:
            return hits[0], False
        exact = [w for w in rows if w["name"] == said]
        if len(exact) == 1:
            return exact[0], False
        labels = [w["name"] for w in rows]
        asked = "; ".join(labels) if labels else "no warehouses"
        raise Refusal(f"There is no warehouse called '{said}'. Which one: {asked}?", "warehouse_unknown",
                      options=labels, field="warehouse",
                      choices=[{"label": name, "ref": name} for name in labels])
    default = next((w for w in rows if w["company_default"]), None)
    if default is not None:
        return default, True
    if not rows:
        raise Refusal("These books have no warehouses; add one before setting a reorder level.",
                      "warehouse_unknown", field="warehouse")
    if len(rows) == 1:
        return rows[0], True
    labels = [w["name"] for w in rows]
    raise Refusal(f"Which warehouse holds the reorder level: {'; '.join(labels)}?", "warehouse_unknown",
                  options=labels, field="warehouse",
                  choices=[{"label": name, "ref": name} for name in labels])


@dataclass(frozen=True)
class ReorderPlan:
    item: dict
    warehouse: dict
    level: Decimal
    quantity: Decimal
    maximum: Decimal | None
    multiple: Decimal | None
    days: int | None
    factor: int
    supplier: dict | None
    filled_warehouse: bool
    read_set: list[tuple[str, str]]


def plan_set(ctx: Ctx, inp: SetReorderLevel) -> ReorderPlan:
    """Check and resolve the whole level without writing: the stock item, the warehouse, the figures against
    each other, then the supplier and the duplicate. The quantities parsed on the way in."""
    item = masters.find_item(ctx, inp.item)
    if item["kind"] != "stock":
        raise Refusal(f"{item['name']} is a service item, so it cannot have a reorder level.", "item_not_stock")
    warehouse, filled = _resolve_warehouse(ctx, _lookup_warehouses(ctx), inp.warehouse)
    if inp.maximum is not None and inp.maximum < inp.level:
        raise Refusal(f"The maximum {fmt_qty(inp.maximum)} is under the level {fmt_qty(inp.level)}; "
                      "the maximum must be at or above the level.", "reorder_max_under_min",
                      field="maximum", maximum=fmt_qty(inp.maximum), level=fmt_qty(inp.level))
    supplier = None
    if inp.supplier is not None:
        supplier = masters.find_supplier(ctx, inp.supplier)
    dupe = ctx.conn.execute(select(rt.purchase_reorder_level.c.id).where(
        rt.purchase_reorder_level.c.company_id == ctx.company_id,
        rt.purchase_reorder_level.c.item_id == item["id"],
        rt.purchase_reorder_level.c.warehouse_id == warehouse["warehouse"])).first()
    if dupe is not None:
        raise Refusal(f"A reorder level for {item['name']} in {warehouse['name']} already exists.",
                      "reorder_duplicate", item=item["name"], warehouse=warehouse["name"])
    rows = {("company", ctx.company_id), ("item", item["id"]), ("stock_warehouse", warehouse["warehouse"])}
    if supplier is not None:
        rows.add(("party", supplier["id"]))
    return ReorderPlan(item, warehouse, inp.level, inp.quantity, inp.maximum, inp.multiple,
                       inp.demand_period, inp.demand_factor, supplier, filled, sorted(rows))


def preview_set(ctx: Ctx, inp: SetReorderLevel) -> Preview:
    plan = plan_set(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Set a reorder level")
    sh.line("Item", plan.item["name"])
    sh.line("Warehouse", plan.warehouse["name"])
    if plan.supplier is not None:
        sh.line("Supplier", plan.supplier["name"])
    unit = plan.item["unit"]
    sh.line("Level", f"{sh.quantity(fmt_qty(plan.level))} {unit}")
    sh.line("Quantity", f"{sh.quantity(fmt_qty(plan.quantity))} {unit}")
    if plan.maximum is not None:
        sh.line("Maximum", f"{sh.quantity(fmt_qty(plan.maximum))} {unit}")
    if plan.multiple is not None:
        sh.line("Multiple", f"{sh.quantity(fmt_qty(plan.multiple))} {unit}")
    if plan.days is not None:
        sh.line("Demand window", f"{sh.quantity(plan.days)} days")
    sh.line("Factor", f"{sh.quantity(plan.factor)}%")
    sh.book("Nothing is posted.")
    if plan.filled_warehouse:
        sh.filled("warehouse", plan.warehouse["name"], "default",
                  f"{plan.warehouse['name']}: you did not name a warehouse, so the default warehouse is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps(
        {"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def read_set_level(ctx: Ctx, inp: SetReorderLevel) -> list[tuple[str, str]]:
    return plan_set(ctx, inp).read_set


def commit_set(ctx: Ctx, inp: SetReorderLevel, key: str) -> Result:
    plan = plan_set(ctx, inp)
    lid = new_id()
    try:
        with ctx.conn.begin_nested():
            ctx.conn.execute(rt.purchase_reorder_level.insert().values(
                id=lid, company_id=ctx.company_id, item_id=plan.item["id"],
                warehouse_id=plan.warehouse["warehouse"], level=fmt_qty(plan.level),
                reorder_qty=fmt_qty(plan.quantity),
                max_qty=fmt_qty(plan.maximum) if plan.maximum is not None else None,
                multiple=fmt_qty(plan.multiple) if plan.multiple is not None else None,
                demand_days=plan.days, demand_factor=plan.factor,
                supplier_id=plan.supplier["id"] if plan.supplier is not None else None,
                operation_key=key, created_by=ctx.actor, created_at=now()))
    except IntegrityError:  # set concurrently: the second card says so
        raise Refusal(f"A reorder level for {plan.item['name']} in {plan.warehouse['name']} already exists.",
                      "reorder_duplicate", item=plan.item["name"],
                      warehouse=plan.warehouse["name"]) from None
    audit(ctx, NAME, "purchase_reorder_level", lid,
          detail={"item": plan.item["name"], "warehouse": plan.warehouse["name"]})
    return Result(f"Set the reorder level for {plan.item['name']} in {plan.warehouse['name']}: "
                  f"order {fmt_qty(plan.quantity)} when {fmt_qty(plan.level)} or fewer are left.",
                  {"item": plan.item["name"], "warehouse": plan.warehouse["name"]}, [], [])


def _free_of(ctx: Ctx, item_id: str, warehouse_id: str) -> tuple[Decimal, list]:
    """The pair's free figure and the read rows it came from, through stock's free service."""
    out = call_service(ctx, "purchases", "stock.free_quantity",
                       {"item": item_id, "warehouse": warehouse_id})
    rows = [(str(table), str(key)) for table, key in out.get("read_set", [])]
    return to_decimal(out["warehouses"][0]["free"]), rows


def _moved_out(ctx: Ctx, item_id: str, since: date) -> Decimal:
    """The item's outflow since the date, through stock's outflow read."""
    out = call_service(ctx, "purchases", "stock.stock_outflow",
                       {"item": item_id, "since": since.isoformat()})
    return to_decimal(out["out_qty"])


def _round_up(need: Decimal, multiple: Decimal) -> Decimal:
    """The need rounded up to the multiple."""
    with localcontext() as context:
        context.prec = max(60, len(need.as_tuple().digits) + abs(need.as_tuple().exponent) + 40)
        units = (need / multiple).to_integral_value(rounding=ROUND_CEILING)
        return units * multiple


def _receipt_warehouse_of(ctx: Ctx, item_id: str, cache: dict[str, str | None]) -> str | None:
    """The item's receipt warehouse id, asked once per item in one read: where a line that names
    no warehouse counts."""
    if item_id not in cache:
        out = call_service(ctx, "purchases", "stock.receipt_warehouse", {"item": item_id})
        cache[item_id] = out.get("warehouse")
    return cache[item_id]


def _inflow_rows(ctx: Ctx, item_id: str, lines: list[dict]) -> list[tuple[str, str]]:
    """The order, receipt and return rows behind one item's counted open quantities. They are picked by the item,
    not by one parameter for each open line."""
    if not lines:
        return []
    order, line = ot.purchase_order, ot.purchase_order_line
    receipt, part, returned = ot.purchase_receipt, ot.purchase_receipt_line, ot.purchase_return_line
    refs = {(row["order"], row["line"]) for row in lines}
    item_lines = select(line.c.id).where(line.c.company_id == ctx.company_id, line.c.item_id == item_id)
    inputs = [(row[0], row[1]) for row in ctx.conn.execute(select(
        order.c.id, line.c.id, order.c.number, line.c.line_no).join(
        line, (line.c.company_id == order.c.company_id) & (line.c.order_id == order.c.id)).where(
        order.c.company_id == ctx.company_id, line.c.item_id == item_id,
        order.c.status.notin_(FINAL))).all() if (row[2], row[3]) in refs]
    read = [(order.name, number) for number, _ in inputs] + [(line.name, key) for _, key in inputs]
    counted = {key for _, key in inputs}
    receipts = [(row[0], row[1]) for row in ctx.conn.execute(select(
        part.c.receipt_id, part.c.id, part.c.order_line_id).where(
        part.c.company_id == ctx.company_id, part.c.order_line_id.in_(item_lines))).all() if row[2] in counted]
    read.extend((receipt.name, key) for key, _ in receipts)
    read.extend((part.name, key) for _, key in receipts)
    if receipts:
        received = {key for _, key in receipts}
        read.extend((returned.name, key) for key, receipt_line_id in ctx.conn.execute(select(
            returned.c.id, returned.c.receipt_line_id).where(
            returned.c.company_id == ctx.company_id, returned.c.receipt_line_id.in_(
                select(part.c.id).where(part.c.company_id == ctx.company_id,
                                        part.c.order_line_id.in_(item_lines))))).all()
            if receipt_line_id in received)
    return read


def items_of_proposals(ctx: Ctx, item_ids) -> dict[str, dict]:
    """The items of the proposals: those with a reorder level by a subquery, the others (wanted by component
    demand alone) in parts."""
    wanted = set(item_ids)
    level = rt.purchase_reorder_level
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(
            select(level.c.item_id).where(level.c.company_id == ctx.company_id)))).mappings()
        if r["id"] in wanted}
    missing = sorted(wanted - items.keys())
    if missing:
        for named in dialect.id_filters(ctx.conn, m.item.c.id, missing):
            items.update((r["id"], dict(r)) for r in ctx.conn.execute(select(m.item).where(
                m.item.c.company_id == ctx.company_id, named)).mappings())
    return items


def _suppliers_of_proposals(ctx: Ctx, supplier_ids: set[str]) -> dict[str, str]:
    """The names of the suppliers of the levels read: those a level still names by a subquery, the others (a level
    given another supplier since it was read) in parts."""
    level = rt.purchase_reorder_level
    names = dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id.in_(
            select(level.c.supplier_id).where(level.c.company_id == ctx.company_id)))).all())
    missing = sorted(supplier_ids - names.keys())
    if missing:
        for named in dialect.id_filters(ctx.conn, m.party.c.id, missing):
            names.update(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
                m.party.c.company_id == ctx.company_id, named)).all())
    return names


def _quarantine(ctx: Ctx, item: str, warehouse: str, bins_by_warehouse: dict) -> tuple[Decimal, list]:
    if warehouse not in bins_by_warehouse:
        found = call_service(ctx, "purchases", "stock.warehouse_bins", {"warehouse": warehouse})
        bins_by_warehouse[warehouse] = {row["bin"] for row in found["bins"] if row["kind"] == "quarantine"}
    stock = call_service(ctx, "purchases", "stock.bin_quantities", {"item": item, "warehouse": warehouse})
    bins = bins_by_warehouse[warehouse]
    return (sum((to_decimal(row["qty"]) for row in stock["bins"] if row["bin"] in bins), ZERO),
            [tuple(row) for row in stock["read_set"]])


def _component_demand(ctx: Ctx, as_of: date) -> tuple[dict, list]:
    try:
        found = call_service(ctx, "purchases", "manufacturing.component_demand", {"as_of": as_of.isoformat()})
    except Refusal as exc:
        if exc.code == "plugin_not_enabled" and exc.data.get("plugin") == "manufacturing":
            return {}, []
        raise
    return {(row["item_id"], row["warehouse_id"]): to_decimal(row["quantity"]) for row in found["demand"]}, [
        tuple(row) for row in found["read_set"]]


def _suggested(level_row: dict, level: Decimal | None, available: Decimal, demand: Decimal) -> Decimal:
    replenishment = ZERO
    if level is not None and available <= level:
        qty = to_decimal(level_row["reorder_qty"])
        if level_row["max_qty"] is not None:
            replenishment = to_decimal(level_row["max_qty"]) - available
        else:
            replenishment = qty + (level - available if available + qty <= level else ZERO)
    with localcontext() as context:
        context.prec = max(60, len(demand.as_tuple().digits) + abs(demand.as_tuple().exponent) + 40)
        suggested = max(replenishment, demand - available)
        multiple = level_row.get("multiple")
        return _round_up(suggested, to_decimal(multiple)) if multiple is not None else suggested


def reorder_proposals(ctx: Ctx, *, as_of: date) -> list[dict]:
    """One proposal per item and warehouse, combining the reorder level and gross component demand."""
    demand, demand_read = _component_demand(ctx, as_of)
    levels = {(r["item_id"], r["warehouse_id"]): r for r in ctx.conn.execute(select(rt.purchase_reorder_level).where(
        rt.purchase_reorder_level.c.company_id == ctx.company_id)).mappings()}
    keys = levels.keys() | demand.keys()
    if not keys:
        return []
    items = items_of_proposals(ctx, {item for item, _ in keys})
    warehouses = {w["warehouse"]: w["name"] for w in _lookup_warehouses(ctx)}
    suppliers = _suppliers_of_proposals(ctx, {r["supplier_id"] for r in levels.values() if r["supplier_id"]})
    out = []
    lines_by_item: dict[str, list[dict]] = {}
    fallback: dict[str, str | None] = {}
    bins_by_warehouse: dict[str, set[str]] = {}
    for item_id, wid in sorted(keys, key=lambda key: (items[key[0]]["name"], warehouses[key[1]], key)):
        lv = levels.get((item_id, wid), {})
        needed = demand.get((item_id, wid), ZERO)
        free, free_rows = _free_of(ctx, item_id, wid)
        quarantined, bin_rows = _quarantine(ctx, item_id, wid, bins_by_warehouse)
        if item_id not in lines_by_item:
            lines_by_item[item_id] = open_lines(ctx, item_id=item_id)
        inflow_lines = []
        for line in lines_by_item[item_id]:
            destination = line["warehouse"] or _receipt_warehouse_of(ctx, item_id, fallback)
            if destination == wid:
                inflow_lines.append(line)
        available = max(ZERO, free - quarantined) + sum((line["open"] for line in inflow_lines), ZERO)
        level = to_decimal(lv["level"]) if lv else None
        suggested = _suggested(lv, level, available, needed)
        if suggested <= ZERO:
            continue
        daily, cover = None, None
        if lv.get("demand_days") is not None:
            # The window is its whole days ending on the day asked: a 30-day window counts that day and
            # the 29 before it, so the outflow and the divisor cover the same days.
            moved = _moved_out(ctx, item_id, as_of - timedelta(days=lv["demand_days"] - 1))
            with localcontext() as context:
                context.prec = 60
                daily = (moved * lv["demand_factor"] / 100 / lv["demand_days"]).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP)
                cover = 0 if daily == 0 else int(
                    (available / daily).to_integral_value(rounding=ROUND_FLOOR))
        item = items[item_id]
        read_set = [("item", item_id), ("stock_warehouse", wid), *free_rows, *bin_rows,
                    *_inflow_rows(ctx, item_id, inflow_lines), *demand_read]
        if lv:
            read_set.append(("purchase_reorder_level", lv["id"]))
        if item_id in fallback:
            stock = call_service(ctx, "purchases", "stock.stock_on_hand", {"item": item_id, "warehouse": wid})
            read_set.extend((table, key) for table, key in stock["read_set"] if table == "stock_item")
            read_set.extend(("stock_warehouse", key) for key in warehouses)
        out.append({"level_id": lv.get("id"), "item_id": item_id, "item": item["name"],
                    "unit": item["unit"], "warehouse_id": wid, "warehouse": warehouses[wid], "level": level,
                    "available": available, "demand": needed, "quarantined": quarantined, "suggested": suggested,
                    "daily_demand": daily, "days_cover": cover, "supplier_id": lv.get("supplier_id"),
                    "supplier": suppliers.get(lv.get("supplier_id")), "read_set": sorted(set(read_set))})
    return out


def _ordering_summary(count: int) -> str:
    return "1 item needs ordering" if count == 1 else f"{count} items need ordering"


def _exact_qty_text(qty: Decimal) -> str:
    return format(qty, "f").rstrip("0").rstrip(".") if qty.as_tuple().exponent < 0 else format(qty, "f")


def list_reorder_proposals(ctx: Ctx, inp: ListReorderProposals) -> Result:
    """Answer with what is available and what to order."""
    rows = reorder_proposals(ctx, as_of=ctx.today)
    if not rows:
        return Result("No items sit at or under their reorder level.", {"count": 0})
    if any(row["demand"] for row in rows):
        head = _ordering_summary(len(rows)) + ":"
    else:
        head = "1 item sits at or under its reorder level:" if len(rows) == 1 else \
            f"{len(rows)} items sit at or under their reorder level:"
    sh = Shown(ctx.currency)
    lines, figures = [head], []
    for row in rows:
        where = f"{row['item']} @ {row['warehouse']}"
        if row["level"] is None:
            demand = sh.quantity(_exact_qty_text(row["demand"]), "demand", where)
            available = sh.quantity(fmt_qty(row["available"]), "available", where)
            suggested = sh.quantity(_exact_qty_text(row["suggested"]), "suggested", where)
            lines.append(f"  Demand {demand} for {row['item']} at {row['warehouse']}: "
                         f"no reorder level is set, so the shortfall is suggested. "
                         f"{available} available, suggested {suggested}.")
            figures.extend((demand, available, suggested))
            continue
        available = sh.quantity(fmt_qty(row["available"]), "available", where)
        level = sh.quantity(fmt_qty(row["level"]), "level", where)
        suggested = sh.quantity(_exact_qty_text(row["suggested"]), "suggested", where)
        text = f"  {where}: {available} available of level {level}, suggested {suggested}"
        figures.extend((available, level, suggested))
        if row["daily_demand"] is not None:
            daily = sh.quantity(fmt_qty(row["daily_demand"]), "daily_demand", where)
            cover = sh.quantity(row["days_cover"], "days_cover", where)
            text += f", daily demand {daily}, cover {cover} days"
            figures.extend((daily, cover))
        if row["demand"]:
            demand = sh.quantity(_exact_qty_text(row["demand"]), "demand", where)
            text += f", demand {demand}"
            figures.append(demand)
        lines.append(text + ".")
    return Result("\n".join(lines), {"count": len(rows)}, figures, sh.amounts)


class ReorderDueWorkIn(ServiceModel):
    date: dt.date | None = None


class ReorderDueWorkOut(ServiceModel):
    count: int
    summary: str


def reorder_due_work_fn(ctx: Ctx, inp: ReorderDueWorkIn) -> dict:
    """The reorder levels at or under their point: a count and one line. A read: it writes nothing and
    prepares no card."""
    rows = reorder_proposals(ctx, as_of=inp.date or ctx.today)
    count = len(rows)
    if any(row["demand"] for row in rows):
        return {"count": count, "summary": _ordering_summary(count) + "."}
    if count == 0:
        return {"count": 0, "summary": "No items sit at or under their reorder level."}
    if count == 1:
        return {"count": 1, "summary": "1 item sits at or under its reorder level."}
    return {"count": count, "summary": f"{count} items sit at or under their reorder level."}


REORDER_DUE_WORK = Service(DUE_NAME, "read", ReorderDueWorkIn, ReorderDueWorkOut, reorder_due_work_fn)


def run_proposals(ctx: Ctx, inp: ListReorderProposals) -> Result:
    return list_reorder_proposals(ctx, inp)


def preview_level(ctx: Ctx, inp: SetReorderLevel) -> Preview:
    return preview_set(ctx, inp)


def read_set(ctx: Ctx, inp: SetReorderLevel) -> list[tuple[str, str]]:
    return read_set_level(ctx, inp)


def commit(ctx: Ctx, inp: SetReorderLevel, key: str) -> Result:
    return commit_set(ctx, inp, key)


SET_REORDER_LEVEL = WriteContract(
    NAME, "purchases", "write",
    "Set the point at which an item in a warehouse needs reordering, and how much to order then.",
    SetReorderLevel, preview=preview_level, commit=commit, read_set=read_set,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    moves_money=False, policy_class="ask", amounts=(),
    no_date_reason={"en": "setting a reorder level posts nothing."})

LIST_REORDER_PROPOSALS = Contract(
    READ_NAME, "purchases", "read",
    "What is short, and what to buy: for the open customer orders, for the parts of products to make, "
    "and for the reorder levels. Use this for any question about what is short.",
    ListReorderProposals, run=run_proposals,
    amounts=("available", "level", "suggested", "daily_demand", "days_cover", "demand"))

CONTRACTS = [SET_REORDER_LEVEL, LIST_REORDER_PROPOSALS]

SERVICES = [REORDER_DUE_WORK]

DECLARES = {
    "areas": [AreaDecl(key="reorder",
                       words=("What is short, and what to buy: for the open customer orders, for the parts of products "
                              "to make, and for the reorder levels. Use this for any question about "
                              "what is short."),
                       place=67)],
    "tool_areas": {NAME: ToolPlace(area="reorder", place=10),
                   READ_NAME: ToolPlace(area="reorder", place=20)},
    # The receipt module declares the warehouse list, and returns declares stock.bin_quantities.
    "uses": ["stock.free_quantity?", "stock.stock_outflow?", "stock.warehouse_bins?",
             "manufacturing.component_demand?"],
    "due_work": [DueWork(service="reorder_due_work", batches=[])],
}
