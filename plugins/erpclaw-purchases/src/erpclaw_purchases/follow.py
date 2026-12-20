"""Follow up purchase orders: the open lines, the unconfirmed orders, the supplier's
confirmation, and the daily read of what needs chasing.

The open lines come from `open_lines`, the one seam other readers share: the
stock lines of orders that are neither closed nor cancelled, with goods still
due. The daily read counts late lines, orders unconfirmed past 14 days, and
the value received but not billed; it writes nothing. Recording a confirmation
stores the supplier's number and date without posting anything.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import datetime as dt
import hashlib
import json

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import (Contract, Input, Preview, Result, Service, ServiceModel, Shown,
                                    WriteContract)
from erpclaw_core.declarations import DueWork, ToolPlace
from erpclaw_core.money import fmt_qty, quantize, to_decimal

from . import order_tables as ot
from . import progress as pg

OPEN_NAME = "list_open_purchase_lines"
UNCONFIRMED_NAME = "list_unconfirmed_orders"
CONFIRM_NAME = "record_order_confirmation"
FINAL = ("closed", "cancelled")
PAST_DAYS = 14


def open_lines(ctx: Ctx, *, item_id: str | None = None, warehouse_id: str | None = None) -> list[dict]:
    """The open lines of the books' purchase orders: stock lines of orders that
    are neither closed nor cancelled, with goods still due.

    One dict per line: the order number, the line number, the item name, the
    stored warehouse (none when the line names none), and the ordered,
    received and still-due (open) quantities as exact decimals. In order
    number, then line number order. Narrow by item or warehouse id when given.
    """
    orders = [dict(r) for r in ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.status.notin_(FINAL))).mappings()]
    out = []
    for order in sorted(orders, key=lambda o: o["number"]):
        lines = pg.order_lines(ctx, order["id"])
        if not lines:
            continue
        kinds = {r["id"]: r["kind"] for r in ctx.conn.execute(select(
            m.item.c.id, m.item.c.kind).where(
            m.item.c.company_id == ctx.company_id,
            m.item.c.id.in_([ln["item_id"] for ln in lines]))).mappings()}
        entries = {e["line_no"]: e for e in pg.line_progress(ctx, order["id"])}
        for ln in lines:
            if item_id is not None and ln["item_id"] != item_id:
                continue
            if warehouse_id is not None and ln["warehouse_id"] != warehouse_id:
                continue
            if kinds.get(ln["item_id"]) != "stock":
                continue
            entry = entries[ln["line_no"]]
            if entry["still_due"] <= 0:
                continue
            out.append({"order": order["number"], "line": ln["line_no"], "item": entry["item"],
                        "warehouse": ln["warehouse_id"], "ordered": entry["ordered"],
                        "received": entry["received"], "open": entry["still_due"]})
    return out


def _open_orders(ctx: Ctx) -> list[dict]:
    """Every purchase order that is neither closed nor cancelled, by number."""
    return sorted([dict(r) for r in ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.status.notin_(FINAL))).mappings()], key=lambda o: o["number"])


def _stored_lines(ctx: Ctx, orders: list[dict]) -> dict[tuple[str, int], dict]:
    """Each open order's stored lines, by order number and line number."""
    found = {}
    for order in orders:
        for ln in pg.order_lines(ctx, order["id"]):
            found[(order["number"], ln["line_no"])] = ln
    return found


def _unconfirmed(ctx: Ctx) -> list[dict]:
    """Sent orders with no confirmation that are neither closed nor cancelled,
    oldest send first: an order with a receipt and no confirmation stays."""
    q = select(ot.purchase_order, m.party.c.name.label("supplier")).join(
        m.party, (m.party.c.id == ot.purchase_order.c.supplier_id)
        & (m.party.c.company_id == ot.purchase_order.c.company_id)).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.sent_at.is_not(None),
        ot.purchase_order.c.confirmed_at.is_(None),
        ot.purchase_order.c.status.notin_(FINAL)).order_by(
        ot.purchase_order.c.sent_at, ot.purchase_order.c.number)
    return [dict(r) for r in ctx.conn.execute(q).mappings()]


class ListOpenPurchaseLines(Input):
    late_only: bool = Field(default=False, description="Show only lines past their expected date.")
    supplier: str | None = Field(default=None, max_length=200,
                                 description="Supplier name, if the owner named one.")
    as_of: dt.date | None = Field(
        default=None, description="The date lateness is read against (ISO); leave out for today.")


class ListUnconfirmedOrders(Input):
    as_of: dt.date | None = Field(
        default=None, description="The date waiting days count to (ISO); leave out for today.")


class RecordOrderConfirmation(Input):
    order: str = Field(max_length=30, description="The order number, e.g. PO-2026-00001.")
    confirmation: str = Field(min_length=1, max_length=60,
                              description="The supplier's confirmation number, as typed.")
    date: dt.date | None = Field(
        default=None, description="The confirmation date (ISO); leave out for today.")


def list_open_purchase_lines(ctx: Ctx, inp: ListOpenPurchaseLines) -> Result:
    """The open lines of purchase orders: what is still due, and what is late."""
    as_of = inp.as_of or ctx.today
    supplier_id, who = None, ""
    if inp.supplier is not None:
        supplier = masters.find_supplier(ctx, inp.supplier)
        supplier_id, who = supplier["id"], f" for {supplier['name']}"
    orders = [o for o in _open_orders(ctx) if supplier_id is None or o["supplier_id"] == supplier_id]
    stored = _stored_lines(ctx, orders)
    rows = []
    for entry in open_lines(ctx):
        ln = stored.get((entry["order"], entry["line"]))
        if ln is None:
            continue
        late = ln["expected_date"] < as_of
        if inp.late_only and not late:
            continue
        value = quantize(entry["open"] * pg.net_rate(ln), ctx.currency)
        rows.append({"order": entry["order"], "line": entry["line"], "item": entry["item"],
                     "ordered": entry["ordered"], "received": entry["received"], "open": entry["open"],
                     "expected_date": ln["expected_date"], "late": late,
                     "days_late": (as_of - ln["expected_date"]).days if late else 0, "value": value})
    rows.sort(key=lambda r: (r["expected_date"], r["order"], r["line"]))
    label = "Late purchase lines" if inp.late_only else "Open purchase lines"
    head = f"{label} as of {as_of:%d %b %Y}{who}: {len(rows)}."
    if as_of < ctx.today:
        head += " A past date reads the rows as they are now."
    if not rows:
        return Result(head, {"count": 0, "as_of": as_of.isoformat(), "lines": []})
    sh, shown = Shown(ctx.currency), []
    lines = [head]
    data = []
    for r in rows:
        figure = sh.amount(r["value"], "still_due_value", f"{r['order']} line {r['line']}")
        shown.append(figure)
        when = f"{r['days_late']} days late" if r["late"] else "on time"
        lines.append(f"  {r['order']} line {r['line']}: {fmt_qty(r['open'])} x {r['item']} still due "
                     f"of {fmt_qty(r['ordered'])} ordered, expected {r['expected_date']:%d %b %Y}, "
                     f"{when}: {figure} {ctx.currency}.")
        data.append({"order": r["order"], "line": r["line"], "item": r["item"],
                     "ordered": fmt_qty(r["ordered"]), "received": fmt_qty(r["received"]),
                     "still_due": fmt_qty(r["open"]), "expected_date": r["expected_date"].isoformat(),
                     "late": r["late"], "days_late": r["days_late"]})
    return Result("\n".join(lines), {"count": len(rows), "as_of": as_of.isoformat(), "lines": data},
                  shown, sh.amounts)


def list_unconfirmed_orders(ctx: Ctx, inp: ListUnconfirmedOrders) -> Result:
    """Sent purchase orders the supplier has not confirmed, with waiting days."""
    as_of = inp.as_of or ctx.today
    rows = _unconfirmed(ctx)
    head = f"Unconfirmed purchase orders as of {as_of:%d %b %Y}: {len(rows)}."
    if not rows:
        return Result(head, {"count": 0, "as_of": as_of.isoformat(), "orders": []})
    sh, shown = Shown(ctx.currency), []
    lines = [head]
    data = []
    for r in rows:
        waiting = (as_of - r["sent_at"]).days
        past = waiting > PAST_DAYS
        figure = sh.amount(r["total"], "total", r["number"])
        shown.append(figure)
        mark = ", past 14 days" if past else ""
        lines.append(f"  {r['number']} for {r['supplier']}, sent {r['sent_at']:%d %b %Y}, "
                     f"waiting {waiting} days{mark}: {figure} {ctx.currency}.")
        data.append({"number": r["number"], "supplier": r["supplier"],
                     "sent_at": r["sent_at"].isoformat(), "waiting_days": waiting,
                     "past_14_days": past, "total": str(r["total"])})
    return Result("\n".join(lines), {"count": len(rows), "as_of": as_of.isoformat(), "orders": data},
                  shown, sh.amounts)


@dataclass(frozen=True)
class ConfirmationPlan:
    order: dict
    supplier_name: str
    when: date
    still: tuple
    filled_date: bool


def _refuse_final(order: dict) -> None:
    """A cancelled or closed order takes no confirmation."""
    if order["status"] == "cancelled":
        raise Refusal(f"{order['number']} is cancelled, so no confirmation can be recorded.",
                      "order_cancelled", field="order")
    if order["status"] == "closed":
        raise Refusal(f"{order['number']} is closed, so no confirmation can be recorded.",
                      "order_closed", field="order")


def _plan_confirmation(ctx: Ctx, inp: RecordOrderConfirmation) -> ConfirmationPlan:
    order = pg.find_order(ctx, inp.order)
    _refuse_final(order)
    supplier = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == order["supplier_id"]
    )).scalar_one_or_none() or order["supplier_id"]
    still = tuple((e["line_no"], e["still_due"]) for e in pg.line_progress(ctx, order["id"]))
    return ConfirmationPlan(order, supplier, inp.date or ctx.today, still, inp.date is None)


def _confirmation_token(card, plan: ConfirmationPlan) -> str:
    body = {"card": card.as_dict(),
            "order": [plan.order["id"], plan.order["status"], str(plan.order["confirmed_at"]),
                      plan.order["confirmation_no"]],
            "still": [[n, str(due)] for n, due in plan.still]}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def preview_confirmation(ctx: Ctx, inp: RecordOrderConfirmation) -> Preview:
    plan = _plan_confirmation(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record an order confirmation")
    sh.line("Order", plan.order["number"])
    sh.line("Supplier", plan.supplier_name)
    sh.line("Confirmation", inp.confirmation)
    total = sh.amount(to_decimal(plan.order["total"]))
    sh.line("Total", f"{total} {ctx.currency}")
    figures = [sh.quantity(fmt_qty(due)) for _, due in plan.still]
    sh.line("Still due", ", ".join(figures))
    sh.book("Nothing is posted.")
    if plan.filled_date:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    card = sh.card()
    return Preview(card, _confirmation_token(card, plan))


def read_set_confirmation(ctx: Ctx, inp: RecordOrderConfirmation) -> list[tuple[str, str]]:
    plan = _plan_confirmation(ctx, inp)
    out = [("company", ctx.company_id), ("party", plan.order["supplier_id"]),
           ("purchase_order", plan.order["id"])]
    out += [("purchase_order_line", ln["id"]) for ln in pg.order_lines(ctx, plan.order["id"])]
    return out


def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed confirmation by its operation key, from its outcome row (the order row carries no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


def commit_confirmation(ctx: Ctx, inp: RecordOrderConfirmation, key: str) -> Result:
    plan = _plan_confirmation(ctx, inp)
    order = pg.lock_order(ctx, plan.order["id"])
    _refuse_final(order)
    if order["confirmed_at"] is None:
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == order["id"]).values(
            confirmation_no=inp.confirmation, confirmed_at=plan.when))
        order = {**order, "confirmation_no": inp.confirmation, "confirmed_at": plan.when}
    else:
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == order["id"]).values(confirmation_no=inp.confirmation))
        order = {**order, "confirmation_no": inp.confirmation}
    status = pg.recompute_status(ctx, order)
    audit(ctx, CONFIRM_NAME, "purchase_order", order["id"],
          detail={"number": order["number"], "confirmation_no": inp.confirmation, "status": status})
    return Result(f"Recorded confirmation {inp.confirmation} for purchase order {order['number']} "
                  f"from {plan.supplier_name}.", {"number": order["number"]})


class DueWorkIn(ServiceModel):
    date: dt.date | None = None


class DueWorkOut(ServiceModel):
    count: int
    summary: str


def due_work_fn(ctx: Ctx, inp: DueWorkIn) -> dict:
    """The purchase work that is due: late lines, orders unconfirmed past 14
    days, and the value received but not billed. A read: it writes nothing."""
    as_of = inp.date or ctx.today
    orders = _open_orders(ctx)
    stored = _stored_lines(ctx, orders)
    late = 0
    for entry in open_lines(ctx):
        ln = stored.get((entry["order"], entry["line"]))
        if ln is not None and ln["expected_date"] < as_of:
            late += 1
    unconfirmed = sum(1 for r in _unconfirmed(ctx) if (as_of - r["sent_at"]).days > PAST_DAYS)
    rest = sum((e["rest"] for o in orders for e in pg.line_progress(ctx, o["id"])), to_decimal(0))
    parts = []
    if late:
        parts.append("1 purchase order line is late." if late == 1 else
                     f"{late} purchase order lines are late.")
    if unconfirmed:
        parts.append("1 purchase order waits for confirmation past 14 days." if unconfirmed == 1 else
                     f"{unconfirmed} purchase orders wait for confirmation past 14 days.")
    if rest > 0:
        parts.append("Received goods wait to be billed.")
    if not parts:
        return {"count": 0, "summary": "No purchase work is due."}
    return {"count": late + unconfirmed + (1 if rest > 0 else 0), "summary": " ".join(parts)}


DUE_WORK = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work_fn)


def run_open(ctx: Ctx, inp: ListOpenPurchaseLines) -> Result:
    return list_open_purchase_lines(ctx, inp)


def run_unconfirmed(ctx: Ctx, inp: ListUnconfirmedOrders) -> Result:
    return list_unconfirmed_orders(ctx, inp)


def preview(ctx: Ctx, inp: RecordOrderConfirmation) -> Preview:
    return preview_confirmation(ctx, inp)


def read_set(ctx: Ctx, inp: RecordOrderConfirmation) -> list[tuple[str, str]]:
    return read_set_confirmation(ctx, inp)


def commit(ctx: Ctx, inp: RecordOrderConfirmation, key: str) -> Result:
    return commit_confirmation(ctx, inp, key)


LIST_OPEN_PURCHASE_LINES = Contract(
    OPEN_NAME, "purchases", "read",
    "List the open lines of purchase orders: what is still due, and what is late.",
    ListOpenPurchaseLines, run=run_open, amounts=("still_due_value",))

LIST_UNCONFIRMED_ORDERS = Contract(
    UNCONFIRMED_NAME, "purchases", "read",
    "List sent purchase orders the supplier has not confirmed, with waiting days.",
    ListUnconfirmedOrders, run=run_unconfirmed, amounts=("total",))

RECORD_ORDER_CONFIRMATION = WriteContract(
    CONFIRM_NAME, "purchases", "write",
    "Record a supplier's confirmation of a purchase order, by its number.",
    RecordOrderConfirmation, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=_committed, moves_money=False, policy_class="routine", amounts=())

CONTRACTS = [LIST_OPEN_PURCHASE_LINES, LIST_UNCONFIRMED_ORDERS, RECORD_ORDER_CONFIRMATION]

SERVICES = [DUE_WORK]

DECLARES = {
    "tool_areas": {OPEN_NAME: ToolPlace(area="purchase_orders", place=40),
                   UNCONFIRMED_NAME: ToolPlace(area="purchase_orders", place=50),
                   CONFIRM_NAME: ToolPlace(area="purchase_orders", place=60)},
    "due_work": [DueWork(service="due_work", batches=[])],
}
