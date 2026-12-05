"""Stock's barcode lookup for other plugins: one read service over the one lookup.

The service answers what the item barcode lookup answers, and a bin's code with its bin; the
lookup itself stays the only implementation, in the barcodes module.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import barcodes


class ResolveBarcodeIn(ServiceModel):
    text: str


class ResolveBarcodeOut(ServiceModel):
    item: dict | None
    bin: dict | None = None  # a bin's code: the bin, its code and its warehouse; then no item
    unit: str | None
    code: str
    kind: str


def answer(ctx: Ctx, inp: ResolveBarcodeIn) -> dict:
    """The item and unit for a scanned code, or the bin a bin's code names, through the one lookup. The
    row's keys cross as plain text, as a service's plain data asks."""
    found = barcodes.code_owner(ctx, inp.text)
    if found["item"] is None:
        return found
    return {**found, "item": {str(name): value for name, value in found["item"].items()}}


SERVICE = Service("resolve_barcode", "read", ResolveBarcodeIn, ResolveBarcodeOut, answer)

CONTRACTS: list = []
SERVICES = [SERVICE]
