"""Two reads of serial numbers for other apps: where one number stands, and the numbers a document moved."""
from __future__ import annotations

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import serials
from . import tables as t


class SerialStatusIn(ServiceModel):
    item_id: str
    serial: str


class SerialStatusOut(ServiceModel):
    known: bool
    status: str | None = None


class VoucherSerialsIn(ServiceModel):
    voucher_type: str
    voucher_id: str


class VoucherSerialsOut(ServiceModel):
    numbers: list[str]


def serial_status(ctx: Ctx, inp: SerialStatusIn) -> dict:
    """Whether a unit of the item was ever received under that number, and where it stands now."""
    state = serials.status(ctx, inp.serial, inp.item_id)
    return {"known": state is not None, "status": None if state is None else state["status"]}


def voucher_serials(ctx: Ctx, inp: VoucherSerialsIn) -> dict:
    """The serial numbers the live entries of one document moved, A to Z."""
    legs = serials._entries(ctx, t.entry.c.voucher_type == inp.voucher_type, t.entry.c.voucher_id == inp.voucher_id)
    found = serials.numbers(ctx, list(legs))
    return {"numbers": sorted(found.values())}


SERVICES = [Service("serial_status", "read", SerialStatusIn, SerialStatusOut, serial_status),
            Service("voucher_serials", "read", VoucherSerialsIn, VoucherSerialsOut, voucher_serials)]
