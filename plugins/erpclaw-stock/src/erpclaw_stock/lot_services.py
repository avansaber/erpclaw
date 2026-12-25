"""Lots and serials on hand, for other plugins: two read services over this plugin's own lot and serial functions.

The lots of an item in a warehouse come in pick order (`lots.order_for_pick`: the sooner expiry first, the lots with
no expiry date last), each with its expiry and whether it has expired on the caller's day (`lots.expired`). The
serials come by number, each with the lot that brought it in (`serials.on_hand`). Every rule lives in those
functions; these bodies only call them and shape the rows.
"""
from __future__ import annotations

from datetime import date

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import lots, serials
from . import service as s


class OnHandIn(ServiceModel):
    item: str
    warehouse: str


class LotRow(ServiceModel):
    lot: str
    number: str
    expiry: date | None
    qty: str
    expired: bool


class LotsOnHandOut(ServiceModel):
    lots: list[LotRow]


class SerialRow(ServiceModel):
    serial: str
    number: str
    lot: str | None


class SerialsOnHandOut(ServiceModel):
    serials: list[SerialRow]


def lots_in_pick_order(ctx: Ctx, inp: OnHandIn) -> dict:
    """The item's lots on hand in the warehouse, in pick order, each marked expired or not on the caller's day."""
    hands = lots.order_for_pick(lots.lots_on_hand(ctx, inp.item, inp.warehouse, valued=False))
    return {"lots": [{"lot": h.lot_id, "number": h.number, "expiry": h.expiry.isoformat() if h.expiry else None,
                      "qty": s.qty_text(h.qty),
                      "expired": lots.expired(h.number, h.expiry, ctx.today)} for h in hands]}


def serials_by_number(ctx: Ctx, inp: OnHandIn) -> dict:
    """The item's serials on hand in the warehouse, by number, each with its lot."""
    held = serials.on_hand(ctx, inp.item, inp.warehouse)
    rows = [{"serial": sid, "number": row["number"], "lot": row["lot_id"]} for sid, row in held.items()]
    return {"serials": sorted(rows, key=lambda r: (r["number"], r["serial"]))}


SERVICES = [
    Service("lots_on_hand", "read", OnHandIn, LotsOnHandOut, lots_in_pick_order),
    Service("serials_on_hand", "read", OnHandIn, SerialsOnHandOut, serials_by_number),
]
