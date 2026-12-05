"""The goods-in pair and the return-out pair of the stock contract (stock/3, additive): services another plugin
calls inside one of its own transactions. Stock never posts for another plugin's document: the write services write
the stock rows, return the inventory lines, and register the pre-commit comparison; the document's owner posts the
lines in its own single posting. Receipt lines carry lot, expiry, unit, the serial, the first serial and the serial
count; return lines carry lot, unit and the serial. A set scan is resolved before the service: it must name the
line's item, and its unit is the line's when the line names none. Each input already carries bin, a field not in
ERPClaw yet; a set one is refused, and the service ignores it.
"""
from __future__ import annotations

from datetime import date

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel

from . import CardRow, LedgerLine, Omitting, OriginalLine
from . import service
from .barcodes import scan_line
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


def preview_receive(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    out = service.preview_receive(ctx, inp.posting_date, _receive_values(ctx, inp.lines))
    return {**out, "read_set": _rows(out["read_set"])}


def receive_in(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    return service.receive_in(ctx, inp.voucher_type, inp.voucher, inp.posting_date,
                              _receive_values(ctx, inp.lines))


def preview_return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    out = service.preview_return_out(ctx, inp.posting_date, inp.original.voucher, inp.original.line, inp.qty,
                                     lot=inp.lot, unit=_return_unit(ctx, inp), serial=inp.serial)
    return {**out, "read_set": _rows(out["read_set"])}


def return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    return service.return_out(ctx, inp.voucher_type, inp.voucher, inp.posting_date, inp.original.voucher,
                              inp.original.line, inp.qty, lot=inp.lot, unit=_return_unit(ctx, inp),
                              serial=inp.serial)


PREVIEW_RECEIVE = Service("preview_receive", "read", ReceiveInput, PreviewReceiveOut, preview_receive)
RECEIVE_IN = Service("receive_in", "write", ReceiveInput, ReceiveOut, receive_in)
PREVIEW_RETURN_OUT = Service("preview_return_out", "read", ReturnOutInput, PreviewReturnOutOut, preview_return_out)
RETURN_OUT = Service("return_out", "write", ReturnOutInput, ReturnOutOut, return_out)
