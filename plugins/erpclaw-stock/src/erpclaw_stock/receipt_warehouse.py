"""An item's receipt warehouse, for order lines and the reorder read: where a receipt with no
warehouse named puts the item's goods.

The one read other plugins use to learn it: the item's own default warehouse, else the
company's, in the goods-received destination order. It never refuses for "none found": when
stock does not keep the item, the books have no warehouse, or two or more warehouses and
neither default, it answers no warehouse with `why` `none`, and the warehouse names when
there are two or more.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel

from . import service as s

NAME = "receipt_warehouse"


class ReceiptWarehouseIn(ServiceModel):
    item: str


class ReceiptWarehouseOut(ServiceModel):
    item: str
    warehouse: str | None
    name: str | None
    why: str
    warehouses: list[str]


def receipt_warehouse(ctx: Ctx, item_id: str) -> dict:
    """The item's receipt warehouse: its own default, else the company's; no warehouse with
    `why` `none` when stock does not keep the item or neither default names one."""
    try:
        kept = s.stock_item(ctx, item_id)
    except Refusal as exc:
        if exc.code != "not_stock_item":
            raise
        kept = None
    rows = s.warehouses(ctx)
    names = [row["name"] for row in rows] if len(rows) >= 2 else []
    if kept is None:
        return {"item": item_id, "warehouse": None, "name": None, "why": "none",
                "warehouses": names}
    if kept["default_warehouse_id"] is not None:
        found = s.warehouse(ctx, kept["default_warehouse_id"])
        return {"item": item_id, "warehouse": found["id"], "name": found["name"],
                "why": "item_default", "warehouses": names}
    default = next((row for row in rows if row["is_default"]), None)
    if default is not None:
        return {"item": item_id, "warehouse": default["id"], "name": default["name"],
                "why": "company_default", "warehouses": names}
    return {"item": item_id, "warehouse": None, "name": None, "why": "none", "warehouses": names}


def receipt_warehouse_fn(ctx: Ctx, inp: ReceiptWarehouseIn) -> dict:
    """An item's receipt warehouse for the calling plugin: ids and names, never a refusal."""
    return receipt_warehouse(ctx, inp.item)


RECEIPT_WAREHOUSE = Service(NAME, "read", ReceiptWarehouseIn, ReceiptWarehouseOut, receipt_warehouse_fn)

SERVICES = [RECEIPT_WAREHOUSE]
