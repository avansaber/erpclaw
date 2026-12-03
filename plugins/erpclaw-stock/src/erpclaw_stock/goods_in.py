"""The goods-in pair and the return-out pair of the stock contract (stock/3, additive): services another plugin
calls inside one of its own transactions. Stock never posts for another plugin's document: the write services write
the stock rows, return the inventory lines, and register the pre-commit comparison; the document's owner posts the
lines in its own single posting. Receipt lines carry lot, expiry and unit; return lines carry lot and unit. Each
input already carries the fields not in ERPClaw yet (serial, bin, scan, first serial, serial count); a set one is
refused, and the service ignores them.
"""
from __future__ import annotations

from datetime import date

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import CardRow, LedgerLine, Omitting, OriginalLine
from . import service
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


def preview_receive(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    out = service.preview_receive(ctx, inp.posting_date, [ln.model_dump() for ln in inp.lines])
    return {**out, "read_set": _rows(out["read_set"])}


def receive_in(ctx: Ctx, inp: ReceiveInput) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), LOT_UNIT_FIELDS, line=n)
    return service.receive_in(ctx, inp.voucher_type, inp.voucher, inp.posting_date,
                              [ln.model_dump() for ln in inp.lines])


def preview_return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    out = service.preview_return_out(ctx, inp.posting_date, inp.original.voucher, inp.original.line, inp.qty,
                                     lot=inp.lot, unit=inp.unit)
    return {**out, "read_set": _rows(out["read_set"])}


def return_out(ctx: Ctx, inp: ReturnOutInput) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot", "unit"))
    return service.return_out(ctx, inp.voucher_type, inp.voucher, inp.posting_date, inp.original.voucher,
                              inp.original.line, inp.qty, lot=inp.lot, unit=inp.unit)


PREVIEW_RECEIVE = Service("preview_receive", "read", ReceiveInput, PreviewReceiveOut, preview_receive)
RECEIVE_IN = Service("receive_in", "write", ReceiveInput, ReceiveOut, receive_in)
PREVIEW_RETURN_OUT = Service("preview_return_out", "read", ReturnOutInput, PreviewReturnOutOut, preview_return_out)
RETURN_OUT = Service("return_out", "write", ReturnOutInput, ReturnOutOut, return_out)
