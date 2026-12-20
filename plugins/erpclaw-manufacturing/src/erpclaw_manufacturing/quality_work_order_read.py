"""Read a work order's finished item, quantities and completion tracking for other apps."""
from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import fmt_qty

from .contracts.kit import _warehouse_row
from .contracts.work_order import order_row
from .work_order_cost import progress


class WorkOrderNumber(ServiceModel):
    number: str


class Completion(ServiceModel):
    id: str
    completion: int
    good: str
    lot_id: str | None
    lot: str | None
    serial_id: str | None
    serial: str | None


class WorkOrder(ServiceModel):
    id: str
    number: str
    item_id: str
    item: str
    warehouse_id: str
    warehouse: str
    state: str
    ordered: str
    good: str
    scrapped: str
    completions: list[Completion]
    read_set: list[tuple[str, str]]


def work_order(ctx: Ctx, inp: WorkOrderNumber) -> dict:
    """Read one issued work-order number with its finished item and ordered completions."""
    number = inp.number.strip().upper()
    row = order_row(ctx, number)
    if row is None or row["number"] != number:
        raise Refusal(f"There is no work order {number}.", "order_unknown", number=number)
    item = models.item
    item_id = row["finished_item_id"]
    name = ctx.conn.execute(select(item.c.name).where(
        item.c.company_id == ctx.company_id, item.c.id == item_id)).scalar_one()
    warehouse = _warehouse_row(ctx, {"id": item_id}, row["warehouse_id"])
    done = progress(ctx, row["id"])
    read_set = [("mfg_work_order", row["id"]), ("item", item_id), ("stock_warehouse", warehouse["id"])]
    completions = []
    for part in done.completions:
        completions.append({"id": part["id"], "completion": part["completion_no"], "good": part["good"],
                            "lot_id": part["lot_id"], "lot": part["lot"],
                            "serial_id": part["serial_id"], "serial": part["serial"]})
        read_set.append(("mfg_work_order_completion", part["id"]))
    return {"id": row["id"], "number": row["number"], "item_id": item_id, "item": name,
            "warehouse_id": warehouse["id"], "warehouse": warehouse["name"], "state": row["status"],
            "ordered": row["qty"], "good": fmt_qty(done.good), "scrapped": fmt_qty(done.scrapped),
            "completions": completions, "read_set": [list(dependency) for dependency in read_set]}


SERVICE = Service("work_order", "read", WorkOrderNumber, WorkOrder, work_order)
