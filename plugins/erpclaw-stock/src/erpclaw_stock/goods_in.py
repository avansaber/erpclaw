"""The goods-in pair and the return-out pair of the stock contract (stock/3, additive): services another plugin
calls inside one of its own transactions. Stock never posts for another plugin's document: the write services write
the stock rows, return the inventory lines, and register the pre-commit comparison; the document's owner posts the
lines in its own single posting. Receipt lines carry lot, expiry, unit, the serial, the first serial and the serial
count; return lines carry lot, unit and the serial. A set scan is resolved before the service: it must name the
line's item, and its unit is the line's when the line names none. A receipt line may name a bin of the warehouse it
goes to, and its goods are put away into it; with none, they go into the item's default bin for that warehouse, if
it has one (`apply_default_bin`, which stock's own goods receipt calls too). A return line names the bin its goods
leave, or with none leaves the bin its receipt entry put the goods into, else the stock outside bins, which must
cover it while bins of the warehouse hold the item. The bin's quantity moves with the entry, after the service wrote
it, in the same commit, and the entry gets its row for the bin; the calling plugin declares the bin move among its
uses.
"""
from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel

from . import CardRow, LedgerLine, Omitting, OriginalLine
from . import service
from . import tables as t
from .barcodes import scan_line
from .bin_rule import LineBin, at_bin, check_outside, check_taken, follow, line_bin, receipt_bin
from .bins import bin_quantities
from .default_bin import find_default
from .lots import convert_quantity
from .pass_through import refuse_unfilled

LOT_UNIT_FIELDS = ("lot", "expiry", "unit")


class ReceiveLineIn(ServiceModel):
    item: str
    warehouse: str | None = None
    qty: str
    rate: str
    lot: str | None = None
    serial: str | None = None
    expiry: date | None = None
    unit: str | None = None
    bin: str | None = None
    scan: str | None = None
    first_serial: str | None = None
    serial_count: str | None = None
    value: str | None = None  # a stated value of the line: above zero and not above the quantity times the rate


class ReceiveInput(ServiceModel):
    voucher_type: str
    voucher: str
    posting_date: date
    lines: list[ReceiveLineIn] = Field(min_length=1, max_length=20)


class ReceiveLineOut(Omitting):
    warehouse: str
    name: str
    why: str | None = None  # when the line named no warehouse: only_one, item_default or company_default
    value: str
    currency: str
    card_rows: list[CardRow] | None = None
    entry_ids: list[str] | None = None  # once written: the line's own entries, one for each unit of a line of serials


class PreviewReceiveOut(Omitting):
    lines: list[ReceiveLineOut]
    ledger_lines: list[LedgerLine]
    read_set: list[list[str]]
    warnings: list[str] | None = None


class ReceiveOut(Omitting):
    lines: list[ReceiveLineOut]
    ledger_lines: list[LedgerLine]
    entry_ids: list[str]
    warnings: list[str] | None = None


class ReturnOutInput(ServiceModel):
    voucher_type: str
    voucher: str
    posting_date: date
    original: OriginalLine
    qty: str
    lot: str | None = None
    serial: str | None = None
    unit: str | None = None
    bin: str | None = None
    scan: str | None = None


class ReceiptBin(ServiceModel):
    """The bin a return that names no bin leaves because its receipt put the goods there, and what it holds now."""
    code: str
    held: str


class PreviewReturnOutOut(Omitting):
    cost: str
    receipt_cost: str
    currency: str
    ledger_lines: list[LedgerLine]
    read_set: list[list[str]]
    card_rows: list[CardRow] | None = None
    receipt_bin: ReceiptBin | None = None


class ReturnOutOut(Omitting):
    cost: str
    receipt_cost: str
    currency: str
    ledger_lines: list[LedgerLine]
    entry_id: str
    card_rows: list[CardRow] | None = None


def _rows(read_set) -> list[list[str]]:
    return [list(r) for r in read_set]


def _receive_values(ctx: Ctx, lines: list[ReceiveLineIn]) -> list[dict]:
    """Each line's values for the service, with a set scan resolved first: the scan must name the line's item,
    and its unit is the line's when the line names none. A refusal names the scan and its 1-based line, as the
    seam's other first checks do. The scan itself never reaches the service."""
    out = []
    for n, ln in enumerate(lines, 1):
        values = ln.model_dump()
        scan = (values.pop("scan", None) or "").strip() or None
        if scan is None:
            out.append(values)
            continue
        unit = (values.get("unit") or "").strip() or None
        item = service.company_item(ctx, values["item"])
        try:
            found = scan_line(ctx, scan, item, unit, "scan")
        except Refusal as error:
            error.data["field"] = "scan"
            error.data["line"] = n
            raise
        if unit is None:
            values["unit"] = found["unit"]
        out.append(values)
    return out


def _return_unit(ctx: Ctx, inp: ReturnOutInput) -> str | None:
    """The return's unit for the service: the line's own, or the scan's when the line names none. A set scan
    must name the original line's item."""
    unit = (inp.unit or "").strip() or None
    scan = (inp.scan or "").strip() or None
    if scan is None:
        return inp.unit
    original = service.original_receipt(ctx, inp.original.voucher, inp.original.line, inp.lot, inp.serial)
    item = service.company_item(ctx, original["item_id"])
    try:
        found = scan_line(ctx, scan, item, unit, "scan")
    except Refusal as error:
        error.data["field"] = "scan"
        raise
    return inp.unit if unit is not None else found["unit"]


def _stock_qty(ctx: Ctx, item_id: str, qty: str, unit: str | None) -> Decimal:
    """A line's quantity in stock units: as said, or converted from its unit as the service converts it."""
    converted = convert_quantity(ctx, service.company_item(ctx, item_id), qty, unit)
    return converted.stock_quantity if converted is not None else service.parse_qty(qty)


def _bin_row(ctx: Ctx, item_id: str, place: LineBin, after: Decimal, words: str) -> dict:
    """The card row of a line's bin: what goes in or out, and what the bin holds after."""
    item = service.company_item(ctx, item_id)
    held = service.qty_text(after)
    return {"label": at_bin(item["name"], place), "value": f"{words} bin {place.code}, {held} {item['unit']} there "
            "after", "figures": [{"text": held, "kind": "quantity"}]}


@dataclasses.dataclass
class PutAway:
    """Where a receipt line's goods go: `place`, the bin they go into (the one the line names, else the item's
    default bin for the warehouse), or None for the stock outside bins. `default` is the item's default bin in the
    warehouse when the line named none: its row, its code, whether it is active and the warehouse's name. A card
    binds `read_set`; `checked` holds the rows a commit compares with its card's, which no commit before it moves."""
    place: LineBin | None
    default: dict | None = None
    read_set: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    checked: list[tuple[str, str]] = dataclasses.field(default_factory=list)


def apply_default_bin(ctx: Ctx, item_id: str, warehouse_id: str, said: str | None, *, field: str,
                      line: int | None = None) -> PutAway:
    """The bin a receipt line of the item into the warehouse puts its goods away into: the one the line names, which
    always wins (`line_bin` checks it and its refusals carry `field` and `line`); with none, the item's default bin
    for the warehouse. The whole line goes into that one bin, never split. A default bin no longer active leaves the
    goods outside bins: the line has the default and no place, and its card says so; the receipt goes on. With no
    bin named and no default, the goods stay outside bins, as they always did. The default row joins the read set,
    so a card goes stale when the default changes. Both receipt paths call this one place: the goods-in pair here
    and stock's own goods receipt."""
    if (said or "").strip():
        place = line_bin(ctx, item_id, warehouse_id, said, required=False, into=True, field=field, line=line)
        return PutAway(place, None, list(place.read_set))
    row = find_default(ctx, item_id, warehouse_id)
    if row is None:
        return PutAway(None)
    found = bin_quantities(ctx, item_id, warehouse_id)
    held = next((p for p in found["bins"] if p["bin"] == row["bin_id"]), None)
    if held is None:  # never stored: the card that sets a default takes a bin of the warehouse only
        return PutAway(None)
    read = [tuple(r) for r in found["read_set"]]
    default = {"id": row["id"], "code": held["code"], "active": held["active"],
               "warehouse": found["warehouse"]["name"]}
    rows = sorted({("stock_default_bin", row["id"]), *read})
    checked = [("stock_default_bin", row["id"]), ("stock_bin", held["bin"])]
    if not held["active"]:
        return PutAway(None, default, rows, checked)
    return PutAway(LineBin(held["bin"], held["code"], held["qty"], read), default, rows, checked)


def default_bin_row(item: dict, put: PutAway, qty: Decimal) -> dict:
    """The card row of a line that named no bin and took the item's default bin: the bin the goods go into, or,
    when the default bin is no longer active, that bin and that nothing is put away. Every receipt card shows it."""
    code, where = put.default["code"], put.default["warehouse"]
    if put.place is not None:
        return {"label": "Default bin", "value": f"No bin was named, so the goods go into bin {code}, the default "
                f"bin for {item['name']} in {where}."}
    held = service.qty_text(qty)
    return {"label": "Default bin", "value": f"No bin was named, and bin {code}, the default bin for {item['name']} "
            f"in {where}, is not active, so nothing is put away: {held} {item['unit']} stay outside bins.",
            "figures": [{"text": held, "kind": "quantity"}]}


def _put_away(ctx: Ctx, values: list[dict],
              answered: list[dict]) -> list[tuple[int, str, str, PutAway, Decimal]]:
    """Each receipt line's bin, in the warehouse the service sent the line to, with the line's 1-based number and
    stock quantity: the bin it names, else the item's default bin there (`apply_default_bin`); a line with neither
    stays unassigned. Each line with a bin gains its card row, and each line the default applied to its default row."""
    out = []
    for n, (line, got) in enumerate(zip(values, answered), 1):
        put = apply_default_bin(ctx, line["item"], got["warehouse"], line.get("bin"), field="bin", line=n)
        if put.place is None and put.default is None:
            continue
        qty = _stock_qty(ctx, line["item"], line["qty"], line.get("unit"))
        rows = []
        if put.place is not None:
            words = f"{service.qty_text(qty)} put away into"
            rows.append(_bin_row(ctx, line["item"], put.place, put.place.qty + qty, words))
        if put.default is not None:
            rows.append(default_bin_row(service.company_item(ctx, line["item"]), put, qty))
        got["card_rows"] = [*got.get("card_rows", []), *rows]
        out.append((n, line["item"], got["warehouse"], put, qty))
    return out


def _line_entries(ctx: Ctx, entry_ids: list[str]) -> dict[int, list[str]]:
    """The entries the service wrote, by the 1-based number of the receipt line they came from: a line's entries
    share one line number (one for each serial of a line of serials), numbered on from the voucher's last line."""
    numbers = dict(ctx.conn.execute(select(t.entry.c.id, t.entry.c.line_no).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.id.in_(entry_ids))).all()) if entry_ids else {}
    first = min(numbers.values(), default=1)
    out: dict[int, list[str]] = {}
    for eid in entry_ids:
        out.setdefault(numbers[eid] - first + 1, []).append(eid)
    return out


def preview_receive(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    values = _receive_values(ctx, inp.lines)
    out = service.preview_receive(ctx, inp.posting_date, values)
    rows = {tuple(r) for r in out["read_set"]}
    for _, _, _, put, _ in _put_away(ctx, values, out["lines"]):
        rows.update(put.read_set)
    return {**out, "read_set": _rows(sorted(rows))}


def receive_in(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    values = _receive_values(ctx, inp.lines)
    out = service.receive_in(ctx, inp.voucher_type, inp.voucher, inp.posting_date, values)
    by_line = _line_entries(ctx, out["entry_ids"])
    for n, item_id, warehouse_id, put, qty in _put_away(ctx, values, out["lines"]):
        if put.checked:  # a default set or changed after the card was shown is not the bin it named: stale
            service.check_fresh(ctx, [], put.checked)
        follow(ctx, item_id, warehouse_id, put.place, qty, by_line[n])
    return out


def _taken_from(ctx: Ctx, inp: ReturnOutInput, unit: str | None, *,
                written: bool) -> tuple[str, str, LineBin | None, Decimal, list[tuple[str, str]], bool]:
    """The return's item and warehouse, the bin its goods leave, its stock quantity, the bin rows read, and whether
    the bin is the one the receipt put the goods into. A named bin wins, and more than it holds is refused. With no
    bin named, the goods leave the bin the receipt entry they go back against put them into, which must hold them
    (`receipt_bin`); where that entry has no bin, they leave the stock outside bins, which must cover them while bins
    of the warehouse hold the item (`check_outside`; `written`: the service already wrote the entry)."""
    original = service.original_receipt(ctx, inp.original.voucher, inp.original.line, inp.lot, inp.serial)
    item_id, warehouse_id = original["item_id"], original["warehouse_id"]
    place = line_bin(ctx, item_id, warehouse_id, inp.bin, required=False, into=False, field="bin")
    qty = _stock_qty(ctx, item_id, inp.qty, unit)
    if place is not None:
        check_taken(ctx, item_id, warehouse_id, place, qty)
        return item_id, warehouse_id, place, qty, list(place.read_set), False
    put = receipt_bin(ctx, original["id"], item_id, warehouse_id, qty, {"field": "bin"})
    if put is not None:
        return item_id, warehouse_id, put, qty, list(put.read_set), True
    rows = check_outside(ctx, item_id, warehouse_id, qty, {"field": "bin"}, written=written)
    return item_id, warehouse_id, None, qty, rows, False


def _bin_left(ctx: Ctx, out: dict, item_id: str, place: LineBin | None, qty: Decimal, put: bool) -> None:
    """The card row of the bin the return's goods leave; for the bin the receipt put them into, it says so."""
    if place is None:
        return
    words = f"{service.qty_text(qty)} out of"
    row = _bin_row(ctx, item_id, place, place.qty - qty, words)
    if put:
        unit = service.company_item(ctx, item_id)["unit"]
        row["value"] = (f"{words} bin {place.code}, where the receipt put them away; "
                        f"{service.qty_text(place.qty - qty)} {unit} there after")
    out["card_rows"] = [*out.get("card_rows", []), row]


def preview_return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    unit = _return_unit(ctx, inp)
    out = service.preview_return_out(ctx, inp.posting_date, inp.original.voucher, inp.original.line, inp.qty,
                                     lot=inp.lot, unit=unit, serial=inp.serial)
    item_id, _, place, qty, read, put = _taken_from(ctx, inp, unit, written=False)
    _bin_left(ctx, out, item_id, place, qty, put)
    rows = {tuple(r) for r in out["read_set"]} | set(read)
    if put:
        out["receipt_bin"] = {"code": place.code, "held": service.qty_text(place.qty)}
    return {**out, "read_set": _rows(sorted(rows))}


def return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    unit = _return_unit(ctx, inp)
    out = service.return_out(ctx, inp.voucher_type, inp.voucher, inp.posting_date, inp.original.voucher,
                             inp.original.line, inp.qty, lot=inp.lot, unit=unit, serial=inp.serial)
    # the service locked the head and wrote the entry; the bins read now cannot move under this return
    item_id, warehouse_id, place, qty, _, put = _taken_from(ctx, inp, unit, written=True)
    _bin_left(ctx, out, item_id, place, qty, put)
    follow(ctx, item_id, warehouse_id, place, -qty, [out["entry_id"]])
    return out


PREVIEW_RECEIVE = Service("preview_receive", "read", ReceiveInput, PreviewReceiveOut, preview_receive)
RECEIVE_IN = Service("receive_in", "write", ReceiveInput, ReceiveOut, receive_in)
PREVIEW_RETURN_OUT = Service("preview_return_out", "read", ReturnOutInput, PreviewReturnOutOut, preview_return_out)
RETURN_OUT = Service("return_out", "write", ReturnOutInput, ReturnOutOut, return_out)
