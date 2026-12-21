"""The sales lines still due, at their receipt defaults."""
from datetime import date

from sqlalchemy import select

from erpclaw_core import dialect
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.plugins import call_service

from . import stock_sales as ss
from . import tables as t


class OpenOrderLinesIn(ServiceModel):
    pass


class OpenOrderLine(ServiceModel):
    number: str
    line: int
    item_id: str
    item: str
    due: str
    delivery_date: date
    warehouse_id: str | None
    warehouse: str | None


class OpenOrderLinesOut(ServiceModel):
    lines: list[OpenOrderLine]
    read_set: list[list[str]]


def open_order_lines(ctx: Ctx, inp: OpenOrderLinesIn) -> dict:
    order = t.order
    open_order = (order.c.company_id == ctx.company_id) & order.c.status.in_(
        ("submitted", "partly_delivered", "delivered"))
    orders = ctx.conn.execute(select(order).where(open_order).order_by(
        order.c.delivery_date, order.c.number)).mappings().all()
    due_lines = []
    read_set = set()
    deliveries = set()
    for head in orders:
        state = ss.order_state(ctx, dict(head))
        read_set.add((order.name, head["id"]))
        read_set.update((t.order_line.name, line["id"]) for line in state.lines)
        for delivery in state.deliveries:
            deliveries.add(delivery["id"])
            read_set.add((t.delivery.name, delivery["delivery_id"]))
        for line in state.lines:
            due = to_decimal(line["quantity"]) - state.delivered[line["id"]]
            if due > 0:
                due_lines.append((head, line, due))
    if deliveries:
        read_set.update((t.delivery_line.name, key) for key in deliveries)
        returns = t.return_line
        read_set.update((returns.name, key) for key, line_id in ctx.conn.execute(select(
            returns.c.id, returns.c.delivery_line_id).where(returns.c.company_id == ctx.company_id))
            if line_id in deliveries)

    # The items of the open orders' lines, by a subquery, and of those the ones still due.
    due_items = {line["item_id"] for _, line, _ in due_lines}
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(select(t.order_line.c.item_id).join(
            order, (order.c.company_id == t.order_line.c.company_id) & (order.c.id == t.order_line.c.order_id)
        ).where(open_order)))).mappings() if r["id"] in due_items}
    # An order can leave the open set between the statements: read by name the items the subquery no longer holds.
    missing = sorted(due_items - items.keys())
    if missing:
        for named in dialect.id_filters(ctx.conn, m.item.c.id, missing):
            items.update((r["id"], dict(r)) for r in ctx.conn.execute(select(m.item).where(
                m.item.c.company_id == ctx.company_id, named)).mappings())
    defaults = {}
    for key in items:
        try:
            found = call_service(ctx, "sales", "stock.receipt_warehouse", {"item": key})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            break
        if found["why"] != "none":
            defaults[key] = (found["warehouse"], found["name"])
        else:
            defaults[key] = (None, None)
    # The receipt service supplies the choice. Keep every warehouse row that can change those
    # defaults: a row becoming or ceasing to be the company default changes a line's warehouse
    # even when no warehouse was chosen, so the chosen rows alone do not cover it.
    if defaults:
        try:
            listed = call_service(ctx, "sales", "stock.list_warehouses", {})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            listed = {"warehouses": []}
        for row in listed["warehouses"]:
            read_set.add(("stock_warehouse", row["warehouse"]))
        # An item's own default lives on its stock item row: setting, changing or clearing it
        # changes the receipt answer without touching any warehouse row. The on-hand read
        # names that row in its read set; an item stock does not keep has no such row.
        for key in defaults:
            try:
                on_hand = call_service(ctx, "sales", "stock.stock_on_hand", {"item": key})
            except Refusal as exc:
                if exc.code not in ("not_stock_item", "plugin_not_enabled"):
                    raise
                continue
            read_set.update((table, row_id) for table, row_id in on_hand["read_set"]
                            if table == "stock_item")
    read_set.update(("item", key) for key in items)
    lines = []
    for head, line, due in due_lines:
        item = items[line["item_id"]]
        warehouse_id, warehouse = defaults.get(item["id"], (None, None))
        lines.append({"number": head["number"], "line": line["line_no"], "item_id": item["id"],
                      "item": item["name"], "due": fmt_qty(due), "delivery_date": head["delivery_date"].isoformat(),
                      "warehouse_id": warehouse_id, "warehouse": warehouse})
    return {"lines": lines, "read_set": [[str(table), key] for table, key in sorted(read_set)]}


SERVICE = Service("open_order_lines", "read", OpenOrderLinesIn, OpenOrderLinesOut, open_order_lines)
SERVICES = [SERVICE]
DECLARES = {"uses": ["stock.receipt_warehouse?", "stock.list_warehouses?", "stock.stock_on_hand?"]}
