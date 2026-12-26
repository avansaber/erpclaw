"""A count entered against its plan; the differences post at book cost.

A plan freezes what the books held, one line for each place of an item. This
write takes what was counted, compares it with what the books hold now in the
plan's warehouse, and posts each difference at book cost, as a physical count
does. Every line is read as the count reads it (`count_stock._read_count_lines`):
where bins of the warehouse hold an item, a line names one bin, or the word for
stock in no bin, and counts that place; a lot, and the stock outside lots,
is counted in the whole warehouse and the named bin takes the difference. A
gain is valued at the average cost before the count, and a gain where the
books hold none takes the line's rate. Each line matches the plan's line of its
place, or the plan's line for the whole warehouse. A plan line that froze the
whole warehouse is never counted into one place: while other places hold the
item, the count sheet counts each of them on its own line, else it is refused. Lines
of the plan that were not counted post nothing, and the card names them; the
entry still closes the plan. When nothing differs, the card posts nothing and
still closes the plan.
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
from .bins import UNASSIGNED, bin_quantities
from .count_plans import FOLD_AFTER, FOLD_SHOW, OUTSIDE, WHOLE, find_count_plan, plan_place
from .count_stock import (CountObservation, CountSaid, _note_rows, _read_count_lines, lot_in_bin_words,
                          next_stock_count_number, place_label, write_count_lines)
from .entry_posting import EntryPostingError, entry_posting_lines
from .opening_stock import Number

NAME = "record_count_sheet"
VOUCHER = "stock_count"
AREA = "stock_counts"
PLACE = 30
ZERO = Decimal(0)
WHOLE_WAREHOUSE = "count_whole_warehouse"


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
                            description="The bin counted, only if the owner named one; unassigned for the stock "
                                        "outside bins.")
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
class SheetPlan:
    date: dt.date
    period: dict
    plan_row: dict
    warehouse: dict
    observations: list[CountObservation]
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


def _has_column(table, column: str) -> bool:
    return table is not None and column in table.c


def _find_plan_tables():
    plan_table = t.metadata.tables.get("stock_count_plan")
    line_table = t.metadata.tables.get("stock_count_line")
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
    table = t.metadata.tables.get("stock_barcode")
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
        if said_item is not None and masters.normalise_name(said_item) != masters.normalise_name(item_full["name"]):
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
    if said_item is not None and masters.normalise_name(said_item) != masters.normalise_name(item["name"]):
        raise Refusal(f"The scan {said_scan} is the barcode of {item['name']}, "
                      f"not {said_item}.", "scan_mismatch", field=f"lines.{index}.item")
    if said_unit is not None and coded_unit is not None and said_unit != coded_unit:
        raise Refusal(f"The scan {said_scan} is a barcode for {coded_unit}, "
                      f"not {said_unit}.", "scan_mismatch", field=f"lines.{index}.unit")
    return item, said_unit or coded_unit


def _lot_table():
    return t.metadata.tables.get("stock_lot")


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


def _resolve_lot(ctx: Ctx, item: dict, said: str | None, index: int) -> dict | None:
    """The lot row a line names, None where it names none."""
    if said is None or (isinstance(said, str) and said.strip() == ""):
        return None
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
    return hit


def _check_lot_tracked(ctx: Ctx, item: dict, lot: dict | None, index: int) -> None:
    if lot is None:
        return
    lot_number = lot["number"]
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


def _row_place(row: CountObservation) -> str:
    """Where a sheet line counts, as a plan line's place reads (`plan_place`): a bin's id, the stock outside bins, or
    the whole warehouse. A lot, and the stock outside lots, is counted in the whole warehouse."""
    if row.item.get("lot_tracked") or (row.bin is None and not row.outside_bins):
        return WHOLE
    return row.bin.bin_id if row.bin is not None else OUTSIDE


def _plan_match(row: CountObservation, planned: list[dict]) -> dict | None:
    """The plan line a sheet line matches: the one of the same item, lot and place, else the item's line for the
    whole warehouse, as a plan made before the item was kept in bins holds it; None where the plan has neither."""
    lot_id = row.lot["id"] if row.lot is not None else None
    same = [cand for cand in planned if cand["item_id"] == row.item["id"] and (cand.get("lot_id") or None) == lot_id]
    place = _row_place(row)
    return (next((cand for cand in same if plan_place(cand) == place), None)
            or next((cand for cand in same if plan_place(cand) == WHOLE), None))


def _joined(words: list[str]) -> str:
    """Words joined with ", " and a final " and "."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _refuse_whole_warehouse(ctx: Ctx, plan_row: dict, warehouse: dict, observations: list[CountObservation],
                            matches: list[dict | None]) -> None:
    """Refuse a sheet that counts a plan line for the whole warehouse into one place while the item is now held in
    another, unless the count sheet counts every place that holds it now, each on its own line: the plan's figure takes
    in every place, so one place counted against it would post a false difference. A lot's line, and the line of
    the stock outside lots, count the whole warehouse, so they never meet this. The places are read under the head
    locks the lines took."""
    counted: dict[str, set[str]] = {}
    for row in observations:
        place = _row_place(row)
        if place != WHOLE:
            counted.setdefault(row.item["id"], set()).add(place)
    for row, match in zip(observations, matches):
        own = _row_place(row)
        if own == WHOLE or match is None or plan_place(match) != WHOLE:
            continue
        found = bin_quantities(ctx, row.item["id"], warehouse["id"])
        held = [p for p in found["bins"] if p["qty"] > 0]
        rest = found["unassigned"]["qty"]
        now = {p["bin"] for p in held} | ({OUTSIDE} if rest > 0 else set())
        if not now - {own} or now <= counted[row.item["id"]]:
            continue
        item, unit = row.item["name"], row.item["unit"]
        places = [f"bin {p['code']} ({fmt_qty(p['qty'])})" for p in held]
        if rest > 0:
            places.append(f"outside bins ({fmt_qty(rest)})")
        planned = fmt_qty(match["expected_qty"])
        raise Refusal(f"Plan {plan_row['number']} has one figure for {item} in all of {warehouse['name']}: "
                      f"{planned} {unit}. {item} is now in {_joined(places)}. Count each of these places on its own "
                      "line of this sheet.", WHOLE_WAREHOUSE, field=f"lines.{row.number - 1}.bin",
                      plan=plan_row["number"], item=item, warehouse=warehouse["name"], planned=planned,
                      places=[p["code"] for p in held] + ([UNASSIGNED] if rest > 0 else []))


def _moved_words(observations: list[CountObservation], matches: list[dict | None]) -> list[str]:
    """The card's words for each matched plan line whose books moved since the plan. A line for one place compares
    the plan's figure with what that place holds now: a move between bins writes no entry, so only the figures can
    tell. A line for the whole warehouse speaks when the pair took an entry since the plan, as plans did before
    they knew bins, and gives the warehouse's books now where the count sheet counts it by place."""
    words, said = [], set()
    for row, match in zip(observations, matches):
        if match is None or match["id"] in said:
            continue
        if plan_place(match) == WHOLE:
            current = row.pair.head["last_seq"] if row.pair.head is not None else 0
            if current == match["head_seq"]:
                continue
            by_place = row.lot is None and not row.outside_lots and (row.bin is not None or row.outside_bins)
            books_now, label = (row.warehouse_qty if by_place else row.books_qty), row.item["name"]
        else:
            if row.books_qty == match["expected_qty"]:
                continue
            books_now, label = row.books_qty, match["label"]
        said.add(match["id"])
        words.append(f"{label} moved since the plan: planned {fmt_qty(match['expected_qty'])}, "
                     f"books now {fmt_qty(books_now)}.")
    return words


def _not_counted_words(left: list[dict]) -> str:
    """The card's words for the plan lines no sheet line counted, each named as the plan card names it. "{n} lines
    not counted" comes first; a long list names the first lines and counts the rest."""
    names = [line["label"] for line in left]
    if len(names) > FOLD_AFTER:
        names = [*names[:FOLD_SHOW], f"{len(names) - FOLD_SHOW} more"]
    head = "1 line not counted" if len(left) == 1 else f"{len(left)} lines not counted"
    return f"{head}: {_joined(names)}."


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
    accounts: dict[str, dict] = {}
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
    said: list[CountSaid] = []
    for index, line in enumerate(inp.lines):
        item, unit = _resolve_item(ctx, line, index)
        if item["kind"] != "stock":
            raise Refusal(f"{item['name']} is a service item, so it cannot have a stock count.",
                          "item_not_stock")
        lot = _resolve_lot(ctx, item, line.lot, index)
        _check_lot_tracked(ctx, item, lot, index)
        counted_stock = _to_stock_qty(ctx, item, line.quantity, unit, index)
        said.append(CountSaid(index, item, warehouse, lot, counted_stock, line.rate, unit,
                              line.quantity if unit is not None else None, line.bin))
    observations = _read_count_lines(ctx, said, when, lock=lock, sheet=True)
    matches = [_plan_match(row, planned) for row in observations]
    _refuse_whole_warehouse(ctx, plan_row, warehouse, observations, matches)
    moves: list[s.Move] = []
    for row in observations:
        _note_rows(rows, row)
        if row.move is not None:
            accounts[row.pair.account] = s._inventory_account_row(ctx, row.pair.account,
                                                                  warehouse["name"])
            moves.append(row.move)
    warnings = _moved_words(observations, matches)
    matched = {match["id"] for match in matches if match is not None}
    left = [line for line in planned if line["id"] not in matched]
    if left:
        warnings.append(_not_counted_words(left))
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
                     lines, sorted(rows), mode, external, codes, warnings, len(left), gross, net)


def _quantity_text(value: Decimal) -> str:
    return fmt_qty(value)


def _row_label(row: CountObservation) -> str:
    """A sheet line's card label: the item, its lot, and its place ("Gizmo lot L1 @ B-01", "Gizmo @ unassigned")."""
    label = row.item["name"] if row.lot is None else f"{row.item['name']} lot {row.lot['number']}"
    return place_label(label, row)


def _record_quantities(sh: Shown, books: Decimal, counted: Decimal, difference: Decimal) -> None:
    """The counted line's three figures: the books, the count and the signed difference, each as the line shows it
    (a whole difference between two counts with places reads "-1", never "-1.000")."""
    sh.quantity(_quantity_text(books))
    sh.quantity(_quantity_text(counted))
    sh.quantity(_quantity_text(difference))


def _cost_words(row: CountObservation, currency: str, sh: Shown) -> str:
    if row.move is None:
        return ""
    if row.rate_used is not None:
        unit = row.unit or row.item.get("unit") or ""
        return f" at owner cost {sh.unit_price(row.rate_used)} {currency} per {unit}".rstrip()
    if row.difference > 0:
        return "; average cost on hand"
    method = row.pair.item.get("method")
    return "; FIFO cost" if method == "fifo" else "; moving-average cost"


def _difference_words(row: CountObservation, currency: str, sh: Shown) -> str:
    if row.move is None:
        return ""
    if row.rate_used is not None:
        unit = row.unit or row.item.get("unit") or ""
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
        label = _row_label(row)
        books_text = _quantity_text(row.books_qty)
        counted_text = _quantity_text(row.counted)
        diff_text = _quantity_text(row.difference)
        _record_quantities(sh, row.books_qty, row.counted, row.difference)
        text = (f"books {books_text}, counted {counted_text}, difference {diff_text} "
                f"{row.item.get('unit')}")
        if row.unit is not None and row.unit_qty is not None:
            text += f" (counted {_quantity_text(row.unit_qty)} {row.unit})"
        if row.move is None:
            text += "; no adjustment"
        else:
            value = row.move.value
            text += f", value {sh.amount(value)} {ctx.currency}{_cost_words(row, ctx.currency, sh)}"
            if row.supplied_rate is not None and row.rate_used is None:
                text += "; the supplied rate is not used for this adjustment"
        sh.line(label, text)
        if row.lot is not None and row.bin is not None:
            sh.line(f"Bin {row.bin.code}", lot_in_bin_words(row.lot["number"], row.counted, plan.warehouse["name"],
                                                            row.bin.code, row.difference))
    if fold and matched:
        if len(matched) == 1:
            sh.line("Matches", "1 line matches the books")
        else:
            sh.line("Matches", f"{len(matched)} lines match the books")
    for row in plan.observations:
        if row.move is None:
            continue
        label = f"Difference {_row_label(row)}"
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
    write_count_lines(ctx, voucher_id, plan.observations, plan.date)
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
    amounts=("value",), moves_money=True, policy_class="routine")

CONTRACTS = [CONTRACT]

DECLARES: dict = {
    "tool_areas": {NAME: ToolPlace(area=AREA, place=PLACE)},
    "approval_amounts": [NAME],
}
