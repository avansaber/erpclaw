"""Pick lists by chat: making one for a sales order, cancelling it, and reading it.

The pick plan lives here, beside the warehouse's own pick lists. Every stock figure comes through the stock plugin's
declared services and the order's lines through the sales plugin's `undelivered_lines`; the order the owner named
is found through the sales plugin's declared order read.

A pick takes free stock: on hand less reserved (stock's free figure) less what the warehouse's other open pick lists
hold of the item, read from its own rows. Without lines from the owner, code plans every line still to deliver: the
bins in code order, the stock in no bin last; for an item tracked by lot, the lots in pick order (the sooner expiry
first), never an expired lot; for an item tracked by serial, each serial by number. A pick list moves no stock and
posts nothing: the delivery that carries it does.

A pick never takes from a quarantine bin. Such bins stay out of the places a pick may take from, the card names
what was left out in them, and a bin the owner names that is a quarantine bin is refused. The free figure still
counts the goods in them as free stock.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import find_item
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service
from erpclaw_core.text import same_text

from . import tables as t
from .bins import CALLER, UNASSIGNED, Quantity, _stock, _warehouse

ZERO = Decimal(0)
HOLDING = ("open", "picked")  # a list that still holds its stock: not delivered, not cancelled
CLOSED_ORDER = ("cancelled", "completed")
NOTHING_POSTS = "Nothing posts to the books: picking moves no stock."
CANCEL_POSTS = "Nothing posts to the books: cancelling frees what the list held for other picks."


def _sales(ctx: Ctx, service: str, **inp) -> dict:
    return call_service(ctx, CALLER, f"sales.{service}", inp)


def _order(ctx: Ctx, said: str) -> dict:
    """The sales order the owner named, by its number in the issued form, with its lines still to deliver from the
    sales plugin's `undelivered_lines`."""
    try:
        found = _sales(ctx, "order_by_number", number=said)["id"]
    except Refusal as exc:
        if exc.code == "order_unknown":
            raise Refusal(f"I can't find sales order '{said.strip()}'.", "order_unknown") from None
        raise
    return {"id": found, **_sales(ctx, "undelivered_lines", order=found)}


def _pick_warehouse(ctx: Ctx, said: str | None) -> tuple[dict, bool]:
    """The warehouse named, else the company's default one (or the only one), and whether code filled it in."""
    if said:
        return _warehouse(ctx, said), False
    rows = [{"id": w["warehouse"], "name": w["name"], "default": w["company_default"]}
            for w in _stock(ctx, "list_warehouses")["warehouses"]]
    chosen = [w for w in rows if w["default"]] or (rows if len(rows) == 1 else [])
    if len(chosen) != 1:
        raise Refusal("Which warehouse should the pick list take the goods from?", "warehouse_missing",
                      options=[w["name"] for w in rows], field="warehouse")
    return {"id": chosen[0]["id"], "name": chosen[0]["name"]}, True


def _items(ctx: Ctx, ids) -> dict[str, dict]:
    rows = ctx.conn.execute(select(m.item.c.id, m.item.c.name, m.item.c.unit, m.item.c.kind, m.item.c.lot_tracked,
                                   m.item.c.serial_tracked).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(sorted(set(ids))))).mappings()
    return {r["id"]: dict(r) for r in rows}


def _holding(ctx: Ctx, *where) -> list[dict]:
    """The lines of this company's pick lists that still hold stock, with their list: an open list holds what is
    still to pick, a picked one what was picked."""
    p, ln = t.pick, t.pick_line
    rows = ctx.conn.execute(select(
        p.c.id.label("pick_id"), p.c.status, p.c.order_id, p.c.warehouse_id, ln.c.id, ln.c.order_line_id,
        ln.c.item_id, ln.c.bin_id, ln.c.lot_id, ln.c.serial, ln.c.to_pick, ln.c.picked).join(
        ln, (ln.c.company_id == p.c.company_id) & (ln.c.pick_id == p.c.id)).where(
        p.c.company_id == ctx.company_id, p.c.status.in_(HOLDING), *where).order_by(p.c.number, ln.c.line_no))
    return [{**r, "qty": to_decimal(r["to_pick"] if r["status"] == "open" else r["picked"])}
            for r in rows.mappings()]


def _sum(rows: list[dict], key: str) -> dict:
    out: dict = {}
    for r in rows:
        out[r[key]] = out.get(r[key], ZERO) + r["qty"]
    return out


@dataclass
class ItemStock:
    """One item's stock in the warehouse as this pick may take it; each list is used up as the plan takes from it."""
    item: dict
    on_hand: Decimal
    reserved: Decimal
    held: Decimal
    free: Decimal
    places: list[list] = field(default_factory=list)  # [bin id or None, code, available], bins in code order
    quarantined: list[list] = field(default_factory=list)  # [bin id, code, available] of the quarantine bins
    lots: list[list] = field(default_factory=list)  # [lot id, number, expired, available], in pick order
    serials: list[list] = field(default_factory=list)  # [number, lot id], by number, none on another list
    loose: Decimal = ZERO  # what is in no lot or serial, less what other lists hold of it
    read_set: list = field(default_factory=list)


def _quarantine_bins(ctx: Ctx, warehouse_id: str) -> dict[str, str]:
    """The warehouse's quarantine bins by id, in code order: stock's kind list, read once for a plan."""
    return {b["bin"]: b["code"] for b in _stock(ctx, "warehouse_bins", warehouse=warehouse_id)["bins"]
            if b["kind"] == "quarantine"}


def _quarantined_qty(st: ItemStock) -> Decimal:
    """What sits in quarantine bins, less what other open or picked lists already hold of it."""
    return sum((place[2] for place in st.quarantined if place[2] > 0), ZERO)


def _item_stock(ctx: Ctx, item: dict, warehouse: dict, held: list[dict]) -> ItemStock:
    """Free stock and the places, lots and serials of one item, each less what the other open lists hold."""
    inp = {"item": item["id"], "warehouse": warehouse["id"]}
    free = _stock(ctx, "free_quantity", **inp)
    row = free["warehouses"][0]
    mine = [h for h in held if h["item_id"] == item["id"]]
    taken = sum((h["qty"] for h in mine), ZERO)
    on_hand = to_decimal(row["on_hand"])
    st = ItemStock(item, on_hand, to_decimal(row["reserved"]), taken, max(to_decimal(row["free"]) - taken, ZERO))
    found = _stock(ctx, "bin_quantities", **inp)
    quarantine = warehouse.get("quarantine_bins")
    if quarantine is None:
        quarantine = _quarantine_bins(ctx, warehouse["id"])
    by_bin = _sum(mine, "bin_id")
    held_bins = [[b["bin"], b["code"], to_decimal(b["qty"]) - by_bin.get(b["bin"], ZERO)] for b in found["bins"]]
    st.places = [place for place in held_bins if place[0] not in quarantine]
    # Every quarantine bin stays listed, even one holding nothing now, so a stored line naming it is
    # still caught when the list is confirmed.
    st.quarantined = [[bin_id, code, ZERO] for bin_id, code in quarantine.items()]
    for place in held_bins:
        known = next((q for q in st.quarantined if q[0] == place[0]), None)
        if known is not None:
            known[1], known[2] = place[1], place[2]
    st.places.append([None, UNASSIGNED, to_decimal(found["unassigned_qty"]) - by_bin.get(None, ZERO)])
    if item["serial_tracked"]:
        rows = _stock(ctx, "serials_on_hand", **inp)["serials"]
        named = {h["serial"] for h in mine if h["serial"]}
        st.serials = [[r["number"], r["lot"]] for r in rows if r["number"] not in named]
        st.loose = on_hand - len(rows) - sum((h["qty"] for h in mine if not h["serial"]), ZERO)
    elif item["lot_tracked"]:
        rows = _stock(ctx, "lots_on_hand", **inp)["lots"]
        by_lot = _sum(mine, "lot_id")
        st.lots = [[r["lot"], r["number"], r["expired"], to_decimal(r["qty"]) - by_lot.get(r["lot"], ZERO)]
                   for r in rows]
        st.loose = on_hand - sum((to_decimal(r["qty"]) for r in rows), ZERO) - by_lot.get(None, ZERO)
    st.read_set = [tuple(r) for r in free["read_set"]] + [tuple(r) for r in found["read_set"]]
    return st


def _short(st: ItemStock, warehouse: dict, have: Decimal, asked: Decimal, where: str = "", *,
           quarantined: Decimal = ZERO) -> Refusal:
    item = st.item
    have = max(have, ZERO)
    held = f", {fmt_qty(st.held)} on other open pick lists" if st.held else ""
    reserved = f", {fmt_qty(st.reserved)} reserved" if st.reserved else ""
    figures = f" ({fmt_qty(st.on_hand)} on hand{reserved}{held})" if not where else ""
    extra = ""
    codes = ", ".join(place[1] for place in st.quarantined if place[2] > 0)
    if quarantined > 0 and codes and have < asked <= min(st.free, have + quarantined):
        extra = f" {fmt_qty(quarantined)} more sit in quarantine bins ({codes})."
    return Refusal(f"Only {fmt_qty(have)} {item['unit']} of {item['name']} are free{where} in "
                   f"{warehouse['name']}{figures}; the pick needs {fmt_qty(asked)}.{extra}", "pick_short",
                   item=item["name"], free=fmt_qty(have), asked=fmt_qty(asked))


def _quarantine_refusal(code: str) -> Refusal:
    return Refusal(f"Bin {code} is a quarantine bin; a pick list never takes from it. Move the goods out with "
                   f"move_between_bins first, or name another bin.", "pick_quarantine_bin", bin=code)


def _left_out(st: ItemStock, figure=str):
    """What this pick leaves out: each quarantine bin holding goods of the item, with how much sits in it.
    `figure` writes the quantity; a card passes its own, so the figure is listed with the card's others."""
    for place in st.quarantined:
        if place[2] > 0:
            yield (f"Left out: bin {place[1]} holds {figure(fmt_qty(place[2]))} {st.item['unit']} of "
                   f"{st.item['name']} in quarantine; a pick list never takes from a quarantine bin.")


def _take(entries: list[list], qty: Decimal, at: int) -> list[tuple[list, Decimal]]:
    """Take up to `qty` from the entries in their order, each holding its available quantity at index `at`."""
    out = []
    for entry in entries:
        if qty <= 0:
            break
        if entry[at] <= 0:
            continue
        part = min(entry[at], qty)
        entry[at] -= part
        qty -= part
        out.append((entry, part))
    return out


def _what(st: ItemStock, warehouse: dict, qty: Decimal, lot: str | None) -> list[tuple[tuple, Decimal]]:
    """The lot, serial or untracked stock a quantity takes, as (lot id, lot number, serial) runs."""
    item = st.item
    if lot:
        if not item["lot_tracked"]:
            raise Refusal(f"{item['name']} is not tracked by lot, so a pick takes no lot number ({lot}).",
                          "lot_not_tracked", item=item["name"], lot=lot)
        hit = next((e for e in st.lots if same_text(e[1], lot)), None)
        if hit is None:
            raise Refusal(f"No lot {lot} of {item['name']} is on hand in {warehouse['name']}.", "lot_unknown",
                          options=[e[1] for e in st.lots], lot=lot)
        if hit[2]:
            raise Refusal(f"Lot {hit[1]} of {item['name']} has expired, so a pick never takes it.", "expired_lot",
                          lot=hit[1])
        if hit[3] < qty:
            raise _short(st, warehouse, hit[3], qty, f" in lot {hit[1]}")
        hit[3] -= qty
        return [((hit[0], hit[1], None), qty)]
    if item["serial_tracked"]:
        whole = st.serials[:min(len(st.serials), int(qty))]
        del st.serials[:len(whole)]
        out = [((lot_id, None, number), Decimal(1)) for number, lot_id in whole]
    elif item["lot_tracked"]:
        out = [((e[0], e[1], None), part) for e, part in _take([e for e in st.lots if not e[2]], qty, 3)]
    else:  # untracked: the free figure already holds the quantity
        return [((None, None, None), qty)]
    rest = qty - sum((part for _, part in out), ZERO)
    if rest > 0:
        if st.loose >= rest:
            st.loose -= rest
            out.append(((None, None, None), rest))
        else:
            old = next((e for e in st.lots if e[2] and e[3] > 0), None)
            if old is not None:
                raise Refusal(f"The pick needs lot {old[1]} of {item['name']}, which has expired; a pick never "
                              f"takes an expired lot. Write it off, or pick less.", "expired_lot", lot=old[1])
            raise _short(st, warehouse, qty - rest + max(st.loose, ZERO), qty)
    return out


def _where(ctx: Ctx, st: ItemStock, warehouse: dict, qty: Decimal,
           bin_said: str | None) -> list[tuple[tuple, Decimal]]:
    """The places a quantity is taken from, as (bin id, code) runs: the bin named, else the bins in code order and
    the stock in no bin last."""
    if bin_said:
        found = _stock(ctx, "find_bin", warehouse=warehouse["id"], code=bin_said)
        if found.get("kind") == "quarantine":
            raise _quarantine_refusal(found["code"])
        place = next(p for p in st.places if p[0] == found["bin"])
        if place[2] < qty:
            raise _short(st, warehouse, place[2], qty, f" in bin {place[1]}")
        place[2] -= qty
        return [((place[0], place[1]), qty)]
    out = [((p[0], p[1]), part) for p, part in _take(st.places, qty, 2)]
    if sum((part for _, part in out), ZERO) < qty:
        raise _short(st, warehouse, sum((part for _, part in out), ZERO), qty,
                     quarantined=_quarantined_qty(st))
    return out


def _cut(*runs: list[tuple[object, Decimal]]) -> list[tuple[tuple, Decimal]]:
    """Cut runs of quantity into the pieces where no run changes: each piece names the entry it falls in on every
    run. The first run sets the total; each other run holds at least as much."""
    runs = tuple([r for r in run if r[1] > 0] for run in runs)
    at, rest, pieces = [0] * len(runs), [run[0][1] if run else ZERO for run in runs], []
    while at[0] < len(runs[0]):
        take = min(rest)
        pieces.append((tuple(run[at[k]][0] for k, run in enumerate(runs)), take))
        for k, run in enumerate(runs):
            rest[k] -= take
            if rest[k] == 0:
                at[k] += 1
                rest[k] = run[at[k]][1] if at[k] < len(run) else ZERO
    return pieces


class PickLine(Input):
    item: str = Field(min_length=1, max_length=200, description="The item name exactly as said.")
    quantity: Quantity = Field(description="How many to pick, in the item's stock unit.")
    bin: str | None = Field(default=None, max_length=40,
                            description="The bin to take it from, only if the owner named one; left out, code "
                                        "takes the bins in code order.")
    lot: str | None = Field(default=None, max_length=60,
                            description="The lot number, only if the owner named one; left out, code takes the "
                                        "lots in pick order.")


class MakePickList(Input):
    order: str = Field(min_length=1, max_length=40, description="The sales order number as the owner said it.")
    warehouse: str | None = Field(default=None, max_length=140,
                                  description="The warehouse only if the owner named one; otherwise the company's "
                                              "default warehouse.")
    lines: list[PickLine] | None = Field(default=None, min_length=1, max_length=50,
                                         description="Only when the owner said what to take: each line's item, "
                                                     "quantity, bin and lot. Left out, code picks every line still "
                                                     "to deliver.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


@dataclass
class PickPlan:
    order: dict
    warehouse: dict
    filled: bool
    lines: list[dict]  # order line, item, bin id and code, lot id and number, serial, quantity
    stocks: dict[str, ItemStock]
    need: dict[str, Decimal]
    read_set: list


def _plan(ctx: Ctx, inp: MakePickList) -> PickPlan:
    order = _order(ctx, inp.order)
    if order["status"] in CLOSED_ORDER:
        raise Refusal(f"Sales order {order['number']} is {order['status']}, so nothing on it is picked.",
                      "order_closed", order=order["number"])
    warehouse, filled = _pick_warehouse(ctx, inp.warehouse)
    own = _holding(ctx, t.pick.c.order_id == order["id"])
    on_lists = _sum(own, "order_line_id")
    left = [(ln, to_decimal(ln["undelivered"]) - on_lists.get(ln["line_id"], ZERO)) for ln in order["lines"]]
    items = _items(ctx, {ln["item_id"] for ln, _ in left})
    left = [(ln, qty) for ln, qty in left if qty > 0 and items[ln["item_id"]]["kind"] == "stock"]  # goods only
    if not left:
        waits = " or on an open pick list" if own else ""
        raise Refusal(f"Sales order {order['number']} has no goods left to pick: every line of goods is "
                      f"delivered{waits}.",
                      "nothing_to_pick", order=order["number"])
    items = {ln["item_id"]: items[ln["item_id"]] for ln, _ in left}
    asks: dict[str, list[tuple[Decimal, str | None, str | None]]] = {}
    if inp.lines is None:
        for ln, qty in left:
            asks.setdefault(ln["item_id"], [(ZERO, None, None)])
            asks[ln["item_id"]][0] = (asks[ln["item_id"]][0][0] + qty, None, None)
    else:
        for said in inp.lines:
            item = find_item(ctx, said.item)
            if item["id"] not in items:
                raise Refusal(f"Sales order {order['number']} has no {item['name']} left to pick.",
                              "item_not_on_order", item=item["name"], order=order["number"])
            asks.setdefault(item["id"], []).append((said.quantity, said.bin, said.lot))
    warehouse["quarantine_bins"] = _quarantine_bins(ctx, warehouse["id"])
    held = _holding(ctx, t.pick.c.warehouse_id == warehouse["id"], t.pick_line.c.item_id.in_(sorted(asks)))
    need = {iid: sum((qty for qty, _, _ in reqs), ZERO) for iid, reqs in asks.items()}
    stocks, lines = {}, []
    for iid, reqs in asks.items():
        st = stocks[iid] = _item_stock(ctx, items[iid], warehouse, held)
        open_qty = sum((qty for ln, qty in left if ln["item_id"] == iid), ZERO)
        if need[iid] > open_qty:
            raise Refusal(f"Sales order {order['number']} has only {fmt_qty(open_qty)} {items[iid]['unit']} of "
                          f"{items[iid]['name']} left to pick; the lines ask {fmt_qty(need[iid])}.",
                          "pick_over_order", item=items[iid]["name"], left=fmt_qty(open_qty))
        if need[iid] > st.free:
            # The eligible figure a short pick reports: the stock in places a pick may take from, no
            # more than the free figure itself. Reserved stock is promised at warehouse level, with no
            # bin of its own, so it is never counted again here; when nothing sits in quarantine this
            # is the free figure, as before.
            eligible = sum((place[2] for place in st.places), ZERO)
            raise _short(st, warehouse, min(max(eligible, ZERO), st.free), need[iid],
                         quarantined=_quarantined_qty(st))
        pieces = []
        for qty, bin_said, lot_said in reqs:
            if bin_said:
                found = _stock(ctx, "find_bin", warehouse=warehouse["id"], code=bin_said)
                if found.get("kind") == "quarantine":
                    raise _quarantine_refusal(found["code"])
            pieces += _cut(_what(st, warehouse, qty, lot_said), _where(ctx, st, warehouse, qty, bin_said))
        wanted, runs = need[iid], []
        for ln, qty in left:
            if ln["item_id"] == iid and wanted > 0:
                runs.append((ln["line_id"], min(qty, wanted)))
                wanted -= min(qty, wanted)
        for (line_id, ((lot_id, lot_no, serial), (bin_id, code))), qty in _cut(runs, pieces):
            key = (line_id, bin_id, lot_id, serial)
            same = next((x for x in lines if x["key"] == key), None)
            if same is not None:
                same["qty"] += qty
                continue
            lines.append({"key": key, "order_line": line_id, "item": items[iid], "bin": bin_id, "code": code,
                          "lot": lot_id, "lot_number": lot_no, "serial": serial, "qty": qty})
    rows = {("company", ctx.company_id)}
    for st in stocks.values():
        rows.update(st.read_set)
    for h in held + own:
        rows.update({("warehouse_pick", h["pick_id"]), ("warehouse_pick_line", h["id"])})
    return PickPlan(order, warehouse, filled, lines, stocks, need, sorted(rows))


def _label(line: dict) -> str:
    where = f" from {line['code']}" if line["bin"] is not None else ""
    lot = f", lot {line['lot_number']}" if line["lot_number"] else ""
    serial = f", serial {line['serial']}" if line["serial"] else ""
    return f"{fmt_qty(line['qty'])} x {line['item']['name']}{where}{lot}{serial}"


def _shown_lines(lines: list[dict]) -> list[dict]:
    """The plan's lines as the card shows them: one row for each item, bin, lot and serial, in plan order."""
    out: list[dict] = []
    for line in lines:
        same = next((x for x in out if (x["item"]["id"], x["bin"], x["lot"], x["serial"]) == (
            line["item"]["id"], line["bin"], line["lot"], line["serial"])), None)
        if same is None:
            out.append(dict(line))
        else:
            same["qty"] += line["qty"]
    return out


def preview_make_pick_list(ctx: Ctx, inp: MakePickList) -> Preview:
    plan = _plan(ctx, inp)
    wh = plan.warehouse["name"]
    sh = Shown(ctx.currency)
    sh.title("Make a pick list")
    sh.line("Order", plan.order["number"])
    sh.line("Warehouse", wh)
    for line in _shown_lines(plan.lines):
        unit, place = line["item"]["unit"], f"bin {line['code']}" if line["bin"] is not None else "no bin"
        lot = f", lot {line['lot_number']}" if line["lot_number"] else ""
        serial = f", serial {line['serial']}" if line["serial"] else ""
        sh.line(_label(line), f"{sh.quantity(line['qty'])} {unit} of {line['item']['name']} from {place}{lot}"
                              f"{serial}")
    for iid, st in plan.stocks.items():
        after = st.free - plan.need[iid]
        sh.line(f"Free after {st.item['name']}",
                f"{sh.quantity(after)} {st.item['unit']} of {st.item['name']} free in {wh} after this pick")
        for said in _left_out(st, sh.quantity):
            sh.line("Left out", said)
    sh.book(NOTHING_POSTS)
    if plan.filled:
        sh.filled("warehouse", wh, "default",
                  f"{wh}: you did not name a warehouse, so the pick list takes from the default warehouse.")
    card = sh.card()
    return Preview(card, state_token(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True, default=str)))


def read_set_make_pick_list(ctx: Ctx, inp: MakePickList) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read_set


def commit_make_pick_list(ctx: Ctx, inp: MakePickList, key: str) -> Result:
    plan = _plan(ctx, inp)
    number = next_number(ctx, "PK", ctx.today)
    pick_id = new_id()
    ctx.conn.execute(t.pick.insert().values(
        id=pick_id, company_id=ctx.company_id, number=number, order_id=plan.order["id"],
        order_number=plan.order["number"], warehouse_id=plan.warehouse["id"], status="open", operation_key=key,
        created_by=ctx.actor, created_at=now()))
    for n, line in enumerate(plan.lines, 1):
        ctx.conn.execute(t.pick_line.insert().values(
            id=new_id(), company_id=ctx.company_id, pick_id=pick_id, line_no=n, order_line_id=line["order_line"],
            item_id=line["item"]["id"], bin_id=line["bin"], lot_id=line["lot"], serial=line["serial"],
            to_pick=fmt_qty(line["qty"]), picked="0"))
    said = "; ".join(_label(line) for line in _shown_lines(plan.lines))
    left_out = " ".join(said_out for st in plan.stocks.values() for said_out in _left_out(st))
    return Result(f"Made pick list {number} for sales order {plan.order['number']} in {plan.warehouse['name']}: "
                  f"{said}. {left_out + ' ' if left_out else ''}Nothing posted.", {"number": number}, [], [])


def _find_pick(ctx: Ctx, said: str) -> dict:
    """The pick list the owner named, by its number in the issued form."""
    row = ctx.conn.execute(select(t.pick).where(t.pick.c.company_id == ctx.company_id,
                                                t.pick.c.number == said.strip().upper())).mappings().first()
    if row is None:
        raise Refusal(f"I can't find pick list '{said.strip()}'.", "pick_unknown")
    return dict(row)


def _warehouse_name(ctx: Ctx, warehouse_id: str) -> str:
    return next(w["name"] for w in _stock(ctx, "list_warehouses")["warehouses"] if w["warehouse"] == warehouse_id)


class CancelPickList(Input):
    pick: str = Field(min_length=1, max_length=40, description="The pick list number as the owner said it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _cancel_plan(ctx: Ctx, inp: CancelPickList) -> dict:
    pick = _find_pick(ctx, inp.pick)
    if pick["status"] == "done":
        raise Refusal(f"Pick list {pick['number']} is done: its delivery went out, so it never reopens or cancels.",
                      "pick_already_done", pick=pick["number"])
    if pick["status"] == "cancelled":
        raise Refusal(f"Pick list {pick['number']} is already cancelled.", "pick_already_cancelled",
                      pick=pick["number"])
    lines = ctx.conn.execute(select(t.pick_line.c.id).where(
        t.pick_line.c.company_id == ctx.company_id, t.pick_line.c.pick_id == pick["id"])).scalars().all()
    return {"pick": pick, "warehouse": _warehouse_name(ctx, pick["warehouse_id"]),
            "read_set": sorted({("company", ctx.company_id), ("warehouse_pick", pick["id"]),
                                *(("warehouse_pick_line", lid) for lid in lines)})}


def preview_cancel_pick_list(ctx: Ctx, inp: CancelPickList) -> Preview:
    plan = _cancel_plan(ctx, inp)
    pick = plan["pick"]
    sh = Shown(ctx.currency)
    sh.title("Cancel a pick list")
    sh.line("Pick list", f"{pick['number']} for sales order {pick['order_number']} in {plan['warehouse']}")
    sh.line("Status", f"{pick['status']} → cancelled")
    sh.book(CANCEL_POSTS)
    card = sh.card()
    return Preview(card, state_token(json.dumps({"card": card.as_dict(), "rows": plan["read_set"]}, sort_keys=True, default=str)))


def read_set_cancel_pick_list(ctx: Ctx, inp: CancelPickList) -> list[tuple[str, str]]:
    return _cancel_plan(ctx, inp)["read_set"]


def commit_cancel_pick_list(ctx: Ctx, inp: CancelPickList, key: str) -> Result:
    pick = _cancel_plan(ctx, inp)["pick"]
    done = ctx.conn.execute(t.pick.update().where(
        t.pick.c.company_id == ctx.company_id, t.pick.c.id == pick["id"], t.pick.c.status.in_(HOLDING)).values(
        status="cancelled"))
    if done.rowcount != 1:
        raise Refusal(f"Pick list {pick['number']} changed while the card waited; nothing was cancelled.",
                      "pick_changed", pick=pick["number"])
    return Result(f"Cancelled pick list {pick['number']}; what it held is free for other picks. Nothing posted.",
                  {"number": pick["number"]}, [], [])


class GetPickList(Input):
    pick: str = Field(min_length=1, max_length=40, description="The pick list number as the owner said it.")


def run_get_pick_list(ctx: Ctx, inp: GetPickList) -> Result:
    """The pick list with each line's quantity to pick and picked: by item, bin (or the stock in no bin), lot and
    serial, in line order."""
    pick = _find_pick(ctx, inp.pick)
    wh = _warehouse_name(ctx, pick["warehouse_id"])
    rows = [dict(r) for r in ctx.conn.execute(select(t.pick_line).where(
        t.pick_line.c.company_id == ctx.company_id, t.pick_line.c.pick_id == pick["id"]).order_by(
        t.pick_line.c.line_no)).mappings()]
    items = _items(ctx, {r["item_id"] for r in rows})
    codes, lots = {}, {}
    for iid in items:
        inp_ = {"item": iid, "warehouse": pick["warehouse_id"]}
        codes.update({b["bin"]: b["code"] for b in _stock(ctx, "bin_quantities", **inp_)["bins"]})
        if items[iid]["lot_tracked"]:
            lots.update({r["lot"]: r["number"] for r in _stock(ctx, "lots_on_hand", **inp_)["lots"]})
    shown: dict[str, list] = {}
    for r in rows:
        item = items[r["item_id"]]
        of = f"{item['name']} | {codes[r['bin_id']] if r['bin_id'] else UNASSIGNED}"
        if r["lot_id"]:
            of += f" | lot {lots.get(r['lot_id'], 'no longer on hand')}"
        if r["serial"]:
            of += f" | serial {r['serial']}"
        got = shown.setdefault(of, [item, ZERO, ZERO])
        got[1] += to_decimal(r["to_pick"])
        got[2] += to_decimal(r["picked"])
    sh = Shown(ctx.currency)
    said = [f"{of}: {sh.quantity(to_pick, 'to_pick', of)} {item['unit']} to pick, "
            f"{sh.quantity(picked, 'picked', of)} picked" for of, (item, to_pick, picked) in shown.items()]
    text = (f"Pick list {pick['number']} for sales order {pick['order_number']} in {wh}, {pick['status']}.\n"
            + "\n".join(said))
    return Result(text, {"number": pick["number"], "order": pick["order_number"], "status": pick["status"],
                         "warehouse": wh}, amounts=sh.amounts)


MAKE_PICK_LIST = WriteContract(
    "make_pick_list", CALLER, "write",
    "Make a pick list for a sales order: what to take from which bin and lot, from free stock only; it moves no "
    "stock and posts nothing.",
    MakePickList, preview=preview_make_pick_list, commit=commit_make_pick_list,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="make_pick_list"),
    read_set=read_set_make_pick_list, moves_money=False, policy_class="routine",
    no_date_reason={"en": "a pick list moves no stock and posts nothing."}, amounts=())

CANCEL_PICK_LIST = WriteContract(
    "cancel_pick_list", CALLER, "write",
    "Cancel an open or picked pick list, freeing what it held for other picks; a done list never cancels. It "
    "posts nothing.",
    CancelPickList, preview=preview_cancel_pick_list, commit=commit_cancel_pick_list,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="cancel_pick_list"),
    read_set=read_set_cancel_pick_list, moves_money=False, policy_class="ask",
    no_date_reason={"en": "cancelling a pick list posts nothing."}, amounts=())

GET_PICK_LIST = Contract(
    "get_pick_list", CALLER, "read",
    "Show a pick list: its order, warehouse and status, and each line's quantity to pick and picked.",
    GetPickList, run=run_get_pick_list, amounts=("to_pick", "picked"))

CONTRACTS = [MAKE_PICK_LIST, CANCEL_PICK_LIST, GET_PICK_LIST]

DECLARES = {
    "tool_areas": {"make_pick_list": ToolPlace(area="warehouse", place=50),
                   "cancel_pick_list": ToolPlace(area="warehouse", place=70),
                   "get_pick_list": ToolPlace(area="warehouse", place=80)},
    "uses": ["stock.free_quantity", "stock.lots_on_hand", "stock.serials_on_hand", "sales.undelivered_lines",
             "sales.order_by_number"],
}
