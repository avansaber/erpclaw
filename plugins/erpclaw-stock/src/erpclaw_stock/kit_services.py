"""The consume and receive-at-value pairs, and the reversal of what they wrote: services another plugin calls inside
one of its own transactions, for a document that turns goods into other goods (a kit built from its components).

`consume` issues goods at their book cost (FIFO or moving average, through the issue path) and returns only the
inventory credit: the caller posts its own debit, never a cost of goods sold. `receive_at_value` receives goods at
an exact total value the caller gives, with no rate and no rounding of the total, and returns only the inventory
debit. Both write the stock rows, return the inventory lines and register the pre-commit comparison, so the
caller's single posting must carry exactly those lines. Lines carry lot, serial, unit and bin: a unit converts as
receipts convert, a named bin is lowered (consume) or filled (receive) in the same commit, through the bin move, so
the bins never hold more than the warehouse; the calling plugin declares the bin move among its uses.

`reverse_consumed` reverses one voucher's consume and receive-at-value entries at their own values, inventory lines
only, while they are still the latest movements of their items, and registers the comparison on the mirror's exact
nets: the caller reverses its own posting (`ledger.reverse`) in the same commit. Each mirror undoes its original's
move in its own bins in that commit, as every stock reversal does (`mirror_entry`): goods a receipt put into a bin
leave it, goods a consume took from a bin go back into it; its preview binds those bins' rows. Its preview plans
the vouchers the same commit reverses first (`reversed_first`) before this one, so its checks see the stock and the
bins as their mirrors leave them, and its card rows speak for all of them: one row for each item, bin and direction.
Each write has a preview twin that runs every check and writes nothing.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import MoneyError, to_amount

from . import CardRow, Cost, LedgerLine, Mirror, Net, Omitting, Voucher
from . import lots as lotmod
from . import serials
from . import service as s
from .bin_rule import LineBin, at_bin, check_taken, follow, line_bin
from .pass_through import refuse_unfilled

ZERO = Decimal(0)
CONSUME_WAY = "Name the bin the goods leave from."


# ---------------------------------------------------------------- the models

class ConsumeLineIn(ServiceModel):
    item: str
    warehouse: str
    qty: str
    lot: str | None = None
    serial: str | None = None
    unit: str | None = None
    bin: str | None = None


class ConsumeIn(ServiceModel):
    voucher_type: str
    voucher: str
    posting_date: date
    lines: list[ConsumeLineIn] = Field(min_length=1, max_length=20)


class PreviewConsumeOut(Omitting):
    lines: list[Cost]
    ledger_lines: list[LedgerLine]
    read_set: list[list[str]]


class ConsumeOut(Omitting):
    lines: list[Cost]
    ledger_lines: list[LedgerLine]
    entry_ids: list[str]


class AtValueLineIn(ServiceModel):
    item: str
    warehouse: str
    qty: str
    value: str
    lot: str | None = None
    serial: str | None = None
    expiry: date | None = None
    unit: str | None = None
    bin: str | None = None


class AtValueIn(ServiceModel):
    voucher_type: str
    voucher: str
    posting_date: date
    line: AtValueLineIn


class AtValueLineOut(Omitting):
    warehouse: str
    name: str
    value: str
    currency: str
    card_rows: list[CardRow] | None = None


class PreviewAtValueOut(Omitting):
    line: AtValueLineOut
    ledger_lines: list[LedgerLine]
    read_set: list[list[str]]
    warnings: list[str] | None = None


class AtValueOut(Omitting):
    line: AtValueLineOut
    line_no: int
    ledger_lines: list[LedgerLine]
    entry_ids: list[str]
    warnings: list[str] | None = None


class PreviewReverseConsumedIn(ServiceModel):
    original: Voucher
    reversal_date: date
    reversed_first: list[Voucher] = Field(default_factory=list, description=(
        "Vouchers the same commit reverses before this one, newest first: their movements after it do not count as "
        "later movements, the checks see the stock and the bins as their reversals leave them, and the card rows "
        "speak for their reversals and this one together."))


class ReverseConsumedIn(ServiceModel):
    original: Voucher
    reversal_date: date
    reversal: Voucher


class PreviewReverseConsumedOut(Omitting):
    mirror_entries: list[Mirror]
    contribution: list[Net]
    read_set: list[list[str]]
    card_rows: list[CardRow] | None = None


class ReverseConsumedOut(ServiceModel):
    contribution: list[Net]
    entry_ids: list[str]


def _rows(read_set) -> list[list[str]]:
    return [list(r) for r in sorted(set(tuple(r) for r in read_set))]


def _bin_row(ctx: Ctx, item_id: str, place: LineBin, after: Decimal, words: str) -> dict:
    """The card row of a line's bin: what goes in or out, and what the bin holds after."""
    item = s.company_item(ctx, item_id)
    held = s.qty_text(after)
    return {"label": at_bin(item["name"], place), "value": f"{words} bin {place.code}, {held} {item['unit']} there "
            "after", "figures": [{"text": held, "kind": "quantity"}]}


# ---------------------------------------------------------------- consume

def _stock_qty(ctx: Ctx, item_id: str, qty: str, unit: str | None) -> tuple[Decimal, str | None, Decimal | None]:
    """The line's quantity in stock units, converted from its unit as receipts convert it: (stock quantity, the
    unit named, the quantity in that unit), the last two None with no unit."""
    said = s.parse_qty(qty)
    converted = lotmod.convert_quantity(ctx, s.company_item(ctx, item_id), qty, unit)
    if converted is None:
        return said, None, None
    return converted.stock_quantity, unit.strip(), said


def _consume_plan(ctx: Ctx, inp: ConsumeIn, *, lock: bool, first_line: int = 1):
    """The consume's moves, each line's bin and unit, and the rows read: every check of the issue path (the item,
    the warehouse, the quantity, the date, short stock, the free figure, the lot, the serial, the bins), in the
    issue's own words. A named bin is the line's `from_bins` part, and must hold the quantity."""
    values, places, units = [], [], []
    rows: set[tuple[str, str]] = set()
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), (), line=n)
        s.stock_item(ctx, ln.item)
        s.warehouse(ctx, ln.warehouse)
        qty, unit, unit_qty = _stock_qty(ctx, ln.item, ln.qty, ln.unit)
        s.head(ctx, ln.item, ln.warehouse, lock=lock)  # the head first, so the bins read cannot move under it
        place = line_bin(ctx, ln.item, ln.warehouse, ln.bin, required=False, into=False, field="bin", line=n)
        if place is not None:
            check_taken(ctx, ln.item, ln.warehouse, place, qty)
            rows.update(place.read_set)
        values.append({"item": ln.item, "warehouse": ln.warehouse, "qty": s.qty_text(qty), "lot": ln.lot,
                       "serial": ln.serial, "from_bins": s.qty_text(qty) if place is not None else None})
        places.append(place)
        units.append((unit, unit_qty, qty))
    moves = s._issue_moves(ctx, values, inp.posting_date, lock=lock, first_line=first_line, reserved=True,
                           outside_bins=True, way=CONSUME_WAY)
    for n, (unit, unit_qty, qty) in enumerate(units, first_line):
        own = [mv for mv in moves if mv.line_no == n]
        if unit is not None and len(own) == 1:  # one move carries the line's unit; split lots keep stock units
            own[0].unit, own[0].unit_qty = unit, unit_qty
    pairs = list({id(mv.pair): mv.pair for mv in moves}.values())
    rows.update(("stock_head", p.head["id"]) for p in pairs if p.head is not None)
    rows.update(s._issue_reservation_rows(ctx, pairs))
    return values, places, units, moves, pairs, rows


def _consumed_lines(ctx: Ctx, moves, values, places, units, first_line: int) -> list[dict]:
    out = s._issue_costs(ctx, moves, values, first_line)
    for line, (unit, unit_qty, qty), place, value in zip(out, units, places, values):
        rows = list(line.get("card_rows", []))
        if unit is not None:
            item = s.company_item(ctx, value["item"])
            rows.append(lotmod.unit_card_row(s.qty_text(unit_qty), unit, s.qty_text(qty), item.get("unit") or "unit"))
        if place is not None:
            rows.append(_bin_row(ctx, value["item"], place, place.qty - qty, f"{s.qty_text(qty)} out of"))
        if rows:
            line["card_rows"] = rows
    return out


def preview_consume(ctx: Ctx, inp: ConsumeIn) -> dict:
    values, places, units, moves, _, rows = _consume_plan(ctx, inp, lock=False)
    return {"lines": _consumed_lines(ctx, moves, values, places, units, 1),
            "ledger_lines": s.ledger_lines(ctx, moves, inventory_only=True), "read_set": _rows(rows)}


def consume(ctx: Ctx, inp: ConsumeIn) -> dict:
    s.authorize(ctx, None, "consume")
    first = s.next_line(ctx, inp.voucher_type, inp.voucher)
    values, places, units, moves, pairs, rows = _consume_plan(ctx, inp, lock=True, first_line=first)
    s.check_fresh(ctx, pairs, sorted(r for r in rows if r[0] != "stock_head"))
    out = s.ledger_lines(ctx, moves, inventory_only=True)
    ids = [s._entry_id(ctx, mv, inp.posting_date, inp.voucher_type, inp.voucher) for mv in moves]
    by_line: dict[int, list[str]] = {}
    for mv, eid in zip(moves, ids):
        by_line.setdefault(mv.line_no, []).append(eid)
    for n, (value, place, (_, _, qty)) in enumerate(zip(values, places, units), first):
        # the named bin goes down with the line's entries (one each for a line of several lots)
        follow(ctx, value["item"], value["warehouse"], place, -qty, by_line.get(n, []))
    s.contribute(ctx, ("voucher", inp.voucher_type, inp.voucher), s.lines_net(out))
    return {"lines": _consumed_lines(ctx, moves, values, places, units, first), "ledger_lines": out,
            "entry_ids": ids}


# ---------------------------------------------------------------- receive at value

def _total(ctx: Ctx, raw: str) -> Decimal:
    """The total value as exact text at the books currency's scale, zero or more: never a rate, never rounded."""
    try:
        return to_amount(raw, ctx.currency)
    except MoneyError:
        raise Refusal(f"The value {raw} is not an amount in {ctx.currency}.", "bad_amount", field="value",
                      value=raw) from None


def _at_value_plan(ctx: Ctx, inp: AtValueIn, *, lock: bool, line_no: int = 1):
    """The receipt's moves at the given total, its bin and the rows read: the item, the warehouse, the quantity and
    its unit, the value, the date, the lot and the serials, in the receipt's own words."""
    ln = inp.line
    refuse_unfilled(ln.model_dump(), ())
    item = s.company_item(ctx, ln.item)
    s.stock_item(ctx, ln.item)
    s.warehouse(ctx, ln.warehouse)
    qty, unit, unit_qty = _stock_qty(ctx, ln.item, ln.qty, ln.unit)
    value = _total(ctx, ln.value)
    p = s._pair(ctx, {}, ln.item, ln.warehouse, inp.posting_date, lock=lock)
    if p.item["method"] == "fifo" and p.freight_check is not None:  # goods made of parts with freight never join
        own = p.freight_check
        p.freight_check = lambda: own() or s.voucher_used_freight(ctx, inp.voucher_type, inp.voucher)
    place = line_bin(ctx, ln.item, ln.warehouse, ln.bin, required=False, into=True, field="bin")
    marks = lotmod.item_marks(ctx, ln.item)
    lot = lotmod.resolve_receipt_lot(ctx, ln.item, item["name"], marks, ln.lot, ln.expiry, inp.posting_date,
                                     take_number=lock)
    lot_number = lot.number
    if not lock and lot.filled_number is not None and lot.lot_id is None:
        lot_number = lot.filled_number
    got = serials.receipt_numbers(ctx, ln.item, item["name"], qty, serial=ln.serial, seen=set(), create=lock,
                                  is_tracked=p.serial_tracked)
    if got.numbers:
        moves = s._serial_receipt_moves(ctx, p, got, value, line_no, lot_id=lot.lot_id, lot_number=lot_number,
                                        lot_expiry=lot.expiry, warning=lot.warning)
    else:
        mv = s.Move(p, "in", qty, value, line_no, layer=p.item["method"] == "fifo", lot_id=lot.lot_id,
                    lot_number=lot_number, lot_expiry=lot.expiry, unit=unit, unit_qty=unit_qty, warning=lot.warning)
        if mv.layer:
            mv.merge_into = s._merge_target(p, qty, value, lot.lot_id)
        s._apply(p, mv)
        moves = [mv]
    rows = {("stock_head", p.head["id"])} if p.head is not None else set()
    if place is not None:
        rows.update(place.read_set)
    return moves, p, place, qty, rows


def _received(ctx: Ctx, inp: AtValueIn, moves, place: LineBin | None, qty: Decimal) -> dict:
    [line] = s._receive_lines(ctx, moves)
    if place is not None:
        line["card_rows"] = [*line.get("card_rows", []),
                             _bin_row(ctx, inp.line.item, place, place.qty + qty, f"{s.qty_text(qty)} put away into")]
    return line


def _warnings(out: dict, moves) -> dict:
    said = [mv.warning for mv in moves if mv.warning]
    if said:
        out["warnings"] = said
    return out


def preview_receive_at_value(ctx: Ctx, inp: AtValueIn) -> dict:
    moves, _, place, qty, rows = _at_value_plan(ctx, inp, lock=False)
    return _warnings({"line": _received(ctx, inp, moves, place, qty),
                      "ledger_lines": s.ledger_lines(ctx, moves, inventory_only=True), "read_set": _rows(rows)}, moves)


def receive_at_value(ctx: Ctx, inp: AtValueIn) -> dict:
    s.authorize(ctx, None, "receive_at_value")
    line_no = s.next_line(ctx, inp.voucher_type, inp.voucher)
    moves, p, place, qty, rows = _at_value_plan(ctx, inp, lock=True, line_no=line_no)
    s.check_fresh(ctx, [p], sorted(r for r in rows if r[0] != "stock_head"))
    out = s.ledger_lines(ctx, moves, inventory_only=True)
    ids = [s._entry_id(ctx, mv, inp.posting_date, inp.voucher_type, inp.voucher) for mv in moves]
    follow(ctx, inp.line.item, inp.line.warehouse, place, qty, ids)  # put away into the named bin, after its entries
    s.contribute(ctx, ("voucher", inp.voucher_type, inp.voucher), s.lines_net(out))
    return _warnings({"line": _received(ctx, inp, moves, place, qty), "line_no": line_no, "ledger_lines": out,
                      "entry_ids": ids}, moves)


# ---------------------------------------------------------------- the reversal of a consume and its receipt

def _reverse_plan(ctx: Ctx, original: Voucher, reversal_date: date, *, lock: bool,
                  reversed_first: list[Voucher] | None = None, state: dict | None = None):
    """The mirror of every entry of the voucher, newest first per item: refused once another movement of an item
    followed them (`not_latest`), or when they were reversed already. Movements that leave the stock as it was do
    not count: an entry and its reversal both after them, and those of the vouchers the same commit reverses first
    (`reversed_first`), so the parts of one document reverse newest first. `state` carries the stock and the bins
    from the plans of those vouchers into this one."""
    first = tuple((v.voucher_type, v.voucher) for v in reversed_first or [])
    try:
        return s._reverse_moves(ctx, original.voucher_type, original.voucher, reversal_date, lock=lock,
                                reversed_first=first, state=state)
    except Refusal as refused:
        if refused.code != "not_latest":
            raise
        data = {k: v for k, v in refused.data.items() if k in ("item", "warehouse")}
        raise Refusal("Stock has moved since this document, so it cannot be reversed.", "not_latest",
                      **data) from None


def _nets(ctx: Ctx, moves) -> list[dict]:
    """The mirror's exact nets on the inventory accounts: a consume gives its value back, a receipt takes its value
    out. No cost of goods sold: neither side ever posted one."""
    net: dict[str, Decimal] = {}
    for mv in moves:
        if mv.value:
            net[mv.pair.account] = net.get(mv.pair.account, ZERO) + (mv.value if mv.direction == "in" else -mv.value)
    return [{"account": a, "net": s.money_text(v, ctx.currency), "currency": ctx.currency}
            for a, v in net.items() if v != 0]


def preview_reverse_consumed(ctx: Ctx, inp: PreviewReverseConsumedIn) -> dict:
    # the vouchers the same commit reverses first are planned first, in that order, so this one's checks see the
    # stock and the bins as their mirrors leave them, as the commit will
    state: dict = {}
    before: list = []
    for n, voucher in enumerate(inp.reversed_first):
        before += _reverse_plan(ctx, voucher, inp.reversal_date, lock=False, reversed_first=inp.reversed_first[:n],
                                state=state)
    moves = _reverse_plan(ctx, inp.original, inp.reversal_date, lock=False, reversed_first=inp.reversed_first,
                          state=state)
    combined = before + moves
    rows = {("stock_head", mv.pair.head["id"]) for mv in combined}
    rows.update(s.reversal_bin_rows(ctx, combined))
    out: dict = {"mirror_entries": [s._mirror_entry(mv, ctx) for mv in moves], "contribution": _nets(ctx, moves),
                 "read_set": _rows(rows)}
    # the card rows speak for every reversal of the commit up to this one: one row for each item, bin and
    # direction, with what all of their mirrors move there
    said = [{"label": "Bins", "value": words} for words in s.bins_words(ctx, combined)]
    if said:
        out["card_rows"] = said
    return out


def reverse_consumed(ctx: Ctx, inp: ReverseConsumedIn) -> dict:
    s.authorize(ctx, None, "reverse_consumed")
    moves = _reverse_plan(ctx, inp.original, inp.reversal_date, lock=True)
    s.check_fresh(ctx, list({id(mv.pair): mv.pair for mv in moves}.values()))
    nets = _nets(ctx, moves)
    # each mirror undoes its original's move in its own bins, as every stock reversal does: finished goods leave
    # the bin their receipt filled, consumed goods go back into the bin they left
    ids = [s.mirror_entry(ctx, mv, inp.reversal_date, inp.reversal.voucher_type, inp.reversal.voucher)
           for mv in moves]
    s.contribute(ctx, ("reversal", inp.original.voucher_type, inp.original.voucher, inp.reversal.voucher_type,
                       inp.reversal.voucher), {n["account"]: Decimal(n["net"]) for n in nets})
    return {"contribution": nets, "entry_ids": ids}


SERVICES = [
    Service("consume", "write", ConsumeIn, ConsumeOut, consume),
    Service("preview_consume", "read", ConsumeIn, PreviewConsumeOut, preview_consume),
    Service("receive_at_value", "write", AtValueIn, AtValueOut, receive_at_value),
    Service("preview_receive_at_value", "read", AtValueIn, PreviewAtValueOut, preview_receive_at_value),
    Service("reverse_consumed", "write", ReverseConsumedIn, ReverseConsumedOut, reverse_consumed),
    Service("preview_reverse_consumed", "read", PreviewReverseConsumedIn, PreviewReverseConsumedOut,
            preview_reverse_consumed),
]
