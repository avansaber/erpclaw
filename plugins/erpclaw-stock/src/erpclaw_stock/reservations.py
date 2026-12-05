"""Promised stock: reservations against an order, a job or a named need.

A reservation promises units of an item in a warehouse without moving them: free stock is what is on
hand less what the open reservations still hold. A reservation moves no stock and posts nothing; the
issue path consumes it, and the owner frees it back by card. What is used or freed comes from the use
and release rows, never from a mark on the reservation; an order that is cancelled now frees every
reservation that names it, counted when read.

The order is the sales order's number as text, read through shared metadata for its number and
status; this plugin keeps no reference to the sales row.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Service, ServiceModel, Shown, WriteContract
from erpclaw_core.db import metadata
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.text import same_text

from . import service as s
from . import tables as t
from .opening_stock import _warehouse

NAME = "reserve_stock"
RELEASE_NAME = "release_reservation"

ZERO = Decimal(0)


def _amount(value):
    """A quantity above zero, refused as a bad amount with its field and value."""
    try:
        return s.parse_qty(value, field="quantity")
    except Refusal as exc:
        raise Refusal(exc.message, "bad_amount", **exc.data) from None


Number = Annotated[Decimal, BeforeValidator(_amount)]


class ReserveStock(Input):
    item: str = Field(min_length=1, max_length=200,
                      description="The item name exactly as said.")
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="The warehouse only if named; otherwise the default warehouse.")
    quantity: Number = Field(description="How many to promise, in the item's stock unit.")
    purpose: str = Field(min_length=1, max_length=200,
                         description="Why the stock is promised: a job name or a note.")
    order: str | None = Field(default=None, min_length=1, max_length=40,
                              description="The sales order number, only if promised against an order.")
    wanted_date: dt.date | None = Field(default=None,
                                        description="When the stock is wanted, only if a date was said (ISO).")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ReleaseReservation(Input):
    reservation: str = Field(min_length=1, max_length=40,
                             description="The reservation number, such as RSV-2026-00001.")
    quantity: Number | None = Field(default=None,
                                    description="How many to free; left out, all still open.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _sales_orders(ctx: Ctx) -> list[tuple[str, str]]:
    """Number and status of the company's sales orders, through shared metadata: this plugin never imports
    another plugin's package. In number order, so a repeated read meets the rows in one order."""
    table = metadata.tables["sales_order"]
    return [(r["number"], r["status"]) for r in ctx.conn.execute(
        select(table.c.number, table.c.status).where(
            table.c.company_id == ctx.company_id).order_by(table.c.number)).mappings()]


def _find_order(rows: list[tuple[str, str]], said: str) -> tuple[str, str] | None:
    """The order said, compared as names compare; None when no row fits. An exact number meets first, then
    a name that reads the same, so the owner's typing meets the stored number."""
    for number, status in rows:
        if number == said:
            return number, status
    for number, status in rows:
        if same_text(number, said):
            return number, status
    return None


def _cancelled(ctx: Ctx, numbers: set[str]) -> set[str]:
    """The numbers of the set whose sales order is cancelled now. A number no order holds counts as kept:
    what cannot be shown freed stays promised, so stock is never promised twice."""
    if not numbers:
        return set()
    rows = _sales_orders(ctx)
    exact = {number: status for number, status in rows}
    out = set()
    for said in numbers:
        status = exact.get(said)
        if status is None:
            hit = next((row for row in rows if same_text(row[0], said)), None)
            status = hit[1] if hit is not None else None
        if status == "cancelled":
            out.add(said)
    return out


def _use_sums(ctx: Ctx, reservation_ids: list[str]) -> dict[str, Decimal]:
    """Live used quantities by reservation: a use counts while its entry stands, so an issue that was
    reversed frees its use again."""
    if not reservation_ids:
        return {}
    uses = [dict(r) for r in ctx.conn.execute(select(t.reservation_use).where(
        t.reservation_use.c.company_id == ctx.company_id,
        t.reservation_use.c.reservation_id.in_(reservation_ids))).mappings()]
    if not uses:
        return {}
    entry_ids = list({u["entry_id"] for u in uses})
    entries = [dict(r) for r in ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id,
        (t.entry.c.id.in_(entry_ids)) | (t.entry.c.reverses_entry_id.in_(entry_ids)))).mappings()]
    live = {e["id"] for e in s.live_entries(entries)}
    out: dict[str, Decimal] = {}
    for u in uses:
        if u["entry_id"] in live:
            out[u["reservation_id"]] = out.get(u["reservation_id"], ZERO) + u["qty"]
    return out


def _release_sums(ctx: Ctx, reservation_ids: list[str]) -> dict[str, Decimal]:
    """Freed quantities by reservation, from its release rows."""
    if not reservation_ids:
        return {}
    out: dict[str, Decimal] = {}
    for rid, qty in ctx.conn.execute(select(
            t.reservation_release.c.reservation_id, t.reservation_release.c.qty).where(
            t.reservation_release.c.company_id == ctx.company_id,
            t.reservation_release.c.reservation_id.in_(reservation_ids))).all():
        out[rid] = out.get(rid, ZERO) + qty
    return out


def free_quantity(ctx: Ctx, item_id: str, warehouse_id: str | None = None) -> dict:
    """Free stock of one item, the one place the figure comes from: on hand from the heads less the open
    rest of its open reservations, each its quantity less live uses less releases. A reservation whose
    order is now cancelled counts as freed. One row for each warehouse asked: the warehouse alone when
    named, else every warehouse of the company, each with its on hand, reserved and free; and the read
    set of the heads and the reservation rows the figures came from."""
    reservations = [dict(r) for r in ctx.conn.execute(select(t.reservation).where(
        t.reservation.c.company_id == ctx.company_id, t.reservation.c.item_id == item_id,
        *((t.reservation.c.warehouse_id == warehouse_id,) if warehouse_id is not None else ())).order_by(
        t.reservation.c.number)).mappings()]
    ids = [r["id"] for r in reservations]
    freed_orders = _cancelled(ctx, {r["order_number"] for r in reservations if r["order_number"]})
    uses = _use_sums(ctx, ids)
    freed = _release_sums(ctx, ids)
    reserved: dict[str, Decimal] = {}
    for r in reservations:
        if r["order_number"] in freed_orders:
            continue
        rest = r["qty"] - uses.get(r["id"], ZERO) - freed.get(r["id"], ZERO)
        if rest > 0:
            reserved[r["warehouse_id"]] = reserved.get(r["warehouse_id"], ZERO) + rest
    heads = {h["warehouse_id"]: h for h in s.stock_heads(ctx, item_id, warehouse_id)}
    want = [warehouse_id] if warehouse_id is not None else [w["id"] for w in s.warehouses(ctx)]
    rows, read_set = [], []
    for wid in want:
        head = heads.get(wid)
        on_hand = head["qty"] if head is not None else ZERO
        held = reserved.get(wid, ZERO)
        free = on_hand - held
        rows.append({"warehouse_id": wid, "on_hand": on_hand, "reserved": held,
                     "free": free if free > 0 else ZERO})
        if head is not None:
            read_set.append(("stock_head", head["id"]))
    read_set += [("stock_reservation", r["id"]) for r in reservations]
    return {"warehouses": rows, "read_set": read_set}


def _default_warehouse(ctx: Ctx, stock_item: dict) -> dict:
    """The warehouse a reserve takes when none is named: the item's own default, else the company's."""
    if stock_item["default_warehouse_id"] is not None:
        return s.warehouse(ctx, stock_item["default_warehouse_id"])
    whs = s.warehouses(ctx)
    default = next((w for w in whs if w["is_default"]), None)
    if default is not None:
        return default
    if not whs:
        raise Refusal("These books have no warehouses; add one before reserving stock.", "no_warehouse")
    names = [w["name"] for w in whs]
    raise Refusal(f"Which warehouse holds the stock to reserve: {'; '.join(names)}?", "warehouse_ambiguous",
                  options=names, field="warehouse",
                  choices=[{"label": n, "ref": n} for n in names])


@dataclass
class ReservePlan:
    item: dict
    warehouse: dict
    qty: Decimal
    qty_text: str
    purpose: str
    order_number: str | None
    wanted_date: dt.date | None
    free_after: Decimal
    filled_warehouse: bool
    read_set: list[tuple[str, str]]


def plan_reserve(ctx: Ctx, inp: ReserveStock, *, lock: bool = False) -> ReservePlan:
    """Check, resolve and price the whole reserve without writing or taking a number: the stock item, the
    warehouse, the free figure, then the order. The quantity parsed on the way in, above zero."""
    item = masters.find_item(ctx, inp.item)
    if item["kind"] != "stock":
        raise Refusal(f"{item['name']} is a service item, so it cannot be reserved as stock.", "item_not_stock")
    if inp.warehouse is not None:
        warehouse, filled = _warehouse(ctx, inp.warehouse), False
    else:
        warehouse, filled = _default_warehouse(ctx, s.stock_item(ctx, item["id"])), True
    if lock:
        s.head(ctx, item["id"], warehouse["id"], lock=True)
    found = free_quantity(ctx, item["id"], warehouse["id"])
    free = found["warehouses"][0]["free"]
    if inp.quantity > free:
        raise Refusal(f"Only {fmt_qty(free)} {item['unit']} of {item['name']} are free in "
                      f"{warehouse['name']}; {fmt_qty(inp.quantity)} were asked.", "reservation_short",
                      item=item["name"], asked=fmt_qty(inp.quantity), free=fmt_qty(free))
    order_number = None
    if inp.order is not None and inp.order.strip():
        said = inp.order.strip()
        hit = _find_order(_sales_orders(ctx), said)
        if hit is None:
            raise Refusal(f"I can't find sales order '{said}'.", "order_unknown")
        if hit[1] in ("cancelled", "completed"):
            raise Refusal(f"Sales order {hit[0]} is {hit[1]}; a reservation needs an open order.",
                          "order_closed", order=hit[0], status=hit[1])
        order_number = hit[0]
    purpose = inp.purpose.strip()
    if not purpose:
        raise Refusal("Give the purpose of the reservation.", "purpose_missing")
    rows = {("company", ctx.company_id), ("item", item["id"]), ("stock_warehouse", warehouse["id"])}
    rows.update(found["read_set"])
    return ReservePlan(item, warehouse, inp.quantity, fmt_qty(inp.quantity), purpose, order_number,
                       inp.wanted_date, free - inp.quantity, filled, sorted(rows))


def preview_reserve(ctx: Ctx, inp: ReserveStock) -> Preview:
    plan = plan_reserve(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Reserve stock")
    sh.line("Item", f"{plan.item['name']}: {sh.quantity(plan.qty_text)} {plan.item['unit']} in "
                    f"{plan.warehouse['name']}")
    sh.line("Purpose", plan.purpose)
    if plan.order_number is not None:
        sh.line("Order", plan.order_number)
    if plan.wanted_date is not None:
        sh.line("Wanted date", plan.wanted_date.isoformat())
    sh.line("Free after", f"{sh.quantity(fmt_qty(plan.free_after))} {plan.item['unit']} free in "
                          f"{plan.warehouse['name']}")
    sh.book("Nothing is posted. Stock stays where it is.")
    if plan.filled_warehouse:
        sh.filled("warehouse", plan.warehouse["name"], "default",
                  f"{plan.warehouse['name']}: you did not name a warehouse, so the default warehouse is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps(
        {"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def reserve_read_set(ctx: Ctx, inp: ReserveStock) -> list[tuple[str, str]]:
    return plan_reserve(ctx, inp).read_set


def commit_reserve(ctx: Ctx, inp: ReserveStock, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_reserve(ctx, inp, lock=True)
    s.check_fresh(ctx, [], plan.read_set)
    number = next_number(ctx, "RSV", ctx.today)
    ctx.conn.execute(t.reservation.insert().values(
        id=new_id(), company_id=ctx.company_id, number=number, item_id=plan.item["id"],
        warehouse_id=plan.warehouse["id"], qty=plan.qty_text, purpose=plan.purpose,
        order_number=plan.order_number, wanted_date=plan.wanted_date, operation_key=key,
        created_by=ctx.actor, created_at=now()))
    return Result(f"Reserved {plan.qty_text} {plan.item['unit']} of {plan.item['name']} in "
                  f"{plan.warehouse['name']}: {number}.", {"number": number}, [], [])


def find_reservation(ctx: Ctx, said: str) -> dict:
    """The reservation by its number, compared as names compare; an unknown one refuses."""
    want = said.strip()
    rows = [dict(r) for r in ctx.conn.execute(select(t.reservation).where(
        t.reservation.c.company_id == ctx.company_id).order_by(t.reservation.c.number)).mappings()]
    for row in rows:
        if row["number"] == want:
            return row
    for row in rows:
        if same_text(row["number"], want):
            return row
    raise Refusal(f"I can't find a reservation called '{said}'.", "reservation_unknown")


def _rest_of(ctx: Ctx, reservation: dict) -> Decimal:
    """The reservation's still-open quantity: its quantity less live uses less releases, or nothing when its
    order is now cancelled. Used stock stays used: only the open rest can be freed."""
    if reservation["order_number"] is not None \
            and reservation["order_number"] in _cancelled(ctx, {reservation["order_number"]}):
        return ZERO
    rest = reservation["qty"] - _use_sums(ctx, [reservation["id"]]).get(reservation["id"], ZERO) \
        - _release_sums(ctx, [reservation["id"]]).get(reservation["id"], ZERO)
    return rest if rest > 0 else ZERO


def _rest_rows(ctx: Ctx, reservation_id: str) -> list[tuple[str, str]]:
    """The use and release rows the open rest came from, for the read set: a row that lands after the card
    was shown ends the card instead of freeing twice."""
    rows = []
    for table in (t.reservation_use, t.reservation_release):
        rows += [(table.name, r[0]) for r in ctx.conn.execute(select(table.c.id).where(
            table.c.company_id == ctx.company_id,
            table.c.reservation_id == reservation_id)).all()]
    return rows


@dataclass
class ReleasePlan:
    reservation: dict
    item: dict
    warehouse: dict
    freed: Decimal
    freed_text: str
    free_after: Decimal
    read_set: list[tuple[str, str]]


def plan_release(ctx: Ctx, inp: ReleaseReservation, *, lock: bool = False) -> ReleasePlan:
    """Check and resolve the whole release without writing: the reservation, its open rest, then the quantity
    against it. An empty quantity frees all still open."""
    reservation = find_reservation(ctx, inp.reservation)
    item = s.company_item(ctx, reservation["item_id"])
    warehouse = s.warehouse(ctx, reservation["warehouse_id"])
    if lock:
        s.head(ctx, item["id"], warehouse["id"], lock=True)
    rest = _rest_of(ctx, reservation)
    if rest <= 0:
        raise Refusal(f"{reservation['number']} has nothing still open.", "reservation_closed",
                      reservation=reservation["number"])
    qty = rest if inp.quantity is None else inp.quantity
    if qty > rest:
        raise Refusal(f"Only {fmt_qty(rest)} of {reservation['number']} are still open; {fmt_qty(qty)} were "
                      "asked to free.", "bad_amount", reservation=reservation["number"],
                      open=fmt_qty(rest), asked=fmt_qty(qty))
    found = free_quantity(ctx, item["id"], warehouse["id"])
    rows = {("company", ctx.company_id), ("item", item["id"]), ("stock_warehouse", warehouse["id"]),
            ("stock_reservation", reservation["id"])}
    rows.update(found["read_set"])
    rows.update(_rest_rows(ctx, reservation["id"]))
    return ReleasePlan(reservation, item, warehouse, qty, fmt_qty(qty),
                       found["warehouses"][0]["free"] + qty, sorted(rows))


def preview_release(ctx: Ctx, inp: ReleaseReservation) -> Preview:
    plan = plan_release(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Release reservation")
    sh.line("Reservation", plan.reservation["number"])
    sh.line("Freed", f"{sh.quantity(plan.freed_text)} {plan.item['unit']} freed")
    sh.line("Free after", f"{sh.quantity(fmt_qty(plan.free_after))} {plan.item['unit']} free in "
                          f"{plan.warehouse['name']}")
    sh.book("Nothing is posted. Stock stays where it is.")
    card = sh.card()
    token = hashlib.sha256(json.dumps(
        {"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def release_read_set(ctx: Ctx, inp: ReleaseReservation) -> list[tuple[str, str]]:
    return plan_release(ctx, inp).read_set


def commit_release(ctx: Ctx, inp: ReleaseReservation, key: str) -> Result:
    s.authorize(ctx, None, RELEASE_NAME)
    plan = plan_release(ctx, inp, lock=True)
    s.check_fresh(ctx, [], plan.read_set)
    ctx.conn.execute(t.reservation_release.insert().values(
        id=new_id(), company_id=ctx.company_id, reservation_id=plan.reservation["id"], qty=plan.freed_text,
        operation_key=key, created_by=ctx.actor, created_at=now()))
    return Result(f"Freed {plan.freed_text} {plan.item['unit']} from {plan.reservation['number']}.",
                  {"number": plan.reservation["number"]}, [], [])


class FreeQuantityIn(ServiceModel):
    item: str
    warehouse: str | None = None


class FreeWarehouseOut(ServiceModel):
    warehouse: str
    on_hand: str
    reserved: str
    free: str


class FreeQuantityOut(ServiceModel):
    warehouses: list[FreeWarehouseOut]
    read_set: list[list[str]]


def free_quantity_fn(ctx: Ctx, inp: FreeQuantityIn) -> dict:
    """Free stock for the calling plugin: on hand, reserved and free for each warehouse asked."""
    s.stock_item(ctx, inp.item)
    wid = s.warehouse(ctx, inp.warehouse)["id"] if inp.warehouse is not None else None
    found = free_quantity(ctx, inp.item, wid)
    return {"warehouses": [{"warehouse": r["warehouse_id"], "on_hand": s.qty_text(r["on_hand"]),
                            "reserved": s.qty_text(r["reserved"]), "free": s.qty_text(r["free"])}
                           for r in found["warehouses"]],
            "read_set": [list(r) for r in found["read_set"]]}


RESERVE_STOCK = WriteContract(
    NAME, "stock", "write", "Reserve stock for a job or an order; it moves no stock.",
    ReserveStock, preview=preview_reserve, commit=commit_reserve,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    read_set=reserve_read_set, amounts=(), moves_money=False,
    no_date_reason={"en": "reserving stock posts nothing."})

RELEASE_RESERVATION = WriteContract(
    RELEASE_NAME, "stock", "write", "Free the stock a reservation still holds; it moves no stock.",
    ReleaseReservation, preview=preview_release, commit=commit_release,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=RELEASE_NAME),
    read_set=release_read_set, amounts=(), moves_money=False,
    no_date_reason={"en": "freeing a reservation posts nothing."})

FREE_QUANTITY = Service("free_quantity", "read", FreeQuantityIn, FreeQuantityOut, free_quantity_fn)

CONTRACTS = [RESERVE_STOCK, RELEASE_RESERVATION]
SERVICES = [FREE_QUANTITY]

DECLARES = {
    "tool_areas": {"reserve_stock": ToolPlace(area="stock", place=120),
                   "release_reservation": ToolPlace(area="stock", place=130)},
}
