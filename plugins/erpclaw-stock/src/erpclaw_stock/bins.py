"""Bins: the named places inside a warehouse, and how much of each item each place holds.

The head of an item in a warehouse stays the one row with a value. A bin holds a quantity only: its value is read
pro rata from the head's value by quantity and never stored. What no bin holds is the unassigned rest, the head
less the bins, computed on read and shown on its own line so nothing hides; it stays pickable by warehouse until
every unit sits in a bin. A move between two places of one warehouse posts nothing and changes neither the head
nor the warehouse total; a move out, with no target, lowers a bin for goods a delivery issued from it. A move that
names the stock entry whose goods it puts away or takes out records that entry's bin (the entry-bin rows), so a
reversal can undo the entry's own move in its own bin.

Other plugins reach all of it through the declared services at the end; every check lives here once.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.core_contracts import say
from erpclaw_core.money import canonical, share_of
from erpclaw_core.previews import PreviewBase
from erpclaw_core.text import same_text

from . import service as s
from . import tables as t

ZERO = Decimal(0)
UNASSIGNED = "unassigned"
CODE_MAX = 40


def _bins(ctx: Ctx, warehouse_id: str) -> list[dict]:
    """The warehouse's bins, by code."""
    rows = ctx.conn.execute(select(t.bin).where(t.bin.c.company_id == ctx.company_id,
                                                t.bin.c.warehouse_id == warehouse_id)).mappings()
    return sorted((dict(r) for r in rows), key=lambda r: r["code"])


def _code(code: str | None) -> str:
    said = (code or "").strip()
    if not said:
        raise Refusal("Give the bin's code.", "bin_code_missing", field="code")
    if len(said) > CODE_MAX:
        raise Refusal(f"A bin code has at most {CODE_MAX} characters; {said} has {len(said)}.", "bin_code_long",
                      field="code")
    return said


def reserved_code(said: str, field: str = "code") -> None:
    """Refuse the word for stock in no bin as a code a bin field would read."""
    if same_text(said, UNASSIGNED):
        raise Refusal(f"{UNASSIGNED} is the word for stock in no bin. Choose another code.", "bin_code_reserved",
                      field=field)


def bin_barcodes(ctx: Ctx, warehouse_id: str) -> list[dict]:
    """The barcodes of the warehouse's bins, by code: each code with its bin's id and code."""
    rows = ctx.conn.execute(select(t.barcode.c.code, t.barcode.c.created_at, t.bin.c.id,
                                   t.bin.c.code.label("bin_code")).join(
        t.bin, (t.bin.c.company_id == t.barcode.c.company_id) & (t.bin.c.id == t.barcode.c.bin_id)).where(
        t.barcode.c.company_id == ctx.company_id, t.bin.c.warehouse_id == warehouse_id)).mappings()
    return sorted((dict(r) for r in rows), key=lambda r: r["code"])


def _by_barcode(ctx: Ctx, rows: list[dict], said: str) -> list[dict]:
    """The bin among `rows` whose barcode is this code exactly; a barcode of a bin elsewhere names none of them."""
    bin_id = ctx.conn.execute(select(t.barcode.c.bin_id).where(
        t.barcode.c.company_id == ctx.company_id, t.barcode.c.code == said)).scalar_one_or_none()
    return [r for r in rows if bin_id is not None and r["id"] == bin_id]


def _match_bin(ctx: Ctx, rows: list[dict], said: str) -> list[dict]:
    """The bins of one warehouse a said code names, in the one match order every bin field reads: the stored code
    exactly, else the codes that are the same text but for case and spacing, else the bin whose barcode is this
    code exactly. One bin is a match; none or several name no bin."""
    hit = [r for r in rows if r["code"] == said] or [r for r in rows if same_text(r["code"], said)]
    if not hit:
        hit = _by_barcode(ctx, rows, said)
    return hit


def find_bin(ctx: Ctx, warehouse_id: str, code: str) -> dict:
    """The warehouse's bin with this code: the stored code exactly, else the one code that is the same text but for
    case and spacing, else the bin of the warehouse whose barcode is this code exactly. None is refused as
    bin_unknown, naming the warehouse's codes."""
    wh = s.warehouse(ctx, warehouse_id)
    said = _code(code)
    rows = _bins(ctx, warehouse_id)
    hit = _match_bin(ctx, rows, said)
    if len(hit) == 1:
        return {**hit[0], "warehouse_name": wh["name"]}
    codes = [r["code"] for r in rows]
    known = f" Its bins are {', '.join(codes)}." if codes else " It has no bins yet."
    raise Refusal(f"{wh['name']} has no bin {said}.{known}", "bin_unknown", options=codes, bin=said,
                  warehouse=wh["name"])


def _label_code(ctx: Ctx, rows: list[dict], found: dict, barcodes: list[str]) -> str:
    """The code a label of this bin prints: the first of its barcodes, first added first, that the bin lookup
    reads back to this same bin, else the bin's own code. A barcode the lookup reads to another bin, or cannot
    read at all, is skipped, so a scan of the label in a bin field finds the bin it was printed for."""
    for code in barcodes:
        hit = _match_bin(ctx, rows, code)
        if len(hit) == 1 and hit[0]["id"] == found["id"]:
            return code
    return found["code"]


def warehouse_bins(ctx: Ctx, warehouse_id: str) -> dict:
    """Every bin of a warehouse, by code, each with its barcodes first added first and the code its label prints.
    An unknown warehouse is refused as the other bin reads refuse it."""
    wh = s.warehouse(ctx, warehouse_id)
    rows = _bins(ctx, warehouse_id)
    by_bin: dict[str, list[dict]] = {}
    for row in bin_barcodes(ctx, warehouse_id):
        by_bin.setdefault(row["id"], []).append(row)
    bins = []
    for found in rows:
        codes = [r["code"] for r in sorted(by_bin.get(found["id"], []), key=lambda r: (r["created_at"], r["code"]))]
        bins.append({"bin": found["id"], "code": found["code"], "kind": found["kind"], "active": found["active"],
                     "barcodes": codes, "label_code": _label_code(ctx, rows, found, codes)})
    return {"warehouse": wh["id"], "warehouse_name": wh["name"], "bins": bins}


def _bin(ctx: Ctx, warehouse_id: str, bin_id: str) -> dict:
    row = ctx.conn.execute(select(t.bin).where(t.bin.c.company_id == ctx.company_id,
                                               t.bin.c.id == bin_id)).mappings().first()
    if row is None or row["warehouse_id"] != warehouse_id:
        raise Refusal("That bin is not a bin of this warehouse.", "bin_unknown", bin=bin_id)
    return dict(row)


def bin_quantities(ctx: Ctx, item_id: str, warehouse_id: str) -> dict:
    """Each bin's quantity of one item in one warehouse, and the unassigned rest: the head from the stock heads less
    the bins. Each place's value is its pro rata share of the head's value by quantity, the shares adding up to the
    head's value. The read set holds the head, every bin of the warehouse and every bin row of the item, so a card
    built on these figures goes stale when any of them moves."""
    wh = s.warehouse(ctx, warehouse_id)
    s.stock_item(ctx, item_id)
    heads = s.stock_heads(ctx, item_id, warehouse_id)
    head = heads[0] if heads else None
    on_hand, value = (head["qty"], head["value"]) if head is not None else (ZERO, ZERO)
    bins = _bins(ctx, warehouse_id)
    held = {r["bin_id"]: dict(r) for r in ctx.conn.execute(select(t.bin_stock).where(
        t.bin_stock.c.company_id == ctx.company_id, t.bin_stock.c.item_id == item_id,
        t.bin_stock.c.bin_id.in_([b["id"] for b in bins]))).mappings()} if bins else {}
    places = [{"bin": b["id"], "code": b["code"], "active": b["active"],
               "qty": held[b["id"]]["qty"] if b["id"] in held else ZERO,
               "row": held[b["id"]]["id"] if b["id"] in held else None} for b in bins]
    rest = {"bin": None, "code": UNASSIGNED, "active": True, "row": None,
            "qty": on_hand - sum((p["qty"] for p in places), ZERO)}
    done, taken = ZERO, ZERO
    for place in [*places, rest]:
        done += place["qty"]
        place["value"] = share_of(value, done, on_hand, taken, ctx.currency) if on_hand > 0 else ZERO
        taken += place["value"]
    read_set = ([("stock_head", head["id"])] if head is not None else []) + [("stock_bin", b["id"]) for b in bins]
    read_set += [("stock_bin_stock", r["id"]) for r in held.values()]
    return {"warehouse": wh, "on_hand": on_hand, "value": value, "bins": places, "unassigned": rest,
            "read_set": read_set}


def preview_bin_move(ctx: Ctx, item_id: str, warehouse_id: str, from_bin: str | None, to_bin: str | None,
                     quantity: object, *, out: bool = False, lock: bool = False) -> dict:
    """Check one move without writing: from a bin or the unassigned stock (`from_bin` None) to a bin or the
    unassigned stock (`to_bin` None), or out of a bin with no target (`out`). The two places are two places of the
    one warehouse, the quantity is above zero and never above what the from-place holds, and the target bin is
    active. Gives each place before and after, the unchanged warehouse total and the read set."""
    qty = s.parse_qty(quantity, field="quantity")
    item = s.company_item(ctx, item_id)
    if lock:
        s.head(ctx, item_id, warehouse_id, lock=True)
    found = bin_quantities(ctx, item_id, warehouse_id)
    if out and (to_bin is not None or from_bin is None):
        raise Refusal("A move out names the bin it leaves and no target.", "bin_move_places")
    if not out and from_bin == to_bin:
        raise Refusal("A move names two different places of the warehouse.", "bin_move_places")
    places = {p["bin"]: p for p in found["bins"]}

    def place(bin_id: str | None) -> dict:
        if bin_id is None:
            return found["unassigned"]
        if bin_id not in places:
            _bin(ctx, warehouse_id, bin_id)
        return places[bin_id]

    source, target = place(from_bin), None if out else place(to_bin)
    if target is not None and not target["active"]:
        raise Refusal(f"Bin {target['code']} is not active, so goods cannot move into it.", "bin_inactive",
                      bin=target["code"])
    if qty > source["qty"]:
        have = s.qty_text(max(source["qty"], ZERO))
        raise Refusal(f"Only {have} {item['unit']} of {item['name']} are {_where(source)} in "
                      f"{found['warehouse']['name']}; {s.qty_text(qty)} were asked.", "bin_short",
                      item=item["name"], bin=source["code"], asked=s.qty_text(qty), have=have)
    moves = [(source, -qty)] + ([] if target is None else [(target, qty)])
    shown = [{"bin": p["bin"], "code": p["code"], "row": p["row"], "before": p["qty"], "after": p["qty"] + delta}
             for p, delta in moves]
    total = f"{s.qty_text(found['on_hand'])} {item['unit']}, value {canonical(found['value'], ctx.currency)} " \
            f"{ctx.currency}, unchanged"
    rows = [{"label": f"From {shown[0]['code']}", "value": f"{s.qty_text(shown[0]['after'])} {item['unit']} left"}]
    if target is not None:
        rows.append({"label": f"To {shown[1]['code']}",
                     "value": f"{s.qty_text(shown[1]['after'])} {item['unit']} after the move"})
    rows.append({"label": "Warehouse total", "value": total})
    return {"item": item, "warehouse": found["warehouse"], "quantity": qty, "from": shown[0],
            "to": shown[1] if target is not None else None, "on_hand": found["on_hand"], "value": found["value"],
            "read_set": found["read_set"], "card_rows": rows}


def _where(place: dict) -> str:
    return "unassigned" if place["bin"] is None else f"in bin {place['code']}"


def move_bin_stock(ctx: Ctx, item_id: str, warehouse_id: str, from_bin: str | None, to_bin: str | None,
                   quantity: object, *, out: bool = False, entry: str | None = None) -> dict:
    """Make the move the preview checked, inside the commit of an approved card that declares it, the head locked
    first and every row it read compared with the card's. Only the bin rows change: no ledger line, no entry, no
    change of the head. A bin row this commit changes counts as moved, so a second move in the same commit reads
    it as it now is. The commit's bins guard checks the pair before the commit ends. With `entry`, the stock entry
    of this commit whose goods the move puts into the bin or takes out of it: the move writes that entry's row for
    the bin (`bin_move`)."""
    s.authorize(ctx, None, "move_bin_stock")
    return bin_move(ctx, item_id, warehouse_id, from_bin, to_bin, quantity, out=out, entry=entry)


def _entry_fits(ctx: Ctx, item_id: str, warehouse_id: str, entry: str, plan: dict, out: bool) -> str:
    """The bin a named entry's row is for, once the entry is checked: written in this commit, of the move's item and
    warehouse, an `in` entry's goods going from the stock outside bins into a bin and an `out` entry's leaving a bin
    with no target, and its rows within its quantity. A caller that breaks one of these has a fault, so it is an
    error, not a refusal."""
    written = ctx.extra.get("stock_entries_written", {}).get(entry)
    if written is None:
        raise ValueError("a bin move names only an entry its own commit wrote")
    if (written["item"], written["warehouse"]) != (item_id, warehouse_id):
        raise ValueError("a bin move names an entry of its own item and warehouse")
    if written["direction"] == "in" and not out and plan["from"]["bin"] is None and plan["to"]["bin"] is not None:
        bin_id = plan["to"]["bin"]
    elif written["direction"] == "out" and out:
        bin_id = plan["from"]["bin"]
    else:
        raise ValueError("an in entry's goods go into a bin, and an out entry's leave one")
    eb = t.entry_bin
    rows = [(r["bin_id"], Decimal(r["qty"])) for r in ctx.conn.execute(select(eb.c.bin_id, eb.c.qty).where(
        eb.c.company_id == ctx.company_id, eb.c.entry_id == entry)).mappings()]
    if any(b == bin_id for b, _ in rows):
        raise ValueError("an entry has one row for each bin")
    if sum((q for _, q in rows), ZERO) + plan["quantity"] > written["qty"]:
        raise ValueError("an entry's rows stay within its quantity")
    return bin_id


def bin_move(ctx: Ctx, item_id: str, warehouse_id: str, from_bin: str | None, to_bin: str | None,
             quantity: object, *, out: bool = False, entry: str | None = None, trusted=None) -> dict:
    """The bin move itself, for a stock write that is already authorized: `move_bin_stock` after its own check, and
    a reversal that follows its entries' bins (with `trusted` where the reversal is a trusted write). With `entry`,
    the entry's row for the bin is written after the bin row, in the same commit."""
    plan = preview_bin_move(ctx, item_id, warehouse_id, from_bin, to_bin, quantity, out=out, lock=True)
    s.check_fresh(ctx, [], plan["read_set"], trusted=trusted)
    bin_id = _entry_fits(ctx, item_id, warehouse_id, entry, plan, out) if entry is not None else None
    moved = ctx.extra.setdefault("stock_heads_moved", set())
    for place in (plan["from"], plan["to"]):
        if place is None or place["bin"] is None:
            continue
        if place["row"] is None:
            place["row"] = new_id()
            ctx.conn.execute(t.bin_stock.insert().values(id=place["row"], company_id=ctx.company_id,
                                                         bin_id=place["bin"], item_id=item_id,
                                                         qty=s.qty_text(place["after"])))
        else:
            ctx.conn.execute(t.bin_stock.update().where(t.bin_stock.c.company_id == ctx.company_id,
                                                        t.bin_stock.c.id == place["row"]).values(
                qty=s.qty_text(place["after"])))
        moved.add(("stock_bin_stock", place["row"]))
    into_bins = (plan["quantity"] if plan["to"] is not None and plan["to"]["bin"] is not None else ZERO) \
        - (plan["quantity"] if plan["from"]["bin"] is not None else ZERO)
    s.note_bin_move(ctx, item_id, warehouse_id, plan["on_hand"], into_bins)  # for the commit's bins guard
    if bin_id is not None:
        ctx.conn.execute(t.entry_bin.insert().values(id=new_id(), company_id=ctx.company_id, entry_id=entry,
                                                     bin_id=bin_id, qty=s.qty_text(plan["quantity"])))
    return plan


def _code_free(ctx: Ctx, wh: dict, rows: list[dict], code: str, but: str | None = None) -> None:
    """Refuse a code another bin of the warehouse has, or the barcode of another bin of the warehouse: a bin field
    reads bin codes before bin barcodes, so a scan of that bin's label would name this bin."""
    for row in rows:
        if row["id"] != but and same_text(row["code"], code):
            raise Refusal(f"{wh['name']} already has a bin {row['code']}.", "bin_exists", bin=row["code"],
                          warehouse=wh["name"])
    for row in bin_barcodes(ctx, wh["id"]):
        if row["id"] != but and same_text(row["code"], code):
            raise Refusal(f"{row['code']} is the barcode of bin {row['bin_code']} in {wh['name']}. Choose another "
                          "code.", "bin_exists", bin=row["bin_code"], warehouse=wh["name"])


def preview_make_bin(ctx: Ctx, warehouse_id: str, code: str, kind: str = "bin") -> dict:
    """Check a new bin without writing: the warehouse exists, the code is new in it and no bin's barcode there, the
    kind is one of the kinds."""
    wh = s.warehouse(ctx, warehouse_id)
    said = _code(code)
    if kind not in t.BIN_KINDS:
        raise Refusal(f"A bin's kind is one of {', '.join(t.BIN_KINDS)}.", "bin_kind", options=list(t.BIN_KINDS),
                      field="kind")
    rows = _bins(ctx, warehouse_id)
    _code_free(ctx, wh, rows, said)
    return {"warehouse": wh, "code": said, "kind": kind,
            "read_set": [("stock_warehouse", wh["id"])] + [("stock_bin", r["id"]) for r in rows]}


def make_bin(ctx: Ctx, warehouse_id: str, code: str, kind: str = "bin") -> dict:
    """Add the bin the preview checked, active and empty, inside an approved card's commit."""
    s.authorize(ctx, None, "make_bin")
    plan = preview_make_bin(ctx, warehouse_id, code, kind)
    s.check_fresh(ctx, [], plan["read_set"])
    plan["bin"] = new_id()
    ctx.conn.execute(t.bin.insert().values(id=plan["bin"], company_id=ctx.company_id, warehouse_id=warehouse_id,
                                           code=plan["code"], kind=kind, active=True, created_at=now()))
    return plan


def preview_change_bin(ctx: Ctx, warehouse_id: str, bin_id: str, code: str | None = None,
                       active: bool | None = None) -> dict:
    """Check a new code or a new active mark without writing: a new code is new in the warehouse and no other bin's
    barcode there, and a bin that holds stock cannot be made inactive."""
    wh = s.warehouse(ctx, warehouse_id)
    row = _bin(ctx, warehouse_id, bin_id)
    rows = _bins(ctx, warehouse_id)
    said = _code(code) if code is not None else None
    new_code = None
    if said is not None and said != row["code"]:
        _code_free(ctx, wh, rows, said, but=row["id"])
        new_code = said
    held = [dict(r) for r in ctx.conn.execute(select(t.bin_stock.c.id, t.bin_stock.c.qty, m.item.c.name).join(
        m.item, m.item.c.id == t.bin_stock.c.item_id).where(
        t.bin_stock.c.company_id == ctx.company_id, t.bin_stock.c.bin_id == bin_id)).mappings()]
    if active is False and row["active"]:
        stocked = [f"{s.qty_text(h['qty'])} {h['name']}" for h in held if h["qty"] > 0]
        if stocked:
            raise Refusal(f"Bin {row['code']} still holds {', '.join(stocked)}; move it out before making the bin "
                          "inactive.", "bin_holds_stock", bin=row["code"])
    new_active = active if active is not None and active != row["active"] else None
    if new_code is None and new_active is None:
        raise Refusal(say("change_missing"), "change_missing")
    return {"warehouse": wh, "bin": row, "code": new_code, "active": new_active,
            "read_set": [("stock_warehouse", wh["id"])] + [("stock_bin", r["id"]) for r in rows]
            + [("stock_bin_stock", h["id"]) for h in held]}


def change_bin(ctx: Ctx, warehouse_id: str, bin_id: str, code: str | None = None,
               active: bool | None = None) -> dict:
    """Give the bin the new code or active mark the preview checked, inside an approved card's commit."""
    s.authorize(ctx, None, "change_bin")
    plan = preview_change_bin(ctx, warehouse_id, bin_id, code, active)
    s.check_fresh(ctx, [], plan["read_set"])
    target = t.bin.update().where(t.bin.c.company_id == ctx.company_id, t.bin.c.id == bin_id)
    if plan["code"] is not None and plan["active"] is not None:
        ctx.conn.execute(target.values(code=plan["code"], active=plan["active"]))
    elif plan["code"] is not None:
        ctx.conn.execute(target.values(code=plan["code"]))
    else:
        ctx.conn.execute(target.values(active=plan["active"]))
    return plan


# ---------------------------------------------------------------- the declared services


def _rows(read_set) -> list[list[str]]:
    return [list(r) for r in read_set]


class FindBinIn(ServiceModel):
    warehouse: str
    code: str


class BinOut(ServiceModel):
    bin: str
    code: str
    kind: str
    active: bool
    warehouse: str
    warehouse_name: str


def find_bin_fn(ctx: Ctx, inp: FindBinIn) -> dict:
    row = find_bin(ctx, inp.warehouse, inp.code)
    return {"bin": row["id"], "code": row["code"], "kind": row["kind"], "active": row["active"],
            "warehouse": row["warehouse_id"], "warehouse_name": row["warehouse_name"]}


class BinQuantitiesIn(ServiceModel):
    item: str
    warehouse: str


class BinPlace(ServiceModel):
    bin: str | None
    code: str
    active: bool
    qty: str
    value: str
    currency: str


class BinQuantitiesOut(ServiceModel):
    warehouse: str
    warehouse_name: str
    on_hand: str
    value: str
    currency: str
    bins: list[BinPlace]
    unassigned_qty: str
    unassigned_value: str
    read_set: list[list[str]]


def bin_quantities_fn(ctx: Ctx, inp: BinQuantitiesIn) -> dict:
    found = bin_quantities(ctx, inp.item, inp.warehouse)
    cur = ctx.currency
    return {"warehouse": found["warehouse"]["id"], "warehouse_name": found["warehouse"]["name"],
            "on_hand": s.qty_text(found["on_hand"]), "value": canonical(found["value"], cur), "currency": cur,
            "bins": [{"bin": p["bin"], "code": p["code"], "active": p["active"], "qty": s.qty_text(p["qty"]),
                      "value": canonical(p["value"], cur), "currency": cur} for p in found["bins"]],
            "unassigned_qty": s.qty_text(found["unassigned"]["qty"]),
            "unassigned_value": canonical(found["unassigned"]["value"], cur), "read_set": _rows(found["read_set"])}


class BinMoveIn(ServiceModel):
    item: str
    warehouse: str
    from_bin: str | None = None
    to_bin: str | None = None
    quantity: str
    out: bool = False
    entry: str | None = None  # the stock entry of this commit whose goods the move puts away or takes out


class MovePlace(ServiceModel):
    bin: str | None
    code: str
    before: str
    after: str


class BinMoveOut(ServiceModel):
    item_name: str
    unit: str
    warehouse_name: str
    quantity: str
    from_place: MovePlace
    to_place: MovePlace | None
    on_hand: str
    value: str
    currency: str


class PreviewBinMoveOut(BinMoveOut, PreviewBase):
    """What the move would leave in each place, the unchanged warehouse total, the rows its card binds and the
    card's rows; no posting lines."""


def _place_out(place: dict | None) -> dict | None:
    if place is None:
        return None
    return {"bin": place["bin"], "code": place["code"], "before": s.qty_text(place["before"]),
            "after": s.qty_text(place["after"])}


def _move_out(ctx: Ctx, plan: dict) -> dict:
    return {"item_name": plan["item"]["name"], "unit": plan["item"]["unit"],
            "warehouse_name": plan["warehouse"]["name"], "quantity": s.qty_text(plan["quantity"]),
            "from_place": _place_out(plan["from"]), "to_place": _place_out(plan["to"]),
            "on_hand": s.qty_text(plan["on_hand"]), "value": canonical(plan["value"], ctx.currency),
            "currency": ctx.currency}


def preview_bin_move_fn(ctx: Ctx, inp: BinMoveIn) -> dict:
    plan = preview_bin_move(ctx, inp.item, inp.warehouse, inp.from_bin, inp.to_bin, inp.quantity, out=inp.out)
    return {**_move_out(ctx, plan), "read_set": _rows(plan["read_set"]), "card_rows": plan["card_rows"]}


def move_bin_stock_fn(ctx: Ctx, inp: BinMoveIn) -> dict:
    return _move_out(ctx, move_bin_stock(ctx, inp.item, inp.warehouse, inp.from_bin, inp.to_bin, inp.quantity,
                                         out=inp.out, entry=inp.entry))


class MakeBinIn(ServiceModel):
    warehouse: str
    code: str
    kind: str = "bin"


class MadeBin(ServiceModel):
    code: str
    kind: str
    warehouse: str
    warehouse_name: str


class PreviewMakeBinOut(MadeBin, PreviewBase):
    """The bin as it would be added, and the rows its card binds."""


class MakeBinOut(MadeBin):
    bin: str


def _made(plan: dict) -> dict:
    return {"code": plan["code"], "kind": plan["kind"], "warehouse": plan["warehouse"]["id"],
            "warehouse_name": plan["warehouse"]["name"]}


def preview_make_bin_fn(ctx: Ctx, inp: MakeBinIn) -> dict:
    plan = preview_make_bin(ctx, inp.warehouse, inp.code, inp.kind)
    return {**_made(plan), "read_set": _rows(plan["read_set"]),
            "card_rows": [{"label": "Bin", "value": f"{plan['code']} ({plan['kind']}) in {plan['warehouse']['name']}"}]}


def make_bin_fn(ctx: Ctx, inp: MakeBinIn) -> dict:
    plan = make_bin(ctx, inp.warehouse, inp.code, inp.kind)
    return {**_made(plan), "bin": plan["bin"]}


class ChangeBinIn(ServiceModel):
    warehouse: str
    bin: str
    code: str | None = None
    active: bool | None = None


class ChangedBin(ServiceModel):
    bin: str
    code: str
    new_code: str | None
    active: bool
    new_active: bool | None
    warehouse_name: str


class PreviewChangeBinOut(ChangedBin, PreviewBase):
    """The bin's code and active mark before and after, and the rows its card binds."""


def _changed(plan: dict) -> dict:
    return {"bin": plan["bin"]["id"], "code": plan["bin"]["code"], "new_code": plan["code"],
            "active": plan["bin"]["active"], "new_active": plan["active"],
            "warehouse_name": plan["warehouse"]["name"]}


def preview_change_bin_fn(ctx: Ctx, inp: ChangeBinIn) -> dict:
    plan = preview_change_bin(ctx, inp.warehouse, inp.bin, inp.code, inp.active)
    rows = [{"label": "Code", "value": f"{plan['bin']['code']} → {plan['code']}"}] if plan["code"] else []
    if plan["active"] is not None:
        rows.append({"label": "Active", "value": "no → yes" if plan["active"] else "yes → no"})
    return {**_changed(plan), "read_set": _rows(plan["read_set"]), "card_rows": rows}


def change_bin_fn(ctx: Ctx, inp: ChangeBinIn) -> dict:
    return _changed(change_bin(ctx, inp.warehouse, inp.bin, inp.code, inp.active))


class WarehouseBinsIn(ServiceModel):
    warehouse: str


class WarehouseBin(ServiceModel):
    bin: str
    code: str
    kind: str
    active: bool
    barcodes: list[str]
    label_code: str


class WarehouseBinsOut(ServiceModel):
    warehouse: str
    warehouse_name: str
    bins: list[WarehouseBin]


def warehouse_bins_fn(ctx: Ctx, inp: WarehouseBinsIn) -> dict:
    return warehouse_bins(ctx, inp.warehouse)


SERVICES = [
    Service("find_bin", "read", FindBinIn, BinOut, find_bin_fn),
    Service("bin_quantities", "read", BinQuantitiesIn, BinQuantitiesOut, bin_quantities_fn),
    Service("preview_bin_move", "read", BinMoveIn, PreviewBinMoveOut, preview_bin_move_fn),
    Service("move_bin_stock", "write", BinMoveIn, BinMoveOut, move_bin_stock_fn),
    Service("preview_make_bin", "read", MakeBinIn, PreviewMakeBinOut, preview_make_bin_fn),
    Service("make_bin", "write", MakeBinIn, MakeBinOut, make_bin_fn),
    Service("preview_change_bin", "read", ChangeBinIn, PreviewChangeBinOut, preview_change_bin_fn),
    Service("change_bin", "write", ChangeBinIn, ChangedBin, change_bin_fn),
    Service("warehouse_bins", "read", WarehouseBinsIn, WarehouseBinsOut, warehouse_bins_fn),
]
CONTRACTS: list = []
