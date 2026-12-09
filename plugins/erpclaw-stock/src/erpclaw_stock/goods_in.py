"""The goods-in pair and the return-out pair of the stock contract (stock/3, additive): services another plugin
calls inside one of its own transactions. Stock never posts for another plugin's document: the write services write
the stock rows, return the inventory lines, and register the pre-commit comparison; the document's owner posts the
lines in its own single posting. Receipt lines carry lot, expiry, unit, the serial, the first serial and the serial
count; return lines carry lot, unit and the serial. A set scan is resolved before the service: it must name the
line's item, and its unit is the line's when the line names none. A receipt line may name a bin of the warehouse it
goes to, and its goods are put away into it; a return line names the bin its goods leave, or with none leaves the
stock outside bins, which must cover it while bins of the warehouse hold the item. The bin's quantity moves with the
entry, after the service wrote it, in the same commit; the calling plugin declares the bin move among its uses.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel

from . import CardRow, LedgerLine, Omitting, OriginalLine
from . import service
from .barcodes import scan_line
from .bin_rule import LineBin, at_bin, check_outside, check_taken, follow, line_bin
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


class ReceiveInput(ServiceModel):
    voucher_type: str
    voucher: str
    posting_date: date
    lines: list[ReceiveLineIn] = Field(min_length=1, max_length=20)


class ReceiveLineOut(Omitting):
    warehouse: str
    name: str
    value: str
    currency: str
    card_rows: list[CardRow] | None = None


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


class PreviewReturnOutOut(Omitting):
    cost: str
    receipt_cost: str
    currency: str
    ledger_lines: list[LedgerLine]
    read_set: list[list[str]]
    card_rows: list[CardRow] | None = None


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


def _put_away(ctx: Ctx, values: list[dict], answered: list[dict]) -> list[tuple[str, str, LineBin, Decimal]]:
    """Each receipt line's bin, in the warehouse the service sent the line to, with the line's stock quantity; a
    line with no bin stays unassigned. Each line with a bin gains its card row."""
    out = []
    for n, (line, got) in enumerate(zip(values, answered), 1):
        place = line_bin(ctx, line["item"], got["warehouse"], line.get("bin"), required=False, into=True,
                         field="bin", line=n)
        if place is None:
            continue
        qty = _stock_qty(ctx, line["item"], line["qty"], line.get("unit"))
        words = f"{service.qty_text(qty)} put away into"
        got["card_rows"] = [*got.get("card_rows", []), _bin_row(ctx, line["item"], place, place.qty + qty, words)]
        out.append((line["item"], got["warehouse"], place, qty))
    return out


def preview_receive(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    values = _receive_values(ctx, inp.lines)
    out = service.preview_receive(ctx, inp.posting_date, values)
    rows = {tuple(r) for r in out["read_set"]}
    for _, _, place, _ in _put_away(ctx, values, out["lines"]):
        rows.update(place.read_set)
    return {**out, "read_set": _rows(sorted(rows))}


def receive_in(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    values = _receive_values(ctx, inp.lines)
    out = service.receive_in(ctx, inp.voucher_type, inp.voucher, inp.posting_date, values)
    for item_id, warehouse_id, place, qty in _put_away(ctx, values, out["lines"]):
        follow(ctx, item_id, warehouse_id, place, qty)
    return out


def _taken_from(ctx: Ctx, inp: ReturnOutInput, unit: str | None, *,
                written: bool) -> tuple[str, str, LineBin | None, Decimal, list[tuple[str, str]]]:
    """The return's item and warehouse, the bin its goods leave, its stock quantity and the bin rows read. More than
    the named bin holds is refused; with no bin named, the goods leave the stock outside bins, which must cover them
    while bins of the warehouse hold the item (`check_outside`; `written`: the service already wrote the entry)."""
    original = service.original_receipt(ctx, inp.original.voucher, inp.original.line, inp.lot, inp.serial)
    item_id, warehouse_id = original["item_id"], original["warehouse_id"]
    place = line_bin(ctx, item_id, warehouse_id, inp.bin, required=False, into=False, field="bin")
    qty = _stock_qty(ctx, item_id, inp.qty, unit)
    if place is not None:
        check_taken(ctx, item_id, warehouse_id, place, qty)
        return item_id, warehouse_id, place, qty, list(place.read_set)
    rows = check_outside(ctx, item_id, warehouse_id, qty, {"field": "bin"}, written=written)
    return item_id, warehouse_id, None, qty, rows


def _bin_left(ctx: Ctx, out: dict, item_id: str, place: LineBin | None, qty: Decimal) -> None:
    if place is not None:
        out["card_rows"] = [*out.get("card_rows", []),
                            _bin_row(ctx, item_id, place, place.qty - qty, f"{service.qty_text(qty)} out of")]


def preview_return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    unit = _return_unit(ctx, inp)
    out = service.preview_return_out(ctx, inp.posting_date, inp.original.voucher, inp.original.line, inp.qty,
                                     lot=inp.lot, unit=unit, serial=inp.serial)
    item_id, _, place, qty, read = _taken_from(ctx, inp, unit, written=False)
    _bin_left(ctx, out, item_id, place, qty)
    rows = {tuple(r) for r in out["read_set"]} | set(read)
    return {**out, "read_set": _rows(sorted(rows))}


def return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    unit = _return_unit(ctx, inp)
    out = service.return_out(ctx, inp.voucher_type, inp.voucher, inp.posting_date, inp.original.voucher,
                             inp.original.line, inp.qty, lot=inp.lot, unit=unit, serial=inp.serial)
    # the service locked the head and wrote the entry; the bins read now cannot move under this return
    item_id, warehouse_id, place, qty, _ = _taken_from(ctx, inp, unit, written=True)
    _bin_left(ctx, out, item_id, place, qty)
    follow(ctx, item_id, warehouse_id, place, -qty)
    return out


PREVIEW_RECEIVE = Service("preview_receive", "read", ReceiveInput, PreviewReceiveOut, preview_receive)
RECEIVE_IN = Service("receive_in", "write", ReceiveInput, ReceiveOut, receive_in)
PREVIEW_RETURN_OUT = Service("preview_return_out", "read", ReturnOutInput, PreviewReturnOutOut, preview_return_out)
RETURN_OUT = Service("return_out", "write", ReturnOutInput, ReturnOutOut, return_out)
