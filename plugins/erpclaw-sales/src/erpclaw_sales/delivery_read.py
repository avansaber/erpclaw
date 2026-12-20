"""The stored lines of a delivery and the sales documents still available to act on them."""
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import fmt_qty

from . import stock_sales as ss
from . import tables as t


class DeliveryNumber(ServiceModel):
    number: str


class DeliveryLine(ServiceModel):
    id: str
    line: int
    order_line_id: str
    item_id: str
    item: str
    delivered: str
    uninvoiced: str
    warehouse_id: str | None
    warehouse: str | None
    credit_invoices: list[str]


class Delivery(ServiceModel):
    id: str
    number: str
    order_number: str
    posting_date: str
    lines: list[DeliveryLine]
    read_set: list[tuple[str, str]]


def _credits(ctx: Ctx, delivery: dict, lines: list[dict], read_set: set[tuple[str, str]]) -> dict[str, list[str]]:
    """Name invoices whose standing allocation still has goods that can be credited."""
    alloc, line, inv = t.invoice_delivery, t.invoice_line, t.invoice
    allocations = list(ctx.conn.execute(select(
        alloc, line.c.quantity.label("billed"), line.c.item_kind, inv.c.id.label("invoice_id"),
        inv.c.number, inv.c.status, inv.c.outstanding, inv.c.posting_date,
    ).join(line, (line.c.company_id == alloc.c.company_id) & (line.c.id == alloc.c.invoice_line_id))
      .join(inv, (inv.c.company_id == line.c.company_id) & (inv.c.id == line.c.invoice_id)).where(
        alloc.c.company_id == ctx.company_id, alloc.c.delivery_line_id.in_([row["id"] for row in lines]),
    ).order_by(inv.c.number, alloc.c.id)).mappings())
    line_ids = list({row["invoice_line_id"] for row in allocations})
    credited = ss.credited(ctx, line_ids)
    credit_line, credit_return = t.credit_note_line, t.credit_note_return
    credits = ctx.conn.execute(select(credit_line.c.id, credit_line.c.credit_note_id).where(
        credit_line.c.company_id == ctx.company_id, credit_line.c.invoice_line_id.in_(line_ids))).all()
    for credit_id, note_id in credits:
        read_set.update({(credit_line.name, credit_id), (t.credit_note.name, note_id)})
    if credits:
        read_set.update((credit_return.name, key) for key in ctx.conn.execute(select(credit_return.c.id).where(
            credit_return.c.company_id == ctx.company_id,
            credit_return.c.credit_note_line_id.in_([row.id for row in credits]))).scalars())

    stock_lines = {row["id"]: row["stock_line"] for row in lines}
    found = defaultdict(list)
    for a in allocations:
        read_set.update({(alloc.name, a["id"]), (line.name, a["invoice_line_id"]), (inv.name, a["invoice_id"])})
        if a["status"] not in ("submitted", "partly_paid", "paid") or a["outstanding"] <= 0:
            continue
        if a["posting_date"] > ctx.today or a["billed"] <= credited[a["invoice_line_id"]][0]:
            continue
        if a["item_kind"] == "stock":
            stock_line = stock_lines[a["delivery_line_id"]]
            back = ss._returned(ctx, a["invoice_line_id"]).get((delivery["id"], stock_line), Decimal(0))
            if stock_line is None or a["quantity"] <= back:
                continue
        if a["number"] not in found[a["delivery_line_id"]]:
            found[a["delivery_line_id"]].append(a["number"])
    return found


def read_delivery(ctx: Ctx, inp: DeliveryNumber) -> dict:
    """Read one delivery with returnable quantities and invoices that can credit its lines."""
    number = inp.number.strip().upper()
    header = ctx.conn.execute(select(t.delivery).where(
        t.delivery.c.company_id == ctx.company_id, t.delivery.c.number == number)).mappings().first()
    if header is None:
        raise Refusal(f"There is no delivery {number}.", "delivery_unknown", number=number)
    order = ctx.conn.execute(select(t.order).where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == header["order_id"])).mappings().one()
    state = ss.order_state(ctx, order)
    order_lines = {row["id"]: row for row in state.lines}
    lines = sorted((row for row in state.deliveries if row["delivery_id"] == header["id"]),
                   key=lambda row: (order_lines[row["order_line_id"]]["line_no"], row["id"]))
    items = ss.items_by_id(ctx, {order_lines[row["order_line_id"]]["item_id"] for row in lines})
    warehouse_ids = {row["warehouse_id"] for row in lines if row["warehouse_id"] is not None}
    warehouses = {}
    if warehouse_ids and ss.stock_on(ctx):
        warehouses = {row["warehouse"]: row["name"] for row in ss.stock(ctx, "list_warehouses")["warehouses"]
                      if row["warehouse"] in warehouse_ids}
    read_set = {(t.delivery.name, header["id"]), (t.order.name, order["id"])}
    read_set.update(("stock_warehouse", key) for key in warehouses)
    read_set.update((t.return_line.name, key) for key in ctx.conn.execute(select(t.return_line.c.id).where(
        t.return_line.c.company_id == ctx.company_id, t.return_line.c.delivery_line_id.in_(
            [row["id"] for row in lines]))).scalars())
    credits = _credits(ctx, header, lines, read_set)

    detail = []
    for position, row in enumerate(lines, 1):
        order_line = order_lines[row["order_line_id"]]
        item = items[order_line["item_id"]]
        warehouse_id = row["warehouse_id"]
        read_set.update({(t.delivery_line.name, row["id"]), (t.order_line.name, order_line["id"]), ("item", item["id"])})
        detail.append({"id": row["id"], "line": position, "order_line_id": order_line["id"], "item_id": item["id"],
                       "item": item["name"], "delivered": format(row["quantity"], "f"),
                       "uninvoiced": fmt_qty(state.uninvoiced(row)), "warehouse_id": warehouse_id,
                       "warehouse": warehouses.get(warehouse_id), "credit_invoices": credits.get(row["id"], [])})
    return {"id": header["id"], "number": header["number"], "order_number": order["number"],
            "posting_date": header["posting_date"].isoformat(), "lines": detail, "read_set": [[str(table), key] for table, key in sorted(read_set)]}


SERVICES = [Service("delivery", "read", DeliveryNumber, Delivery, read_delivery)]
