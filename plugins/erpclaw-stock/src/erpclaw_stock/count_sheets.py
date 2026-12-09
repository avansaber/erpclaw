"""A count entered against its plan; the differences post at book cost.

A plan freezes what the books held. This write takes what was counted,
compares it with what the books hold now in the plan's warehouse, and posts
each difference at book cost, as a physical count does. A gain where the
books hold none takes the line's rate. Lines of the plan that were not
counted post nothing; the entry still closes the plan. When nothing differs,
the card posts nothing and still closes the plan. The plan freezes the
warehouse; where bins of the warehouse hold an item, a line names one bin,
and the bin's quantity moves with the difference. A line of a lot, or the
line with no lot of an item whose lots hold stock, still counts that stock
in the warehouse; any other line counts the bin, whose quantity now is its
books. Where such a line counts one bin while its plan line holds the whole
warehouse, the card says how much of the plan's figure lies outside that bin.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, model_validator
from sqlalchemy import select

from erpclaw_core import integration, ledger, masters, models as m, units
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty

from . import service as s, tables as t
from .barcodes import resolve_barcode, scan_line
from .bin_rule import LineBin, at_bin, follow, line_bin
from .count_plans import find_count_plan
from .count_stock import check_bins_taken, count_loss, lot_in_bin_words, next_stock_count_number
from .entry_posting import EntryPostingError, entry_posting_lines
from .lots import lots_on_hand
from .opening_stock import Number
from .valuation import _rounded, receipt_value

NAME = "record_count_sheet"
VOUCHER = "stock_count"
AREA = "stock_counts"
PLACE = 30
ZERO = Decimal(0)


def _counted_sheet(value):
    if isinstance(value, (str, int, Decimal)) and not isinstance(value, bool):
        if isinstance(value, str):
            text = value.strip()
        elif isinstance(value, Decimal):
            text = format(value, "f")
        else:
            text = str(value)
        if re.fullmatch(r"-[0-9]+(?:\.[0-9]+)?", text) and Decimal(text) < 0:
            raise Refusal("A count can't be below zero.", "count_negative")
        if re.fullmatch(r"0(?:\.0+)?", text):
            return ZERO
    return s.parse_qty(value, "quantity")


SheetCounted = Annotated[Decimal, BeforeValidator(_counted_sheet)]


class CountSheetLine(Input):
    item: str | None = Field(default=None, min_length=1, max_length=200)
    scan: str | None = Field(default=None, min_length=1, max_length=64)
    lot: str | None = Field(default=None, min_length=1, max_length=60)
    unit: str | None = Field(default=None, min_length=1, max_length=20)
    bin: str | None = Field(default=None, min_length=1, max_length=40,
                            description="The bin counted, only if the owner named one.")
    quantity: SheetCounted
    rate: Number | None = None

    @model_validator(mode="after")
    def _one_name(self):
        has_item = self.item is not None and self.item.strip() != ""
        has_scan = self.scan is not None and self.scan.strip() != ""
        if not has_item and not has_scan:
            raise ValueError("a line names its item or its scan")
        return self


class RecordCountSheet(Input):
    plan: str = Field(min_length=1, max_length=40)
    lines: list[CountSheetLine] = Field(min_length=1, max_length=200)
    date: dt.date | None = None


@dataclass
class SheetObservation:
    number: int
    item: dict
    lot_id: str | None
    lot_number: str | None
    unit_name: str | None
    pair: s.Pair
    books_qty: Decimal
    counted: Decimal
    counted_unit_qty: Decimal | None
    difference: Decimal
    move: s.Move | None
    rate_used: Decimal | None
    supplied_rate: Decimal | None
    planned_qty: Decimal | None
    planned_seq: int | None
    bin: LineBin | None = None  # the counted bin, None where the line counts the warehouse
    warehouse_qty: Decimal | None = None  # the warehouse's books before the difference
    outside_lots: bool = False  # the line counts the stock held outside any lot, as the plan's line with no lot


@dataclass
class SheetPlan:
    date: dt.date
    period: dict
    plan_row: dict
    warehouse: dict
    observations: list[SheetObservation]
    moves: list[s.Move]
    accounts: dict[str, dict]
    lines: list[ledger.Line]
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]
    warnings: list[str]
    not_counted: int
    gross: Decimal
    net: Decimal


def _stock_table(name: str):
    try:
        return t.metadata.tables.get(name)
    except Exception:
        return None


def _has_column(table, column: str) -> bool:
    return table is not None and column in table.c


def _find_plan_tables():
    plan_table = _stock_table("stock_count_plan")
    line_table = _stock_table("stock_count_line")
    return plan_table, line_table


def _read_plan(ctx: Ctx, number: str) -> tuple[dict, list[dict], dict, str | None]:
    """A plan by its number, with its lines, its warehouse and its entered count."""
    found = find_count_plan(ctx, number)
    return (dict(found.plan), [dict(row) for row in found.lines],
            dict(found.warehouse), found.entered_number)


def _scan_helpers():
    """The scan helpers, kept in one place so that the count sheet tests can stand in for them."""
    return scan_line, resolve_barcode


def _barcode_row(ctx: Ctx, code: str) -> dict | None:
    table = _stock_table("stock_barcode")
    if table is None:
        return None
    text = code.strip()
    row = ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.code == text
    )).mappings().one_or_none()
    return None if row is None else dict(row)


def _resolve_item(ctx: Ctx, line: CountSheetLine, index: int) -> tuple[dict, str | None]:
    scan_fn, resolve_fn = _scan_helpers()
    said_item = line.item.strip() if isinstance(line.item, str) else None
    said_scan = line.scan.strip() if isinstance(line.scan, str) else None
    said_unit = line.unit.strip() if isinstance(line.unit, str) else None
    if said_item == "":
        said_item = None
    if said_scan == "":
        said_scan = None
    if said_unit == "":
        said_unit = None
    if said_scan is not None and scan_fn is not None:
        named = masters.find_item(ctx, said_item) if said_item is not None else None
        try:
            out = scan_fn(ctx, said_scan, named, said_unit, f"lines.{index}.scan")
        except Refusal:
            raise
        except Exception:
            out = None
        if out is not None:
            return _adapt_scan_line(ctx, out, said_item, said_scan, index)
    if said_scan is not None and resolve_fn is not None:
        try:
            out = resolve_fn(ctx, said_scan)
        except Refusal:
            raise
        except Exception:
            out = None
        if out is not None:
            return _adapt_resolved(ctx, out, said_item, said_unit, said_scan, index)
    if said_scan is not None:
        try:
            row = _barcode_row(ctx, said_scan)
        except Exception:
            row = None
        if row is None:
            raise Refusal(f"No barcode {said_scan} is in these books.", "scan_unknown",
                          field=f"lines.{index}.scan")
        item = s.company_item(ctx, row["item_id"])
        core = ctx.conn.execute(select(m.item).where(
            m.item.c.company_id == ctx.company_id, m.item.c.id == row["item_id"]
        )).mappings().one_or_none()
        if core is None:
            raise Refusal(f"No barcode {said_scan} is in these books.", "scan_unknown",
                          field=f"lines.{index}.scan")
        item_full = dict(core)
        if said_item is not None and masters._norm(said_item) != masters._norm(item_full["name"]):
            raise Refusal(f"The scan {said_scan} is the barcode of {item_full['name']}, "
                          f"not {said_item}.", "scan_mismatch", field=f"lines.{index}.item")
        coded_unit = row.get("unit")
        if said_unit is not None and coded_unit is not None and said_unit != coded_unit:
            raise Refusal(f"The scan {said_scan} is a barcode for {coded_unit}, "
                          f"not {said_unit}.", "scan_mismatch", field=f"lines.{index}.unit")
        return item_full, said_unit or coded_unit
    if said_item is None:
        raise Refusal("Which item?", "item_missing", field=f"lines.{index}.item")
    item = masters.find_item(ctx, said_item)
    return item, said_unit


def _adapt_scan_line(ctx: Ctx, out, said_item: str | None, said_scan: str, index: int):
    if isinstance(out, dict):
        item = out.get("item")
        if isinstance(item, dict) and "name" in item:
            return item, out.get("unit")
        if isinstance(item, str):
            return masters.find_item(ctx, item), out.get("unit")
    if isinstance(out, (tuple, list)) and len(out) >= 1:
        first = out[0]
        unit = out[1] if len(out) > 1 else None
        if isinstance(first, dict) and "name" in first:
            return first, unit
        if isinstance(first, str):
            return masters.find_item(ctx, first), unit
    if said_item is not None:
        return masters.find_item(ctx, said_item), None
    raise Refusal(f"No barcode {said_scan} is in these books.", "scan_unknown",
                  field=f"lines.{index}.scan")


def _adapt_resolved(ctx: Ctx, out, said_item: str | None, said_unit: str | None,
                    said_scan: str, index: int):
    item_name, coded_unit = None, None
    if isinstance(out, dict):
        raw = out.get("item", out.get("name"))
        if isinstance(raw, dict) and "name" in raw:
            item_name = raw["name"]
        elif isinstance(raw, str):
            item_name = raw
        coded_unit = out.get("unit")
    elif isinstance(out, (tuple, list)) and out:
        first = out[0]
        if isinstance(first, dict) and "name" in first:
            item_name = first["name"]
        elif isinstance(first, str):
            item_name = first
        if len(out) > 1 and isinstance(out[1], str):
            coded_unit = out[1]
    if item_name is None:
        if said_item is not None:
            return masters.find_item(ctx, said_item), said_unit
        raise Refusal(f"No barcode {said_scan} is in these books.", "scan_unknown",
                      field=f"lines.{index}.scan")
    item = masters.find_item(ctx, item_name)
    if said_item is not None and masters._norm(said_item) != masters._norm(item["name"]):
        raise Refusal(f"The scan {said_scan} is the barcode of {item['name']}, "
                      f"not {said_item}.", "scan_mismatch", field=f"lines.{index}.item")
    if said_unit is not None and coded_unit is not None and said_unit != coded_unit:
        raise Refusal(f"The scan {said_scan} is a barcode for {coded_unit}, "
                      f"not {said_unit}.", "scan_mismatch", field=f"lines.{index}.unit")
    return item, said_unit or coded_unit


def _lot_table():
    return _stock_table("stock_lot")


def _lots_on_hand(ctx: Ctx, item_id: str, warehouse_id: str) -> dict[str, dict]:
    table = _lot_table()
    if table is None:
        return {}
    rows = ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.item_id == item_id
    )).mappings().all()
    out = {}
    for row in rows:
        data = dict(row)
        out[data["number"].strip().casefold()] = data
    return out


def _resolve_lot(ctx: Ctx, item: dict, said: str | None, index: int) -> tuple[str | None, str | None]:
    if said is None or (isinstance(said, str) and said.strip() == ""):
        return None, None
    number = said.strip()
    lots = _lots_on_hand(ctx, item["id"], "")
    hit = lots.get(number.casefold())
    if hit is None:
        names = sorted(data["number"] for data in lots.values())
        if names:
            raise Refusal(f"{number} is not a lot of {item['name']}.", "lot_unknown",
                          field=f"lines.{index}.lot", options=names,
                          choices=[{"label": n, "ref": n} for n in names])
        raise Refusal(f"{number} is not a lot of {item['name']}.", "lot_unknown",
                      field=f"lines.{index}.lot")
    return hit["id"], hit["number"]


def _check_lot_tracked(ctx: Ctx, item: dict, lot_id: str | None, lot_number: str | None, index: int) -> None:
    if lot_id is None:
        return
    tracked = item.get("lot_tracked")
    if tracked is None:
        table = _lot_table()
        if table is None:
            raise Refusal(f"{item['name']} is not tracked by lot, so it takes no lot number "
                          f"({lot_number}).", "lot_not_tracked", field=f"lines.{index}.lot")
        rows = ctx.conn.execute(select(table.c.id).where(
            table.c.company_id == ctx.company_id, table.c.item_id == item["id"]
        ).limit(1)).first()
        tracked = rows is not None
    if not tracked:
        raise Refusal(f"{item['name']} is not tracked by lot, so it takes no lot number "
                      f"({lot_number}).", "lot_not_tracked", field=f"lines.{index}.lot")


def _units_module():
    """The units module, kept in one place so that the count sheet tests can stand in for it."""
    return units


def _to_stock_qty(ctx: Ctx, item: dict, quantity: Decimal, unit: str | None, index: int) -> Decimal:
    if unit is None:
        return quantity
    mod = _units_module()
    if mod is not None and hasattr(mod, "stock_quantity"):
        try:
            out = mod.stock_quantity(ctx, item, quantity, unit)
        except Refusal as exc:
            if exc.code == "uom_rounds_to_zero":
                return ZERO
            if "field" not in exc.data:
                exc.data["field"] = f"lines.{index}.unit"
            raise
        if hasattr(out, "stock_quantity"):
            return out.stock_quantity
        return out
    if unit == item.get("unit"):
        return quantity
    raise Refusal(f"I can't find a unit called '{unit}'.", "unit_unknown",
                  field=f"lines.{index}.unit")


def _serial_marked(item: dict) -> bool:
    return bool(item.get("serial_tracked"))


def _rate_question(item: dict, warehouse: dict, gain: Decimal, index: int) -> Refusal:
    each = (item.get("unit") or "").casefold() == "each"
    question = f"What did you pay for {'them' if each else 'it'} per {item['name'] if each else item['unit']}?"
    return Refusal(f"{warehouse['name']} holds no {item['name']} on the books, so there is no cost to value the "
                   f"{fmt_qty(gain)} found at. {question}", "rate_missing", field=f"lines.{index}.rate")


def _same_head(first: s.Pair, later: s.Pair) -> None:
    if first.head != later.head:
        raise Refusal("Stock changed while this count was being prepared; ask again.", "stale")


def _count_one(ctx: Ctx, pairs: dict, item: dict, warehouse: dict, lot_id: str | None,
               counted_stock: Decimal, counted_unit: Decimal | None, rate: Decimal | None,
               unit: str | None, number: int, when: dt.date, index: int, lock: bool,
               bin_said: str | None = None, lot_number: str | None = None) -> SheetObservation:
    """One sheet line in the plan's warehouse, with the physical count's math. A line with a lot counts that lot in
    the warehouse: its books are what the lot holds there, and the difference moves that lot only. Bins hold the
    item, not the lot, so where bins hold the item the named bin takes the difference. A line with no lot, for an
    item tracked by lot, counts the stock held outside any lot, as the plan's line with no lot does: its books are
    the warehouse less what the lots hold, and a loss leaves that stock, never a lot. Where its lots hold stock and
    the line names a bin, the bin takes the difference, as for a lot. Any other line with a bin counts the bin: its
    books are what the bin holds now. `pairs` carries the running pairs of the count's lines, so that each move of
    one item takes the next entry number of that item's books; every line's books are the books before the count,
    which the running pair's head still holds."""
    pair = s._pair(ctx, pairs, item["id"], warehouse["id"], when, lock=lock)
    # the head is locked now, so the bins read below cannot move under this count
    place = line_bin(ctx, item["id"], warehouse["id"], bin_said, required=True, into=True,
                     field=f"lines.{index}.bin")
    warehouse_qty = pair.head["qty"] if pair.head is not None else ZERO
    outside_lots = False
    held = ZERO
    if lot_id is None and item.get("lot_tracked"):
        held = sum((h.qty for h in lots_on_hand(ctx, item["id"], warehouse["id"]) if h.qty > 0), ZERO)
    if lot_id is not None:
        hands = lots_on_hand(ctx, item["id"], warehouse["id"])
        books_qty = next((h.qty for h in hands if h.lot_id == lot_id and h.qty > 0), ZERO)
    elif item.get("lot_tracked") and (place is None or held > 0):
        books_qty = max(warehouse_qty - held, ZERO)
        outside_lots = True
    elif place is not None:
        books_qty = place.qty
    else:
        books_qty = warehouse_qty
    if _serial_marked(item):
        if counted_stock != books_qty:
            raise Refusal(f"{item['name']} is tracked by serial number: write off or receive each serial "
                          "number instead.", "serial_count_unsupported", field=f"lines.{index}.quantity")
        return SheetObservation(number, item, lot_id, None, unit, pair, books_qty, counted_stock,
                                counted_unit, ZERO, None, None, rate, None, None, place, warehouse_qty,
                                outside_lots)
    difference = counted_stock - books_qty
    move, rate_used = None, None
    if difference < 0:
        # a counted lot's loss leaves that lot as found, expired or not: a count is not a sale
        move = count_loss(ctx, pair, -difference, number, lot_id, when, lock=lock,
                          outside_lots=lot_id is None and bool(item.get("lot_tracked")))
    elif difference > 0:
        if pair.qty == 0:
            if rate is None:
                raise _rate_question(item, warehouse, difference, index)
            rate_used = rate
            if unit is not None and counted_unit is not None:
                value = receipt_value(counted_unit, rate, ctx.currency)
                if value == 0:
                    raise Refusal(f"That count gain is worth less than {s.smallest_unit(ctx.currency)} "
                                  "at book cost.", "receipt_below_minor_unit",
                                  unit=s.smallest_unit(ctx.currency))
                move = s.Move(pair, "in", difference, value, number, layer=pair.item["method"] == "fifo")
                if move.layer:
                    move.merge_into = s._merge_target(pair, difference, value, lot_id)
                s._apply(pair, move)
            else:
                move = s._receipt_move(ctx, item["id"], warehouse["id"], difference, rate_used,
                                       when, lock=lock, pairs=pairs)
                _same_head(pair, move.pair)
                pair = move.pair
                move.line_no = number
        else:
            value = _rounded(pair.value, difference, pair.qty, ctx.currency)
            if value == 0:
                raise Refusal(f"That count gain is worth less than {s.smallest_unit(ctx.currency)} at book cost.",
                              "receipt_below_minor_unit", unit=s.smallest_unit(ctx.currency))
            move = s.Move(pair, "in", difference, value, number, layer=pair.item["method"] == "fifo")
            if move.layer:
                move.merge_into = s._merge_target(pair, difference, value, lot_id)
            s._apply(pair, move)
    _attach_lot_unit(move, lot_id, unit, counted_unit)
    return SheetObservation(number, item, lot_id, None, unit, pair, books_qty, counted_stock,
                            counted_unit, difference, move, rate_used, rate, None, None, place, warehouse_qty,
                            outside_lots)


def _attach_lot_unit(move: s.Move | None, lot_id: str | None, unit: str | None,
                     unit_qty: Decimal | None) -> None:
    if move is None:
        return
    fields = getattr(move, "__dataclass_fields__", {})
    if lot_id is not None and "lot_id" in fields:
        try:
            move.lot_id = lot_id
        except Exception:
            pass
    if unit is not None and "unit" in fields:
        try:
            move.unit = unit
        except Exception:
            pass
    if unit_qty is not None and "unit_qty" in fields:
        try:
            move.unit_qty = unit_qty
        except Exception:
            pass


def _lot_label(item_name: str, lot_number: str | None, place: LineBin | None = None) -> str:
    if lot_number:
        return at_bin(f"{item_name} lot {lot_number}", place)
    return at_bin(item_name, place)


def _bin_only_words(row: SheetObservation, planned: list[dict]) -> str | None:
    """The card's words for a line that counts one bin while its plan line holds the whole warehouse: the plan froze
    the warehouse, so its figure takes in the stock in other bins and in no bin, which the line does not count. None
    for any other line: a line with no bin, a lot's line, the line of the stock outside lots, a line the plan does not
    hold, a plan line that holds only the stock outside lots, and a bin that holds all the warehouse has."""
    if row.bin is None or row.lot_id is not None or row.outside_lots or row.planned_qty is None:
        return None
    if any(cand.get("item_id") == row.item["id"] and cand.get("lot_id") for cand in planned):
        return None  # the plan's line with no lot is then the stock outside lots, not the whole warehouse
    rest = (row.warehouse_qty if row.warehouse_qty is not None else ZERO) - row.books_qty
    if rest <= 0:
        return None
    verb = "is" if rest == 1 else "are"
    return (f"This line counts bin {row.bin.code} only ({fmt_qty(row.books_qty)} on the books). The plan's "
            f"{fmt_qty(row.planned_qty)} is the whole warehouse: {fmt_qty(rest)} {verb} in other bins or in no bin, "
            "and this sheet does not count them.")


def plan_sheet(ctx: Ctx, inp: RecordCountSheet, *, lock: bool = False) -> SheetPlan:
    plan_row, planned, warehouse, entered = _read_plan(ctx, inp.plan.strip())
    if entered is not None:
        raise Refusal(f"{plan_row['number']} was entered on {entered}; plan a new count.",
                      "count_already_entered")
    when = inp.date or ctx.today
    plan_date = plan_row.get("plan_date") or plan_row.get("date")
    if plan_date is not None and when < plan_date:
        raise Refusal(f"The count date {when.isoformat()} is before its plan's date "
                      f"{plan_date.isoformat()}.", "count_date_before_plan", field="date")
    period = ledger.open_period(ctx, when)
    observations: list[SheetObservation] = []
    moves: list[s.Move] = []
    accounts: dict[str, dict] = {}
    seen: set[tuple[str, str | None]] = set()
    pairs: dict = {}
    rows: set[tuple[str, str]] = {
        ("company", ctx.company_id),
        ("fiscal_year", period["fiscal_year_id"]),
        ("fiscal_period", period["id"]),
    }
    plan_table, line_table = _find_plan_tables()
    if plan_table is not None:
        rows.add(("stock_count_plan", plan_row["id"]))
    if line_table is not None:
        for planned_line in planned:
            rows.add(("stock_count_line", planned_line["id"]))
    rows.add(("stock_warehouse", warehouse["id"]))
    for index, line in enumerate(inp.lines):
        item, unit = _resolve_item(ctx, line, index)
        if item["kind"] != "stock":
            raise Refusal(f"{item['name']} is a service item, so it cannot have a stock count.",
                          "item_not_stock")
        lot_id, lot_number = _resolve_lot(ctx, item, line.lot, index)
        _check_lot_tracked(ctx, item, lot_id, lot_number, index)
        key = (item["id"], lot_id)
        if key in seen:
            if lot_number is not None:
                text = (f"{item['name']} lot {lot_number} appears twice in that count sheet; "
                        "give one figure for it.")
            else:
                text = (f"{item['name']} appears twice in that count sheet; "
                        "give one figure for it.")
            if line.bin is not None:
                text += " A sheet takes one bin of an item; count its other bins with a stock count."
            raise Refusal(text, "count_duplicate")
        seen.add(key)
        counted_stock = _to_stock_qty(ctx, item, line.quantity, unit, index)
        counted_unit = line.quantity if unit is not None else None
        number = index + 1
        row = _count_one(ctx, pairs, item, warehouse, lot_id, counted_stock, counted_unit,
                         line.rate, unit, number, when, index, lock, bin_said=line.bin, lot_number=lot_number)
        row.lot_number = lot_number
        match = None
        for cand in planned:
            same_item = cand.get("item_id") == item["id"]
            same_lot = (cand.get("lot_id") or None) == (lot_id or None)
            if same_item and same_lot:
                match = cand
                break
        if match is not None:
            row.planned_qty = match.get("expected_qty")
            row.planned_seq = match.get("head_seq")
        observations.append(row)
        rows.update({("item", item["id"]), ("stock_item", row.pair.item["id"]),
                     ("stock_warehouse", warehouse["id"]), ("account", row.pair.account)})
        if row.pair.head is not None:
            rows.add(("stock_head", row.pair.head["id"]))
        if row.bin is not None:
            rows.update(row.bin.read_set)
        if row.move is not None:
            accounts[row.pair.account] = s._inventory_account_row(ctx, row.pair.account,
                                                                  warehouse["name"])
            moves.append(row.move)
    check_bins_taken(ctx, observations)
    warnings: list[str] = []
    for row in observations:
        if row.planned_qty is not None and row.planned_seq is not None:
            current = row.pair.head["last_seq"] if row.pair.head is not None else 0
            if current != row.planned_seq:
                books_now = (row.books_qty if row.bin is None or row.lot_id is not None or row.outside_lots
                             else row.warehouse_qty)
                warnings.append(f"{row.item['name']} moved since the plan: planned "
                                f"{fmt_qty(row.planned_qty)}, books now {fmt_qty(books_now)}.")
        bin_only = _bin_only_words(row, planned)
        if bin_only is not None:
            warnings.append(bin_only)
    matched = set()
    for row in observations:
        for cand in planned:
            same_item = cand.get("item_id") == row.item["id"]
            same_lot = (cand.get("lot_id") or None) == (row.lot_id or None)
            if same_item and same_lot:
                matched.add(cand["id"])
                break
    not_counted = len(planned) - len(matched)
    if not_counted == 1:
        warnings.append("1 line not counted")
    elif not_counted > 1:
        warnings.append(f"{not_counted} lines not counted")
    gross = sum((mv.value for mv in moves), ZERO)
    gains = sum((mv.value for mv in moves if mv.direction == "in"), ZERO)
    losses = sum((mv.value for mv in moves if mv.direction == "out"), ZERO)
    net = gains - losses
    lines: list[ledger.Line] = []
    if moves:
        counter = ledger.account_by_type(ctx, "stock_adjustment")
        accounts[counter["id"]] = counter
        rows.add(("account", counter["id"]))
        try:
            posting = entry_posting_lines("count", moves, ctx.currency,
                                          {"stock_adjustment": counter["id"]})
        except EntryPostingError as exc:
            raise Refusal(f"Those count differences and book costs cannot form a stock adjustment: {exc}.",
                          "count_value") from None
        lines = [ledger.Line(p["account"], debit=Decimal(p["debit"]), credit=Decimal(p["credit"]))
                 for p in posting]
        if lines:
            ledger.check_post(ctx, when, VOUCHER, None, lines)
    mode, external = integration.system_of_record(ctx, "accounting")
    codes: dict[str, str] = {}
    if mode == "external" and lines:
        ids = list(dict.fromkeys(ln.account_id for ln in lines))
        codes = integration.account_codes(ctx, external, ids)
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids)
        )).scalars())
    return SheetPlan(when, dict(period), plan_row, warehouse, observations, moves, accounts,
                     lines, sorted(rows), mode, external, codes, warnings, not_counted, gross, net)


def _quantity_text(value: Decimal) -> str:
    return fmt_qty(value)


def _record_quantities(sh: Shown, books: Decimal, counted: Decimal, difference: Decimal) -> None:
    """The counted line's three figures: the books, the count and the signed difference."""
    sh.quantity(books)
    sh.quantity(counted)
    sh.quantity(difference)


def _cost_words(row: SheetObservation, currency: str, sh: Shown) -> str:
    if row.move is None:
        return ""
    if row.rate_used is not None:
        unit = row.unit_name or row.item.get("unit") or ""
        return f" at owner cost {sh.unit_price(row.rate_used)} {currency} per {unit}".rstrip()
    if row.difference > 0:
        return "; average cost on hand"
    method = row.pair.item.get("method")
    return "; FIFO cost" if method == "fifo" else "; moving-average cost"


def _difference_words(row: SheetObservation, currency: str, sh: Shown) -> str:
    if row.move is None:
        return ""
    if row.rate_used is not None:
        unit = row.unit_name or row.item.get("unit") or ""
        return f" at owner cost {sh.unit_price(row.rate_used)} {currency} per {unit}".rstrip()
    if row.difference > 0:
        return " at average cost on hand"
    method = row.pair.item.get("method")
    return " at FIFO cost" if method == "fifo" else " at moving-average cost"


def _preview_needs(gross: Decimal) -> ApprovalNeeds:
    """The approval amount: the gross value of the differences."""
    return ApprovalNeeds(amount=gross)


def preview_sheet(ctx: Ctx, inp: RecordCountSheet) -> Preview:
    plan = plan_sheet(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record a count sheet")
    sh.line("Plan", f"{plan.plan_row['number']}, {plan.warehouse['name']}")
    sh.line("Date", f"{plan.date.day} {plan.date:%b %Y}")
    fold = len(plan.observations) > 60
    matched = [row for row in plan.observations if row.move is None]
    shown = [row for row in plan.observations if row.move is not None] if fold else plan.observations
    for row in shown:
        label = _lot_label(row.item["name"], row.lot_number, row.bin)
        books_text = _quantity_text(row.books_qty)
        counted_text = _quantity_text(row.counted)
        diff_text = _quantity_text(row.difference)
        _record_quantities(sh, row.books_qty, row.counted, row.difference)
        text = (f"books {books_text}, counted {counted_text}, difference {diff_text} "
                f"{row.item.get('unit')}")
        if row.unit_name is not None and row.counted_unit_qty is not None:
            text += f" (counted {_quantity_text(row.counted_unit_qty)} {row.unit_name})"
        if row.move is None:
            text += "; no adjustment"
        else:
            value = row.move.value
            text += f", value {sh.amount(value)} {ctx.currency}{_cost_words(row, ctx.currency, sh)}"
            if row.supplied_rate is not None and row.rate_used is None:
                text += "; the supplied rate is not used for this adjustment"
        sh.line(label, text)
        if row.lot_number is not None and row.bin is not None:
            sh.line(f"Bin {row.bin.code}", lot_in_bin_words(row.lot_number, row.counted, plan.warehouse["name"],
                                                            row.bin.code, row.difference))
    if fold and matched:
        if len(matched) == 1:
            sh.line("Matches", "1 line matches the books")
        else:
            sh.line("Matches", f"{len(matched)} lines match the books")
    for row in plan.observations:
        if row.move is None:
            continue
        label = f"Difference {_lot_label(row.item['name'], row.lot_number, row.bin)}"
        text = f"{sh.amount(row.move.value)} {ctx.currency}{_difference_words(row, ctx.currency, sh)}"
        sh.line(label, text)
    if plan.moves:
        sh.line("Total adjustment", f"{sh.amount(plan.net)} {ctx.currency}")
    if not plan.lines:
        sh.line("Accounting destination", "No ledger posting")
        if not plan.moves:
            sh.book("Nothing posts to the books: the count matches the books.")
        else:
            sh.book(f"The stock cost is less than {s.smallest_unit(ctx.currency)}; stock moves, "
                    "but nothing posts to the ledger.")
    else:
        sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
                f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
        for line in plan.lines:
            account = plan.accounts[line.account_id]
            side, value = ("debit", line.debit) if line.debit else ("credit", line.credit)
            mapped = f" (external account {plan.codes[line.account_id]})" if plan.mode == "external" else ""
            sh.book(f"{account['number']} {account['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    for warning in plan.warnings:
        sh.warning(warning)
    if inp.date is None:
        iso = plan.date.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                       sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=_preview_needs(plan.gross))


def sheet_read_set(ctx: Ctx, inp: RecordCountSheet) -> list[tuple[str, str]]:
    return plan_sheet(ctx, inp).read_set


def commit_sheet(ctx: Ctx, inp: RecordCountSheet, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_sheet(ctx, inp, lock=True)
    s.check_fresh(ctx, [row.pair for row in plan.observations], plan.read_set)
    voucher_id = new_id()
    if plan.lines:
        ledger.check_post(ctx, plan.date, VOUCHER, voucher_id, plan.lines)
    number = next_stock_count_number(ctx, plan.date)
    values: dict = dict(id=voucher_id, company_id=ctx.company_id, kind="count", number=number,
                        posting_date=plan.date, reason=None, created_at=now())
    if _has_column(t.voucher, "count_plan_id"):
        values["count_plan_id"] = plan.plan_row["id"]
    ctx.conn.execute(t.voucher.insert().values(**values))
    for row in plan.observations:
        if row.move is None:
            continue
        mv = row.move
        line_values: dict = dict(id=new_id(), company_id=ctx.company_id, voucher_id=voucher_id,
                                 line_no=row.number, item_id=row.item["id"],
                                 warehouse_id=row.pair.wh["id"], currency=ctx.currency,
                                 qty_moved=s.qty_text(mv.qty), counted_qty=s.qty_text(row.counted),
                                 books_qty=s.qty_text(row.books_qty),
                                 rate=s.qty_text(row.rate_used) if row.rate_used is not None else None,
                                 direction=mv.direction, value=mv.value)
        if _has_column(t.voucher_line, "lot_id"):
            line_values["lot_id"] = row.lot_id
        if _has_column(t.voucher_line, "unit"):
            line_values["unit"] = row.unit_name
        if _has_column(t.voucher_line, "unit_qty"):
            line_values["unit_qty"] = s.qty_text(row.counted_unit_qty) if row.counted_unit_qty is not None else None
        if row.bin is not None:
            line_values["bin_id"] = row.bin.bin_id
        ctx.conn.execute(t.voucher_line.insert().values(**line_values))
        s._entry_id(ctx, mv, plan.date, VOUCHER, voucher_id)
        follow(ctx, row.item["id"], row.pair.wh["id"], row.bin, row.difference)
    if plan.lines:
        ledger.post(ctx, plan.date, VOUCHER, voucher_id, plan.lines, operation_key=key)
    sh = Shown(ctx.currency)
    if not plan.moves:
        text = (f"Recorded count sheet {number} against {plan.plan_row['number']}, dated "
                f"{plan.date.day} {plan.date:%b %Y}: the count matches the books; nothing posts.")
        return Result(text, {"plan": plan.plan_row["number"], "number": number,
                             "voucher_type": VOUCHER, "voucher_id": voucher_id,
                             "posting_date": plan.date.isoformat(), "adjustments": 0})
    adjustments, figures = [], [str(len(plan.moves))]
    for direction, label in (("in", "added"), ("out", "written off")):
        moves = [mv for mv in plan.moves if mv.direction == direction]
        if not moves:
            continue
        amount = sh.amount(sum((mv.value for mv in moves), ZERO), "value", f"{number} {label}")
        adjustments.append(f"{amount} {ctx.currency} {label}")
        figures.append(amount)
    return Result(f"Recorded count sheet {number} against {plan.plan_row['number']}, dated "
                  f"{plan.date.day} {plan.date:%b %Y}: {len(plan.moves)} stock adjustment"
                  f"{'s' if len(plan.moves) != 1 else ''}, {' and '.join(adjustments)}.",
                  {"plan": plan.plan_row["number"], "number": number, "voucher_type": VOUCHER,
                   "voucher_id": voucher_id, "posting_date": plan.date.isoformat(),
                   "adjustments": len(plan.moves)},
                  figures, sh.amounts)


def find_sheet(ctx: Ctx, key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(
        approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == NAME
    )).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(NAME, "stock", "write",
    "Record what was counted against a count plan (a `CP` number); the differences post at book cost.",
    RecordCountSheet, preview=preview_sheet, commit=commit_sheet,
    find_by_operation_key=find_sheet, read_set=sheet_read_set, planned=None,
    amounts=("value",), moves_money=True)

CONTRACTS = [CONTRACT]

DECLARES: dict = {
    "tool_areas": {NAME: ToolPlace(area=AREA, place=PLACE)},
    "approval_amounts": [NAME],
}
