"""Dated material requirements for one company, with each made item's supply allocated once."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import fmt_qty
from erpclaw_core.plugins import call_service

from . import tables as t

ZERO = Decimal(0)
KEY = tuple[str, str]


class ComponentDemandIn(ServiceModel):
    as_of: date


class DemandRow(ServiceModel):
    item_id: str
    item: str
    warehouse_id: str
    warehouse: str
    quantity: str
    needed_date: date


class PlannedRow(DemandRow):
    rev_no: int


class ComponentDemandOut(ServiceModel):
    demand: list[DemandRow]
    planned: list[PlannedRow]
    loops: int
    skipped_no_warehouse: int
    lead_days: int
    horizon_days: int
    read_set: list[list[str]]


def settings(ctx: Ctx) -> dict[str, int]:
    table = t.planning_settings
    row = ctx.conn.execute(select(table.c.lead_days, table.c.horizon_days).where(
        table.c.company_id == ctx.company_id)).mappings().one_or_none()
    return ({"lead_days": row["lead_days"], "horizon_days": row["horizon_days"]} if row is not None
            else {"lead_days": 0, "horizon_days": 90})


def settings_read_set(ctx: Ctx) -> list[tuple[str, str]]:
    return [("company", ctx.company_id), (t.planning_settings.name, ctx.company_id)]


def _shift(day: date, days: int) -> date:
    ordinal = min(date.max.toordinal(), max(date.min.toordinal(), day.toordinal() + days))
    return date.fromordinal(ordinal)


@dataclass(frozen=True)
class Need:
    day: date
    quantity: Decimal
    order: str = ""
    line: int = 0
    path: tuple[str, ...] = ()

    def priority(self) -> tuple:
        return self.day, self.order, self.line


@dataclass
class Supply:
    shared: Decimal
    held_stock: Decimal
    holds: dict[str, Decimal]

    def uncovered(self, need: Need) -> Decimal:
        held = min(need.quantity, self.held_stock, self.holds.get(need.order, ZERO))
        if held:
            self.holds[need.order] -= held
            self.held_stock -= held
        shared = min(need.quantity - held, self.shared)
        self.shared -= shared
        return need.quantity - held - shared


def _bills(ctx: Ctx) -> tuple[dict, dict]:
    rev = t.revision
    numbers = select(rev.c.finished_item_id, func.max(rev.c.rev_no).label("rev_no")).where(
        rev.c.company_id == ctx.company_id).group_by(rev.c.finished_item_id).subquery()
    latest = {r["finished_item_id"]: r for r in ctx.conn.execute(select(rev).join(
        numbers, (rev.c.finished_item_id == numbers.c.finished_item_id) & (rev.c.rev_no == numbers.c.rev_no)).where(
        rev.c.company_id == ctx.company_id)).mappings()}
    lines = defaultdict(list)
    if latest:
        for row in ctx.conn.execute(select(t.line).where(
                t.line.c.company_id == ctx.company_id,
                t.line.c.rev_id.in_([r["id"] for r in latest.values()])).order_by(
                t.line.c.rev_id, t.line.c.line_no)).mappings():
            lines[row["rev_id"]].append(row)
    return latest, lines


def _sales_needs(ctx: Ctx, as_of: date, rules: dict, bills: dict, needs: dict, read: set) -> int:
    try:
        sales = call_service(ctx, "manufacturing", "sales.open_order_lines", {})
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return 0
        raise
    read.update(map(tuple, sales["read_set"]))
    skipped = 0
    cutoff = _shift(as_of, rules["horizon_days"])
    for row in sales["lines"]:
        delivery = date.fromisoformat(row["delivery_date"])
        if row["item_id"] not in bills or delivery > cutoff:
            continue
        if row["warehouse_id"] is None:
            skipped += 1
            continue
        day = _shift(delivery, -rules["lead_days"])
        needs[row["item_id"], row["warehouse_id"]].append(
            Need(day, Decimal(row["due"]), row["number"], row["line"]))
    return skipped


def _work_needs(ctx: Ctx, as_of: date, needs: dict, read: set) -> dict[KEY, Decimal]:
    orders = t.work_order
    active = tuple(state for state in t.ORDER_STATES if state in ("draft", "released", "open"))
    heads = {r["id"]: r for r in ctx.conn.execute(select(orders).where(
        orders.c.company_id == ctx.company_id, orders.c.status.in_(active))).mappings()}
    supply: dict[KEY, Decimal] = defaultdict(Decimal)
    if not heads:
        return supply
    read.update((orders.name, key) for key in heads)
    completed: dict[str, Decimal] = defaultdict(Decimal)
    completion = t.work_order_completion
    for row in ctx.conn.execute(select(completion).where(
            completion.c.company_id == ctx.company_id, completion.c.order_id.in_(
                [key for key, head in heads.items() if head["status"] != "draft"]))).mappings():
        read.add((completion.name, row["id"]))
        completed[row["order_id"]] += Decimal(row["good"])
    remaining = {key: max(ZERO, Decimal(head["qty"]) - completed[key]) for key, head in heads.items()}
    draft_revisions = {head["rev_id"] for head in heads.values() if head["status"] == "draft" and head["rev_id"]}
    bill_lines = defaultdict(list)
    if draft_revisions:
        read.update((t.revision.name, key) for key in draft_revisions)
        for row in ctx.conn.execute(select(t.line).where(
                t.line.c.company_id == ctx.company_id, t.line.c.rev_id.in_(draft_revisions))).mappings():
            read.add((t.line.name, row["id"]))
            bill_lines[row["rev_id"]].append(row)
    order_lines = defaultdict(list)
    line = t.work_order_line
    for row in ctx.conn.execute(select(line).where(
            line.c.company_id == ctx.company_id, line.c.order_id.in_(heads))).mappings():
        read.add((line.name, row["id"]))
        order_lines[row["order_id"]].append(row)
    for key, head in heads.items():
        units = remaining[key]
        if units <= ZERO:
            continue
        wid = head["warehouse_id"]
        supply[head["finished_item_id"], wid] += units
        parts = (bill_lines[head["rev_id"]] if head["status"] == "draft" and head["rev_id"]
                 else order_lines[key])
        for part in parts:
            needs[part["component_item_id"], wid].append(Need(as_of, units * Decimal(part["qty"])))
    return supply


def _postorder(edges: dict, root: str, seen: set[str]) -> list[str]:
    """Depth-first completion order without recursion, including for malformed old bills."""
    result = []
    stack = [(root, False)]
    while stack:
        item, finished = stack.pop()
        if finished:
            result.append(item)
        elif item not in seen:
            seen.add(item)
            stack.append((item, True))
            stack.extend((part, False) for part in reversed(edges[item]))
    return result


def _parent_groups(bills: dict, lines: dict, needs: dict) -> list[list[str]]:
    """Parents before components. A group has more than one member only for a cycle."""
    edges = defaultdict(list)
    reverse = defaultdict(list)
    for item, rev in bills.items():
        for row in lines[rev["id"]]:
            part = row["component_item_id"]
            edges[item].append(part)
            reverse[part].append(item)
    seen: set[str] = set()
    finished = [item for root in sorted({item for item, _ in needs}) for item in _postorder(edges, root, seen)]
    # A second walk in reverse finish order isolates mutually dependent items, so all their
    # outgoing branches finish contributing before any subsequent component is allocated.
    reverse_seen = (edges.keys() | reverse.keys()) - seen
    return [group for root in reversed(finished) if (group := _postorder(reverse, root, reverse_seen))]


def _warehouse(ctx: Ctx, wid: str, warehouses: dict, read: set) -> dict:
    if wid not in warehouses:
        warehouses[wid] = call_service(ctx, "manufacturing", "stock.warehouse_bins", {"warehouse": wid})
        read.add(("stock_warehouse", wid))
        read.update(("stock_bin", row["bin"]) for row in warehouses[wid]["bins"])
    return warehouses[wid]


def _made_supply(ctx: Ctx, key: KEY, needed: list[Need], ordered: Decimal, warehouses: dict, read: set) -> Supply:
    item, wid = key
    args = {"item": item, "warehouse": wid}
    free = call_service(ctx, "manufacturing", "stock.free_quantity", args)
    quantities = call_service(ctx, "manufacturing", "stock.bin_quantities", args)
    reservations = call_service(ctx, "manufacturing", "stock.open_reservations", args)
    for found in (free, quantities, reservations):
        read.update(map(tuple, found["read_set"]))
    bins = _warehouse(ctx, wid, warehouses, read)["bins"]
    quarantine = {row["bin"] for row in bins if row["kind"] == "quarantine"}
    blocked = sum((Decimal(row["qty"]) for row in quantities["bins"] if row["bin"] in quarantine), ZERO)
    stock = free["warehouses"][0]
    shared = max(ZERO, Decimal(stock["free"]) - blocked)
    due_by_order: dict[str, Decimal] = defaultdict(Decimal)
    for need in needed:
        if need.order:
            due_by_order[need.order] += need.quantity
    holds = {row["order_number"]: min(Decimal(row["quantity"]), due_by_order[row["order_number"]])
             for row in reservations["reservations"] if row["order_number"] in due_by_order}
    unavailable = Decimal(stock["reserved"]) - sum(holds.values(), ZERO)
    held_stock = max(ZERO, Decimal(stock["on_hand"]) - blocked - unavailable) - shared
    return Supply(shared + ordered, held_stock, holds)


def _add_total(totals: dict, key: KEY, quantity: Decimal, day: date) -> None:
    before, earliest = totals.get(key, (ZERO, day))
    totals[key] = (before + quantity, min(earliest, day))


def _explode(ctx: Ctx, rules: dict, needs: dict, bills: dict, lines: dict, ordered: dict,
             warehouses: dict, read: set) -> tuple[dict, dict, int]:
    demand, planned = {}, {}
    loops = 0
    supply = {}
    by_item: dict[str, set[str]] = defaultdict(set)
    for item, wid in needs:
        by_item[item].add(wid)
    for group in _parent_groups(bills, lines, needs):
        in_group = set(group)
        while any(by_item[item] for item in group):
            for item in group:
                for wid in sorted(by_item.pop(item, ())):
                    key = item, wid
                    needed = needs.pop(key)
                    if item not in bills:
                        for need in needed:
                            _add_total(demand, key, need.quantity, need.day)
                        continue
                    rev = bills[item]
                    parts = lines[rev["id"]]
                    read.add((t.revision.name, rev["id"]))
                    read.update((t.line.name, part["id"]) for part in parts)
                    if key not in supply:
                        supply[key] = _made_supply(ctx, key, needed, ordered.get(key, ZERO), warehouses, read)
                    next_needs: dict[tuple[date, tuple[str, ...]], Decimal] = defaultdict(Decimal)
                    for need in sorted(needed, key=Need.priority):
                        uncovered = supply[key].uncovered(need)
                        if uncovered <= 0:
                            continue
                        _add_total(planned, key, uncovered, need.day)
                        day = _shift(need.day, -rules["lead_days"])
                        path = (*need.path, item) if len(group) > 1 else (item,)
                        for part in parts:
                            if part["component_item_id"] in path:
                                loops += 1
                        next_needs[day, path] += uncovered
                    for (day, path), uncovered in next_needs.items():
                        for part in parts:
                            component = part["component_item_id"]
                            if component in path:
                                continue
                            quantity = uncovered * Decimal(part["qty"])
                            branch = path if component in in_group else ()
                            needs[component, wid].append(Need(day, quantity, path=branch))
                            by_item[component].add(wid)
    return demand, planned, loops


def _rows(ctx: Ctx, totals: dict, warehouses: dict, items: dict, read: set) -> list[dict]:
    rows = [{"item_id": item, "item": items[item], "warehouse_id": wid,
             "warehouse": _warehouse(ctx, wid, warehouses, read)["warehouse_name"],
             "quantity": fmt_qty(quantity), "needed_date": day.isoformat()}
            for (item, wid), (quantity, day) in totals.items()]
    return sorted(rows, key=lambda row: (row["item"], row["warehouse"], row["item_id"], row["warehouse_id"]))


def component_demand(ctx: Ctx, inp: ComponentDemandIn) -> dict:
    """Allocate stock and work in progress to made items, then give purchases gross leaf demand."""
    rules = settings(ctx)
    read = set(settings_read_set(ctx))
    bills, lines = _bills(ctx)
    needs: dict[KEY, list[Need]] = defaultdict(list)
    warehouses = {}
    skipped = _sales_needs(ctx, inp.as_of, rules, bills, needs, read)

    with localcontext() as decimal_context:
        # Each multiplication adds at most the width of a stored quantity; the extra room covers
        # aligned scales and sums across paths. A path visits each bill at most once.
        decimal_context.prec = 84 * (len(bills) + 2)
        ordered = _work_needs(ctx, inp.as_of, needs, read)
        demand, planned, loops = _explode(ctx, rules, needs, bills, lines, ordered, warehouses, read)
        keys = {item for item, _ in demand.keys() | planned.keys()}
        items = dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
            m.item.c.company_id == ctx.company_id, m.item.c.id.in_(keys))).all()) if keys else {}
        read.update(("item", key) for key in items)
        leaf_rows = _rows(ctx, demand, warehouses, items, read)
        plan_rows = _rows(ctx, planned, warehouses, items, read)
    for row in plan_rows:
        row["rev_no"] = bills[row["item_id"]]["rev_no"]
    return {"demand": leaf_rows, "planned": plan_rows, "loops": loops, "skipped_no_warehouse": skipped,
            **rules, "read_set": [[str(table), key] for table, key in sorted(read)]}


SERVICE = Service("component_demand", "read", ComponentDemandIn, ComponentDemandOut, component_demand)
USES = ["sales.open_order_lines?", "stock.free_quantity", "stock.bin_quantities", "stock.warehouse_bins",
        "stock.open_reservations"]
