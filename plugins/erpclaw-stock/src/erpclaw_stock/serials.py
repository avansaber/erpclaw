"""Serial numbers for the stock service.

One unit for each serial: a receipt names the number of every unit it brings in, one number or a range from a first
number with its count, and each number goes on an entry of quantity 1. A number on hand anywhere is refused at
receipt, and a number that left stock is never received again; a customer return of a sold number puts it back on
hand instead.

Where a number is comes from its entries, never from a status column. Only live entries count (a reversed entry and
its mirror count as none): the number is on hand in the warehouse where its ins outnumber its outs; else its last
live entry says how it left: sold, written off, or returned to the supplier. Numbers compare trimmed and without
case, in Python. Stock held before the mark was set is the head less the numbers on hand; an issue without a number
takes only from that rest.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import select

from erpclaw_core import document_numbers
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.money import fmt_qty, share_of
from erpclaw_core.plugins import manifest_of

from . import numbers as stock_numbers
from . import service
from . import tables as t

ONE = Decimal(1)
DIGITS = re.compile(r"\d+")  # a range counts up the last run of digits, keeping its width
WRITTEN_OFF = ("stock_write_off", "stock_count")


def normalize(number: str) -> str:
    """One spelling to compare by: trimmed, without case."""
    return number.strip().casefold()


def given(value: str | None) -> str | None:
    """A serial field as given: trimmed, or none when empty."""
    return (value or "").strip() or None


def tracked(ctx: Ctx, item_id: str) -> bool:
    """Whether the item carries the serial mark."""
    return bool(ctx.conn.execute(select(m.item.c.serial_tracked).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).scalar_one_or_none())


def check_allowed(item_name: str, is_tracked: bool, shown: str | None) -> None:
    """A serial on an item with no mark is refused; without a serial there is nothing to refuse."""
    if shown is not None and not is_tracked:
        raise Refusal(f"{item_name} is not tracked by serial number, so it takes none ({shown}).",
                      "serial_not_tracked", item=item_name, serial=shown)


def quantity_one(number: str, qty: Decimal) -> None:
    """A named serial is one unit."""
    if qty != ONE:
        raise Refusal(f"Serial {number} is one unit: the quantity is 1, not {fmt_qty(qty)}.", "serial_quantity",
                      serial=number, quantity=fmt_qty(qty))


def required(item_name: str, numbers: list[str] = ()) -> Refusal:
    """A marked item's line that names no serial where one is needed, with the serials to choose from."""
    data = {"choices": choices(numbers)} if numbers else {}
    return Refusal(f"{item_name} is tracked by serial number: give the serial of each unit.", "serial_required",
                   item=item_name, **data)


def series(first: str, count: int) -> list[str]:
    """The count numbers from the first, adding one to its last run of digits and keeping its width: P-101, P-102,
    P-103; A-0099, A-0100. A first serial with no digits is refused."""
    runs = list(DIGITS.finditer(first))
    if not runs:
        raise Refusal(f"Serial {first} has no digits to count from.", "serial_range_bad", serial=first)
    last = runs[-1]
    head, tail, width, start = first[:last.start()], first[last.end():], len(last.group()), int(last.group())
    return [f"{head}{str(start + i).zfill(width)}{tail}" for i in range(count)]


def find(ctx: Ctx, item_id: str, number: str) -> dict | None:
    """The item's serial row of that number, or none."""
    want = normalize(number)
    rows = ctx.conn.execute(select(t.serial).where(t.serial.c.company_id == ctx.company_id,
                                                   t.serial.c.item_id == item_id)).mappings()
    return next((dict(r) for r in rows if normalize(r["number"]) == want), None)


def numbers(ctx: Ctx, serial_ids: list[str]) -> dict[str, str]:
    """Each serial row's number, by its id."""
    if not serial_ids:
        return {}
    return dict(ctx.conn.execute(select(t.serial.c.id, t.serial.c.number).where(
        t.serial.c.company_id == ctx.company_id, t.serial.c.id.in_(sorted(set(serial_ids))))).all())


def _entries(ctx: Ctx, *where) -> dict[str, list[dict]]:
    """The live entries of serials, by serial, in the order they were written."""
    rows = [dict(r) for r in ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.serial_id.is_not(None), *where).order_by(
        t.entry.c.created_at, t.entry.c.seq)).mappings()]
    out: dict[str, list[dict]] = {}
    for e in service.live_entries(rows):
        out.setdefault(e["serial_id"], []).append(e)
    return out


def _held_in(legs: list[dict]) -> str | None:
    """The warehouse a serial is on hand in: where its live ins outnumber its outs."""
    count: dict[str, int] = {}
    for e in legs:
        count[e["warehouse_id"]] = count.get(e["warehouse_id"], 0) + (1 if e["direction"] == "in" else -1)
    return next((w for w, n in count.items() if n > 0), None)


def _how_left(last: dict) -> str:
    if last["against_entry_id"] is not None:
        return "returned"
    if last["voucher_type"] in WRITTEN_OFF:
        return "written_off"
    return "sold"


def status(ctx: Ctx, serial: str, item_id: str | None = None) -> dict | None:
    """Where one serial is, from its live entries: `on_hand` with its warehouse, or how it left (`sold`,
    `written_off`, `returned`) with the warehouse it left from. None when no unit with that number was received, or
    every entry of it was reversed. Without an item, a number two items carry is refused (`serial_ambiguous`)."""
    if item_id is not None:
        row = find(ctx, item_id, serial)
    else:
        want = normalize(serial)
        rows = [dict(r) for r in ctx.conn.execute(select(t.serial).where(
            t.serial.c.company_id == ctx.company_id)).mappings() if normalize(r["number"]) == want]
        if len(rows) > 1:
            names = dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
                m.item.c.company_id == ctx.company_id, m.item.c.id.in_([r["item_id"] for r in rows]))).all())
            raise Refusal(f"Serial {serial.strip()} names units of more than one item.", "serial_ambiguous",
                          serial=serial.strip(), choices=[{"label": names[r["item_id"]], "ref": r["item_id"]}
                                                          for r in sorted(rows, key=lambda r: names[r["item_id"]])])
        row = rows[0] if rows else None
    if row is None:
        return None
    legs = _entries(ctx, t.entry.c.serial_id == row["id"]).get(row["id"], [])
    if not legs:
        return None
    held = _held_in(legs)
    return {"serial_id": row["id"], "number": row["number"], "item_id": row["item_id"],
            "status": "on_hand" if held is not None else _how_left(legs[-1]),
            "warehouse_id": held if held is not None else legs[-1]["warehouse_id"], "entries": legs}


def on_hand(ctx: Ctx, item_id: str, warehouse_id: str) -> dict[str, dict]:
    """The item's serials on hand in that warehouse, by serial id: each with its number and its lot (the lot of the
    entry that brought it in)."""
    out: dict[str, dict] = {}
    for sid, legs in _entries(ctx, t.entry.c.item_id == item_id).items():
        if _held_in(legs) == warehouse_id:
            last_in = next(e for e in reversed(legs) if e["direction"] == "in")
            out[sid] = {"lot_id": last_in["lot_id"]}
    for sid, number in numbers(ctx, list(out)).items():
        out[sid]["number"] = number
    return out


def document(ctx: Ctx, voucher_type: str, voucher_id: str) -> str:
    """A document's number, through stock's own numbers and the lookups the stock plugin declares; a document no
    lookup answers is named by its kind."""
    pair = (voucher_type, voucher_id)
    found = {(n["voucher_type"], n["voucher_id"]): n["number"] for n in stock_numbers.voucher_numbers_fn(
        ctx, stock_numbers.VoucherNumbersIn(pairs=[{"voucher_type": voucher_type, "voucher_id": voucher_id}])
    )["numbers"]}
    if pair not in found and manifest_of("stock") is not None:
        found.update(document_numbers.numbers_for(ctx, "stock", {pair}))
    return found.get(pair) or f"a {voucher_type.replace('_', ' ')}"


def _left(ctx: Ctx, state: dict) -> tuple[str, dict]:
    """How a serial left stock, in words, with the refusal's data."""
    last = state["entries"][-1]
    if state["status"] == "sold":
        label = document(ctx, last["voucher_type"], last["voucher_id"])
        return f"was sold on {label}", {"document": label}
    if state["status"] == "written_off":
        return "was written off", {}
    return "was returned to the supplier", {}


def _warehouse(ctx: Ctx, warehouse_id: str) -> str:
    return service.warehouse(ctx, warehouse_id)["name"]


def not_on_hand(ctx: Ctx, item_id: str, number: str, warehouse_id: str | None) -> Refusal:
    """A serial that is not on hand where asked: elsewhere, sold, written off, returned, or never received."""
    state = status(ctx, number, item_id)
    shown = state["number"] if state is not None else number
    where = f" in {_warehouse(ctx, warehouse_id)}" if warehouse_id is not None else ""
    if state is None:
        return Refusal(f"{shown} is not in stock{where}; no unit with that number was received.",
                       "serial_not_on_hand", serial=shown)
    if state["status"] == "on_hand":
        other = _warehouse(ctx, state["warehouse_id"])
        return Refusal(f"{shown} is not in stock{where}; it is in {other}.", "serial_not_on_hand", serial=shown,
                       warehouse=other)
    words, data = _left(ctx, state)
    return Refusal(f"{shown} is not in stock{where}; it {words}.", "serial_not_on_hand", serial=shown, **data)


def _fresh(ctx: Ctx, item_id: str, number: str) -> None:
    """A number a receipt may take: one on hand anywhere, or one that left stock, is refused."""
    state = status(ctx, number, item_id)
    if state is None:
        return
    shown = state["number"]
    if state["status"] == "on_hand":
        where = _warehouse(ctx, state["warehouse_id"])
        raise Refusal(f"{shown} is already in stock in {where}.", "serial_stock_on_hand", serial=shown,
                      warehouse=where)
    words, data = _left(ctx, state)
    raise Refusal(f"{shown} {words}; a serial number is never used again.",
                  "serial_sold" if state["status"] == "sold" else "serial_used", serial=shown, **data)


def _count(value: str, first: str, qty: Decimal) -> int:
    count = value.strip()
    if not count.isdigit() or int(count) == 0:
        raise Refusal(f"The serial count {value} is not a whole number of units.", "serial_count_mismatch",
                      serial=first, count=value, quantity=fmt_qty(qty))
    return int(count)


class ReceiptSerials(NamedTuple):
    """A receipt line's serial numbers, and their rows once made (none on a preview)."""
    numbers: list[str]
    ids: list[str] | None


def receipt_numbers(ctx: Ctx, item_id: str, item_name: str, qty: Decimal, *, serial: str | None = None,
                    first_serial: str | None = None, serial_count: str | int | None = None,
                    seen: set[str] | None = None, create: bool = False,
                    is_tracked: bool | None = None) -> ReceiptSerials:
    """A receipt line's serial numbers, refused before anything is written: the mark; a marked item's line needs
    them; one number is one unit; a range's count is the quantity; each number is new to stock. `seen` holds the
    numbers of the receipt's earlier lines, so one number twice on a receipt is refused. With `create` the serial
    rows are made (a preview only checks). An item with no mark and no serial fields gives no numbers. `seen` is one
    item's: two items may carry the same number. `is_tracked` is the item's mark when the caller has read it already
    (with its pair); else it is read here."""
    single, first = given(serial), given(first_serial)
    count = None if serial_count is None else str(serial_count)
    if is_tracked is None:
        is_tracked = tracked(ctx, item_id)
    check_allowed(item_name, is_tracked, single or first or given(count))
    if not is_tracked:
        return ReceiptSerials([], None)
    if single is not None and (first is not None or count is not None):
        raise Refusal(f"Give either the serial {single} or a first serial with its count, not both.",
                      "serial_quantity", serial=single, quantity=fmt_qty(qty))
    if single is not None:
        quantity_one(single, qty)
        wanted = [single]
    elif first is not None and count is not None:
        n = _count(count, first, qty)
        if n != qty:
            raise Refusal(f"{n} serials from {first} do not match the quantity {fmt_qty(qty)}.",
                          "serial_count_mismatch", serial=first, count=str(n), quantity=fmt_qty(qty))
        wanted = series(first, n)
    elif first is not None or count is not None:
        raise Refusal(f"A range of serials needs its first serial and its count, and the count is the quantity "
                      f"{fmt_qty(qty)}.", "serial_count_mismatch", quantity=fmt_qty(qty))
    else:
        raise required(item_name)
    seen = set() if seen is None else seen
    for number in wanted:
        if normalize(number) in seen:
            raise Refusal(f"{number} is on this receipt twice.", "serial_stock_on_hand", serial=number)
        _fresh(ctx, item_id, number)
        seen.add(normalize(number))
    if not create:
        return ReceiptSerials(wanted, None)
    ids = []
    for number in wanted:
        row = find(ctx, item_id, number)  # a number that came in before and left keeps its row
        if row is None:
            sid = new_id()
            ctx.conn.execute(t.serial.insert().values(id=sid, company_id=ctx.company_id, item_id=item_id,
                                                      number=number, created_at=now()))
            ids.append(sid)
        else:
            ids.append(row["id"])
    return ReceiptSerials(wanted, ids)


def shares(value: Decimal, count: int, currency: str) -> list[Decimal]:
    """A receipt line's value over its units, at the currency's scale, adding up to the value."""
    out: list[Decimal] = []
    for i in range(1, count + 1):
        out.append(share_of(value, i, count, sum(out, Decimal(0)), currency))
    return out


def choices(numbers: list[str]) -> list[dict]:
    return [{"label": f"Serial {n}", "ref": n} for n in numbers]


def issue_row(number: str, unit_word: str | None = None) -> dict:
    """An issued or returned unit's card row, showing the quantity of 1 it records in the item's unit word:
    "1 each, serial P-102". Without a unit word (the stock move card, whose item line gives the quantity and which
    shows only a row's label and value) the row shows the number alone and records no figure."""
    if unit_word is None:
        return {"label": f"Serial {number}", "value": number}
    return {"label": f"Serial {number}", "value": f"1 {unit_word}, serial {number}",
            "figures": [{"text": "1", "kind": "quantity"}]}


def range_row(received: list[str], unit_word: str) -> dict:
    """A receipt line's card row for its serials, showing the count it records in the item's unit word: "10 each:
    SN-001 to SN-010", the first to the last; one serial reads as one unit, "1 each, serial S-9"."""
    count = str(len(received))
    shown = (f"{count} {unit_word}, serial {received[0]}" if len(received) == 1
             else f"{count} {unit_word}: {received[0]} to {received[-1]}")
    return {"label": "Serials", "value": shown, "figures": [{"text": count, "kind": "quantity"}]}
