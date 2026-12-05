"""The discrepancy report: order lines whose progress differs from the order.

Every line of every order that is not cancelled is read fresh through
the progress module; a line is listed when any flag applies: short
received, unbilled, over billed, rejected, returned, or a credit still
due. Each listed line carries its 2300 rest as its unbilled value, which
is negative when the bills cleared more than the receipts hold.
"""
from __future__ import annotations

import datetime as dt

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty

from . import order_tables as ot
from . import progress as pg

NAME = "get_discrepancy_report"
AMOUNTS = ("unbilled_value",)

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display(day) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


class GetDiscrepancyReport(Input):
    order: str | None = Field(default=None, max_length=30,
                              description="One order number, e.g. PO-2026-00001; empty means every order.")
    supplier: str | None = Field(default=None, max_length=200,
                                 description="Supplier name, if the owner named one.")
    as_of: dt.date | None = Field(default=None, description="The date the report is for; empty means today.")


def _flags(entry: dict, stock: bool) -> list[str]:
    """A line's flags in their fixed order.

    A service line has no receipt leg, so it is never short received and
    never unbilled; its billing base is what was ordered, as the over
    billed rule says. A credit is due only when the net billed quantity
    stands above the net received quantity.
    """
    found = []
    if stock and entry["received"] < entry["ordered"]:
        found.append("short_received")
    if stock and entry["received"] > entry["billed"]:
        found.append("unbilled")
    base = entry["received"] if stock else entry["ordered"]
    if entry["billed"] > base:
        found.append("over_billed")
    if entry["rejected"] > 0:
        found.append("rejected")
    if entry["returned"] > 0:
        found.append("returned")
    if entry["billed"] > base:
        found.append("uncredited")
    return found


def _stock_by_item(ctx: Ctx, item_ids) -> dict[str, bool]:
    ids = list(set(item_ids))
    if not ids:
        return {}
    rows = ctx.conn.execute(select(m.item.c.id, m.item.c.kind).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(ids))).all()
    return {row[0]: row[1] == "stock" for row in rows}


def get_discrepancy_report(ctx: Ctx, inp: GetDiscrepancyReport) -> Result:
    """The flagged lines of the orders that are not cancelled, with each line's rest."""
    supplier_id = None
    if inp.supplier is not None:
        supplier_id = masters.find_supplier(ctx, inp.supplier)["id"]
    only = None
    if inp.order is not None:
        only = pg.find_order(ctx, inp.order)
    day = inp.as_of or ctx.today
    rows = [dict(r) for r in ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id)).mappings()]
    rows = [r for r in rows if r["status"] != "cancelled"]
    if supplier_id is not None:
        rows = [r for r in rows if r["supplier_id"] == supplier_id]
    if only is not None:
        rows = [r for r in rows if r["id"] == only["id"]]
    rows.sort(key=lambda r: (r["order_date"], r["number"]))
    flagged: list[tuple] = []
    for order in rows:
        lines = pg.order_lines(ctx, order["id"])
        stock = _stock_by_item(ctx, [ln["item_id"] for ln in lines])
        for entry in pg.line_progress(ctx, order["id"]):
            marks = _flags(entry, stock.get(entry["item_id"], False))
            if marks:
                flagged.append((order, entry, marks))
    sh = Shown(ctx.currency)
    data_lines = []
    parts = []
    values = []
    for order, entry, marks in flagged:
        of = f"{order['number']} line {entry['line_no']}"
        value = sh.amount(entry["rest"], "unbilled_value", of)
        values.append(value)
        parts.append(f"{of} ({entry['item']}): ordered {fmt_qty(entry['ordered'])}, "
                     f"received {fmt_qty(entry['received'])}, billed {fmt_qty(entry['billed'])}, "
                     f"returned {fmt_qty(entry['returned'])}, credited {fmt_qty(entry['credited'])}; "
                     f"flags: {', '.join(marks)}; unbilled value {value} {ctx.currency}.")
        data_lines.append({"order": order["number"], "line": entry["line_no"], "item": entry["item"],
                           "ordered": fmt_qty(entry["ordered"]), "received": fmt_qty(entry["received"]),
                           "billed": fmt_qty(entry["billed"]), "returned": fmt_qty(entry["returned"]),
                           "credited": fmt_qty(entry["credited"]), "flags": marks})
    if not flagged:
        text = f"No order lines flag a discrepancy as of {_display(day)}."
    else:
        count = len(flagged)
        head = (f"{count} order line flags a discrepancy as of {_display(day)}:"
                if count == 1 else
                f"{count} order lines flag a discrepancy as of {_display(day)}:")
        text = " ".join([head, *parts])
    return Result(text, {"count": len(flagged), "as_of": day.isoformat(), "lines": data_lines},
                  values, sh.amounts)


def run(ctx: Ctx, inp: GetDiscrepancyReport) -> Result:
    return get_discrepancy_report(ctx, inp)


GET_DISCREPANCY_REPORT = Contract(
    NAME, "purchases", "read",
    "List the purchase order lines whose received, billed, returned or credited quantities differ "
    "from the order, with each line's unbilled value.",
    GetDiscrepancyReport, run=run, amounts=AMOUNTS)

CONTRACTS = [GET_DISCREPANCY_REPORT]

DECLARES = {"tool_areas": {NAME: ToolPlace(area="purchase_orders", place=500)}}
