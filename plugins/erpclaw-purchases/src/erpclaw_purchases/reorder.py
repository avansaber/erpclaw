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

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (Contract, Input, Preview, Result, Service, ServiceModel, Shown,
                                    WriteContract)
from erpclaw_core.declarations import AreaDecl, DueWork, ToolPlace
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from . import reorder_tables as rt
from .follow import open_lines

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
        context.prec = 60
        units = (need / multiple).to_integral_value(rounding=ROUND_CEILING)
    return units * multiple


def _receipt_warehouse_of(ctx: Ctx, item_id: str, cache: dict[str, str | None]) -> str | None:
    """The item's receipt warehouse id, asked once per item in one read: where a line that names
    no warehouse counts."""
    if item_id not in cache:
        out = call_service(ctx, "purchases", "stock.receipt_warehouse", {"item": item_id})
        cache[item_id] = out.get("warehouse")
    return cache[item_id]


def reorder_proposals(ctx: Ctx, *, as_of: date) -> list[dict]:
    """The levels at or under their point, by item then warehouse: each with its names, its available (the
    free figure plus the open inflow of its open order lines), the suggested order, and the demand figures
    when a window is set. Without a maximum the suggestion is the reorder quantity, topped up past the
    point when even that would leave the shelf at or under it; with one it fills to the maximum, rounded
    up to the multiple. The read, the daily line and the order card all read from here."""
    levels = [dict(r) for r in ctx.conn.execute(select(rt.purchase_reorder_level).where(
        rt.purchase_reorder_level.c.company_id == ctx.company_id)).mappings()]
    if not levels:
        return []
    item_ids = {lv["item_id"] for lv in levels}
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(sorted(item_ids)))).mappings()}
    warehouses = {w["warehouse"]: w for w in _lookup_warehouses(ctx)}
    supplier_ids = {lv["supplier_id"] for lv in levels if lv["supplier_id"] is not None}
    suppliers = {}
    if supplier_ids:
        suppliers = {r["id"]: r["name"] for r in ctx.conn.execute(select(
            m.party.c.id, m.party.c.name).where(
            m.party.c.company_id == ctx.company_id, m.party.c.id.in_(sorted(supplier_ids)))).mappings()}
    out = []
    lines_by_item: dict[str, list[dict]] = {}
    fallback: dict[str, str | None] = {}
    for lv in sorted(levels, key=lambda r: (items[r["item_id"]]["name"], warehouses[r["warehouse_id"]]["name"])):
        free, free_rows = _free_of(ctx, lv["item_id"], lv["warehouse_id"])
        if lv["item_id"] not in lines_by_item:
            lines_by_item[lv["item_id"]] = open_lines(ctx, item_id=lv["item_id"])
        inflow = ZERO
        for ln in lines_by_item[lv["item_id"]]:
            if ln["warehouse"] is not None:
                if ln["warehouse"] == lv["warehouse_id"]:
                    inflow += ln["open"]
            elif _receipt_warehouse_of(ctx, lv["item_id"], fallback) == lv["warehouse_id"]:
                inflow += ln["open"]
        available = free + inflow
        level = to_decimal(lv["level"])
        if available > level:
            continue
        qty = to_decimal(lv["reorder_qty"])
        if lv["max_qty"] is not None:
            need = to_decimal(lv["max_qty"]) - available
            suggested = need if lv["multiple"] is None else _round_up(need, to_decimal(lv["multiple"]))
        elif available + qty <= level:
            suggested = qty + (level - available)
        else:
            suggested = qty
        if suggested <= 0:
            continue
        daily, cover = None, None
        if lv["demand_days"] is not None:
            # The window is its whole days ending on the day asked: a 30-day window counts that day and
            # the 29 before it, so the outflow and the divisor cover the same days.
            moved = _moved_out(ctx, lv["item_id"], as_of - timedelta(days=lv["demand_days"] - 1))
            with localcontext() as context:
                context.prec = 60
                daily = (moved * lv["demand_factor"] / 100 / lv["demand_days"]).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP)
                cover = 0 if daily == 0 else int(
                    (available / daily).to_integral_value(rounding=ROUND_FLOOR))
        item, warehouse = items[lv["item_id"]], warehouses[lv["warehouse_id"]]
        out.append({"level_id": lv["id"], "item_id": lv["item_id"], "item": item["name"],
                    "unit": item["unit"], "warehouse_id": lv["warehouse_id"],
                    "warehouse": warehouse["name"], "level": level, "available": available,
                    "suggested": suggested, "daily_demand": daily, "days_cover": cover,
                    "supplier_id": lv["supplier_id"], "supplier": suppliers.get(lv["supplier_id"]),
                    "read_set": [("purchase_reorder_level", lv["id"]), *free_rows]})
    return out


def list_reorder_proposals(ctx: Ctx, inp: ListReorderProposals) -> Result:
    """The levels at or under their point, with what is available and what to order. A read: it answers at
    once and writes nothing."""
    rows = reorder_proposals(ctx, as_of=ctx.today)
    if not rows:
        return Result("No items sit at or under their reorder level.", {"count": 0})
    head = "1 item sits at or under its reorder level:" if len(rows) == 1 else \
        f"{len(rows)} items sit at or under their reorder level:"
    sh = Shown(ctx.currency)
    lines, figures = [head], []
    for row in rows:
        where = f"{row['item']} @ {row['warehouse']}"
        available = sh.quantity(fmt_qty(row["available"]), "available", where)
        level = sh.quantity(fmt_qty(row["level"]), "level", where)
        suggested = sh.quantity(fmt_qty(row["suggested"]), "suggested", where)
        text = f"  {where}: {available} available of level {level}, suggested {suggested}."
        extra = []
        if row["daily_demand"] is not None:
            daily = sh.quantity(fmt_qty(row["daily_demand"]), "daily_demand", where)
            cover = sh.quantity(row["days_cover"], "days_cover", where)
            text = (f"  {where}: {available} available of level {level}, suggested {suggested}, "
                    f"daily demand {daily}, cover {cover} days.")
            extra = [daily, cover]
        lines.append(text)
        figures += [available, level, suggested, *extra]
    return Result("\n".join(lines), {"count": len(rows)}, figures, sh.amounts)


class ReorderDueWorkIn(ServiceModel):
    date: dt.date | None = None


class ReorderDueWorkOut(ServiceModel):
    count: int
    summary: str


def reorder_due_work_fn(ctx: Ctx, inp: ReorderDueWorkIn) -> dict:
    """The reorder levels at or under their point: a count and one line. A read: it writes nothing and
    prepares no card."""
    count = len(reorder_proposals(ctx, as_of=inp.date or ctx.today))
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
    moves_money=False, amounts=(),
    no_date_reason={"en": "setting a reorder level posts nothing."})

LIST_REORDER_PROPOSALS = Contract(
    READ_NAME, "purchases", "read",
    "List the items at or under their reorder level, with what is available and what to order.",
    ListReorderProposals, run=run_proposals,
    amounts=("available", "level", "suggested", "daily_demand", "days_cover"))

CONTRACTS = [SET_REORDER_LEVEL, LIST_REORDER_PROPOSALS]

SERVICES = [REORDER_DUE_WORK]

DECLARES = {
    "areas": [AreaDecl(key="reorder",
                       words="Reorder levels, the items at or under them and the purchase orders that refill them.",
                       place=67)],
    "tool_areas": {NAME: ToolPlace(area="reorder", place=10),
                   READ_NAME: ToolPlace(area="reorder", place=20)},
    # stock.list_warehouses is declared once for the plugin, by the receipt module.
    "uses": ["stock.free_quantity?", "stock.stock_outflow?"],
    "due_work": [DueWork(service="reorder_due_work", batches=[])],
}
