"""The pass-through fields of the stock seams.

A service carries a field before ERPClaw has it, so the caller never changes when the field comes: until then a set
field is refused. Each entry below holds what the field waits for and the words of its refusal ("<words> on stock
lines are not in ERPClaw yet."). When a field comes, it leaves this table and the service reads it; the services
stay as they are.
"""
from __future__ import annotations

from collections.abc import Collection

from erpclaw_core.common import Refusal

# Each pass-through field: what it waits for, and the words of its refusal. Table order is refusal order:
# the first set field of a line is the one refused.
FIELDS = {
    "lot": ("lots", "Lot numbers"),
    "serial": ("serials", "Serial numbers"),
    "expiry": ("lots", "Expiry dates"),
    "first_serial": ("serials", "Serial ranges"),
    "serial_count": ("serials", "Serial ranges"),
    "unit": ("units", "Units"),
    "scan": ("barcodes", "Barcode scans"),
    "use_expired_lot": ("lots", "Expired-lot use"),
    "reservation": ("reservations", "Reservations"),
    "bin": ("bins", "Bins"),
}


def _is_set(field: str, value: object) -> bool:
    """Whether the field counts as set: a text that is not empty, a date, `use_expired_lot` true."""
    if value is None:
        return False
    if field == "use_expired_lot":
        return value is True
    if field == "expiry":
        return True
    return value != "" and value is not False


def refuse_unfilled(values: dict, allowed: Collection[str], line: int | None = None) -> None:
    """Refuse the first field `values` sets that is not in ERPClaw yet: `stock_field_unsupported`, with the field and,
    on a service with lines, the 1-based line. Fields in `allowed` are already filled by the caller and pass.
    Every seam runs this first, before any read or any other refusal, so nothing is written."""
    for field, (_, words) in FIELDS.items():
        if field in allowed or field not in values:
            continue
        if _is_set(field, values[field]):
            data: dict[str, object] = {"field": field}
            if line is not None:
                data["line"] = line
            raise Refusal(f"{words} on stock lines are not in ERPClaw yet.", "stock_field_unsupported", **data)
