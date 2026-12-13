"""Read purchase orders: one order with its lines and progress, and the order list.

Both reads compute every figure from the order's rows through the progress
module; nothing here is stored. Amounts cross with the names each contract
declares.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty, fmt_rate, quantize, to_decimal

from . import order_tables as ot
from . import progress as pg

GET_NAME = "get_purchase_order"
LIST_NAME = "list_purchase_orders"
LIST_LIMIT = 200
FINAL = ("closed", "cancelled")

LABELS = {"open": "Open purchase orders", "submitted": "Submitted purchase orders",
          "sent": "Sent purchase orders", "confirmed": "Confirmed purchase orders",
          "partly_received": "Partly received purchase orders", "received": "Received purchase orders",
          "partly_billed": "Partly billed purchase orders", "billed": "Billed purchase orders",
          "closed": "Closed purchase orders", "cancelled": "Cancelled purchase orders",
          "all": "All purchase orders"}


class GetPurchaseOrder(Input):
    order: str = Field(max_length=30, description="The order number, e.g. PO-2026-00001.")


class ListPurchaseOrders(Input):
    status: Literal["open", "submitted", "sent", "confirmed", "partly_received", "received",
                    "partly_billed", "billed", "closed", "cancelled", "all"] = Field(
        default="open",
        description=("Which orders to list: open (neither closed nor cancelled), one status, or all; "
                     "default open."))
    supplier: str | None = Field(default=None, max_length=200,
                                 description="Supplier name, if the owner named one.")


def _supplier_name(ctx: Ctx, supplier_id: str) -> str:
    name = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id)).scalar_one_or_none()
    return name or supplier_id


def get_purchase_order(ctx: Ctx, inp: GetPurchaseOrder) -> Result:
    """One purchase order with its lines: quantities, rates, progress and follow dates."""
    order = pg.find_order(ctx, inp.order)
    lines = pg.order_lines(ctx, order["id"])
    entries = {e["line_no"]: e for e in pg.line_progress(ctx, order["id"])}
    figures = pg.order_figures(ctx, order)
    supplier = _supplier_name(ctx, order["supplier_id"])
    old_number = f", old number {order['import_ref']}" if order.get("import_ref") is not None else ""
    sent = f", sent {order['sent_at']:%d %b %Y}" if order["sent_at"] is not None else ""
    confirmed = (f", confirmed {order['confirmed_at']:%d %b %Y} as {order['confirmation_no']}"
                 if order["confirmed_at"] is not None else "")
    sh, shown = Shown(ctx.currency), []
    total = sh.amount(figures["total"], "total")
    received = sh.amount(figures["received_value"], "received_value")
    billed = sh.amount(figures["billed_value"], "billed_value")
    shown += [total, received, billed]
    parts = [f"Purchase order {order['number']} for {supplier}, dated {order['order_date']:%d %b %Y}, "
             f"for delivery by {order['delivery_date']:%d %b %Y}, status {order['status']}, "
             f"revision {order['revision']}{old_number}{sent}{confirmed}. "
             f"Total {total} {ctx.currency}, received value {received} {ctx.currency}, "
             f"billed value {billed} {ctx.currency}."]
    data_lines = []
    for ln in lines:
        entry = entries[ln["line_no"]]
        line_total = sh.amount(entry["line_total"], "line_total", str(ln["line_no"]))
        line_received = sh.amount(entry["received_value"], "received_value", str(ln["line_no"]))
        still = sh.quantity(fmt_qty(entry["still_due"]), "still_due", str(ln["line_no"]))
        shown += [line_total, line_received, still]
        parts.append(f"Line {ln['line_no']}: {entry['item']}: {fmt_qty(to_decimal(ln['quantity']))} x "
                     f"{fmt_rate(to_decimal(ln['rate']), ctx.currency)} = {line_total}, "
                     f"received {fmt_qty(entry['received'])}, billed {fmt_qty(entry['billed'])}, "
                     f"received value {line_received}, still due {still}.")
        data_lines.append({"line": ln["line_no"], "item": entry["item"],
                           "quantity": str(ln["quantity"]), "rate": str(ln["rate"]),
                           "amount": str(ln["amount"]), "expected_date": ln["expected_date"].isoformat(),
                           "received": fmt_qty(entry["received"]), "billed": fmt_qty(entry["billed"]),
                           "still_due": fmt_qty(entry["still_due"])})
    data = {"number": order["number"], "supplier": supplier, "status": order["status"],
            "order_date": order["order_date"].isoformat(),
            "delivery_date": order["delivery_date"].isoformat(), "revision": order["revision"],
            "total": str(order["total"]),
            "sent_at": order["sent_at"].isoformat() if order["sent_at"] is not None else None,
            "confirmed_at": order["confirmed_at"].isoformat() if order["confirmed_at"] is not None else None,
            "confirmation_no": order["confirmation_no"], "import_ref": order.get("import_ref"),
            "lines": data_lines}
    return Result(" ".join(parts), data, shown, sh.amounts)


def list_purchase_orders(ctx: Ctx, inp: ListPurchaseOrders) -> Result:
    """Purchase orders newest first, with each order's total and open value."""
    supplier_id, supplier_name, who = None, None, ""
    if inp.supplier is not None:
        supplier = masters.find_supplier(ctx, inp.supplier)
        supplier_id, supplier_name = supplier["id"], supplier["name"]
        who = f" for {supplier_name}"
    label = LABELS[inp.status]
    q = select(ot.purchase_order, m.party.c.name.label("supplier")).join(
        m.party, (m.party.c.id == ot.purchase_order.c.supplier_id)
        & (m.party.c.company_id == ot.purchase_order.c.company_id)).where(
        ot.purchase_order.c.company_id == ctx.company_id)
    if supplier_id is not None:
        q = q.where(ot.purchase_order.c.supplier_id == supplier_id)
    rows = [dict(r) for r in ctx.conn.execute(q).mappings()]
    if not rows:
        any_order = ctx.conn.execute(select(ot.purchase_order.c.id).where(
            ot.purchase_order.c.company_id == ctx.company_id).limit(1)).first()
        if any_order is None and supplier_id is None:
            return Result("There are no purchase orders yet.", {"count": 0, "supplier_name": None})
        return Result(f"{label}{who}: none.", {"count": 0, "supplier_name": supplier_name})
    if inp.status == "open":
        rows = [r for r in rows if r["status"] not in FINAL]
    elif inp.status != "all":
        rows = [r for r in rows if r["status"] == inp.status]
    if not rows:
        return Result(f"{label}{who}: none.", {"count": 0, "supplier_name": supplier_name})
    rows.sort(key=lambda r: (r["order_date"], r["number"]), reverse=True)
    valued = []
    for r in rows:
        open_value = quantize(pg.order_figures(ctx, r)["open_value"], ctx.currency)
        valued.append({**r, "open_value": open_value})
    more = len(valued) > LIST_LIMIT
    shown_rows = valued[:LIST_LIMIT]
    sh, shown = Shown(ctx.currency), []
    head_total = sh.amount(sum((r["total"] for r in valued), to_decimal(0)), "total")
    head_open = sh.amount(sum((r["open_value"] for r in valued), to_decimal(0)), "open_value")
    shown += [head_total, head_open]
    lines = [f"{label}{who}: {len(shown_rows)}"
             f"{' (first 200 shown; ask for one supplier to narrow it)' if more else ''}. "
             f"Total {head_total} {ctx.currency}, open value {head_open} {ctx.currency}."]
    data_rows = []
    for r in shown_rows:
        row_total = sh.amount(r["total"], "total", r["number"])
        row_open = sh.amount(r["open_value"], "open_value", r["number"])
        shown += [row_total, row_open]
        lines.append(f"  {r['number']}  {r['order_date']:%d %b %Y}  {r['supplier']:<18}  "
                     f"{row_total:>12}  open {row_open:>10}  {r['status']}")
        data_rows.append({"number": r["number"], "supplier": r["supplier"], "status": r["status"],
                          "order_date": r["order_date"].isoformat(), "total": str(r["total"]),
                          "open_value": str(r["open_value"]), "import_ref": r.get("import_ref")})
    return Result("\n".join(lines), {"count": len(shown_rows), "supplier_name": supplier_name,
                                        "orders": data_rows}, shown, sh.amounts)


def run_get(ctx: Ctx, inp: GetPurchaseOrder) -> Result:
    return get_purchase_order(ctx, inp)


def run_list(ctx: Ctx, inp: ListPurchaseOrders) -> Result:
    return list_purchase_orders(ctx, inp)


GET_PURCHASE_ORDER = Contract(
    GET_NAME, "purchases", "read",
    "Read one purchase order: its lines, total, status, progress and follow dates.",
    GetPurchaseOrder, run=run_get,
    amounts=("total", "received_value", "billed_value", "line_total", "still_due"))

LIST_PURCHASE_ORDERS = Contract(
    LIST_NAME, "purchases", "read",
    "List purchase orders with their totals and open values, newest first.",
    ListPurchaseOrders, run=run_list, amounts=("total", "open_value"))

CONTRACTS = [GET_PURCHASE_ORDER, LIST_PURCHASE_ORDERS]

DECLARES = {
    "tool_areas": {GET_NAME: ToolPlace(area="purchase_orders", place=20),
                   LIST_NAME: ToolPlace(area="purchase_orders", place=30)},
}
