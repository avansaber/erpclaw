"""Read one purchase receipt, including the arrival inspection facts and quantities returned against its lines."""
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import fmt_qty

from .order_tables import purchase_receipt, purchase_return_line
from .receipt_reads import _names, _order_line_items, _receipt_lines
from .receipts import _stock_warehouses


class ReceiptNumber(ServiceModel):
    number: str


class ReceiptLine(ServiceModel):
    id: str
    line: int
    order_line_id: str
    item_id: str
    item: str
    received: str
    rejected: str
    accepted: str
    reason: str | None
    returned: str


class PurchaseReceipt(ServiceModel):
    id: str
    number: str
    status: str
    receipt_date: str
    warehouse_id: str | None
    warehouse: str | None
    supplier_id: str
    supplier: str
    lines: list[ReceiptLine]
    read_set: list[tuple[str, str]]


def purchase_receipts(ctx: Ctx, inp: ReceiptNumber) -> dict:
    """Read the named receipt, its stored lines and what each line has already returned."""
    number = inp.number.strip().upper()
    header = ctx.conn.execute(select(purchase_receipt).where(
        purchase_receipt.c.company_id == ctx.company_id, purchase_receipt.c.number == number)).mappings().first()
    if header is None:
        raise Refusal(f"There is no purchase receipt {number}.", "receipt_unknown", number=number)
    lines = _receipt_lines(ctx, header["id"])
    order_items = _order_line_items(ctx, [line["order_line_id"] for line in lines])
    names = _names(ctx, [{"item": item} for item in order_items.values()], "item", models.item)
    supplier = _names(ctx, [header], "supplier_id", models.party)[header["supplier_id"]]
    warehouse_id, warehouse = header["warehouse_id"], None
    read_set = [("purchase_receipt", header["id"]), ("party", header["supplier_id"])]
    if warehouse_id is not None:
        try:
            warehouse = next((row["name"] for row in _stock_warehouses(ctx)
                              if row["warehouse"] == warehouse_id), None)
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
        if warehouse is not None:
            read_set.append(("stock_warehouse", warehouse_id))

    returned = dict.fromkeys((line["id"] for line in lines), Decimal(0))
    if returned:
        source = purchase_return_line
        for row in ctx.conn.execute(select(source).where(
                source.c.company_id == ctx.company_id,
                source.c.receipt_line_id.in_(returned)).order_by(source.c.id)).mappings():
            returned[row["receipt_line_id"]] += row["quantity"]
            read_set.append(("purchase_return_line", row["id"]))
    detail = []
    for line in lines:
        order_line = line["order_line_id"]
        item_id = order_items[order_line]
        read_set.extend([("purchase_receipt_line", line["id"]), ("purchase_order_line", order_line),
                         ("item", item_id)])
        detail.append({"id": line["id"], "line": line["line_no"], "order_line_id": order_line,
                       "item_id": item_id, "item": names[item_id], "reason": line["reason"],
                       "received": format(line["received"], "f"), "rejected": format(line["rejected"], "f"),
                       "accepted": format(line["accepted"], "f"), "returned": fmt_qty(returned[line["id"]])})
    return {"id": header["id"], "number": header["number"], "status": header["status"],
            "receipt_date": header["receipt_date"].isoformat(), "supplier_id": header["supplier_id"], "supplier": supplier,
            "warehouse_id": warehouse_id, "warehouse": warehouse, "lines": detail, "read_set": [list(row) for row in sorted(set(read_set))]}


SERVICES = [Service("purchase_receipts", "read", ReceiptNumber, PurchaseReceipt, purchase_receipts)]
