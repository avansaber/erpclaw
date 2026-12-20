"""The bin rule of stock's quantity lines: a line that moves quantity in a warehouse whose bins hold the item names
one of those bins.

A line that takes goods out of a warehouse, or counts them, is refused as `bin_required` without a bin while bins of
that warehouse hold the item; the refusal names the bins that hold stock. A return out to a supplier is the one line
that takes goods out without a bin: it leaves the bin its receipt entry put the goods into (`receipt_bin`), else it
takes the stock outside bins when that covers it (`check_outside`), as a delivery does. A line that brings goods in
may name a bin to put them away into; without one its quantity stays unassigned (the head less the bins). A warehouse
with no bins, or whose bins hold none of the item, works as it always did. The named bin's quantity moves with the
line's entries in the same commit, after them, through the bin move, which records each entry's bin (its entry-bin
row); every bin figure and check is the bin module's, applied here to a line.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal

from . import service as s, tables as t
from .bins import bin_quantities, find_bin, move_bin_stock, preview_bin_move

ZERO = Decimal(0)


@dataclass
class LineBin:
    """The bin a line names: its id and code, what it holds of the line's item now, and the rows a card binds."""
    bin_id: str
    code: str
    qty: Decimal
    read_set: list[tuple[str, str]] = field(default_factory=list)


def holding_bins(ctx: Ctx, item_id: str, warehouse_id: str) -> list[str]:
    """The codes of the warehouse's bins that hold some of the item, in code order. A bin quantity is stored in its
    canonical text, so zero is "0"."""
    q = select(t.bin.c.code).join(t.bin_stock, t.bin_stock.c.bin_id == t.bin.c.id).where(
        t.bin.c.company_id == ctx.company_id, t.bin.c.warehouse_id == warehouse_id,
        t.bin_stock.c.company_id == ctx.company_id, t.bin_stock.c.item_id == item_id, t.bin_stock.c.qty != ZERO)
    return sorted(ctx.conn.execute(q).scalars())


def line_bin(ctx: Ctx, item_id: str, warehouse_id: str, said: str | None, *, required: bool, into: bool,
             field: str, line: int | None = None) -> LineBin | None:
    """The bin a line names in the warehouse, or None for none. A named bin is found by its code (`bin_unknown`
    names the warehouse's codes), and goods go `into` an active bin only. With none named, a line that must name
    one (`required`: it takes goods out or counts them) is refused as `bin_required` while bins of the warehouse
    hold the item; a line that brings goods in leaves them unassigned. Called once the line's head is locked, so the
    bins it reads cannot move under it. A refusal carries the line's `field`, and its 1-based `line` on a seam."""
    where: dict = {"field": field} if line is None else {"field": field, "line": line}
    said = (said or "").strip()
    if not said:
        if required and holding_bins(ctx, item_id, warehouse_id):
            raise _required(ctx, item_id, warehouse_id, where)
        return None
    try:
        row = find_bin(ctx, warehouse_id, said)
    except Refusal as exc:
        exc.data.update(where)
        raise
    if into and not row["active"]:
        raise Refusal(f"Bin {row['code']} is not active, so goods cannot go into it.", "bin_inactive",
                      bin=row["code"], **where)
    found = bin_quantities(ctx, item_id, warehouse_id)
    held = next(p["qty"] for p in found["bins"] if p["bin"] == row["id"])
    return LineBin(row["id"], row["code"], held, [tuple(r) for r in found["read_set"]])


def _required(ctx: Ctx, item_id: str, warehouse_id: str, where: dict, *, outside: Decimal | None = None,
              way: str | None = None) -> Refusal:
    """The `bin_required` refusal, naming the bins that hold the item. With `outside`, the unassigned rest a
    movement that names no bin may take, which was too little; `way` is the way out (by default a pick list, or a
    move out of the bin)."""
    item = s.company_item(ctx, item_id)
    found = bin_quantities(ctx, item_id, warehouse_id)
    held = [p for p in found["bins"] if p["qty"] > 0]
    places = ", ".join(f"{p['code']} ({s.qty_text(p['qty'])} {item['unit']})" for p in held)
    data = {"item": item["name"], "warehouse": found["warehouse"]["name"], "bins": [p["code"] for p in held]}
    if outside is None:
        return Refusal(f"{item['name']} is kept in bins of {found['warehouse']['name']}: {places}. Name the bin on "
                       "the line.", "bin_required", **data, **where)
    word = "bin" if len(held) == 1 else "bins"
    way = way or "Deliver it with a pick list, or move it out of the bin first."
    return Refusal(f"{item['name']} in {found['warehouse']['name']} is in {word} {places}; only "
                   f"{s.qty_text(outside)} {item['unit']} are outside a bin. {way}", "bin_required", **data,
                   outside=s.qty_text(outside), **where)


RETURN_WAY = "Name the bin the goods leave from."


def check_outside(ctx: Ctx, item_id: str, warehouse_id: str, qty: Decimal, where: dict, *,
                  written: bool) -> list[tuple[str, str]]:
    """A return out that names no bin takes stock outside bins, the head less the bins, when that covers it; while
    bins of the warehouse hold the item and it does not, it is refused as `bin_required`, naming the bins and the
    way: name the bin. Before the return's entry is written, the quantity must fit in that rest. After it is
    written (`written`), the entry has already taken the quantity from the head, so the bins must hold no more than
    the head: the rest before was what is outside now plus the quantity. Gives the rows the figures came from,
    for the card's read set; none where no bin holds the item."""
    found = bin_quantities(ctx, item_id, warehouse_id)
    if sum((p["qty"] for p in found["bins"]), ZERO) <= 0:
        return []
    outside = found["unassigned"]["qty"] + (qty if written else ZERO)
    if qty > outside:
        raise _required(ctx, item_id, warehouse_id, where, outside=max(outside, ZERO), way=RETURN_WAY)
    return [tuple(r) for r in found["read_set"]]


def receipt_bin(ctx: Ctx, entry_id: str, item_id: str, warehouse_id: str, qty: Decimal,
                where: dict) -> LineBin | None:
    """The bin a return out that names no bin leaves: the bin its own receipt entry put the goods into, the one
    stored fact about where these goods went. Its goods leave that bin when it still holds the return's quantity;
    when it holds less, the return is refused as `bin_required`, naming that bin and the way: name the bin. None
    where the receipt entry has no row (put away outside bins, or before entries had rows): the return then takes
    the stock outside bins, as before. A receipt entry with rows in two bins (none is written today) names no one
    bin, so the return is refused the same way, naming the bins that hold the item."""
    parts = s.entry_bin_parts(ctx, entry_id)
    if not parts:
        return None
    if len(parts) > 1:
        raise _required(ctx, item_id, warehouse_id, where)
    found = bin_quantities(ctx, item_id, warehouse_id)
    held = next((p["qty"] for p in found["bins"] if p["bin"] == parts[0]["bin"]), ZERO)
    if qty > held:
        item, code = s.company_item(ctx, item_id), parts[0]["code"]
        raise Refusal(f"The receipt put {item['name']} into bin {code}, which now holds {s.qty_text(held)} "
                      f"{item['unit']}; this return takes {s.qty_text(qty)}. {RETURN_WAY}", "bin_required",
                      item=item["name"], warehouse=found["warehouse"]["name"], bins=[code], **where)
    return LineBin(parts[0]["bin"], parts[0]["code"], held, [tuple(r) for r in found["read_set"]])


def check_taken(ctx: Ctx, item_id: str, warehouse_id: str, lb: LineBin | None, qty: Decimal) -> None:
    """Refuse taking more out of the named bin than it holds, in the bin move's own words, before anything is
    written."""
    if lb is not None:
        preview_bin_move(ctx, item_id, warehouse_id, lb.bin_id, None, qty, out=True)


def follow(ctx: Ctx, item_id: str, warehouse_id: str, lb: LineBin | None, moved: Decimal,
           entries: list[str]) -> None:
    """Move the named bin's quantity with the line's entries, in the same commit and after they are written:
    `moved` above zero came in, and goes from the unassigned stock into the bin; below zero it went out of the bin.
    One bin move for each of the line's entries (a line of several lots or serials has one entry each), of that
    entry's whole quantity and naming it, so each entry gets its row for the bin."""
    if lb is None or moved == 0:
        return
    written = ctx.extra.get("stock_entries_written", {})
    parts = [(eid, written[eid]["qty"]) for eid in entries]
    if sum((qty for _, qty in parts), ZERO) != abs(moved):
        raise ValueError("a line's entries carry the quantity its bin moves")
    for eid, qty in parts:
        if moved > 0:
            move_bin_stock(ctx, item_id, warehouse_id, None, lb.bin_id, qty, entry=eid)
        else:
            move_bin_stock(ctx, item_id, warehouse_id, lb.bin_id, None, qty, out=True, entry=eid)


def at_bin(label: str, lb: LineBin | None) -> str:
    """A card label with the line's bin: "Gizmo @ B-01"."""
    return label if lb is None else f"{label} @ {lb.code}"
