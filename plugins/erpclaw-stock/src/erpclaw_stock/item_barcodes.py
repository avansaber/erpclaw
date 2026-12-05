"""Stock's item codes for other plugins: one read service over the barcodes module's list of an item's codes.

A label printer needs the code to print for an item; the codes themselves stay in the barcodes module.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel

from . import barcodes


class ItemBarcodesIn(ServiceModel):
    item: str  # the item's id


class ItemCode(ServiceModel):
    code: str
    kind: str
    unit: str | None


class ItemBarcodesOut(ServiceModel):
    codes: list[ItemCode]


def answer(ctx: Ctx, inp: ItemBarcodesIn) -> dict:
    """An item's barcodes, the first added first, each with its kind and unit (none for a piece code)."""
    if not inp.item.strip():
        raise Refusal("Name the item whose barcodes to read.", "item_unknown")
    return {"codes": barcodes.item_codes(ctx, inp.item)}


SERVICE = Service("item_barcodes", "read", ItemBarcodesIn, ItemBarcodesOut, answer)

CONTRACTS: list = []
SERVICES = [SERVICE]
