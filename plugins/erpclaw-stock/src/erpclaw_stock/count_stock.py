"""Physical stock counts, behind the planned-release gate.

Every observation is retained in the approved card/args and every counted head
in its read set. Only differences become movement/voucher rows; line numbers
retain their original positions. No zero direction or schema extension is used.

A line may name a lot, a unit or a scan instead of only typing the item. The
counted figure and the rate are in the line's unit; the difference is in stock
units. Each line of a lot-tracked item counts one lot or the untracked rest, in
the whole warehouse; where bins hold the item, the bin the line names takes the
difference. A difference on a serial-tracked item is refused. Any other line
counts one place: where bins of the warehouse hold the item, one bin, whose
quantity is its books and moves with the difference, or the stock outside bins,
named by the word for stock in no bin; else the warehouse. A count holds one
line for each place of an item, and one for each lot. Every gain is valued at
the item's average cost in the warehouse before the count, so line order never
changes it. The count sheet reads its lines through the same reading below.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import integration, ledger, masters, models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import fmt_qty
from erpclaw_core.numbering import next_number
from erpclaw_core.text import same_text
from erpclaw_core.units import stock_quantity

from . import service as s, tables as t
from .barcodes import resolve_barcode, scan_line
from .bin_rule import LineBin, at_bin, check_outside, check_taken, follow, line_bin
from .bins import UNASSIGNED, bin_quantities
from .entry_posting import EntryPostingError, entry_posting_lines
from .lots import find_lot, lots_on_hand
from .opening_stock import Number
from .valuation import _rounded, fifo_take, moving_average_cost, receipt_value
from .write_off import carry_move_extras, holder_warehouse

NAME = "record_stock_count"
VOUCHER = "stock_count"
ZERO = Decimal(0)


def _counted(value):
    # Reuse the positive stock domain; add only physical zero and its specified
    # negative-count refusal. No float, bool or exponent coercion is introduced.
    if isinstance(value, (str, int, Decimal)) and not isinstance(value, bool):
        text = value.strip() if isinstance(value, str) else format(value, "f") if isinstance(value, Decimal) else str(value)
        if re.fullmatch(r"-[0-9]+(?:\.[0-9]+)?", text) and Decimal(text) < 0:
            raise Refusal("A count can't be below zero.", "count_negative")
        if re.fullmatch(r"0(?:\.0+)?", text):
            return ZERO
    return s.parse_qty(value, "counted")


Counted = Annotated[Decimal, BeforeValidator(_counted)]


class CountLine(Input):
    item: str | None = Field(default=None, min_length=1, max_length=200)
    warehouse: str | None = Field(default=None, min_length=1, max_length=140)
    counted: Counted
    rate: Number | None = None
    scan: str | None = Field(default=None, min_length=1, max_length=64,
                             description="The barcode text scanned for this line.")
    lot: str | None = Field(default=None, min_length=1, max_length=60,
                            description="The lot or batch number on the goods, only if the owner named one.")
    unit: str | None = Field(default=None, min_length=1, max_length=20,
                             description="The unit the counted figure and the rate are in, e.g. box. "
                                         "Leave out for the item's stock unit.")
    bin: str | None = Field(default=None, min_length=1, max_length=40,
                            description="The bin counted, only if the owner named one; unassigned for the stock "
                                        "outside bins.")


class RecordStockCount(Input):
    lines: list[CountLine] = Field(min_length=1, max_length=20)
    date: dt.date | None = None


@dataclass
class CountObservation:
    number: int
    item: dict
    pair: s.Pair
    books_qty: Decimal
    counted: Decimal  # in stock units; `unit_qty` keeps the figure as said
    difference: Decimal
    move: s.Move | None
    rate_used: Decimal | None
    supplied_rate: Decimal | None
    lot: dict | None = None  # the counted lot row, None for the rest or an untracked item
    unit: str | None = None  # the line's unit, None for the stock unit
    unit_qty: Decimal | None = None  # the counted figure as said, in the line's unit
    bin: LineBin | None = None  # the counted bin, None where the line counts the warehouse
    outside_bins: bool = False  # the line names the word for stock in no bin
    outside_lots: bool = False  # an item tracked by lot, with no lot named: the stock held outside any lot
    warehouse_qty: Decimal = ZERO  # the warehouse's books before the count
    place_rows: list[tuple[str, str]] = field(default_factory=list)  # the bin rows the line's place was read from


@dataclass
class CountSaid:
    """One count line as resolved, before it is read against the books: its item, warehouse and lot row (None for
    an untracked item or the stock outside lots), the counted figure in stock units, the owner's rate, the line's
    unit with the figure as said, and the bin as said (a code, the word for stock in no bin, or None). `index` is
    the line's place in the card, from 0."""
    index: int
    item: dict
    warehouse: dict
    lot: dict | None
    counted: Decimal
    rate: Decimal | None
    unit: str | None = None
    unit_qty: Decimal | None = None
    bin_said: str | None = None


@dataclass
class CountPlan:
    date: dt.date
    period: dict
    observations: list[CountObservation]
    moves: list[s.Move]
    accounts: dict[str, dict]
    lines: list[ledger.Line]
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]


def _same_head(first: s.Pair, later: s.Pair) -> None:
    """Refuse a count whose books moved between two reads of one pair: a count never mixes an earlier difference
    with a later snapshot of the books. The count and the count sheet check through this one."""
    if first.head != later.head:
        raise Refusal("Stock changed while this count was being prepared; ask again.", "stale")


def _rate_question(item: dict, pair: s.Pair, gain: Decimal, index: int, *,
                   unit: str | None = None, unit_qty: Decimal | None = None) -> Refusal:
    # Use exact stored labels; never guess a singular form from a plural name.
    each = item["unit"].casefold() == "each"
    per = unit if unit is not None else (item["name"] if each else item["unit"])
    question = f"What did you pay for {'them' if each else 'it'} per {per}?"
    shown = fmt_qty(unit_qty) if unit is not None else fmt_qty(gain)
    return Refusal(f"{pair.wh['name']} holds no {item['name']} on the books, so there is no cost to value the "
                   f"{shown} found at. {question}", "rate_missing", field=f"lines.{index}.rate")


def _lot_choices(hands) -> tuple[list[str], list[dict]]:
    """Lots on hand as refusal choices, earliest expiry first."""
    ordered = sorted(hands, key=lambda h: (h.expiry or dt.date.max, h.number))
    labels = [f"Lot {h.number} ({fmt_qty(h.qty)} on hand)" for h in ordered]
    return labels, [{"label": label, "ref": h.number} for label, h in zip(labels, ordered)]


def _says_outside(said: str | None) -> bool:
    """Whether a line's bin, as said, is the word for stock in no bin."""
    return said is not None and same_text(said, UNASSIGNED)


LOT_ONCE = (" A lot-tracked item is counted once per lot for the whole warehouse; the bin on the line takes the "
            "difference.")


def _duplicate(said: CountSaid, place: LineBin | None, outside_bins: bool, *, sheet: bool) -> Refusal:
    """The refusal of a second line of one item's place, or of one lot, in the words of the count or the count sheet."""
    name, where = said.item["name"], said.warehouse["name"]
    if said.item.get("lot_tracked"):
        named = name if said.lot is None else f"{name} lot {said.lot['number']}"
        text = (f"{named} appears twice in that count sheet; give one figure for it." if sheet else
                f"{named} in {where} appears twice in that count; give one figure for it.")
        if said.bin_said is not None:
            text += LOT_ONCE
    elif place is not None:
        text = (f"{name} in bin {place.code} appears twice in that count sheet; give one figure for it." if sheet
                else f"{name} in bin {place.code} of {where} appears twice in that count; give one figure for it.")
    elif outside_bins:
        text = (f"{name} outside bins appears twice in that count sheet; give one figure for it." if sheet else
                f"{name} outside bins in {where} appears twice in that count; give one figure for it.")
    else:
        text = (f"{name} appears twice in that count sheet; give one figure for it." if sheet else
                f"{name} in {where} appears twice in that count; give one figure for it.")
    return Refusal(text, "count_duplicate")


def _read_count_lines(ctx: Ctx, said: list[CountSaid], when: dt.date, *, lock: bool, sheet: bool = False,
                      pairs: dict | None = None, seen: set | None = None) -> list[CountObservation]:
    """Read resolved count lines against the books, for the count and the count sheet alike, and refuse a count whose
    losses take more out of a place than it holds. Each line counts one place of its item's warehouse:

    - a lot's line counts the lot in the whole warehouse, and the line of an item tracked by lot that names no lot
      counts the stock held outside any lot there; where bins hold the item, the bin the line names takes the
      difference, or the stock outside bins when it names the word for stock in no bin;
    - any other line that names a bin counts that bin: its books are what the bin holds;
    - one that names the word for stock in no bin counts the stock outside bins: the head less the bins;
    - one that names none counts the warehouse, which no bin then holds.

    Every figure is the books before the count, read once the line's head is locked: never the count's running
    pair, so line order changes no books. A count holds one line for each place of an item and one for each lot
    (`count_duplicate`, in the words of the count or, with `sheet`, the count sheet). A loss leaves its place on the
    running pair, at FIFO or moving-average cost. A gain is valued at the item's average cost in the warehouse
    before the count, round(value x gain / quantity) once; only where the warehouse held none of it does the line
    give its own rate, and a rate on one line never values another. `pairs` carries the running pairs across the
    lines and `seen` their places, so that a caller may read its lines one at a time."""
    pairs = {} if pairs is None else pairs
    seen = set() if seen is None else seen
    observations = [_read_count_line(ctx, pairs, seen, one, when, lock=lock, sheet=sheet) for one in said]
    check_bins_taken(ctx, observations)
    check_outside_taken(ctx, observations)
    return observations


def _read_count_line(ctx: Ctx, pairs: dict, seen: set, said: CountSaid, when: dt.date, *, lock: bool,
                     sheet: bool) -> CountObservation:
    """One line of `_read_count_lines`."""
    item, warehouse, lot, index = said.item, said.warehouse, said.lot, said.index
    number = index + 1
    pair = s._pair(ctx, pairs, item["id"], warehouse["id"], when, lock=lock)
    # the head is locked now, so the bins read below cannot move under this count
    outside_bins = _says_outside(said.bin_said)
    place = None if outside_bins else line_bin(ctx, item["id"], warehouse["id"], said.bin_said, required=True,
                                               into=True, field=f"lines.{index}.bin")
    tracked = bool(item.get("lot_tracked"))
    key = (item["id"], warehouse["id"], lot["id"] if lot is not None else None,
           None if tracked or place is None else place.bin_id)
    if key in seen:
        raise _duplicate(said, place, outside_bins, sheet=sheet)
    seen.add(key)
    before_qty, before_value = (pair.head["qty"], pair.head["value"]) if pair.head is not None else (ZERO, ZERO)
    rows = list(place.read_set) if place is not None else []
    rest = None
    if outside_bins:
        found = bin_quantities(ctx, item["id"], warehouse["id"])
        rest, rows = max(found["unassigned"]["qty"], ZERO), [tuple(r) for r in found["read_set"]]
    outside_lots = False
    if lot is not None:
        hand = next((h for h in lots_on_hand(ctx, item["id"], warehouse["id"], valued=False) if h.lot_id == lot["id"]), None)
        books = hand.qty if hand is not None and hand.qty > 0 else ZERO
    elif tracked:
        held = sum((h.qty for h in lots_on_hand(ctx, item["id"], warehouse["id"], valued=False) if h.qty > 0), ZERO)
        books, outside_lots = max(before_qty - held, ZERO), True
    elif place is not None:
        books = place.qty
    elif rest is not None:
        books = rest
    else:
        books = before_qty
    difference = said.counted - books
    if difference != 0 and item.get("serial_tracked"):
        raise Refusal(f"{item['name']} is tracked by serial number: write off or receive each serial number instead.",
                      "serial_count_unsupported", field=f"lines.{index}.{'quantity' if sheet else 'counted'}")
    move, rate_used = None, None
    lot_id = lot["id"] if lot is not None else None
    if difference < 0:
        move = count_loss(ctx, pair, -difference, number, lot_id, when, lock=lock, outside_lots=outside_lots)
    elif difference > 0:
        if before_qty <= 0:
            if said.rate is None:
                raise _rate_question(item, pair, difference, index, unit=said.unit, unit_qty=said.unit_qty)
            rate_used = said.rate
            value = receipt_value(said.unit_qty if said.unit is not None else difference, rate_used, ctx.currency)
            if value == 0:
                raise Refusal(f"That receipt is worth less than {s.smallest_unit(ctx.currency)} at that rate.",
                              "receipt_below_minor_unit", unit=s.smallest_unit(ctx.currency))
        else:
            value = _rounded(before_value, difference, before_qty, ctx.currency)
            if value == 0:
                raise Refusal(f"That count gain is worth less than {s.smallest_unit(ctx.currency)} at book cost.",
                              "receipt_below_minor_unit", unit=s.smallest_unit(ctx.currency))
        move = s.Move(pair, "in", difference, value, number, layer=pair.item["method"] == "fifo", lot_id=lot_id)
        if move.layer:
            move.merge_into = s._merge_target(pair, difference, value, lot_id)
        s._apply(pair, move)
    if move is not None:
        carry_move_extras(move, lot=lot, unit=said.unit, unit_qty=said.unit_qty)
    return CountObservation(number, item, pair, books, said.counted, difference, move, rate_used, said.rate,
                            lot=lot, unit=said.unit, unit_qty=said.unit_qty, bin=place, outside_bins=outside_bins,
                            outside_lots=outside_lots, warehouse_qty=before_qty, place_rows=rows)


def count_loss(ctx: Ctx, pair: s.Pair, qty: Decimal, number: int, lot_id: str | None, when: dt.date, *,
               lock: bool, outside_lots: bool) -> s.Move:
    """A count's loss on the count's own running pair, which every line of the item and warehouse shares: each move
    of one item on one count takes the next entry number of that pair and sees what the lines before it moved. The
    books are read again first, as an issue reads them, and a count whose books moved between the two reads is
    refused as stale, so that it never mixes two snapshots of them. A
    named lot's loss comes out of that lot; with no lot named, `outside_lots` (an item tracked by lot) takes it from
    the stock held outside any lot, never a lot. Under FIFO it takes those groups, oldest first (any group of an item
    without lots, or of books whose groups carry no lot marks, as an issue does); under moving average, the pair's
    average cost. The loss is at most the line's books, so the stock it comes out of always holds it. The count sheet
    takes its losses through this too."""
    _same_head(pair, s._pair(ctx, {}, pair.item["item_id"], pair.wh["id"], when, lock=lock))
    if pair.item["method"] == "fifo":
        groups = pair.groups
        if (lot_id is not None or outside_lots) and pair.group_lots:
            groups = [g for g in pair.groups if pair.group_lots.get(g.id) == lot_id]
        takes = fifo_take(groups, qty, ctx.currency)
        move = s.Move(pair, "out", qty, sum((v for _, _, v in takes), ZERO), number, takes=takes, lot_id=lot_id)
    else:
        move = s.Move(pair, "out", qty, moving_average_cost(pair.qty, pair.value, qty, ctx.currency), number,
                      lot_id=lot_id)
    s._apply(pair, move)
    return move


def _resolve_line_lot(ctx: Ctx, item: dict, wh: dict, lot: str | None, index: int) -> dict | None:
    """The counted lot's row: a lot on an untracked item is refused, and a lot
    that is not this item's is unknown, with its lots as choices. A count
    makes no lot; found goods of a new lot are received."""
    if lot is not None and not item.get("lot_tracked"):
        raise Refusal(f"{item['name']} is not tracked by lot, so it takes no lot number ({lot.strip()}).",
                      "lot_not_tracked", field=f"lines.{index}.lot", item=item["name"], lot=lot.strip())
    if not item.get("lot_tracked") or lot is None:
        return None
    try:
        row = find_lot(ctx, item["id"], lot)
    except Refusal as exc:
        if exc.code != "lot_unknown":
            raise
        row = None
    if row is not None:
        return dict(row)
    options, choices = _lot_choices([h for h in lots_on_hand(ctx, item["id"], wh["id"], valued=False) if h.qty > 0])
    raise Refusal(f"Lot {lot.strip()} is not a lot of {item['name']}. "
                  "Receive found goods of a new lot instead of counting them.", "lot_unknown",
                  field=f"lines.{index}.lot", item=item["name"], lot=lot.strip(),
                  options=options, choices=choices)


def _resolve_line_counted(ctx: Ctx, item: dict, counted: Decimal, unit: str | None,
                          index: int) -> tuple[Decimal, str | None, Decimal | None]:
    """The counted figure as (stock units, unit, as said). The difference is
    in stock units; a figure that converts to nothing counts as nothing found."""
    if unit is None or unit.strip() == "":
        return counted, None, None
    try:
        out = stock_quantity(ctx, item, counted, unit.strip())
    except Refusal as exc:
        if exc.code != "uom_rounds_to_zero":
            exc.data["field"] = f"lines.{index}.unit"
            raise
        return ZERO, unit.strip(), counted
    return out.stock_quantity, unit.strip(), counted


def _resolve_count_line(ctx: Ctx, line: CountLine, index: int) -> CountSaid:
    """One raw count line resolved: the item by name or by scan, its warehouse, its lot and its unit. An item kept
    by lot whose lots hold stock in the warehouse needs a lot on each line."""
    if line.item is None and line.scan is None:
        raise Refusal("Name the item or scan its barcode.", "item_or_scan_required", field=f"lines.{index}.item")
    if line.scan is not None:
        if line.item is None and line.unit is None:
            try:
                found = resolve_barcode(ctx, line.scan)
            except Refusal as exc:
                exc.data.setdefault("field", f"lines.{index}.scan")
                raise
            item, unit_name = found["item"], found["unit"]
        else:
            named = masters.find_item(ctx, line.item) if line.item is not None else None
            try:
                found = scan_line(ctx, line.scan, named, line.unit, f"lines.{index}.scan")
            except Refusal as exc:
                exc.data.setdefault("field", f"lines.{index}.scan")
                raise
            item, unit_name = found["item"], found["unit"]
    else:
        item = masters.find_item(ctx, line.item)
        unit_name = line.unit
    if item["kind"] != "stock":
        raise Refusal(f"{item['name']} is a service item, so it cannot have a stock count.", "item_not_stock")
    try:
        wh = holder_warehouse(ctx, item, line.warehouse)
    except Refusal as exc:
        if exc.code.startswith("warehouse_"):
            exc.data["field"] = f"lines.{index}.warehouse"
        raise
    lot_row = _resolve_line_lot(ctx, item, wh, line.lot, index)
    counted_stock, unit, unit_qty = _resolve_line_counted(ctx, item, line.counted, unit_name, index)
    if lot_row is None and item.get("lot_tracked"):
        hands = [h for h in lots_on_hand(ctx, item["id"], wh["id"], valued=False) if h.qty > 0]
        if hands:
            options, choices = _lot_choices(hands)
            raise Refusal(f"{item['name']} needs a lot number on each count line.", "lot_required",
                          field=f"lines.{index}.lot", item=item["name"], options=options, choices=choices)
    return CountSaid(index, item, wh, lot_row, counted_stock, line.rate, unit, unit_qty, line.bin)


def _note_rows(rows: set, row: CountObservation) -> None:
    """Add the rows one observation was read from to a card's read set."""
    rows.update({("item", row.item["id"]), ("stock_item", row.pair.item["id"]),
                 ("stock_warehouse", row.pair.wh["id"]), ("account", row.pair.account)})
    if row.pair.head is not None:
        rows.add(("stock_head", row.pair.head["id"]))
    rows.update(row.place_rows)


def count_line(ctx: Ctx, pairs: dict, seen: set, rows: set, line: CountLine, index: int,
               when: dt.date, *, lock: bool = False) -> CountObservation:
    """One raw count line against the books now: resolved, then read as `_read_count_lines` reads every count line.
    `pairs` carries the voucher's running pairs across lines, `seen` its places, `rows` its read-set rows."""
    row = _read_count_lines(ctx, [_resolve_count_line(ctx, line, index)], when, lock=lock, pairs=pairs,
                            seen=seen)[0]
    _note_rows(rows, row)
    return row


@dataclass
class CountPosting:
    lines: list[ledger.Line]
    accounts: dict[str, dict]
    mode: str
    external: str | None
    codes: dict[str, str]


def count_posting(ctx: Ctx, moves: list[s.Move], when: dt.date, rows: set) -> CountPosting:
    """The stock-adjustment posting for count moves: each move's inventory
    account and the adjustment counter, the gross lines, and the external
    mapping when the books stage their journal outside. Adds the counter and
    map rows to `rows`. The count sheet posts through this too."""
    accounts: dict[str, dict] = {}
    for mv in moves:
        accounts[mv.pair.account] = s._inventory_account_row(ctx, mv.pair.account, mv.pair.wh["name"])
    counter = ledger.account_by_type(ctx, "stock_adjustment")
    accounts[counter["id"]] = counter
    rows.add(("account", counter["id"]))
    try:
        posting = entry_posting_lines("count", moves, ctx.currency, {"stock_adjustment": counter["id"]})
    except EntryPostingError as exc:
        raise Refusal(f"Those count differences and book costs cannot form a stock adjustment: {exc}.", "count_value") from None
    lines = [ledger.Line(p["account"], debit=Decimal(p["debit"]), credit=Decimal(p["credit"])) for p in posting]
    if lines:
        ledger.check_post(ctx, when, VOUCHER, None, lines)
    mode, external = integration.system_of_record(ctx, "accounting")
    codes = {}
    if mode == "external" and lines:
        ids = list(dict.fromkeys(ln.account_id for ln in lines))
        codes = integration.account_codes(ctx, external, ids)
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids)
        )).scalars())
    return CountPosting(lines, accounts, mode, external, codes)


def write_count_lines(ctx: Ctx, voucher_id: str, observations: list[CountObservation], when: dt.date) -> None:
    """The voucher lines and entries of counted observations with a move; a
    matching line stays in the approved args, card and read set only. The
    count sheet writes its lines through this too."""
    for row in observations:
        if row.move is None:
            continue  # retained in approved args/card/readset, never a fake in/out row
        mv = row.move
        values = dict(id=new_id(), company_id=ctx.company_id, voucher_id=voucher_id, line_no=row.number,
                      item_id=row.item["id"], warehouse_id=row.pair.wh["id"], currency=ctx.currency,
                      qty_moved=s.qty_text(mv.qty), counted_qty=s.qty_text(row.counted),
                      books_qty=s.qty_text(row.books_qty),
                      rate=s.qty_text(row.rate_used) if row.rate_used is not None else None,
                      direction=mv.direction, value=mv.value)
        if row.lot is not None and "lot_id" in t.voucher_line.c:
            values["lot_id"] = row.lot["id"]
        if row.unit is not None and "unit" in t.voucher_line.c:
            values["unit"] = row.unit
            values["unit_qty"] = s.qty_text(row.unit_qty)
        if row.bin is not None:
            values["bin_id"] = row.bin.bin_id
        ctx.conn.execute(t.voucher_line.insert().values(**values))
        eid = s._entry_id(ctx, mv, when, VOUCHER, voucher_id)
        follow(ctx, row.item["id"], row.pair.wh["id"], row.bin, row.difference, [eid])


def plan_count(ctx: Ctx, inp: RecordStockCount, *, lock: bool = False) -> CountPlan:
    when = inp.date or ctx.today
    period = ledger.open_period(ctx, when)
    rows = {("company", ctx.company_id), ("fiscal_year", period["fiscal_year_id"]), ("fiscal_period", period["id"])}
    said = [_resolve_count_line(ctx, line, index) for index, line in enumerate(inp.lines)]
    observations = _read_count_lines(ctx, said, when, lock=lock)
    for row in observations:
        _note_rows(rows, row)
    moves = [row.move for row in observations if row.move is not None]
    if not moves:
        matches = "; ".join(f"{fmt_qty(row.counted)} {row.item['name']}{_lot_bit(row)} in {_place(row)}"
                            for row in observations)
        raise Refusal(f"The count matches the books: {matches}. Nothing to adjust.", "count_matches")
    posting = count_posting(ctx, moves, when, rows)
    return CountPlan(when, dict(period), observations, moves, posting.accounts, posting.lines, sorted(rows),
                     posting.mode, posting.external, posting.codes)


def check_bins_taken(ctx: Ctx, observations: list) -> None:
    """Refuse a count whose losses take more out of a bin than it holds, in the bin move's own words, before
    anything is written. Lots of one item may share a bin, so their losses in it add up. The count sheet checks
    its lines through this too."""
    taken: dict[tuple[str, str, str], tuple[LineBin, Decimal]] = {}
    for row in observations:
        if row.bin is not None and row.difference < 0:
            key = (row.item["id"], row.pair.wh["id"], row.bin.bin_id)
            taken[key] = (row.bin, taken.get(key, (row.bin, ZERO))[1] - row.difference)
    for (item_id, warehouse_id, _), (place, qty) in taken.items():
        check_taken(ctx, item_id, warehouse_id, place, qty)


def _place(row: CountObservation) -> str:
    """Where the observation counted: the warehouse, the stock outside its bins, or one bin of it. A lot, and the
    stock outside lots, is counted in the warehouse."""
    if row.lot is not None or row.outside_lots or (row.bin is None and not row.outside_bins):
        return row.pair.wh["name"]
    if row.bin is None:
        return f"{row.pair.wh['name']} outside bins"
    return f"bin {row.bin.code} of {row.pair.wh['name']}"


def place_label(label: str, row: CountObservation) -> str:
    """A card label with the line's place: "Gizmo @ B-01", or "Gizmo @ unassigned" for the stock outside bins."""
    return f"{label} @ {UNASSIGNED}" if row.outside_bins else at_bin(label, row.bin)


def check_outside_taken(ctx: Ctx, observations: list) -> None:
    """Refuse a count whose losses take more out of the stock outside bins than it holds, while bins of the warehouse
    hold the item, before anything is written. Only a lot's line, or the line of the stock outside lots, can: it
    counts the warehouse, and names the word for stock in no bin to take its difference there. Any other line that
    names it counts that stock, so its loss never takes more."""
    taken: dict[tuple[str, str], tuple[Decimal, int]] = {}
    for row in observations:
        if row.outside_bins and row.difference < 0 and (row.lot is not None or row.outside_lots):
            key = (row.item["id"], row.pair.wh["id"])
            qty, first = taken.get(key, (ZERO, row.number - 1))
            taken[key] = (qty - row.difference, first)
    for (item_id, warehouse_id), (qty, index) in taken.items():
        check_outside(ctx, item_id, warehouse_id, qty, {"field": f"lines.{index}.bin"}, written=False)


def lot_in_bin_words(lot_number: str, counted: Decimal, warehouse_name: str, bin_code: str,
                     difference: Decimal) -> str:
    """The card's words for a lot counted where bins hold the item: the lot is counted in the warehouse, and the
    named bin takes the difference. The count sheet says it the same way."""
    signed = ("+" if difference > 0 else "") + fmt_qty(difference)
    return f"{lot_number}: {fmt_qty(counted)} in {warehouse_name}; {bin_code} takes the difference of {signed}."


def _lot_bit(row: CountObservation) -> str:
    """The lot the observation counted, for a card line or a match sentence."""
    if row.lot is not None:
        return f" lot {row.lot['number']}"
    if row.item.get("lot_tracked"):
        return " (no lot)"
    return ""


def preview_count(ctx: Ctx, inp: RecordStockCount) -> Preview:
    plan = plan_count(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record stock count")
    sh.line("Date", f"{plan.date.day} {plan.date:%b %Y}")
    for row in plan.observations:
        difference = ("+" if row.difference > 0 else "") + fmt_qty(row.difference)
        value = row.move.value if row.move is not None else ZERO
        where = _place(row)
        if row.lot is not None:
            where += f": lot {row.lot['number']}"
        elif row.item.get("lot_tracked"):
            where += ": no lot"
        if row.unit is None:
            counted_bit = f"counted {fmt_qty(row.counted)}"
        else:
            counted_bit = f"counted {fmt_qty(row.unit_qty)} {row.unit} ({fmt_qty(row.counted)} {row.item['unit']})"
        text = f"{where}: books {fmt_qty(row.books_qty)}, {counted_bit}, "
        text += f"difference {difference} {row.item['unit']}, value {sh.amount(value)} {ctx.currency}"
        if row.move is None:
            text += "; no adjustment"
        elif row.rate_used is not None:
            per = row.unit if row.unit is not None else row.item["unit"]
            text += f" at owner cost {sh.unit_price(row.rate_used)} {ctx.currency} per {per}"
        elif row.difference > 0:
            text += "; average cost on hand"
        else:
            text += "; FIFO cost" if row.pair.item["method"] == "fifo" else "; moving-average cost"
            if value == 0:
                text += f" (less than {s.smallest_unit(ctx.currency)})"
        if row.supplied_rate is not None and row.rate_used is None:
            text += "; the supplied rate is not used for this adjustment"
        sh.line(place_label(row.item["name"], row), text)
        if row.lot is not None and row.bin is not None:
            sh.line(f"Bin {row.bin.code}", lot_in_bin_words(row.lot["number"], row.counted, row.pair.wh["name"],
                                                            row.bin.code, row.difference))
    if not plan.lines:
        sh.line("Accounting destination", "No ledger posting")
        sh.book("Stock quantities change at zero book cost; nothing posts to the ledger.")
    else:
        sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
                f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
        for line in plan.lines:
            account = plan.accounts[line.account_id]
            side, value = ("debit", line.debit) if line.debit else ("credit", line.credit)
            mapped = f" (external account {plan.codes[line.account_id]})" if plan.mode == "external" else ""
            sh.book(f"{account['number']} {account['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    # the approval amount: the gross value of the gains and losses, as the count sheet states it
    gross = sum((abs(mv.value) for mv in plan.moves), ZERO)
    return Preview(card, token, needs=ApprovalNeeds(amount=gross))


def count_read_set(ctx: Ctx, inp: RecordStockCount) -> list[tuple[str, str]]:
    return plan_count(ctx, inp).read_set


def next_stock_count_number(ctx: Ctx, posting_date: dt.date) -> str:
    """The next number of the shared stock-count series (physical counts and count sheets are one series).
    The only caller of next_number with "SC"."""
    return next_number(ctx, "SC", posting_date)


def commit_count(ctx: Ctx, inp: RecordStockCount, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_count(ctx, inp, lock=True)
    s.check_fresh(ctx, [row.pair for row in plan.observations], plan.read_set)
    voucher_id = new_id()
    if plan.lines:
        ledger.check_post(ctx, plan.date, VOUCHER, voucher_id, plan.lines)
    number = next_stock_count_number(ctx, plan.date)
    ctx.conn.execute(t.voucher.insert().values(id=voucher_id, company_id=ctx.company_id,
        kind="count", number=number, posting_date=plan.date, reason=None, created_at=now()))
    write_count_lines(ctx, voucher_id, plan.observations, plan.date)
    if plan.lines:
        ledger.post(ctx, plan.date, VOUCHER, voucher_id, plan.lines, operation_key=key)
    sh = Shown(ctx.currency)
    adjustments, figures = [], [str(len(plan.moves))]
    for direction, label in (("in", "added"), ("out", "written off")):
        moves = [mv for mv in plan.moves if mv.direction == direction]
        if not moves:
            continue
        amount = sh.amount(sum((mv.value for mv in moves), ZERO), "value", f"{number} {label}")
        adjustments.append(f"{amount} {ctx.currency} {label}")
        figures.append(amount)
    return Result(f"Recorded stock count {number}, dated {plan.date.day} {plan.date:%b %Y}: "
                  f"{len(plan.moves)} stock adjustment{'s' if len(plan.moves) != 1 else ''}, "
                  f"{' and '.join(adjustments)}.",
                  {"voucher_type": VOUCHER, "voucher_id": voucher_id, "number": number,
                   "posting_date": plan.date.isoformat(), "adjustments": len(plan.moves)},
                  figures, sh.amounts)


def find_count(ctx: Ctx, key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == NAME
    )).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(NAME, "stock", "write", "Record physical stock counts and adjust the differences at book cost.",
    RecordStockCount, preview=preview_count, commit=commit_count, find_by_operation_key=find_count,
    read_set=count_read_set, planned=None, amounts=("value",), moves_money=True, policy_class="routine")
