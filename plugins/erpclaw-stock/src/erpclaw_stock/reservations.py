"""Promised stock: reservations against an order, a job or a named need.

A reservation promises units of an item in a warehouse without moving them: free stock is what is on
hand less what the open reservations still hold. A reservation moves no stock and posts nothing; the
issue path consumes it, and the owner frees it back by card. What is used or freed comes from the use
and release rows, never from a mark on the reservation; an order that is cancelled now frees every
reservation that names it, counted when read.

The order is the sales order's number as text, read through the sales plugin's declared order read for its
stored number and status; this plugin keeps no reference to the sales row. With the sales plugin off, a new
reservation against a named order cannot be checked, and an old reservation's hold stands, so stock is never
promised twice.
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
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.plugins import call_service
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


def _order_states(ctx: Ctx, numbers) -> list[dict]:
    """The stored number and status of each named sales order, through the sales plugin's declared read: an
    exact number meets first, then a name that reads the same, and a number no order holds stays out."""
    return call_service(ctx, "stock", "sales.order_states", {"numbers": list(numbers)})["rows"]


def _matched_orders(ctx: Ctx, numbers: set[str]) -> dict:
    """Each said number mapped to its stored (number, status), or None when no order holds it. With the
    sales plugin off every number maps to None, so old holds stand."""
    if not numbers:
        return {}
    try:
        rows = _order_states(ctx, sorted(numbers))
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {said: None for said in numbers}
    found = {row["said"]: (row["number"], row["status"]) for row in rows}
    return {said: found.get(said) for said in numbers}


def _cancelled(orders: dict) -> set[str]:
    """The numbers of the set whose sales order is cancelled now. A number no order holds counts as kept:
    what cannot be shown freed stays promised, so stock is never promised twice."""
    return {said for said, hit in orders.items() if hit is not None and hit[1] == "cancelled"}


def _use_sums(ctx: Ctx, reservation_ids: list[str], read_set: list | None = None) -> dict[str, Decimal]:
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
    if read_set is not None:
        read_set.extend((t.entry.name, row["id"]) for row in entries)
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


def _reservations(ctx: Ctx, item_id: str, warehouse_id: str | None) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.reservation).where(
        t.reservation.c.company_id == ctx.company_id, t.reservation.c.item_id == item_id,
        *((t.reservation.c.warehouse_id == warehouse_id,) if warehouse_id is not None else ())).order_by(
        t.reservation.c.number)).mappings()]


def _open_rests(ctx: Ctx, reservations: list[dict], orders: dict, read_set: list | None = None) -> dict[str, Decimal]:
    ids = [r["id"] for r in reservations]
    freed_orders = _cancelled(orders)
    uses = _use_sums(ctx, ids, read_set)
    freed = _release_sums(ctx, ids)
    return {r["id"]: max(ZERO, r["qty"] - uses.get(r["id"], ZERO) - freed.get(r["id"], ZERO))
            for r in reservations if r["order_number"] not in freed_orders}


def free_quantity(ctx: Ctx, item_id: str, warehouse_id: str | None = None) -> dict:
    """On hand less open reservations, with the on-hand and free figures by warehouse."""
    reservations = _reservations(ctx, item_id, warehouse_id)
    orders = _matched_orders(ctx, {r["order_number"] for r in reservations if r["order_number"]})
    rests = _open_rests(ctx, reservations, orders)
    reserved: dict[str, Decimal] = {}
    for r in reservations:
        rest = rests.get(r["id"], ZERO)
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


def order_holds(ctx: Ctx) -> dict[tuple[str, str], Decimal]:
    """What open customer orders still have to deliver and no reservation covers, by item and warehouse (the
    warehouse that the order line would take from). Only pairs with something held are in it. With the sales
    plugin off it is empty."""
    try:
        lines = call_service(ctx, "stock", "sales.open_order_lines", {})["lines"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {}
    due: dict[tuple[str, str], Decimal] = {}
    numbers: dict[tuple[str, str], set[str]] = {}
    for line in lines:
        if line["warehouse_id"] is None:
            continue
        key = (line["item_id"], line["warehouse_id"])
        due[key] = due.get(key, ZERO) + Decimal(line["due"])
        numbers.setdefault(key, set()).add(line["number"])
    out = {}
    for key, wanted in due.items():
        reservations = _reservations(ctx, key[0], key[1])
        orders = _matched_orders(ctx, {r["order_number"] for r in reservations if r["order_number"]})
        rests = _open_rests(ctx, reservations, orders)
        said = {n for n, hit in orders.items() if hit is not None and hit[0] in numbers[key]}
        covered = sum((rests.get(r["id"], ZERO) for r in reservations if r["order_number"] in said), ZERO)
        held = wanted - covered
        if held > 0:
            out[key] = held
    return out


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
        rows = _order_states(ctx, [said])
        if not rows:
            raise Refusal(f"I can't find sales order '{said}'.", "order_unknown")
        number, status = rows[0]["number"], rows[0]["status"]
        if status in ("cancelled", "completed"):
            raise Refusal(f"Sales order {number} is {status}; a reservation needs an open order.",
                          "order_closed", order=number, status=status)
        order_number = number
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
    number = reservation["order_number"]
    orders = _matched_orders(ctx, {number} if number is not None else set())
    return _open_rests(ctx, [reservation], orders).get(reservation["id"], ZERO)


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


class OpenReservationsIn(ServiceModel):
    item: str
    warehouse: str


class OpenReservation(ServiceModel):
    order_number: str | None
    quantity: str


class OpenReservationsOut(ServiceModel):
    reservations: list[OpenReservation]
    read_set: list[list[str]]


def open_reservations(ctx: Ctx, inp: OpenReservationsIn) -> dict:
    """The open quantity promised to each order, including a separate total for unlinked holds."""
    s.stock_item(ctx, inp.item)
    warehouse = s.warehouse(ctx, inp.warehouse)
    reservations = _reservations(ctx, inp.item, warehouse["id"])
    orders = _matched_orders(ctx, {r["order_number"] for r in reservations if r["order_number"]})
    read_set: list[tuple[str, str]] = []
    rests = _open_rests(ctx, reservations, orders, read_set)
    by_order: dict[str | None, Decimal] = {}
    for r in reservations:
        read_set.append((t.reservation.name, r["id"]))
        read_set.extend(_rest_rows(ctx, r["id"]))
        rest = rests.get(r["id"], ZERO)
        if rest > 0:
            matched = orders.get(r["order_number"])
            number = matched[0] if matched is not None else r["order_number"]
            by_order[number] = by_order.get(number, ZERO) + rest
    return {"reservations": [{"order_number": number, "quantity": s.qty_text(rest)}
                             for number, rest in by_order.items()],
            "read_set": [[str(table), key] for table, key in sorted(set(read_set))]}


RESERVE_STOCK = WriteContract(
    NAME, "stock", "write", "Reserve stock for a job or an order; it moves no stock.",
    ReserveStock, preview=preview_reserve, commit=commit_reserve,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    read_set=reserve_read_set, amounts=(), moves_money=False, policy_class="routine",
    no_date_reason={"en": "reserving stock posts nothing."})

RELEASE_RESERVATION = WriteContract(
    RELEASE_NAME, "stock", "write", "Free the stock a reservation still holds; it moves no stock.",
    ReleaseReservation, preview=preview_release, commit=commit_release,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=RELEASE_NAME),
    read_set=release_read_set, amounts=(), moves_money=False, policy_class="ask",
    no_date_reason={"en": "freeing a reservation posts nothing."})

FREE_QUANTITY = Service("free_quantity", "read", FreeQuantityIn, FreeQuantityOut, free_quantity_fn)
OPEN_RESERVATIONS = Service("open_reservations", "read", OpenReservationsIn, OpenReservationsOut, open_reservations)

CONTRACTS = [RESERVE_STOCK, RELEASE_RESERVATION]
SERVICES = [FREE_QUANTITY, OPEN_RESERVATIONS]

DECLARES = {
    "tool_areas": {"reserve_stock": ToolPlace(area="stock", place=120),
                   "release_reservation": ToolPlace(area="stock", place=130)},
    "uses": ["sales.order_states?", "sales.open_order_lines?"],
}
