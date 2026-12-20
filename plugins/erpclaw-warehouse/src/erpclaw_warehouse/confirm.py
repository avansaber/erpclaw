"""Confirming a pick list by chat, and handing its picked lines to the delivery that carries it.

`confirm_pick` records what the picker took: each line's picked quantity is its quantity to pick less what the owner
says could not be picked, and the list becomes picked. Before it records anything it reads the stock again through
stock's declared services, as a pick list is made: the free figure, the bins, the lots and the serials, each less
what the other open and picked lists hold. A line in a quarantine bin is refused. A line whose stock is no longer
there is refused as short now. Confirming moves no stock and posts nothing: the delivery that carries the pick does.

Scans are checked, never stored: each scanned text must name, exactly as stored, something on the list. A package's
barcode is the warehouse's own; a lot or serial number is one the list's items hold in its warehouse; an item's or a
bin's barcode is stock's, through stock's declared lookup. A scan of anything else is refused as a mismatch, naming
it, and a scan that names nothing is refused as unknown: nothing is saved, and nothing is guessed.

Two declared services let the sales plugin deliver a pick without reading a warehouse table: `pick_for_delivery`
gives a picked list's lines (order line, item, bin, lot, serial and quantity) and the rows a delivery card binds;
`finish_pick` marks the list done with its delivery, inside that delivery's own commit, so a delivery that fails
leaves the list picked.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Input, Preview, Result, Service, ServiceModel, Shown, WriteContract, state_token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import find_item
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.text import same_text

from . import tables as t
from .bins import UNASSIGNED, Quantity, _stock
from .picks import ZERO, _find_pick, _holding, _item_stock, _items, _quarantine_bins, _quarantine_refusal, \
    _warehouse_name

NOTHING_POSTS = "Nothing posts to the books: the delivery posts."


def _refuse_closed(pick: dict, *, picked_ok: bool) -> None:
    """A list that is done, cancelled, or (for a confirm) already picked takes no confirm and no delivery."""
    number = pick["number"]
    if pick["status"] == "done":
        raise Refusal(f"Pick list {number} is done: its delivery went out, so nothing on it changes.",
                      "pick_already_done", pick=number)
    if pick["status"] == "cancelled":
        raise Refusal(f"Pick list {number} is cancelled; make a new pick list for the order.", "pick_cancelled",
                      pick=number)
    if pick["status"] == "picked" and not picked_ok:
        raise Refusal(f"Pick list {number} is already confirmed; deliver the order with it, or cancel it.",
                      "pick_already_picked", pick=number)


def _pick_lines(ctx: Ctx, pick: dict) -> list[dict]:
    rows = ctx.conn.execute(select(t.pick_line).where(
        t.pick_line.c.company_id == ctx.company_id, t.pick_line.c.pick_id == pick["id"]).order_by(
        t.pick_line.c.line_no)).mappings()
    return [dict(r) for r in rows]


class ShortLine(Input):
    item: str = Field(min_length=1, max_length=200, description="The item name exactly as said.")
    quantity: Quantity = Field(description="How many of it could not be picked, in the item's stock unit.")
    bin: str | None = Field(default=None, max_length=40,
                            description="The bin it was short in, only if the owner named one.")
    lot: str | None = Field(default=None, max_length=60,
                            description="The lot number it was short in, only if the owner named one.")
    serial: str | None = Field(default=None, max_length=60,
                               description="The serial number that could not be picked, only if the owner named "
                                           "one.")


Scan = Annotated[str, Field(min_length=1, max_length=64)]


def _scan_field():
    return Field(default=None, min_length=1, max_length=50,
                 description="Only the barcodes, lot or serial numbers the picker scanned, each exactly as read; "
                             "each must name an item, bin, lot or package of this pick list.")


class ConfirmPick(Input):
    pick: str = Field(min_length=1, max_length=40, description="The pick list number as the owner said it.")
    scans: list[Scan] | None = _scan_field()
    short: list[ShortLine] | None = Field(default=None, min_length=1, max_length=50,
                                          description="Only when the owner said something could not be picked: "
                                                      "each item and how many of it were not picked. Left out, "
                                                      "every line was picked in full.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


@dataclass
class ConfirmPlan:
    pick: dict
    warehouse: dict
    lines: list[dict]  # the pick's lines, each with its item, bin code, lot number, short and picked quantities
    read_set: list
    scans: list[str]  # what each scan named on the list, in scan order


def _take_short(ctx: Ctx, pick: dict, warehouse: dict, lines: list[dict], said: ShortLine) -> None:
    """Lower the picked quantity of the lines the short names, the last line of the plan first."""
    item = find_item(ctx, said.item)
    mine = [ln for ln in lines if ln["item_id"] == item["id"]]
    where = ""
    if mine and said.bin:
        found = _stock(ctx, "find_bin", warehouse=warehouse["id"], code=said.bin)
        mine, where = [ln for ln in mine if ln["bin_id"] == found["bin"]], f" in bin {found['code']}"
    if mine and said.lot:
        mine, where = [ln for ln in mine if ln["lot_number"] and same_text(ln["lot_number"], said.lot)], \
            f"{where} in lot {said.lot.strip()}"
    if mine and said.serial:
        mine, where = [ln for ln in mine if ln["serial"] and same_text(ln["serial"], said.serial)], \
            f"{where} with serial {said.serial.strip()}"
    if not mine:
        raise Refusal(f"Pick list {pick['number']} has no {item['name']}{where} to pick.", "short_not_on_pick",
                      item=item["name"], pick=pick["number"])
    left = said.quantity
    for ln in reversed(mine):
        part = min(ln["qty"] - ln["short"], left)
        ln["short"] += part
        left -= part
    if left > 0:
        held = sum((ln["qty"] for ln in mine), ZERO)
        raise Refusal(f"Pick list {pick['number']} holds only {fmt_qty(held)} {item['unit']} of {item['name']}"
                      f"{where}; {fmt_qty(said.quantity)} can't be short.", "short_over_pick",
                      item=item["name"], held=fmt_qty(held), asked=fmt_qty(said.quantity))


def _mismatch(pick: dict, code: str, what: str) -> Refusal:
    return Refusal(f"Scan {code} is {what}, which is not on pick list {pick['number']}; nothing was saved.",
                   "scan_mismatch", field="scans", scan=code, pick=pick["number"])


def check_scans(ctx: Ctx, pick: dict, rows: list[dict], items: dict[str, dict], lots: dict[str, str],
                scans: list[str] | None) -> list[str]:
    """What each scan names on the pick list, in scan order; refused at the first scan that names nothing on it.

    `rows` are the list's lines (item, bin, lot and serial ids), `items` its items by id, and `lots` the lot numbers
    its items hold in its warehouse, by lot id: those on the list and those not. Each text is matched exactly, once
    its spaces at either end are gone: a package's barcode in the warehouse's own table, then stock's barcodes, then
    the lot and serial numbers."""
    named: list[str] = []
    for said in scans or []:
        code = said.strip()
        package = ctx.conn.execute(select(t.package.c.number, t.package.c.pick_id).where(
            t.package.c.company_id == ctx.company_id, t.package.c.barcode == code)).mappings().first() if code else None
        if package is not None:
            if package["pick_id"] != pick["id"]:
                raise _mismatch(pick, code, f"package {package['number']}")
            named.append(f"{code}: package {package['number']}")
            continue
        found = _resolved(ctx, code)
        if found is not None and found["bin"] is not None:
            where = found["bin"]
            if where["bin"] not in {r["bin_id"] for r in rows}:
                raise _mismatch(pick, code, f"bin {where['code']} in {where['warehouse_name']}")
            named.append(f"{code}: bin {where['code']}")
            continue
        if found is not None:
            if found["item"]["id"] not in items:
                raise _mismatch(pick, code, found["item"]["name"])
            named.append(f"{code}: {found['item']['name']}")
            continue
        lot = next((lot_id for lot_id, number in lots.items() if number == code), None)
        if lot is not None:
            row = next((r for r in rows if r["lot_id"] == lot), None)
            if row is None:
                raise _mismatch(pick, code, f"lot {code}")
            named.append(f"{code}: lot of {items[row['item_id']]['name']}")
            continue
        row = next((r for r in rows if r["serial"] == code), None)
        if row is not None:
            named.append(f"{code}: serial of {items[row['item_id']]['name']}")
            continue
        raise Refusal(f"No barcode, lot or serial number {code} is in these books; nothing was saved.",
                      "scan_unknown", field="scans", scan=code)
    return named


def _resolved(ctx: Ctx, code: str) -> dict | None:
    """What stock's barcode lookup answers for the code: an item or a bin; None for a code it does not hold."""
    if not code:
        return None
    try:
        return _stock(ctx, "resolve_barcode", text=code)
    except Refusal as refusal:
        if refusal.code != "scan_unknown":
            raise
        return None


def _short_now(pick: dict, warehouse: dict, item: dict, have: Decimal, asked: Decimal, where: str) -> Refusal:
    return Refusal(f"Only {fmt_qty(max(have, ZERO))} {item['unit']} of {item['name']} are free{where} in "
                   f"{warehouse['name']} now; pick list {pick['number']} holds {fmt_qty(asked)}. Stock moved since "
                   f"the list was made: say what could not be picked, or cancel the list and make a new one.",
                   "pick_short_now", item=item["name"], free=fmt_qty(max(have, ZERO)), asked=fmt_qty(asked))


def _check_now(pick: dict, warehouse: dict, lines: list[dict], stocks: dict) -> None:
    """What the pick holds is still there: the item's free figure, each bin, each lot, each serial and the stock in
    no lot, each less what the other open and picked lists hold."""
    for iid, st in stocks.items():
        mine = [ln for ln in lines if ln["item_id"] == iid and ln["picked"] > 0]
        item = st.item
        for bin_id, code, _qty in st.quarantined:
            if any(ln["bin_id"] == bin_id for ln in mine):
                raise _quarantine_refusal(code)
        total = sum((ln["picked"] for ln in mine), ZERO)
        if total > st.free:
            raise _short_now(pick, warehouse, item, st.free, total, "")
        for bin_id, code, have in st.places:
            asked = sum((ln["picked"] for ln in mine if ln["bin_id"] == bin_id), ZERO)
            if asked > have:
                place = f" in bin {code}" if bin_id is not None else " in no bin"
                raise _short_now(pick, warehouse, item, have, asked, place)
        lots = {e[0]: e for e in st.lots}
        for lot_id in {ln["lot_id"] for ln in mine if ln["lot_id"] and not ln["serial"]}:
            asked = sum((ln["picked"] for ln in mine if ln["lot_id"] == lot_id), ZERO)
            have = lots[lot_id][3] if lot_id in lots else ZERO
            if asked > have:
                number = lots[lot_id][1] if lot_id in lots else "it held"
                raise _short_now(pick, warehouse, item, have, asked, f" in lot {number}")
        free_serials = {number for number, _ in st.serials}
        for ln in mine:
            if ln["serial"] and ln["serial"] not in free_serials:
                raise _short_now(pick, warehouse, item, ZERO, ln["picked"], f" with serial {ln['serial']}")
        if item["lot_tracked"] or item["serial_tracked"]:
            loose = sum((ln["picked"] for ln in mine if not ln["lot_id"] and not ln["serial"]), ZERO)
            if loose > st.loose:
                raise _short_now(pick, warehouse, item, st.loose, loose, " outside a lot or serial")


def _confirm_plan(ctx: Ctx, inp: ConfirmPick) -> ConfirmPlan:
    pick = _find_pick(ctx, inp.pick)
    _refuse_closed(pick, picked_ok=False)
    warehouse = {"id": pick["warehouse_id"], "name": _warehouse_name(ctx, pick["warehouse_id"])}
    warehouse["quarantine_bins"] = _quarantine_bins(ctx, warehouse["id"])
    lines = _pick_lines(ctx, pick)
    items = _items(ctx, {ln["item_id"] for ln in lines})
    held = _holding(ctx, t.pick.c.warehouse_id == warehouse["id"], t.pick.c.id != pick["id"],
                    t.pick_line.c.item_id.in_(sorted(items)))
    stocks = {iid: _item_stock(ctx, item, warehouse, held) for iid, item in items.items()}
    for ln in lines:
        st = stocks[ln["item_id"]]
        ln["item"], ln["qty"], ln["short"] = st.item, to_decimal(ln["to_pick"]), ZERO
        codes = {bin_id: code for bin_id, code, _ in [*st.places, *st.quarantined]}
        ln["code"] = codes.get(ln["bin_id"], UNASSIGNED)
        ln["lot_number"] = next((e[1] for e in st.lots if e[0] == ln["lot_id"]), None)
    lots = {e[0]: e[1] for st in stocks.values() for e in st.lots}
    scans = check_scans(ctx, pick, lines, items, lots, inp.scans)
    for said in inp.short or []:
        _take_short(ctx, pick, warehouse, lines, said)
    for ln in lines:
        ln["picked"] = ln["qty"] - ln["short"]
    if not any(ln["picked"] > 0 for ln in lines):
        raise Refusal(f"Nothing on pick list {pick['number']} would be picked; cancel the list instead.",
                      "nothing_picked", pick=pick["number"])
    _check_now(pick, warehouse, lines, stocks)
    rows = {("company", ctx.company_id), ("warehouse_pick", pick["id"]),
            *(("warehouse_pick_line", ln["id"]) for ln in lines)}
    for st in stocks.values():
        rows.update(st.read_set)
    for h in held:
        rows.update({("warehouse_pick", h["pick_id"]), ("warehouse_pick_line", h["id"])})
    return ConfirmPlan(pick, warehouse, lines, sorted(rows), scans)


def _place(ln: dict) -> str:
    where = f"from bin {ln['code']}" if ln["bin_id"] is not None else "from no bin"
    lot = f", lot {ln['lot_number']}" if ln["lot_number"] else ""
    serial = f", serial {ln['serial']}" if ln["serial"] else ""
    return f"{fmt_qty(ln['picked'])} {where}{lot}{serial}"


def _by_item(lines: list[dict]) -> list[tuple[dict, Decimal, Decimal, list[dict]]]:
    """Each item of the pick in line order: its picked and short totals and its lines."""
    out: dict[str, list] = {}
    for ln in lines:
        got = out.setdefault(ln["item_id"], [ln["item"], ZERO, ZERO, []])
        got[1] += ln["picked"]
        got[2] += ln["short"]
        got[3].append(ln)
    return [tuple(v) for v in out.values()]


def preview_confirm_pick(ctx: Ctx, inp: ConfirmPick) -> Preview:
    plan = _confirm_plan(ctx, inp)
    pick = plan.pick
    sh = Shown(ctx.currency)
    sh.title("Confirm a pick")
    sh.line("Pick list", f"{pick['number']} for sales order {pick['order_number']} in {plan.warehouse['name']}")
    for item, picked, short, lines in _by_item(plan.lines):
        places = "; ".join(_place(ln) for ln in lines if ln["picked"] > 0) or "nothing"
        sh.line(item["name"], f"{sh.quantity(fmt_qty(picked))} {item['unit']} picked: {places}")
        if short > 0:
            sh.line(f"Not picked {item['name']}",
                    f"{sh.quantity(fmt_qty(short))} {item['unit']} of {item['name']} could not be picked")
    if plan.scans:
        sh.line("Scans", "; ".join(plan.scans))
    sh.book(NOTHING_POSTS)
    card = sh.card()
    return Preview(card, state_token(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True, default=str)))


def read_set_confirm_pick(ctx: Ctx, inp: ConfirmPick) -> list[tuple[str, str]]:
    return _confirm_plan(ctx, inp).read_set


def commit_confirm_pick(ctx: Ctx, inp: ConfirmPick, key: str) -> Result:
    plan = _confirm_plan(ctx, inp)
    pick = plan.pick
    done = ctx.conn.execute(t.pick.update().where(
        t.pick.c.company_id == ctx.company_id, t.pick.c.id == pick["id"], t.pick.c.status == "open").values(
        status="picked"))
    if done.rowcount != 1:
        raise Refusal(f"Pick list {pick['number']} changed while the card waited; nothing was confirmed.",
                      "pick_changed", pick=pick["number"])
    for ln in plan.lines:
        ctx.conn.execute(t.pick_line.update().where(
            t.pick_line.c.company_id == ctx.company_id, t.pick_line.c.id == ln["id"]).values(
            picked=fmt_qty(ln["picked"])))
    said = "; ".join(f"{fmt_qty(picked)} x {item['name']}" for item, picked, _, _ in _by_item(plan.lines)
                     if picked > 0)
    return Result(f"Confirmed pick list {pick['number']}: picked {said}. Nothing posted; the delivery posts.",
                  {"number": pick["number"]}, [], [])


CONFIRM_PICK = WriteContract(
    "confirm_pick", "warehouse", "write",
    "Confirm what the picker picked on a pick list, with what could not be picked and what was scanned; it moves no "
    "stock and posts nothing: the delivery posts.",
    ConfirmPick, preview=preview_confirm_pick, commit=commit_confirm_pick,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="confirm_pick"),
    read_set=read_set_confirm_pick, moves_money=False, policy_class="routine",
    no_date_reason={"en": "confirming a pick moves no stock and posts nothing."}, amounts=())

CONTRACTS = [CONFIRM_PICK]


# ---------------------------------------------------------------- the services a delivery calls


class PickForDeliveryIn(ServiceModel):
    pick: str  # the pick list number as the owner said it
    order: str  # the id of the sales order the delivery is for


class PickedLine(ServiceModel):
    order_line: str
    item: str
    bin: str | None
    bin_code: str
    lot: str | None
    lot_number: str | None
    serial: str | None
    quantity: str


class PickForDeliveryOut(ServiceModel):
    pick: str
    number: str
    warehouse: str
    warehouse_name: str
    lines: list[PickedLine]
    read_set: list[list[str]]


def pick_for_delivery_fn(ctx: Ctx, inp: PickForDeliveryIn) -> dict:
    """A confirmed pick list of the order, with each line picked: its order line, item, bin (or the stock in no
    bin), lot and serial, and the quantity. Refused: a list of another order, one not confirmed yet, one done or
    cancelled, and a picked lot no longer on hand."""
    pick = _find_pick(ctx, inp.pick)
    if pick["order_id"] != inp.order:
        raise Refusal(f"Pick list {pick['number']} is for sales order {pick['order_number']}, not this order.",
                      "pick_other_order", pick=pick["number"], order=pick["order_number"])
    _refuse_closed(pick, picked_ok=True)
    if pick["status"] == "open":
        raise Refusal(f"Pick list {pick['number']} is not confirmed yet: confirm what was picked first.",
                      "pick_not_picked", pick=pick["number"])
    rows = _pick_lines(ctx, pick)
    items = _items(ctx, {r["item_id"] for r in rows})
    wh = pick["warehouse_id"]
    codes, lots = {}, {}
    for iid, item in items.items():
        codes.update({b["bin"]: b["code"] for b in _stock(ctx, "bin_quantities", item=iid, warehouse=wh)["bins"]})
        if item["lot_tracked"]:
            lots.update({r["lot"]: r["number"] for r in _stock(ctx, "lots_on_hand", item=iid, warehouse=wh)["lots"]})
    out = []
    for r in rows:
        if to_decimal(r["picked"]) <= 0:
            continue
        if r["lot_id"] and r["lot_id"] not in lots and not r["serial"]:
            raise Refusal(f"A lot pick list {pick['number']} holds of {items[r['item_id']]['name']} is no longer on "
                          f"hand; stock moved since the pick was confirmed.", "pick_short_now", pick=pick["number"])
        out.append({"order_line": r["order_line_id"], "item": r["item_id"], "bin": r["bin_id"],
                    "bin_code": codes.get(r["bin_id"], UNASSIGNED) if r["bin_id"] else UNASSIGNED,
                    "lot": r["lot_id"], "lot_number": lots.get(r["lot_id"]), "serial": r["serial"],
                    "quantity": r["picked"]})
    read_set = [["warehouse_pick", pick["id"]], *(["warehouse_pick_line", r["id"]] for r in rows)]
    return {"pick": pick["id"], "number": pick["number"], "warehouse": wh,
            "warehouse_name": _warehouse_name(ctx, wh), "lines": out, "read_set": read_set}


class FinishPickIn(ServiceModel):
    pick: str  # the pick list's id
    delivery: str  # the id of the delivery that carried it


class FinishPickOut(ServiceModel):
    number: str
    status: str


def finish_pick_fn(ctx: Ctx, inp: FinishPickIn) -> dict:
    """The confirmed list done, with the delivery that carried it, in that delivery's commit."""
    done = ctx.conn.execute(t.pick.update().where(
        t.pick.c.company_id == ctx.company_id, t.pick.c.id == inp.pick, t.pick.c.status == "picked").values(
        status="done", delivery_id=inp.delivery).returning(t.pick.c.number))
    number = done.scalar_one_or_none()
    if number is None:
        raise Refusal("The pick list changed while the card waited; nothing was delivered.", "pick_changed")
    return {"number": number, "status": "done"}


SERVICES = [
    Service("pick_for_delivery", "read", PickForDeliveryIn, PickForDeliveryOut, pick_for_delivery_fn),
    Service("finish_pick", "write", FinishPickIn, FinishPickOut, finish_pick_fn),
]

DECLARES = {"tool_areas": {"confirm_pick": ToolPlace(area="warehouse", place=60)},
            "uses": ["stock.resolve_barcode"]}
