"""The stock service: warehouses and stock items, every movement's rules, its valuation, its rows and the ledger lines
its owner posts. Other plugins reach it only through the stock contract's services (`__init__.py`); this module is
their implementation and the setup functions a company's stock starts from.

Every movement checks, in order, stopping at the first and writing nothing: the item is a stock item of the company
and the warehouse the company's; the quantity is an exact decimal, positive, of at most four places; the date is in an
open period, not after today and not before the pair's last movement (`check_date`); an issue never takes more than is
on hand; a return comes back against its issue, at most what is left to return; the method is one of the two; each
account named has its role.
The stock plugin never posts for another plugin's document: it returns the lines, and the document's owner posts them
in its single posting, which the pre-commit comparison checks before the commit ends.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from erpclaw_core import accounts, ledger, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.money import MINOR_UNITS, MoneyError, canonical, fmt_qty, quantize, to_amount, to_decimal

from . import tables as t
from .setup_names import warehouse_name
from .valuation import Group, _rounded, fifo_take, moving_average_cost, receipt_value, return_cost

from . import lots as lotmod
from . import serials

ZERO = Decimal(0)
ONE = Decimal(1)
QTY_PLACES = 4
POINTS_TO_CREDIT_NOTE = "a credit note (return_in)"


# ---------------------------------------------------------------- figures

def qty_text(qty: Decimal) -> str:
    return fmt_qty(qty)


def money_text(value: Decimal, currency: str) -> str:
    return canonical(quantize(value, currency), currency)


def smallest_unit(currency: str) -> str:
    """The currency's smallest unit in words: "0.01 USD", "1 JPY", "0.001 KWD"."""
    places = MINOR_UNITS.get(currency, 2)
    return f"{Decimal(1).scaleb(-places):f} {currency}"


QTY_DIGITS = 14  # whole digits a quantity may have: with its four places, well inside any Decimal context
QTY_TEXT = re.compile(r"^(0|[1-9][0-9]*)(?:\.([0-9]+))?$")


def parse_qty(value: object, field: str = "qty") -> Decimal:
    """An exact decimal written plainly (digits, an optional point and decimals), positive, of at most fourteen whole
    digits and four places; trailing zeros after the point are allowed. It is read from its text alone, so no
    Decimal context can round it. Anything else is refused with the field and the value: floats (never exact),
    exponents, separators, signs, NaN and infinity included."""
    shown = value if isinstance(value, str) else repr(value)

    def refuse(why: str) -> Refusal:
        return Refusal(f"The {field} {shown} {why}.", "bad_quantity", field=field, value=shown)

    if isinstance(value, bool) or isinstance(value, float):
        raise refuse("is not an exact quantity")
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise refuse("is not a number")
        text = format(value, "f")
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise refuse("is not an exact quantity")
    match = QTY_TEXT.match(text)
    if match is None:
        raise refuse("is not a plain positive number")
    whole, places = match.group(1), (match.group(2) or "").rstrip("0")
    if len(whole) > QTY_DIGITS:
        raise refuse(f"has more than {QTY_DIGITS} whole digits")
    if len(places) > QTY_PLACES:
        raise refuse(f"has more than {QTY_PLACES} decimal places")
    qty = Decimal(f"{whole}.{places}" if places else whole)
    if qty <= 0:
        raise refuse("must be more than zero")
    return qty


# ---------------------------------------------------------------- masters

def warehouse(ctx: Ctx, warehouse_id: str) -> dict:
    row = ctx.conn.execute(select(t.warehouse).where(t.warehouse.c.company_id == ctx.company_id,
                                                     t.warehouse.c.id == warehouse_id)).mappings().first()
    if row is None:
        raise Refusal(f"{ctx.company_name} has no such warehouse.", "not_company_warehouse", warehouse=warehouse_id)
    return dict(row)


def warehouses(ctx: Ctx) -> list[dict]:
    """The company's warehouses in the order they were made."""
    return [dict(r) for r in ctx.conn.execute(select(t.warehouse).where(
        t.warehouse.c.company_id == ctx.company_id).order_by(t.warehouse.c.position)).mappings()]


def stock_item(ctx: Ctx, item_id: str) -> dict:
    """The item as a stock item of this company, its method checked."""
    row = ctx.conn.execute(select(t.stock_item).where(t.stock_item.c.company_id == ctx.company_id,
                                                      t.stock_item.c.item_id == item_id)).mappings().first()
    if row is None:
        raise Refusal(f"That item is not kept in stock by {ctx.company_name}.", "not_stock_item", item=item_id)
    if row["method"] not in t.METHODS:  # the table's check holds; a restored or edited row is refused, never defaulted
        raise Refusal(f"The item's valuation method '{row['method']}' is not one of {', '.join(t.METHODS)}.",
                      "bad_valuation_method", item=item_id)
    return dict(row)


def _inventory_account_row(ctx: Ctx, account_id: str, name: str) -> dict:
    row = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                                   m.account.c.id == account_id)).mappings().first()
    if row is None or row["account_type"] != "stock" or row["is_group"]:
        raise Refusal(f"The warehouse {name}'s account is not an inventory account of {ctx.company_name}.",
                      "not_inventory_account", account=account_id)
    if row["frozen"]:
        raise Refusal(f"{row['number']} {row['name']} is frozen.", "frozen_account")
    return dict(row)


def _check_inventory_account(ctx: Ctx, account_id: str, warehouse_name: str, warehouse_id: str | None) -> str:
    row = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                                   m.account.c.id == account_id)).mappings().first()
    if row is None or row["account_type"] != "stock" or row["is_group"]:
        raise Refusal(f"The warehouse {warehouse_name}'s account is not an inventory account of {ctx.company_name}.",
                      "not_inventory_account", warehouse=warehouse_id)
    return row["id"]


def inventory_account(ctx: Ctx, wh: dict) -> str:
    """The warehouse's inventory account, checked to hold the stock role in this company."""
    return _check_inventory_account(ctx, wh["account_id"], wh["name"], wh["id"])


def role_account(ctx: Ctx, role: str) -> str:
    return ledger.account_by_type(ctx, role)["id"]


def _warehouse_setup(ctx: Ctx, name: str, account_id: str | None, default: bool) -> tuple[str, dict]:
    """The preview and internal write share the ordered setup rules, before any insert."""
    name = warehouse_name(name)
    existing = warehouses(ctx)
    same = next((w for w in existing if masters.normalise_name(w["name"]) == masters.normalise_name(name)), None)
    if same:
        raise Refusal(f"{ctx.company_name} already has a warehouse called {same['name']}.",
                      "warehouse_exists", warehouse=same["id"], name=same["name"])
    if account_id is None:
        rows = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.account_type == "stock",
            m.account.c.is_group.is_(False), m.account.c.frozen.is_(False)).order_by(
            m.account.c.number)).mappings().all()
        if len(rows) > 1:
            options = [f"{row['number']} {row['name']}" for row in rows]
            raise Refusal(f"Which inventory account should {name} use: {'; '.join(options)}?", "account_ambiguous",
                          options=options, field="account",
                          choices=[{"label": label, "ref": row["number"]} for label, row in zip(options, rows)])
        account = ledger.account_by_type(ctx, "stock")
    else:
        account = _inventory_account_row(ctx, account_id, name)
    previous = next((w for w in existing if w["is_default"]), None)
    if default and previous:
        raise Refusal(f"{ctx.company_name}'s default warehouse is already {previous['name']}.",
                      "default_warehouse_exists", warehouse=previous["id"])
    return name, account


def preview_create_warehouse(ctx: Ctx, name: str, account_id: str | None = None, *, default: bool = False) -> dict:
    name, account = _warehouse_setup(ctx, name, account_id, default)
    return {"name": name, "account": {"account": account["id"], "number": account["number"], "name": account["name"]},
            "company_default": default, "read_set": [["account", account["id"]]]}


def create_warehouse(ctx: Ctx, name: str, account_id: str | None = None, *, default: bool = False) -> str:
    """Internal setup keeps its signature; service writes require the exact account shown on the card."""
    name, account = _warehouse_setup(ctx, name, account_id, default)
    position = (ctx.conn.execute(select(func.max(t.warehouse.c.position)).where(
        t.warehouse.c.company_id == ctx.company_id)).scalar() or 0) + 1
    wid = new_id()
    ctx.conn.execute(t.warehouse.insert().values(id=wid, company_id=ctx.company_id, name=name, account_id=account["id"],
                                                 is_default=default, position=position, created_at=now()))
    return wid


def company_item(ctx: Ctx, item_id: str) -> dict:
    row = ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id,
                                               m.item.c.id == item_id)).mappings().first()
    if row is None:
        raise Refusal(f"{ctx.company_name} has no such item.", "not_company_item", item=item_id)
    return dict(row)


def _stock_item_setup(ctx: Ctx, item_id: str | None, method: str, default_warehouse: str | None) -> tuple:
    if method not in t.METHODS:
        raise Refusal(f"The valuation method '{method}' is not one of {', '.join(t.METHODS)}.", "bad_valuation_method",
                      item=item_id, method=method)
    item = company_item(ctx, item_id) if item_id is not None else None
    if item is not None:
        existing = ctx.conn.execute(select(t.stock_item).where(
            t.stock_item.c.company_id == ctx.company_id, t.stock_item.c.item_id == item_id)).mappings().first()
        if existing is not None:
            label = "FIFO" if existing["method"] == "fifo" else "moving average"
            message = f"{item['name']} is already kept in stock, valued by {label}"
            if method != existing["method"]:
                raise Refusal(message + "; a stock item's valuation method never changes.", "valuation_method_fixed",
                              item=item_id, method=existing["method"])
            extra = {"default_warehouse": existing["default_warehouse_id"]} if existing["default_warehouse_id"] else {}
            raise Refusal(message + ".", "already_stock_item", item=item_id, method=existing["method"], **extra)
    default = warehouse(ctx, default_warehouse) if default_warehouse is not None else None
    return item, default


def preview_make_stock_item(ctx: Ctx, item_id: str | None, method: str,
                            default_warehouse: str | None = None) -> dict:
    item, default = _stock_item_setup(ctx, item_id, method, default_warehouse)
    result = {"method": method, "read_set": [["item", item["id"]]] if item is not None else []}
    if default is not None:
        result["default_warehouse"] = {"warehouse": default["id"], "name": default["name"]}
    return result


def make_stock_item(ctx: Ctx, item_id: str, method: str, default_warehouse: str | None = None) -> str:
    item, _ = _stock_item_setup(ctx, item_id, method, default_warehouse)
    sid = new_id()
    ctx.conn.execute(t.stock_item.insert().values(id=sid, company_id=ctx.company_id, item_id=item_id, method=method,
                                                  default_warehouse_id=default_warehouse, created_at=now()))
    if item["kind"] == "service":
        masters.mark_stock_item(ctx, item_id)
    return sid


# ---------------------------------------------------------------- heads and FIFO groups

def head(ctx: Ctx, item_id: str, warehouse_id: str, *, lock: bool = False) -> dict | None:
    q = select(t.head).where(t.head.c.company_id == ctx.company_id, t.head.c.item_id == item_id,
                             t.head.c.warehouse_id == warehouse_id)
    row = ctx.conn.execute(ledger.for_update(ctx, q) if lock else q).mappings().first()
    return None if row is None else dict(row)


def on_hand(ctx: Ctx, item_id: str, warehouse_id: str) -> tuple[Decimal, Decimal]:
    h = head(ctx, item_id, warehouse_id)
    return (ZERO, ZERO) if h is None else (h["qty"], h["value"])


def stock_heads(ctx: Ctx, item_id: str | None = None,
                warehouse_id: str | None = None) -> list[dict]:
    q = select(t.head).where(t.head.c.company_id == ctx.company_id)
    if item_id is not None:
        q = q.where(t.head.c.item_id == item_id)
    if warehouse_id is not None:
        q = q.where(t.head.c.warehouse_id == warehouse_id)
    rows = ctx.conn.execute(q.order_by(t.head.c.item_id, t.head.c.warehouse_id)).mappings().all()
    return [dict(r) for r in rows]


def live_entries(entries: list[dict]) -> list[dict]:
    mirror_of = {e.get("reverses_entry_id") for e in entries if e.get("reverses_entry_id")}
    return [e for e in entries
            if e.get("id") not in mirror_of and not e.get("reverses_entry_id")]


def fifo_groups(ctx: Ctx, item_id: str, warehouse_id: str) -> list[Group]:
    """The pair's FIFO groups, oldest first, each with what it still holds: its layers less its takes plus its
    give-backs, and each receipt layer's value with its live value entries (an `adj` raises it, a `cut` lowers it).
    Nothing is stored twice."""
    layers = ctx.conn.execute(select(t.layer, t.entry.c.seq).join(t.entry, t.entry.c.id == t.layer.c.entry_id).where(
        t.layer.c.company_id == ctx.company_id, t.layer.c.item_id == item_id,
        t.layer.c.warehouse_id == warehouse_id).order_by(t.entry.c.seq)).mappings().all()
    held: dict[str, list[Decimal]] = {}
    for r in layers:
        held.setdefault(r["group_id"], [ZERO, ZERO])
        held[r["group_id"]][0] += r["qty"]
        held[r["group_id"]][1] += r["value"]
    if held:
        for r in ctx.conn.execute(select(t.take).where(t.take.c.company_id == ctx.company_id,
                                                       t.take.c.group_id.in_(list(held)))).mappings():
            sign = -1 if r["kind"] == "take" else 1
            held[r["group_id"]][0] += sign * r["qty"]
            held[r["group_id"]][1] += sign * r["value"]
        by_entry = {r["entry_id"]: r["group_id"] for r in layers}
        entries = [dict(x) for x in ctx.conn.execute(select(t.entry).where(
            t.entry.c.company_id == ctx.company_id, t.entry.c.item_id == item_id,
            t.entry.c.warehouse_id == warehouse_id)).mappings()]
        for adj in [x for x in live_entries(entries) if x["direction"] in ("adj", "cut")]:
            gid = by_entry.get(adj.get("against_entry_id") or "")
            if gid is not None and gid in held:
                held[gid][1] += adj["value"] if adj["direction"] == "adj" else -adj["value"]
    return [Group(gid, qty, value) for gid, (qty, value) in held.items()]


def _group_lot_map(ctx: Ctx, item_id: str, warehouse_id: str) -> dict[str, str | None]:
    try:
        if not lotmod._layer_lot_cols(ctx):
            return {}
    except Exception:
        return {}
    from sqlalchemy import column, table as sa_table

    lay = sa_table("stock_layer", column("company_id"), column("item_id"), column("warehouse_id"),
                   column("group_id"), column("lot_id"))
    try:
        rows = ctx.conn.execute(
            select(lay.c.group_id, lay.c.lot_id).where(
                lay.c.company_id == ctx.company_id, lay.c.item_id == item_id,
                lay.c.warehouse_id == warehouse_id)
        ).all()
    except Exception:
        return {}
    out: dict[str, str | None] = {}
    for gid, lid in rows:
        if gid not in out:
            out[gid] = lid
    return out


# ---------------------------------------------------------------- the rules

FUTURE_DATE = "A stock movement can't be dated in the future."


def check_date(ctx: Ctx, posting_date: date, h: dict | None, *, undoes: date | None = None,
               each_undone: bool = False) -> None:
    """The one date rule of every stock movement, on the card and again at the commit. No movement is dated after
    today; one exception, `undoes`: the undo of an entry dated after today takes that entry's own day, so that the
    two stand on one day and no day shows one without the other. The day is in an open period, and not before the
    pair's last movement that stands (`_standing_after`; `each_undone`: an incoming movement of a pair whose every
    entry is undone, opening stock again, which no undone pair blocks)."""
    if posting_date > ctx.today and posting_date != undoes:
        raise Refusal(FUTURE_DATE, "future_date", field="date", date=posting_date.isoformat(),
                      today=ctx.today.isoformat())
    ledger.open_period(ctx, posting_date)
    if h is not None and posting_date < h["last_date"]:
        last = _standing_after(ctx, h, posting_date, each_undone=each_undone)
        if last is not None:
            raise Refusal(f"Stock of that item last moved in that warehouse on {last.isoformat()}; a movement "
                          f"cannot be dated before it.", "backdated", last_movement=last.isoformat())


def _standing_after(ctx: Ctx, h: dict, posting_date: date, *, each_undone: bool = False) -> date | None:
    """The last day after `posting_date` on which a movement of the pair still stands, or None. An entry with its
    undo stands for nothing, and blocks no earlier day, when the two are of the same day (every day shows both or
    neither), or when the entry brought goods in (the days between show more stock, never less), or when the
    movement asked for brings goods in to a pair whose every entry is undone (`each_undone`: it adds to each day,
    and nothing of the pair stands to be valued again). Any other entry stands. Books whose entries do not show the head's last day keep that day."""
    if not h.get("item_id") or not h.get("warehouse_id"):
        return h["last_date"]
    e = t.entry
    rows = ctx.conn.execute(select(e.c.id, e.c.posting_date, e.c.reverses_entry_id).where(
        e.c.company_id == ctx.company_id, e.c.item_id == h["item_id"], e.c.warehouse_id == h["warehouse_id"],
        e.c.posting_date > posting_date)).all()
    if not rows:
        return h["last_date"]
    undone = {r.reverses_entry_id: r for r in rows if r.reverses_entry_id is not None}
    originals = {r.id: (r.posting_date, r.direction) for r in ctx.conn.execute(
        select(e.c.id, e.c.posting_date, e.c.direction).where(e.c.company_id == ctx.company_id,
                                                              e.c.id.in_(list(undone))))} if undone else {}
    gone: set[str] = set()
    for original_id, mirror in undone.items():
        day, direction = originals.get(original_id, (None, None))
        if each_undone or day == mirror.posting_date or direction == "in":
            gone |= {original_id, mirror.id}
    standing = [r.posting_date for r in rows if r.id not in gone]
    return max(standing) if standing else None


def undo_day(ctx: Ctx, said: date | None, original: date) -> date:
    """The day of an undo: the day said; else today, or the original's own day when that is after today (see
    `check_date`)."""
    if said is not None:
        return said
    return original if original > ctx.today else ctx.today


def undo_day_words(iso: str, number: str) -> str:
    """The card's words for an undo that takes the day of an original dated after today."""
    return f"{iso}: you did not send date. {number} is dated after today, so its undo takes the same day."


def _short(ctx: Ctx, item_id: str, warehouse_id: str, qty: Decimal, have: Decimal) -> Refusal:
    elsewhere = [f"{w['name']}: {qty_text(on_hand(ctx, item_id, w['id'])[0])}" for w in warehouses(ctx)
                 if w["id"] != warehouse_id and on_hand(ctx, item_id, w["id"])[0] > 0]
    where = warehouse(ctx, warehouse_id)["name"]
    more = f" Elsewhere: {'; '.join(elsewhere)}." if elsewhere else " No other warehouse holds it."
    return Refusal(f"{where} holds {qty_text(have)} of that item, less than {qty_text(qty)}.{more}",
                   "insufficient_stock", warehouse=warehouse_id, on_hand=qty_text(have))


def _short_available(pair: Pair, qty: Decimal, free: Decimal) -> Refusal:
    """An issue with no reservation above the free stock: refused with the free figure."""
    shown = free if free > 0 else ZERO
    return Refusal(f"{pair.wh['name']} holds {qty_text(pair.qty)} of that item, {qty_text(shown)} of them free; "
                   f"{qty_text(qty)} were asked.", "short_available", warehouse=pair.wh["id"],
                   free=qty_text(shown))


def _reserve_line(ctx: Ctx, line: dict, qty: Decimal, p: Pair, claimed: dict | None) -> str | None:
    """The second check in the issue path, after the physical check: the reservation the line uses, or none.

    A line with a reservation: it exists and is open, of the same item and warehouse, and the quantity is not
    above its open rest. A line with none: refused when it would take stock promised to others, that is a
    quantity above the free figure. `claimed` carries the voucher so far: each pair's reserved total read once
    (`held`), and what its earlier lines already used (`taken` by reservation, `pair_taken` by pair), so two
    lines of one voucher cannot use the same promised units twice. `claimed` is None for a movement that is not
    an issue (a count, a write-off, a move between warehouses): those record what happened to the goods and
    take no reservation, so nothing is checked."""
    from .reservations import _rest_of, find_reservation, free_quantity

    if claimed is None:
        return None
    named = (line.get("reservation") or "").strip() or None
    if named is not None:
        found = find_reservation(ctx, named)
        rest = _rest_of(ctx, found) - claimed["taken"].get(found["id"], ZERO)
        if rest <= 0:
            raise Refusal(f"{found['number']} has nothing still open.", "reservation_closed",
                          reservation=found["number"])
        if found["item_id"] != p.item["item_id"] or found["warehouse_id"] != p.wh["id"]:
            wanted = f"{company_item(ctx, found['item_id'])['name']} in {warehouse(ctx, found['warehouse_id'])['name']}"
            have = f"{company_item(ctx, p.item['item_id'])['name']} in {p.wh['name']}"
            raise Refusal(f"{found['number']} reserves {wanted}; this line issues {have}.",
                          "reservation_mismatch", reservation=found["number"])
        if qty > rest:
            raise Refusal(f"Only {qty_text(rest)} of {found['number']} are still open; {qty_text(qty)} were asked.",
                          "reservation_short", reservation=found["number"], open=qty_text(rest),
                          asked=qty_text(qty))
        claimed["taken"][found["id"]] = claimed["taken"].get(found["id"], ZERO) + qty
        key = (p.item["item_id"], p.wh["id"])
        claimed["pair_taken"][key] = claimed["pair_taken"].get(key, ZERO) + qty
        return found["id"]
    key = (p.item["item_id"], p.wh["id"])
    if key not in claimed["held"]:
        claimed["held"][key] = free_quantity(ctx, p.item["item_id"], p.wh["id"])["warehouses"][0]["reserved"]
    free = p.qty - claimed["held"][key] + claimed["pair_taken"].get(key, ZERO)
    if qty > free:
        raise _short_available(p, qty, free)
    return None


def _issue_reservation_rows(ctx: Ctx, pairs) -> list[tuple[str, str]]:
    """The reservation rows of each pair the voucher moves, for the issue's read set: a row that lands or is
    used after the card was shown ends the card instead of promising the same units twice."""
    rows = set()
    for p in pairs:
        for row_id in ctx.conn.execute(select(t.reservation.c.id).where(
                t.reservation.c.company_id == ctx.company_id, t.reservation.c.item_id == p.item["item_id"],
                t.reservation.c.warehouse_id == p.wh["id"])).scalars():
            rows.add(("stock_reservation", row_id))
    return sorted(rows)


@dataclass
class Pair:
    """One (item, warehouse) as a voucher moves it: the head before, and what the voucher's movements so far left."""
    item: dict
    wh: dict
    account: str
    head: dict | None
    qty: Decimal
    value: Decimal
    groups: list[Group] = field(default_factory=list)
    group_lots: dict = field(default_factory=dict)
    serial_tracked: bool = False  # the item's serial mark, read once with the pair
    # whether the item, or one it was made of or taken from, ever had a freight (no joining): asked only when a
    # receipt could join a group, through `freight_check`
    freighted: bool | None = None
    freight_check: object = None


def _pair(ctx: Ctx, pairs: dict, item_id: str, warehouse_id: str, posting_date: date, *, lock: bool,
          dated: bool = True, undoes: date | None = None, each_undone: bool = False) -> Pair:
    key = (item_id, warehouse_id)
    if key not in pairs:
        item, wh = stock_item(ctx, item_id), warehouse(ctx, warehouse_id)  # validate the item, its kind and the warehouse
        h = head(ctx, item_id, warehouse_id, lock=lock)
        groups = fifo_groups(ctx, item_id, warehouse_id) if item["method"] == "fifo" else []
        lots_map = _group_lot_map(ctx, item_id, warehouse_id) if item["method"] == "fifo" else {}
        pairs[key] = Pair(item, wh, inventory_account(ctx, wh), h, *((h["qty"], h["value"]) if h else (ZERO, ZERO)),
                          groups, lots_map, serials.tracked(ctx, item_id),
                          None if item["method"] == "fifo" else False,
                          lambda: item_id in freighted_items(ctx))
    p = pairs[key]
    if dated:
        check_date(ctx, posting_date, p.head, undoes=undoes, each_undone=each_undone)  # validate the period and the pair's movement date
    return p


@dataclass
class Move:
    """One stock row a movement will write, with what it does to its pair's FIFO groups."""
    pair: Pair
    direction: str
    qty: Decimal
    value: Decimal
    line_no: int
    takes: list[tuple[str, Decimal, Decimal]] = field(default_factory=list)  # (group, qty, value) taken
    give_backs: list[tuple[str, Decimal, Decimal]] = field(default_factory=list)
    layer: bool = False  # an incoming FIFO entry: a new layer, its own group (or merged into `merge_into`)
    merge_into: str | None = None
    take_layer: str | None = None  # a reversed FIFO receipt or return: the layer it subtracts
    against: str | None = None
    reverses: str | None = None
    qty_after: Decimal = ZERO
    value_after: Decimal = ZERO
    original: dict | None = None  # reversal contribution comes from this entry, never its voucher type
    lot_id: str | None = None
    lot_number: str | None = None
    lot_expiry: object | None = None
    unit: str | None = None
    unit_qty: Decimal | None = None
    warning: str | None = None
    serial_id: str | None = None  # a unit with a serial: always one of quantity 1
    serial_number: str | None = None
    reservation_id: str | None = None  # the reservation the line uses up, or none
    bins: list[dict] = field(default_factory=list)  # a reversal's mirror: the bin parts it puts back or takes out
    why: str | None = None  # a receipt line that named no warehouse: why the one it goes to was taken


def _apply(p: Pair, mv: Move) -> None:
    """Move the pair's running state by one movement, so the next line of the same voucher sees it."""
    sign = 1 if mv.direction == "in" or (mv.direction == "adj" and mv.reverses is None) else -1
    p.qty += sign * mv.qty
    p.value += sign * mv.value
    mv.qty_after, mv.value_after = p.qty, p.value
    if p.item["method"] != "fifo":
        return
    out = {g: (q, v) for g, q, v in mv.takes}
    back = {g: (q, v) for g, q, v in mv.give_backs}
    p.groups = [Group(g.id, g.qty - out.get(g.id, (ZERO, ZERO))[0] + back.get(g.id, (ZERO, ZERO))[0],
                      g.value - out.get(g.id, (ZERO, ZERO))[1] + back.get(g.id, (ZERO, ZERO))[1]) for g in p.groups]
    if mv.layer and mv.merge_into is None:
        gid = f"new:{len(p.groups)}"
        p.groups.append(Group(gid, mv.qty, mv.value))
        p.group_lots[gid] = mv.lot_id
    elif mv.layer:
        p.groups = [Group(g.id, g.qty + mv.qty, g.value + mv.value) if g.id == mv.merge_into else g for g in p.groups]


def held_in_bins(ctx: Ctx, item_id: str, warehouse_id: str) -> Decimal:
    """What the bins of the warehouse hold of the item, together; zero where no bin holds it."""
    bins = list(ctx.conn.execute(select(t.bin.c.id).where(t.bin.c.company_id == ctx.company_id,
                                                          t.bin.c.warehouse_id == warehouse_id)).scalars())
    if not bins:
        return ZERO
    held = ctx.conn.execute(select(t.bin_stock.c.qty).where(
        t.bin_stock.c.company_id == ctx.company_id, t.bin_stock.c.item_id == item_id,
        t.bin_stock.c.bin_id.in_(bins))).scalars()
    return sum((Decimal(q) for q in held), ZERO)


def _bins_hold(ctx: Ctx, p: Pair) -> Decimal:
    """What the bins of the pair's warehouse hold of its item, together; zero where no bin holds it."""
    return held_in_bins(ctx, p.item["item_id"], p.wh["id"])


# ---------------------------------------------------------------- the bins guard: bins never hold more than the warehouse

BINS_CHECK = "stock:bins_above_stock"


def note_head_before(ctx: Ctx, item_id: str, warehouse_id: str, qty: Decimal) -> None:
    """Keep the pair's head quantity as the commit first changes the pair: as the writer read it under the head
    lock, before any change of this commit. A second call for the pair keeps the first figure."""
    ctx.extra.setdefault("stock_heads_before", {}).setdefault((item_id, warehouse_id), qty)


def note_bin_move(ctx: Ctx, item_id: str, warehouse_id: str, on_hand: Decimal, into_bins: Decimal) -> None:
    """A bin move of this commit: the pair's head as the move read it under the head lock, and what the move added
    to the bins of the warehouse together (below zero: took out of them). Bin quantities change only through the
    bin move, and only under the head lock, so the bins before the commit are the bins at its end less what its
    moves added."""
    note_head_before(ctx, item_id, warehouse_id, on_hand)
    added = ctx.extra.setdefault("stock_bins_added", {})
    added[(item_id, warehouse_id)] = added.get((item_id, warehouse_id), ZERO) + into_bins
    watch_bins(ctx, item_id, warehouse_id)


def watch_bins(ctx: Ctx, item_id: str, warehouse_id: str) -> None:
    """The commit lowered the pair's head or moved one of its bins, either of which can leave the bins holding more
    than the warehouse: register the bins guard, once per commit. Inside an approved commit it registers there; a
    trusted write registers it on its Trusted (`authorize` keeps it), whose caller runs it before it commits. A
    warehouse with no bins holds nothing in bins, so it needs no guard: a bin that gains stock later in the commit
    does so through the bin move, which registers it."""
    changed = ctx.extra.setdefault("stock_bins_changed", [])
    if (item_id, warehouse_id) not in changed:
        changed.append((item_id, warehouse_id))
    if ctx.conn.execute(select(t.bin.c.id).where(t.bin.c.company_id == ctx.company_id,
                                                 t.bin.c.warehouse_id == warehouse_id).limit(1)).first() is None:
        return
    trusted = ctx.extra.get("stock_trusted")
    if trusted is not None:
        trusted.checks.setdefault(BINS_CHECK, check_bins_above_stock)
        return
    from erpclaw_core import approval_scope

    if approval_scope.can_register(ctx):
        ctx.register_check(BINS_CHECK, check_bins_above_stock)


def check_bins_above_stock(ctx: Ctx) -> None:
    """Before the commit ends: for each pair it changed, the bins hold no more than the warehouse has. Only a commit
    that makes the excess (what the bins hold beyond the head) larger than it was before the commit is refused, so
    books that already hold an excess are not locked. The excess before is the head as the commit first read it
    under the lock, against the bins less what the commit's own bin moves added."""
    heads_before = ctx.extra.get("stock_heads_before", {})
    added = ctx.extra.get("stock_bins_added", {})
    for key in ctx.extra.get("stock_bins_changed", []):
        h = head(ctx, *key)
        held = held_in_bins(ctx, *key)
        now = h["qty"] if h else ZERO
        excess = held - now
        before = held - added.get(key, ZERO) - heads_before.get(key, now)
        if excess > 0 and excess > before:
            item, wh = company_item(ctx, key[0]), warehouse(ctx, key[1])
            raise Refusal(f"The bins of {wh['name']} would hold more {item['name']} than the warehouse has, so "
                          "nothing was saved. Move the goods out of the bin first.", "bins_above_stock",
                          item=item["name"], warehouse=wh["name"])


def bins_words(ctx: Ctx, moves: list[Move]) -> list[str]:
    """The words a stock cancel card adds for the bins of a reversal. A mirror that follows its original's bins
    names each bin, with what goes back into it or leaves it ("5 unit of Widget go back into bin A-01 of Main
    Warehouse."), and the part with no bin as stock outside bins. A mirror with no bin, where bins of its warehouse
    hold the item, says as before that goods given back go to the stock outside bins and goods taken out leave it,
    the bins keeping what they hold."""
    words: list[str] = []
    parts: dict[tuple, Decimal] = {}  # (item, warehouse, direction, bin or None) -> quantity, in card order
    for mv in moves:
        key = (mv.pair.item["item_id"], mv.pair.wh["id"], mv.direction)
        if mv.bins:
            for part in mv.bins:
                parts[(*key, part["bin"], part["code"])] = parts.get((*key, part["bin"], part["code"]), ZERO) \
                    + part["qty"]
            rest = mv.qty - sum((part["qty"] for part in mv.bins), ZERO)
            if rest > 0:
                parts[(*key, None, None)] = parts.get((*key, None, None), ZERO) + rest
            continue
        if held_in_bins(ctx, *key[:2]) <= 0:
            continue
        said = ("The goods go back to stock outside bins." if mv.direction == "in" else
                "The goods leave stock outside bins; the bins keep what they hold.")
        if said not in words:
            words.append(said)
    for (item_id, warehouse_id, direction, bin_id, code), qty in parts.items():
        item, wh = company_item(ctx, item_id), warehouse(ctx, warehouse_id)
        goods = f"{qty_text(qty)} {item['unit']} of {item['name']}"
        one = qty == ONE
        if direction == "in":
            place = f"into bin {code} of {wh['name']}" if bin_id else f"to stock outside bins in {wh['name']}"
            words.append(f"{goods} {'goes' if one else 'go'} back {place}.")
        else:
            place = f"bin {code} of {wh['name']}" if bin_id else f"stock outside bins in {wh['name']}"
            words.append(f"{goods} {'leaves' if one else 'leave'} {place}.")
    return words


def check_outside_bins(ctx: Ctx, p: Pair, qty: Decimal, seen: dict, where: dict, *, from_bins: Decimal = ZERO,
                       way: str | None = None) -> None:
    """The bins of a warehouse never hold more of an item than the warehouse has: a movement that lowers the
    pair's quantity without lowering a bin takes only from the unassigned rest, the pair's quantity before it less
    what the bins hold. `from_bins` is the part of the quantity that leaves bins the caller lowers in the same
    commit (a pick's bins); the rest must fit, else the movement is refused as `bin_required`, naming the bins and
    `way`, the way out. `seen` keeps, for each pair of one document, what its bins hold less what earlier lines take
    from them. Runs once the pair's head is locked, and every bin move locks that head first, so the bins it reads
    cannot move under it. A warehouse whose bins hold none of the item works as it always did."""
    key = (p.item["item_id"], p.wh["id"])
    if key not in seen:
        seen[key] = _bins_hold(ctx, p)
    held = seen[key]
    rest = p.qty - held
    if held > 0 and qty - from_bins > rest:
        from .bin_rule import _required

        raise _required(ctx, p.item["item_id"], p.wh["id"], where, outside=max(rest, ZERO), way=way)
    seen[key] = held - from_bins


ISSUE_WAYS = {"sales_invoice": "Move it out of the bin first, then make the invoice."}


def issue_way(voucher_type: str | None) -> str | None:
    """The way out an issue's `bin_required` names, by the issuing voucher's type: an invoice cannot pick, so it
    moves the goods out of the bin first; any other (a delivery) by default a pick list or a move out of the bin."""
    return ISSUE_WAYS.get(voucher_type or "")


def _issue_moves(ctx: Ctx, lines: list[dict], posting_date: date, *, lock: bool, first_line: int = 1,
                   sale: bool = True, reserved: bool = False, outside_bins: bool = False,
                   way: str | None = None) -> list[Move]:
    """The out movements of a voucher's lines. `reserved`: the issue services' second check runs on each line
    (its reservation, or the free figure when it names none). `outside_bins`: the issue services' bin check runs on
    each line, which takes from the unassigned rest but for its `from_bins` part (`check_outside_bins`), its
    refusal naming `way`; the quantity lines of stock's own documents name their bin instead (the bin rule)."""
    pairs: dict = {}
    claimed = {"held": {}, "taken": {}, "pair_taken": {}} if reserved else None
    binned: dict | None = {} if outside_bins else None
    moves = []
    units: dict[int, tuple[str, str]] = {}  # each line's named serial: (serial id, number)
    for n, line in enumerate(lines, first_line):
        qty = parse_qty(line.get("qty"))  # validate the positive quantity
        p = _pair(ctx, pairs, line["item"], line["warehouse"], posting_date, lock=lock)
        if binned is not None and qty <= p.qty:  # more than the head is short, as any item
            said = line.get("from_bins")
            check_outside_bins(ctx, p, qty, binned, {"line": n},
                               from_bins=min(parse_qty(said, field="from_bins"), qty) if said else ZERO, way=way)
        unit = _issue_serial(ctx, p, line, qty, dict(units.values()))
        if unit is not None:
            units[n] = unit[:2]
            if unit[2] is not None:
                line = {**line, "lot": unit[2]}  # a serial of a lot comes out of its own lot
        lot_field = (line.get("lot") or "").strip()
        tick_field = bool(line.get("use_expired_lot"))
        try:
            marks = lotmod.item_marks(ctx, line["item"])
        except Exception:
            marks = None
        if marks is None or (not marks.tracked and not lot_field and not tick_field):
            if qty > p.qty:
                raise _short(ctx, line["item"], line["warehouse"], qty, p.qty)
            claimed_id = _reserve_line(ctx, line, qty, p, claimed)
            if p.item["method"] == "fifo":
                takes = fifo_take(p.groups, qty, ctx.currency)
                mv = Move(p, "out", qty, sum((v for _, _, v in takes), ZERO), n, takes=takes,
                          reservation_id=claimed_id)
            else:
                mv = Move(p, "out", qty, moving_average_cost(p.qty, p.value, qty, ctx.currency), n,
                          reservation_id=claimed_id)
            _apply(p, mv)
            moves.append(mv)
            continue
        named = lot_field
        if not marks.tracked:
            if qty > p.qty:
                raise _short(ctx, line["item"], line["warehouse"], qty, p.qty)
            item_name = company_item(ctx, line["item"])["name"]
            lotmod.check_allowed(item_name, marks, line.get("lot"), None)
            claimed_id = _reserve_line(ctx, line, qty, p, claimed)
            if p.item["method"] == "fifo":
                takes = fifo_take(p.groups, qty, ctx.currency)
                mv = Move(p, "out", qty, sum((v for _, _, v in takes), ZERO), n, takes=takes,
                          reservation_id=claimed_id)
            else:
                mv = Move(p, "out", qty, moving_average_cost(p.qty, p.value, qty, ctx.currency), n,
                          reservation_id=claimed_id)
            _apply(p, mv)
            moves.append(mv)
            continue
        item_name = company_item(ctx, line["item"])["name"]
        if not named and qty > p.qty:
            raise _short(ctx, line["item"], line["warehouse"], qty, p.qty)
        picks = lotmod.pick_lots(
            ctx, line["item"], item_name, line["warehouse"], p.wh["name"], qty,
            line.get("lot"), posting_date, bool(line.get("use_expired_lot")), sale, marks, p.qty)
        claimed_id = _reserve_line(ctx, line, qty, p, claimed)
        if p.item["method"] == "fifo":
            for pick in picks:
                if pick.lot_id is not None:
                    subset = [g for g in p.groups if p.group_lots.get(g.id) == pick.lot_id]
                else:
                    subset = [g for g in p.groups if p.group_lots.get(g.id) is None]
                    if not subset and not p.group_lots:
                        subset = p.groups
                takes = fifo_take(subset, pick.qty, ctx.currency)
                mv = Move(p, "out", pick.qty, sum((v for _, _, v in takes), ZERO), n, takes=takes,
                          lot_id=pick.lot_id, lot_number=pick.number, lot_expiry=pick.expiry,
                          reservation_id=claimed_id)
                _apply(p, mv)
                moves.append(mv)
        else:
            total = moving_average_cost(p.qty, p.value, qty, ctx.currency)
            left_cost = total
            left_qty = qty
            for i, pick in enumerate(picks):
                if i == len(picks) - 1:
                    cost = left_cost
                else:
                    from .valuation import _rounded as _val_rounded

                    cost = _val_rounded(total, pick.qty, qty, ctx.currency)
                    if cost > left_cost:
                        cost = left_cost
                mv = Move(p, "out", pick.qty, cost, n, lot_id=pick.lot_id,
                          lot_number=pick.number, lot_expiry=pick.expiry, reservation_id=claimed_id)
                _apply(p, mv)
                moves.append(mv)
                left_cost -= cost
                left_qty -= pick.qty
    for mv in moves:  # a named serial is one unit, so its line is one move
        if mv.line_no in units:
            mv.serial_id, mv.serial_number = units[mv.line_no]
    return moves


def _issue_serial(ctx: Ctx, p: Pair, line: dict, qty: Decimal, taken: dict[str, str]) -> tuple | None:
    """An issue line's serial, checked before the line moves: a named serial is one unit, on hand in the line's
    warehouse and not taken by an earlier line; a marked item's line that names none takes only from the stock held
    before the mark was set (the head less the serials on hand). The named serial as (id, number, its lot's
    number), or none."""
    wanted = serials.given(line.get("serial"))
    if wanted is None and not p.serial_tracked:
        return None
    name = company_item(ctx, line["item"])["name"]
    serials.check_allowed(name, p.serial_tracked, wanted)
    here = {sid: h for sid, h in serials.on_hand(ctx, line["item"], p.wh["id"]).items() if sid not in taken}
    if wanted is None:
        if p.qty >= qty > p.qty - len(here):  # more than the rest; more than the head is short, as any item
            raise serials.required(name, sorted(h["number"] for h in here.values()))
        return None
    serials.quantity_one(wanted, qty)
    sid = next((s for s, h in here.items() if serials.normalize(h["number"]) == serials.normalize(wanted)), None)
    if sid is None:
        if serials.normalize(wanted) in {serials.normalize(n) for n in taken.values()}:
            raise Refusal(f"{wanted} is on this document twice.", "serial_not_on_hand", serial=wanted)
        raise serials.not_on_hand(ctx, line["item"], wanted, p.wh["id"])
    number, lot_id = here[sid]["number"], here[sid]["lot_id"]
    lot_number = None if lot_id is None else ctx.conn.execute(select(t.lot.c.number).where(
        t.lot.c.company_id == ctx.company_id, t.lot.c.id == lot_id)).scalar_one()
    named = (line.get("lot") or "").strip()
    if named and (lot_number is None or lotmod.normalize(lot_number) != lotmod.normalize(named)):
        rest = f"; it is in lot {lot_number}." if lot_number is not None else "."
        raise Refusal(f"{number} is not in lot {named}{rest}", "serial_not_on_hand", serial=number, lot=named)
    return sid, number, lot_number


FREIGHT_VOUCHER = "stock_landed_cost"
NOT_BUILDS = ("stock_move", "stock_count")
VALUE_ONLY = ("adj", "cut")  # entries that change value and move no goods


def freighted_items(ctx: Ctx) -> set[str]:
    """The items that ever had a freight, live or undone, and every item made of one or taken from one: a voucher
    in which such an item goes out (not a move or a count; a take-apart too, whose kit goes out against its build)
    marks the items it brings in. Read once for each request; books without a freight ask one question."""
    known = ctx.extra.get("stock_freighted_items")
    if known is not None:
        return known
    e, out = t.entry, t.entry.alias("made_from")
    marked = set(ctx.conn.execute(select(e.c.item_id).where(
        e.c.company_id == ctx.company_id, e.c.voucher_type == FREIGHT_VOUCHER).distinct()).scalars())
    marked |= set(ctx.conn.execute(select(t.landed_cost_line.c.item_id).where(
        t.landed_cost_line.c.company_id == ctx.company_id).distinct()).scalars())
    while marked:
        vouchers = select(out.c.voucher_id).where(
            out.c.company_id == ctx.company_id, out.c.item_id.in_(sorted(marked)), out.c.direction == "out",
            out.c.voucher_type.not_in(NOT_BUILDS))
        new = set(ctx.conn.execute(select(e.c.item_id).where(
            e.c.company_id == ctx.company_id, e.c.voucher_id.in_(vouchers), e.c.direction == "in",
            e.c.against_entry_id.is_(None), e.c.item_id.not_in(sorted(marked))).distinct()).scalars())
        if not new:
            break
        marked |= new
    ctx.extra["stock_freighted_items"] = marked
    return marked


def voucher_used_freight(ctx: Ctx, voucher_type: str, voucher_id: str) -> bool:
    """Whether the voucher took out goods of an item a freight touched: what it brings in holds that money."""
    marked = freighted_items(ctx)
    if not marked:
        return False
    e = t.entry
    return ctx.conn.execute(select(e.c.id).where(
        e.c.company_id == ctx.company_id, e.c.voucher_type == voucher_type, e.c.voucher_id == voucher_id,
        e.c.direction == "out", e.c.item_id.in_(sorted(marked)))).first() is not None


def forget_freighted_items(ctx: Ctx) -> None:
    """A freight was written: the next question reads the marks again."""
    ctx.extra.pop("stock_freighted_items", None)


def _merge_target(p: Pair, qty: Decimal, value: Decimal, lot_id: str | None = None) -> str | None:
    """A FIFO receipt joins the last open group of the same lot when its rate equals that group's, and only when no
    freight ever touched the item: goods with freight money never join a group, and no group with it takes goods."""
    target = _same_rate_group(p, qty, value, lot_id)
    if target is not None and p.freighted is None:
        p.freighted = bool(p.freight_check()) if p.freight_check is not None else False
    return None if p.freighted else target


def _same_rate_group(p: Pair, qty: Decimal, value: Decimal, lot_id: str | None) -> str | None:
    open_groups = [g for g in p.groups if g.qty > 0 and p.group_lots.get(g.id) == lot_id]
    if not open_groups:
        all_open = [g for g in p.groups if g.qty > 0]
        if all_open and not p.group_lots:
            last = all_open[-1]
            return last.id if value * last.qty == last.value * qty and not last.id.startswith("new:") else None
        return None
    last = open_groups[-1]
    return last.id if value * last.qty == last.value * qty and not last.id.startswith("new:") else None


# ---------------------------------------------------------------- ledger lines and the pre-commit comparison

def ledger_lines(ctx: Ctx, moves: list[Move], *, srnb: bool = False,
                 inventory_only: bool = False) -> list[dict]:
    """One line per account: cost of goods sold first, then the inventory accounts, then (a receipt) stock received
    not billed; a zero amount gives no line. Amounts at the company currency's scale. `inventory_only`: the
    inventory accounts alone (a receipt's debits, a return out's credit, a value entry's debits); the document's
    owner posts its own counter line."""
    cogs = inv = None
    net: dict[str, Decimal] = {}
    for mv in moves:
        if mv.value == 0:
            continue
        sign = 1 if mv.direction == "in" or (mv.direction == "adj" and mv.reverses is None) else -1
        net[mv.pair.account] = net.get(mv.pair.account, ZERO) + sign * mv.value
        if inventory_only:
            continue
        if srnb:
            inv = inv or role_account(ctx, "stock_received_not_billed")
            net[inv] = net.get(inv, ZERO) - sign * mv.value
        else:
            cogs = cogs or role_account(ctx, "cost_of_goods_sold")
            net[cogs] = net.get(cogs, ZERO) - sign * mv.value
    order = ([cogs] if cogs else []) + [a for a in net if a not in (cogs, inv)] + ([inv] if inv else [])
    out = []
    for a in order:
        if net.get(a, ZERO) != 0:
            amount = abs(net[a])
            out.append({"account": a, "debit": money_text(amount if net[a] > 0 else ZERO, ctx.currency),
                        "credit": money_text(amount if net[a] < 0 else ZERO, ctx.currency),
                        "currency": ctx.currency})
    return out


def lines_net(lines: list[dict]) -> dict[str, Decimal]:
    net: dict[str, Decimal] = {}
    for ln in lines:
        net[ln["account"]] = net.get(ln["account"], ZERO) + Decimal(ln["debit"]) - Decimal(ln["credit"])
    return net


def stock_role_accounts(ctx: Ctx) -> set[str]:
    """The accounts the comparison owns: every warehouse's inventory account and every cost-of-goods-sold account."""
    accounts = {w["account_id"] for w in warehouses(ctx)}
    accounts |= set(ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == "cost_of_goods_sold")).scalars())
    return accounts


def _posting_net(ctx: Ctx, posting_id: str | None) -> dict[str, Decimal]:
    if posting_id is None:
        return {}
    net: dict[str, Decimal] = {}
    le = m.ledger_entry
    for r in ctx.conn.execute(select(le.c.account_id, le.c.debit, le.c.credit).where(le.c.posting_id == posting_id)):
        net[r.account_id] = net.get(r.account_id, ZERO) + r.debit - r.credit
    return net


def _posting_id(ctx: Ctx, voucher_type: str, voucher_id: str) -> str | None:
    p = m.posting
    return ctx.conn.execute(select(p.c.id).where(p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
                                                 p.c.voucher_id == voucher_id, p.c.reverses_posting_id.is_(None))).scalar()


def _reversal_posting_id(ctx: Ctx, voucher_type: str, voucher_id: str) -> str | None:
    original = _posting_id(ctx, voucher_type, voucher_id)
    if original is None:
        return None
    return ctx.conn.execute(select(m.posting.c.id).where(m.posting.c.reverses_posting_id == original)).scalar()


def contribute(ctx: Ctx, target: tuple[str, ...], net: dict[str, Decimal], trusted: Trusted | None = None) -> None:
    """Add a write service's stock contribution to its voucher's, and register the voucher's comparison: before the
    commit ends, the posting's net on every stock-role account and every account contributed must equal it. `target`
    is ("voucher", type, id) for an issue or a return; ("reversal", type, id, reversal type, reversal id) for the
    reversal of that voucher, whose postings are the original's reversal (`ledger.reverse`) and any posting the
    caller made under the reversal's own voucher, so stock lines posted again there are caught."""
    totals = ctx.extra.setdefault("stock_contribution", {}).setdefault(target, {})
    for a, v in net.items():
        totals[a] = totals.get(a, ZERO) + v

    def compare(ctx: Ctx) -> None:
        kind, vtype, vid = target[:3]
        if kind == "voucher":
            postings = [_posting_id(ctx, vtype, vid)]
        else:
            postings = [_reversal_posting_id(ctx, vtype, vid), _posting_id(ctx, target[3], target[4])]
        posted: dict[str, Decimal] = {}
        for pid in postings:
            for a, v in _posting_net(ctx, pid).items():
                posted[a] = posted.get(a, ZERO) + v
        expected = ctx.extra["stock_contribution"][target]
        for a in stock_role_accounts(ctx) | set(expected):
            if posted.get(a, ZERO) != expected.get(a, ZERO):
                raise Refusal("The document's posting does not carry the stock lines the stock service computed for "
                              "it, so nothing was saved.", "stock_posting_mismatch", account=a,
                              posted=money_text(posted.get(a, ZERO), ctx.currency),
                              expected=money_text(expected.get(a, ZERO), ctx.currency))

    key = "stock:" + ":".join(target)
    if trusted is not None:
        trusted.checks.setdefault(key, compare)
    else:
        ctx.register_check(key, compare)


# ---------------------------------------------------------------- who may write, and the stale backstop

class Trusted:
    """The explicit authority of an internal caller that writes stock outside any card (the stock tests' books, a
    system job): never the approval flag, so it cannot be mistaken for an approved commit. The stock services, the
    only way in from another plugin, the assistant or the API, never pass one. The comparisons its writes would have
    registered are collected here; the caller runs `verify` before it commits."""

    def __init__(self, why: str):
        if not why:
            raise ValueError("a trusted write states why it is trusted")
        self.why = why
        self.checks: dict[str, object] = {}

    def verify(self, ctx: Ctx) -> None:
        for check in list(self.checks.values()):
            check(ctx)


def authorize(ctx: Ctx, trusted: Trusted | None, write: str) -> None:
    """Require core's current approval or the explicit, non-approval Trusted path."""
    from erpclaw_core import approval_scope, approvals
    from erpclaw_core.plugins import declares_service, owner_of_contract

    if trusted is not None:
        if ctx.extra.get("commit") or approval_scope.related_issued(ctx):
            raise ValueError("a trusted write never runs under an approval's commit flag")
        ledger.lock_chain(ctx)  # preserve chain-first order for the explicit bootstrap path
        ctx.extra["stock_trusted"] = trusted  # where the write's bins guard registers (`watch_bins`)
        return
    approval_id = approvals.committing(ctx)
    card = ctx.conn.execute(select(m.approval.c.contract).where(
        m.approval.c.id == approval_id, m.approval.c.company_id == ctx.company_id
    )).first() if approval_id else None
    plugin = owner_of_contract(card.contract) if card is not None else None
    declared = plugin is not None and (plugin == "stock" or declares_service(plugin, f"stock.{write}"))
    if card is None or not declared:
        raise Refusal("A stock write runs only inside the commit of an approved card that declares it.",
                      "not_approved")


def check_fresh(ctx: Ctx, pairs: list[Pair], extra_rows: list[tuple[str, str]] = (),
                trusted: Trusted | None = None) -> None:
    """A write service runs inside an approved card's commit, after the card's read set was locked and compared.
    Backstop: every head it moves, and the entries it reads, must be in that card's read set with the digest stored
    at approval, unless this commit already moved them. A card whose read set left them out, or a row that moved, is
    refused as stale. A trusted internal write has no card, so nothing to compare."""
    from erpclaw_core.approvals import committing, row_digest

    if trusted is not None:  # authorized by the caller's own explicit path (authorize ran first)
        return
    approval_id = committing(ctx)
    if approval_id is None:
        raise Refusal("A stock write runs only inside the commit of an approved card that declares it.",
                      "not_approved")
    approval = ctx.conn.execute(select(m.approval.c.read_set_json).where(
        m.approval.c.id == approval_id, m.approval.c.company_id == ctx.company_id)).scalar_one()
    stored = {(tbl, key): dig for tbl, key, dig in json.loads(approval)}
    moved = ctx.extra.setdefault("stock_heads_moved", set())
    rows = [("stock_head", p.head["id"]) for p in pairs if p.head is not None] + list(extra_rows)
    for tbl, key in rows:
        if (tbl, key) in moved:
            continue
        if stored.get((tbl, key)) != row_digest(ctx.conn, tbl, key):
            raise Refusal("The stock this card read has changed since it was shown, so nothing was saved; ask again "
                          "for a fresh card.", "stale", table=tbl)


# ---------------------------------------------------------------- writing

def _entry_id(ctx: Ctx, mv: Move, posting_date: date, voucher_type: str, voucher_id: str) -> str:
    p = mv.pair
    seq = (p.head["last_seq"] if p.head else 0) + 1
    eid = new_id()
    base = dict(
        id=eid, company_id=ctx.company_id, item_id=p.item["item_id"], warehouse_id=p.wh["id"],
        currency=ctx.currency, posting_date=posting_date, seq=seq, direction=mv.direction,
        qty=qty_text(mv.qty), value=quantize(mv.value, ctx.currency),
        qty_after=qty_text(mv.qty_after), value_after=quantize(mv.value_after, ctx.currency),
        voucher_type=voucher_type, voucher_id=voucher_id, line_no=mv.line_no,
        against_entry_id=mv.against, reverses_entry_id=mv.reverses, created_at=now())
    if mv.serial_id is not None:
        base["serial_id"] = mv.serial_id
    use_clause = False
    if mv.lot_id is not None or mv.unit is not None:
        try:
            has_lot = lotmod._entry_lot_cols(ctx)
            has_unit = lotmod._entry_unit_cols(ctx)
        except Exception:
            has_lot = has_unit = False
        if (mv.lot_id is not None and has_lot) or (mv.unit is not None and has_unit):
            use_clause = "lot_id" not in t.entry.c or "unit" not in t.entry.c
            if not use_clause:
                if mv.lot_id is not None and has_lot:
                    base["lot_id"] = mv.lot_id
                if mv.unit is not None and has_unit:
                    base["unit"] = mv.unit
                    if mv.unit_qty is not None:
                        base["unit_qty"] = qty_text(mv.unit_qty)
    if use_clause:
        from sqlalchemy import column as sa_column
        from sqlalchemy import table as sa_table

        ent = sa_table(
            "stock_ledger_entry", sa_column("id"), sa_column("company_id"), sa_column("item_id"),
            sa_column("warehouse_id"), sa_column("currency"), sa_column("posting_date"), sa_column("seq"),
            sa_column("direction"), sa_column("qty"), sa_column("value"), sa_column("qty_after"),
            sa_column("value_after"), sa_column("voucher_type"), sa_column("voucher_id"),
            sa_column("line_no"), sa_column("against_entry_id"), sa_column("reverses_entry_id"),
            sa_column("created_at"), sa_column("lot_id"), sa_column("unit"), sa_column("unit_qty"),
            sa_column("serial_id"))
        if mv.lot_id is not None:
            base["lot_id"] = mv.lot_id
        if mv.unit is not None:
            base["unit"] = mv.unit
            if mv.unit_qty is not None:
                base["unit_qty"] = qty_text(mv.unit_qty)
        ctx.conn.execute(ent.insert().values(**base))
    else:
        ctx.conn.execute(t.entry.insert().values(**base))
    _fifo_rows(ctx, mv, eid)
    _move_head(ctx, p, seq, mv, posting_date)
    note_entry_written(ctx, eid, mv)
    return eid


def note_entry_written(ctx: Ctx, eid: str, mv: Move) -> None:
    """Keep an entry this commit wrote, with its pair, direction and quantity: a bin move may name only such an
    entry, and records the entry's bin within its quantity."""
    ctx.extra.setdefault("stock_entries_written", {})[eid] = {
        "item": mv.pair.item["item_id"], "warehouse": mv.pair.wh["id"], "direction": mv.direction, "qty": mv.qty}


def _fifo_rows(ctx: Ctx, mv: Move, eid: str) -> None:
    if mv.pair.item["method"] != "fifo":
        return
    rows = [(g, q, v, "take", None) for g, q, v in mv.takes] + [(g, q, v, "give_back", None) for g, q, v in mv.give_backs]
    if mv.take_layer is not None:
        layer = ctx.conn.execute(select(t.layer).where(t.layer.c.id == mv.take_layer)).mappings().one()
        rows.append((layer["group_id"], layer["qty"], layer["value"], "take", layer["id"]))
    for g, q, v, kind, layer_id in rows:
        ctx.conn.execute(t.take.insert().values(id=new_id(), company_id=ctx.company_id, entry_id=eid, group_id=g,
                                                layer_id=layer_id, currency=ctx.currency, qty=qty_text(q),
                                                value=quantize(v, ctx.currency), kind=kind))
    if mv.layer:
        lid = new_id()
        group = mv.merge_into or lid
        base = dict(id=lid, company_id=ctx.company_id, entry_id=eid,
                    item_id=mv.pair.item["item_id"], warehouse_id=mv.pair.wh["id"],
                    currency=ctx.currency, qty=qty_text(mv.qty),
                    value=quantize(mv.value, ctx.currency), group_id=group)
        use_clause = False
        if mv.lot_id is not None:
            try:
                has = lotmod._layer_lot_cols(ctx)
            except Exception:
                has = False
            if has:
                if "lot_id" in t.layer.c:
                    base["lot_id"] = mv.lot_id
                else:
                    use_clause = True
                    base["lot_id"] = mv.lot_id
        if use_clause:
            from sqlalchemy import column as sa_column
            from sqlalchemy import table as sa_table

            lay = sa_table(
                "stock_layer", sa_column("id"), sa_column("company_id"), sa_column("entry_id"),
                sa_column("item_id"), sa_column("warehouse_id"), sa_column("currency"),
                sa_column("qty"), sa_column("value"), sa_column("group_id"), sa_column("lot_id"))
            ctx.conn.execute(lay.insert().values(**base))
        else:
            ctx.conn.execute(t.layer.insert().values(**base))
        # the running state's placeholder for this layer's group becomes its id, for a later line of the voucher
        new_map = dict(mv.pair.group_lots)
        mv.pair.groups = [Group(lid, g.qty, g.value) if g.id.startswith("new:") else g for g in mv.pair.groups]
        for key in [k for k in new_map if k.startswith("new:")]:
            new_map[lid] = new_map.pop(key)
            break
        mv.pair.group_lots = new_map


def _move_head(ctx: Ctx, p: Pair, seq: int, mv: Move, posting_date: date) -> None:
    qty, value = qty_text(mv.qty_after), quantize(mv.value_after, ctx.currency)
    was = p.head["qty"] if p.head is not None else ZERO  # as read under the head lock, or as this commit left it
    note_head_before(ctx, p.item["item_id"], p.wh["id"], was)
    if p.head is None:  # a pair's first movement: under the chain head's lock, so no insert race
        hid = new_id()
        ctx.conn.execute(t.head.insert().values(id=hid, company_id=ctx.company_id, item_id=p.item["item_id"],
                                                warehouse_id=p.wh["id"], currency=ctx.currency, last_seq=seq,
                                                qty=qty, value=value, last_date=posting_date))
    else:  # the four columns the runtime role may update, named so the grants test reads them
        hid = p.head["id"]
        ctx.conn.execute(t.head.update().where(t.head.c.id == hid).values(last_seq=seq, qty=qty, value=value,
                                                                          last_date=posting_date))
    p.head = head(ctx, p.item["item_id"], p.wh["id"])
    ctx.extra.setdefault("stock_heads_moved", set()).add(("stock_head", hid))
    if mv.qty_after < was:  # a head that goes up never leaves the bins holding more than the warehouse
        watch_bins(ctx, p.item["item_id"], p.wh["id"])


# ---------------------------------------------------------------- issues

def _cost_line(ctx: Ctx, mv: Move) -> dict:
    """An issue line's cost; a zero cost carries its note for the card: less than the currency's smallest unit."""
    line = {"cost": money_text(mv.value, ctx.currency), "currency": ctx.currency}
    if mv.value == 0:
        line["card_note"] = f"less than {smallest_unit(ctx.currency)}"
    return line


def _issue_costs(ctx: Ctx, moves: list[Move], lines: list[dict], first_line: int) -> list[dict]:
    by_no: dict[int, list[Move]] = {}
    for mv in moves:
        by_no.setdefault(mv.line_no, []).append(mv)
    out: list[dict] = []
    for idx in range(len(lines)):
        group = by_no.get(first_line + idx, [])
        total = sum((m.value for m in group), ZERO)
        line: dict = {"cost": money_text(total, ctx.currency), "currency": ctx.currency}
        if total == 0:
            line["card_note"] = f"less than {smallest_unit(ctx.currency)}"
        if group:
            try:
                item_id = lines[idx].get("item")
                marks = lotmod.item_marks(ctx, item_id) if item_id else None
                if marks is not None and marks.tracked:
                    item = company_item(ctx, item_id)
                    unit_word = item.get("unit") or "unit"
                    picks = [
                        lotmod.Pick(m.lot_id, m.lot_number, m.lot_expiry, m.qty) for m in group
                    ]
                    rows = lotmod.lot_card_rows(picks, unit_word)
                    if rows:
                        line["card_rows"] = rows
            except Exception:
                pass
        numbered = [mv for mv in group if mv.serial_number is not None]
        if numbered:
            unit_word = company_item(ctx, numbered[0].pair.item["item_id"]).get("unit") or "unit"
            line["card_rows"] = [*line.get("card_rows", []),
                                 *(serials.issue_row(mv.serial_number, unit_word) for mv in numbered)]
        out.append(line)
    return out


def preview_issue(ctx: Ctx, posting_date: date, lines: list[dict], voucher_type: str | None = None) -> dict:
    moves = _issue_moves(ctx, lines, posting_date, lock=False, reserved=True, outside_bins=True,
                         way=issue_way(voucher_type))
    pairs = list({id(mv.pair): mv.pair for mv in moves}.values())
    heads = {("stock_head", p.head["id"]) for p in pairs if p.head is not None}
    return {"lines": _issue_costs(ctx, moves, lines, 1),
            "ledger_lines": ledger_lines(ctx, moves),
            "read_set": sorted(heads | set(_issue_reservation_rows(ctx, pairs)))}


def next_line(ctx: Ctx, voucher_type: str, voucher_id: str) -> int:
    """A voucher's lines are numbered across calls: several calls for one document continue its numbering."""
    e = t.entry
    last = ctx.conn.execute(select(func.max(e.c.line_no)).where(
        e.c.company_id == ctx.company_id, e.c.voucher_type == voucher_type, e.c.voucher_id == voucher_id,
        e.c.reverses_entry_id.is_(None))).scalar()
    return (last or 0) + 1


def issue(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, lines: list[dict], *,
          trusted: Trusted | None = None) -> dict:
    authorize(ctx, trusted, "issue")
    first = next_line(ctx, voucher_type, voucher_id)
    moves = _issue_moves(ctx, lines, posting_date, lock=True, first_line=first, reserved=True, outside_bins=True,
                         way=issue_way(voucher_type))
    pairs = list({id(mv.pair): mv.pair for mv in moves}.values())
    check_fresh(ctx, pairs, _issue_reservation_rows(ctx, pairs), trusted=trusted)
    out = ledger_lines(ctx, moves)
    ids = [_entry_id(ctx, mv, posting_date, voucher_type, voucher_id) for mv in moves]
    for mv, eid in zip(moves, ids):
        if mv.reservation_id is not None:
            ctx.conn.execute(t.reservation_use.insert().values(
                id=new_id(), company_id=ctx.company_id, reservation_id=mv.reservation_id, entry_id=eid,
                qty=qty_text(mv.qty), created_at=now()))
    contribute(ctx, ("voucher", voucher_type, voucher_id), lines_net(out), trusted)
    return {"lines": _issue_costs(ctx, moves, lines, first), "ledger_lines": out, "entry_ids": ids}


# ---------------------------------------------------------------- receipts for another plugin's document (the goods-in pair)

def _stated_value(said: object, most: Decimal, currency: str, line_no: int) -> Decimal:
    """A receipt line's stated value: exact money above zero and not above the quantity times the rate."""
    try:
        value = to_decimal(said)
    except Exception:
        value = None
    if value is None or not value.is_finite() or quantize(value, currency) != value or value <= 0 or value > most:
        raise Refusal(f"Line {line_no}: the stated value {said} must be above zero and at most "
                      f"{money_text(most, currency)}, the quantity times the rate.", "bad_value", line=line_no)
    return value


def _receive_moves(ctx: Ctx, lines: list[dict], posting_date: date, *, lock: bool,
                   first_line: int = 1) -> list[Move]:
    """Receipt lines as `_receipt_move` values them, over all the lines with one shared map of pairs (as
    `_issue_moves`), so a second line of one pair sees the first. A line with no warehouse goes where the
    goods-received destination sends it. A line of serials is one move of quantity 1 for each serial."""
    from .goods_received import _destination
    pairs: dict = {}
    moves = []
    seen: dict[str, set[str]] = {}  # each item's serials on the receipt's lines so far
    for n, line in enumerate(lines, first_line):
        qty_text_in = line.get("qty")
        rate_text_in = line.get("rate")
        qty_in, rate = parse_qty(qty_text_in), parse_qty(rate_text_in, "rate")
        item_row = company_item(ctx, line["item"])
        converted = lotmod.convert_quantity(ctx, item_row, str(qty_text_in), line.get("unit"))
        qty = converted.stock_quantity if converted is not None else qty_in
        unit_qty = qty_in if converted is not None else None
        unit_name = (line.get("unit") or "").strip() or None if converted is not None else None
        wh, why = _destination(ctx, stock_item(ctx, line["item"]), line.get("warehouse"))
        p = _pair(ctx, pairs, line["item"], wh["id"], posting_date, lock=lock)
        value = receipt_value(qty_in, rate, ctx.currency)
        if value == 0:
            raise Refusal(f"That receipt is worth less than {smallest_unit(ctx.currency)} at that rate.",
                          "receipt_below_minor_unit", unit=smallest_unit(ctx.currency))
        if line.get("value") is not None:
            value = _stated_value(line["value"], value, ctx.currency, n)
        marks = lotmod.item_marks(ctx, line["item"])
        res = lotmod.resolve_receipt_lot(
            ctx, line["item"], item_row["name"], marks, line.get("lot"),
            line.get("expiry"), posting_date, take_number=lock)
        lot_id, lot_number, lot_expiry = res.lot_id, res.number, res.expiry
        warn = res.warning
        if not lock and res.filled_number is not None and res.lot_id is None:
            lot_number = res.filled_number
        got = serials.receipt_numbers(ctx, line["item"], item_row["name"], qty, serial=line.get("serial"),
                                      first_serial=line.get("first_serial"), serial_count=line.get("serial_count"),
                                      seen=seen.setdefault(line["item"], set()), create=lock,
                                      is_tracked=p.serial_tracked)
        if got.numbers:
            units = _serial_receipt_moves(ctx, p, got, value, n, lot_id=lot_id, lot_number=lot_number,
                                          lot_expiry=lot_expiry, warning=warn)
            for unit in units:
                unit.why = why
            moves.extend(units)
            continue
        mv = Move(p, "in", qty, value, n, layer=p.item["method"] == "fifo",
                  lot_id=lot_id, lot_number=lot_number, lot_expiry=lot_expiry,
                  unit=unit_name, unit_qty=unit_qty, warning=warn, why=why)
        if mv.layer:
            mv.merge_into = _merge_target(p, qty, value, lot_id)
        _apply(p, mv)
        moves.append(mv)
    return moves


def _receive_line(ctx: Ctx, mv: Move) -> dict:
    """A received line as its owner shows it: where the goods went, and what they are worth."""
    out: dict = {"warehouse": mv.pair.wh["id"], "name": mv.pair.wh["name"],
                 "value": money_text(mv.value, ctx.currency), "currency": ctx.currency}
    if mv.why is not None:
        out["why"] = mv.why
    rows: list[dict] = []
    if mv.lot_number is not None:
        try:
            item = company_item(ctx, mv.pair.item["item_id"])
            unit_word = item.get("unit") or "unit"
            when = ""
            if mv.lot_expiry is not None:
                exp = mv.lot_expiry
                if not isinstance(exp, date):
                    try:
                        from datetime import date as _d

                        exp = _d.fromisoformat(str(exp))
                    except Exception:
                        exp = None
                if exp is not None:
                    when = f", expiring {exp.day} {exp:%b %Y}"
                else:
                    when = ", no expiry date"
            else:
                when = ", no expiry date"
            rows.append({
                "label": f"Lot {mv.lot_number}",
                "value": f"{qty_text(mv.qty)} {unit_word} in lot {mv.lot_number}{when}",
                "figures": [{"text": qty_text(mv.qty), "kind": "quantity"}],
            })
        except Exception:
            pass
    if mv.unit is not None and mv.unit_qty is not None:
        try:
            item = company_item(ctx, mv.pair.item["item_id"])
            stock_unit = item.get("unit") or "unit"
            rows.append(lotmod.unit_card_row(
                qty_text(mv.unit_qty), mv.unit, qty_text(mv.qty), stock_unit))
        except Exception:
            pass
    if rows:
        out["card_rows"] = rows
    return out


def _serial_receipt_moves(ctx: Ctx, p: Pair, got: serials.ReceiptSerials, value: Decimal, line_no: int, *,
                          lot_id: str | None = None, lot_number: str | None = None, lot_expiry: object | None = None,
                          warning: str | None = None) -> list[Move]:
    """A receipt line of serials into one pair: one move of quantity 1 for each serial, under the line's number,
    the line's value shared between them at the currency's scale; each unit is a FIFO layer of its own. The
    serials come from `serials.receipt_numbers`."""
    moves = []
    for i, (number, share) in enumerate(zip(got.numbers, serials.shares(value, len(got.numbers), ctx.currency))):
        mv = Move(p, "in", ONE, share, line_no, layer=p.item["method"] == "fifo", lot_id=lot_id,
                  lot_number=lot_number, lot_expiry=lot_expiry, warning=warning if i == 0 else None,
                  serial_id=got.ids[i] if got.ids else None, serial_number=number)
        if mv.layer:
            mv.merge_into = _merge_target(p, ONE, share, lot_id)
        _apply(p, mv)
        moves.append(mv)
    return moves


def _receive_lines(ctx: Ctx, moves: list[Move], entry_ids: list[str] | None = None) -> list[dict]:
    """One received line for each input line: a line of serials shows as one line, its units together, with one
    row for its serials. Once written (`entry_ids`, one for each move), each line names its own entries: a line of
    serials has one for each unit, so the owner pairs entries with its lines by these, never by counting."""
    by_line: dict[int, list[int]] = {}
    for at, mv in enumerate(moves):
        by_line.setdefault(mv.line_no, []).append(at)
    out = []
    for of_line in by_line.values():
        group = [moves[at] for at in of_line]
        line = _receive_line(ctx, replace(group[0], qty=sum((mv.qty for mv in group), ZERO),
                                          value=sum((mv.value for mv in group), ZERO)))
        received = [mv.serial_number for mv in group if mv.serial_number is not None]
        if received:
            unit_word = company_item(ctx, group[0].pair.item["item_id"]).get("unit") or "unit"
            line["card_rows"] = [*line.get("card_rows", []), serials.range_row(received, unit_word)]
        if entry_ids is not None:
            line["entry_ids"] = [entry_ids[at] for at in of_line]
        out.append(line)
    return out


def entry_marks(ctx: Ctx, entry_ids: list[str]) -> list[dict]:
    """The company's stock entries named, each with the lot and the serial it moved, by number and by id, and the
    lot's expiry day (`YYYY-MM-DD`) when it has one, in entry id order. An id that is no entry of the company
    gives no row."""
    e, lot, serial = t.entry, lotmod.lot, t.serial
    rows = ctx.conn.execute(
        select(e.c.id.label("entry"), lot.c.number.label("lot"), serial.c.number.label("serial"),
               e.c.lot_id, e.c.serial_id, lot.c.expiry_date).select_from(e)
        .outerjoin(lot, (lot.c.company_id == e.c.company_id) & (lot.c.id == e.c.lot_id))
        .outerjoin(serial, (serial.c.company_id == e.c.company_id) & (serial.c.id == e.c.serial_id))
        .where(e.c.company_id == ctx.company_id, e.c.id.in_(entry_ids)).order_by(e.c.id)).mappings()
    names = ("entry", "lot", "serial", "lot_id", "serial_id")  # plain text keys: only plain data crosses a service
    out = []
    for row in rows:
        one = {name: row[name] for name in names if row[name] is not None}
        if row["expiry_date"] is not None:
            one["expiry"] = row["expiry_date"].isoformat()
        out.append(one)
    return out


def preview_receive(ctx: Ctx, posting_date: date, lines: list[dict]) -> dict:
    moves = _receive_moves(ctx, lines, posting_date, lock=False)
    pairs = {id(mv.pair): mv.pair for mv in moves}.values()
    out: dict = {"lines": _receive_lines(ctx, moves),
                 "ledger_lines": ledger_lines(ctx, moves, inventory_only=True),
                 "read_set": sorted({("stock_head", p.head["id"]) for p in pairs if p.head is not None})}
    warns = [mv.warning for mv in moves if mv.warning]
    if warns:
        out["warnings"] = warns
    return out


def receive_in(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, lines: list[dict], *,
               trusted: Trusted | None = None) -> dict:
    authorize(ctx, trusted, "receive_in")
    moves = _receive_moves(ctx, lines, posting_date, lock=True, first_line=next_line(ctx, voucher_type, voucher_id))
    check_fresh(ctx, list({id(mv.pair): mv.pair for mv in moves}.values()), trusted=trusted)
    out = ledger_lines(ctx, moves, inventory_only=True)
    ids = [_entry_id(ctx, mv, posting_date, voucher_type, voucher_id) for mv in moves]
    contribute(ctx, ("voucher", voucher_type, voucher_id), lines_net(out), trusted)
    res: dict = {"lines": _receive_lines(ctx, moves, ids), "ledger_lines": out, "entry_ids": ids}
    warns = [mv.warning for mv in moves if mv.warning]
    if warns:
        res["warnings"] = warns
    return res


# ---------------------------------------------------------------- returns

def _entry_lot_id(ctx: Ctx, entry_id: str) -> str | None:
    try:
        if not lotmod._entry_lot_cols(ctx):
            return None
    except Exception:
        return None
    from sqlalchemy import column as sa_column
    from sqlalchemy import table as sa_table

    ent = sa_table("stock_ledger_entry", sa_column("id"), sa_column("company_id"), sa_column("lot_id"))
    try:
        return ctx.conn.execute(
            select(ent.c.lot_id).where(ent.c.company_id == ctx.company_id, ent.c.id == entry_id)
        ).scalar_one_or_none()
    except Exception:
        return None


def _entry_unit(ctx: Ctx, entry_id: str) -> tuple[str | None, Decimal | None]:
    try:
        if not lotmod._entry_unit_cols(ctx):
            return None, None
    except Exception:
        return None, None
    from sqlalchemy import column as sa_column
    from sqlalchemy import table as sa_table

    ent = sa_table("stock_ledger_entry", sa_column("id"), sa_column("company_id"),
                   sa_column("unit"), sa_column("unit_qty"))
    try:
        row = ctx.conn.execute(
            select(ent.c.unit, ent.c.unit_qty).where(
                ent.c.company_id == ctx.company_id, ent.c.id == entry_id)
        ).mappings().first()
    except Exception:
        return None, None
    if row is None:
        return None, None
    return row["unit"], row["unit_qty"]


def _serial_original(ctx: Ctx, rows: list, serial: str | None, verb: str) -> dict | None:
    """The entry of a document line that a return names by its serial: one the line issued (or received, for a
    return out); a line of serials that names none is refused with its serials as choices. None when the line holds
    no serials and names none."""
    wanted = serials.given(serial)
    first = rows[0]
    name = company_item(ctx, first["item_id"])["name"]
    serials.check_allowed(name, serials.tracked(ctx, first["item_id"]), wanted)
    numbered = {r["serial_id"]: r for r in rows if r["serial_id"] is not None}
    if wanted is None and not numbered:
        return None
    names = serials.numbers(ctx, list(numbered))
    if wanted is None:
        raise serials.required(name, sorted(names.values()))
    sid = next((sid for sid, number in names.items() if serials.normalize(number) == serials.normalize(wanted)),
               None)
    if sid is None:
        label = serials.document(ctx, first["voucher_type"], first["voucher_id"])
        raise Refusal(f"{wanted} was not {verb} on line {first['line_no']} of {label}.", "serial_not_on_line",
                      serial=wanted, line=first["line_no"], choices=serials.choices(sorted(names.values())))
    return {**numbered[sid], "_serial": names[sid], "_lot_id": numbered[sid]["lot_id"]}


NO_LOT = "no lot"  # the fixed reference of goods that left with no lot


def _lot_numbers(ctx: Ctx, lot_ids: list[str]) -> dict[str, tuple[str, date | None]]:
    """Each lot's number and expiry day, by its id."""
    if not lot_ids:
        return {}
    lot = lotmod.lot
    return {r.id: (r.number, r.expiry_date) for r in ctx.conn.execute(select(lot.c.id, lot.c.number, lot.c.expiry_date)
                                                                     .where(lot.c.company_id == ctx.company_id,
                                                                            lot.c.id.in_(sorted(set(lot_ids)))))}


def _live_issues(ctx: Ctx, voucher_id: str, line_no: int) -> list[dict]:
    """The issue entries of a document line that no reversal has taken back, in entry order."""
    e = t.entry
    rows = ctx.conn.execute(select(e).where(e.c.company_id == ctx.company_id, e.c.voucher_id == voucher_id,
                                            e.c.line_no == line_no, e.c.direction == "out",
                                            e.c.reverses_entry_id.is_(None)).order_by(e.c.seq)).mappings().all()
    return [dict(r) for r in rows]


def returnable(ctx: Ctx, voucher_id: str, line_no: int) -> dict:
    """What can still come back against one document line, one row for each issue entry that is not reversed: the
    lot and the serial it moved, the lot's expiry, the quantity issued and the quantity that can still come back
    (less every return and every return since reversed). A line that moved no lot and no serial has rows with
    neither. The rows keep entry order; an item that is not tracked gives rows with no lot."""
    rows = _live_issues(ctx, voucher_id, line_no)
    if not rows:
        return {"item": None, "rows": []}
    reversed_ = set(ctx.conn.execute(select(t.entry.c.reverses_entry_id).where(
        t.entry.c.reverses_entry_id.in_([r["id"] for r in rows]))).scalars())
    rows = [r for r in rows if r["id"] not in reversed_]
    lots = _lot_numbers(ctx, [r["lot_id"] for r in rows if r.get("lot_id") is not None])
    names = serials.numbers(ctx, [r["serial_id"] for r in rows if r.get("serial_id") is not None])
    out = []
    for r in rows:
        back_qty, _ = returned_against(ctx, r["id"])
        number, expiry = lots.get(r.get("lot_id"), (None, None))
        row = {"entry": r["id"], "qty": qty_text(r["qty"]), "left": qty_text(max(r["qty"] - back_qty, ZERO))}
        if number is not None:
            row["lot"] = number
            row["lot_id"] = r["lot_id"]
            if expiry is not None:
                row["expiry"] = expiry.isoformat()
        if r.get("serial_id") is not None:
            row["serial"] = names.get(r["serial_id"])
            row["serial_id"] = r["serial_id"]
        out.append(row)
    first = rows[0] if rows else None
    item = company_item(ctx, first["item_id"])["name"] if first else None
    unit = (company_item(ctx, first["item_id"]).get("unit") or "unit") if first else "unit"
    return {"item": item, "unit": unit, "rows": out}


def original_issue(ctx: Ctx, voucher_id: str, line_no: int, lot: str | None = None,
                   serial: str | None = None) -> dict:
    """The issue entry a return goes back against, by the line, the lot and the serial it names. A line that left
    from more than one lot, with none named, is a question that gives each lot and what can still come back;
    goods that left with no lot are the lot `no lot`."""
    rows = _live_issues(ctx, voucher_id, line_no)
    if not rows:
        raise Refusal("There is no stock issue for that document line to take goods back against.",
                      "no_original_issue", voucher=voucher_id, line=line_no)
    item_id = rows[0]["item_id"]
    lots = _lot_numbers(ctx, [r["lot_id"] for r in rows if r.get("lot_id") is not None])
    no_lot = lotmod.normalize(lot or "") == lotmod.normalize(NO_LOT) and not any(
        lotmod.normalize(number) == lotmod.normalize(NO_LOT) for number, _ in lots.values())
    if (lot or "").strip() and not no_lot:  # a lot on an item that takes none is refused, a serial or not
        lotmod.check_allowed(company_item(ctx, item_id)["name"], lotmod.item_marks(ctx, item_id), lot, None)
    named = _serial_original(ctx, rows, serial, "issued")
    if named is not None:
        if (lot or "").strip():  # a lot and a serial named together must have left together
            number = lots.get(named.get("lot_id"), (None, None))[0]
            if (number is None) != no_lot or (number is not None and lotmod.normalize(number) != lotmod.normalize(lot)):
                item_name = company_item(ctx, item_id)["name"]
                where = f"Lot {number}" if number is not None else "no lot"
                raise Refusal(f"{named['_serial']} of {item_name} did not leave from lot {lot.strip()}: it left from "
                              f"{where}.", "lot_not_on_line", item=item_name, lot=lot.strip(), serial=named["_serial"])
        return named
    if not (lot or "").strip():
        if len(rows) == 1:
            return dict(rows[0])
        if not lotmod.item_marks(ctx, item_id).tracked:
            return dict(rows[0])
        choices = []
        for r in rows:
            back_qty, _ = returned_against(ctx, r["id"])
            left = qty_text(max(r["qty"] - back_qty, ZERO))
            number = lots.get(r.get("lot_id"), (None, None))[0]
            choices.append({"label": f"Lot {number} ({left} can come back)" if number else
                            f"No lot ({left} can come back)", "ref": number or NO_LOT})
        item_name = company_item(ctx, item_id)["name"]
        raise Refusal(f"{item_name} needs a lot number to take goods back.",
                      "lot_required", item=item_name, choices=choices)
    want = lotmod.normalize(lot or "")
    for r in rows:
        number = lots.get(r.get("lot_id"), (None, None))[0]
        if number is not None and lotmod.normalize(number) == want:
            return {**r, "_lot_id": r["lot_id"]}
    if no_lot:  # goods that left with no lot
        for r in rows:
            if r.get("lot_id") is None:
                return dict(r)
    raise Refusal("There is no stock issue for that document line to take goods back against.",
                  "no_original_issue", voucher=voucher_id, line=line_no)


def _serial_row(ctx: Ctx, out: dict, mv: Move) -> None:
    """A return's card row for its serial, after its lot's."""
    if mv.serial_number is not None:
        unit_word = company_item(ctx, mv.pair.item["item_id"]).get("unit") or "unit"
        out["card_rows"] = [*out.get("card_rows", []), serials.issue_row(mv.serial_number, unit_word)]


def returned_against(ctx: Ctx, issue_id: str) -> tuple[Decimal, Decimal]:
    """What has come back against an issue so far: its returns, less any return since reversed. A value-only entry
    against the same entry (a freight on goods that arrived there, or the undo of one) is no return."""
    e = t.entry
    returns = ctx.conn.execute(select(e.c.id, e.c.qty, e.c.value).where(
        e.c.against_entry_id == issue_id, e.c.direction.not_in(VALUE_ONLY))).all()
    reversed_ = set(ctx.conn.execute(select(e.c.reverses_entry_id).where(
        e.c.reverses_entry_id.in_([r.id for r in returns]))).scalars()) if returns else set()
    live = [r for r in returns if r.id not in reversed_]
    return sum((r.qty for r in live), ZERO), sum((r.value for r in live), ZERO)


def _back_cost(ctx: Ctx, original: dict, back_qty: Decimal, back_value: Decimal, qty: Decimal) -> Decimal:
    """What goods that come back against an issue cost: the cost they left with, part by part, less what the undo
    of a freight took back from that issue since (spread over the units that had not come back then)."""
    undone = undone_from(ctx, [original["id"]])
    if not undone:
        return return_cost(original["qty"], original["value"], back_qty, back_value, qty, ctx.currency)

    def part(value: Decimal, done: Decimal, whole: Decimal) -> Decimal:
        return value if done == whole else _rounded(value, done, whole, ctx.currency)

    issued, value = original["qty"], original["value"]
    cost = part(value, back_qty + qty, issued) - part(value, back_qty, issued)
    for row in undone:
        since = max(back_qty - (issued - row["qty"]), ZERO)
        cost -= part(row["value"], min(since + qty, row["qty"]), row["qty"]) - part(row["value"], since, row["qty"])
    return max(cost, ZERO)


def _return_move(ctx: Ctx, original: dict, posting_date: date, qty_value: object, *, lock: bool) -> Move:
    qty = parse_qty(qty_value)  # validate the positive quantity
    if original["reverses_entry_id"] is not None or ctx.conn.execute(select(t.entry.c.id).where(
            t.entry.c.reverses_entry_id == original["id"])).first():
        raise Refusal("That issue has been reversed; nothing can come back against it.", "issue_reversed")
    if original.get("_serial") is not None:
        serials.quantity_one(original["_serial"], qty)
    p = _pair(ctx, {}, original["item_id"], original["warehouse_id"], posting_date, lock=lock)
    back_qty, back_value = returned_against(ctx, original["id"])
    if back_qty + qty > original["qty"]:  # never return more than the original issue
        raise Refusal(f"Only {qty_text(original['qty'] - back_qty)} of the {qty_text(original['qty'])} issued can "
                      f"still come back.", "return_exceeds_issue", issued=qty_text(original["qty"]),
                      returned=qty_text(back_qty))
    cost = _back_cost(ctx, original, back_qty, back_value, qty)
    lot_id = original.get("_lot_id") or _entry_lot_id(ctx, original["id"])
    mv = Move(p, "in", qty, cost, 1, against=original["id"], layer=p.item["method"] == "fifo",
              lot_id=lot_id, serial_id=original.get("serial_id"), serial_number=original.get("_serial"))
    _apply(p, mv)  # a return keeps its own group: it never merges into an open group
    return mv


def preview_return(ctx: Ctx, posting_date: date, voucher_id: str, line_no: int, qty: object,
                   lot: str | None = None, serial: str | None = None) -> dict:
    original = original_issue(ctx, voucher_id, line_no, lot, serial)
    mv = _return_move(ctx, original, posting_date, qty, lock=False)
    out: dict = {"cost": money_text(mv.value, ctx.currency), "ledger_lines": ledger_lines(ctx, [mv]),
                 "currency": ctx.currency,
                 "read_set": sorted({("stock_head", mv.pair.head["id"]), ("stock_ledger_entry", original["id"])})}
    if mv.lot_id is not None:
        try:
            lrow = ctx.conn.execute(
                select(lotmod.lot.c.number, lotmod.lot.c.expiry_date).where(
                    lotmod.lot.c.company_id == ctx.company_id, lotmod.lot.c.id == mv.lot_id)
            ).mappings().first()
            if lrow is not None:
                item = company_item(ctx, original["item_id"])
                unit_word = item.get("unit") or "unit"
                out["card_rows"] = [lotmod.return_lot_row(lrow["number"], fmt_qty(mv.qty), unit_word,
                                                          lrow["expiry_date"])]
        except Exception:
            pass
    _serial_row(ctx, out, mv)
    return out


def return_in(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, original_voucher: str,
              line_no: int, qty: object, *, trusted: Trusted | None = None, lot: str | None = None,
              serial: str | None = None) -> dict:
    authorize(ctx, trusted, "return_in")
    original = original_issue(ctx, original_voucher, line_no, lot, serial)
    mv = _return_move(ctx, original, posting_date, qty, lock=True)
    check_fresh(ctx, [mv.pair], [("stock_ledger_entry", original["id"])], trusted=trusted)
    out = ledger_lines(ctx, [mv])
    eid = _entry_id(ctx, mv, posting_date, voucher_type, voucher_id)
    contribute(ctx, ("voucher", voucher_type, voucher_id), lines_net(out), trusted)
    res: dict = {"cost": money_text(mv.value, ctx.currency), "currency": ctx.currency,
                 "ledger_lines": out, "entry_id": eid}
    if mv.lot_id is not None:
        try:
            lrow = ctx.conn.execute(
                select(lotmod.lot.c.number, lotmod.lot.c.expiry_date).where(
                    lotmod.lot.c.company_id == ctx.company_id, lotmod.lot.c.id == mv.lot_id)
            ).mappings().first()
            if lrow is not None:
                item = company_item(ctx, original["item_id"])
                unit_word = item.get("unit") or "unit"
                res["card_rows"] = [lotmod.return_lot_row(lrow["number"], fmt_qty(mv.qty), unit_word,
                                                          lrow["expiry_date"])]
        except Exception:
            pass
    _serial_row(ctx, res, mv)
    return res


# ---------------------------------------------------------------- returns out (goods sent back against a receipt)

def original_receipt(ctx: Ctx, voucher_id: str, line_no: int, lot: str | None = None,
                     serial: str | None = None) -> dict:
    """The receipt entry a return out goes back against: direction `in`, no `against_entry_id`, not a reversal's
    mirror, and not an opening, count or write-off entry (those never come back through a document). What is left
    is a goods-received line, an internal receipt line, or a line the goods-in pair wrote under its owner's voucher.
    A line of serials holds one entry for each serial: the return names the one it sends back."""
    e = t.entry
    rows = ctx.conn.execute(select(e).where(e.c.company_id == ctx.company_id, e.c.voucher_id == voucher_id,
                                            e.c.line_no == line_no, e.c.direction == "in",
                                            e.c.against_entry_id.is_(None), e.c.reverses_entry_id.is_(None),
                                            e.c.voucher_type.notin_(("stock_opening", "stock_count",
                                                                      "stock_write_off"))).order_by(e.c.seq)
                            ).mappings().all()
    if not rows:
        raise Refusal("There is no stock receipt for that document line to return goods against.",
                      "no_original_receipt", voucher=voucher_id, line=line_no)
    named = _serial_original(ctx, rows, serial, "received")
    if named is not None:
        return named
    out = dict(rows[0])
    if (lot or "").strip():
        try:
            marks = lotmod.item_marks(ctx, out["item_id"])
            lotmod.check_allowed(company_item(ctx, out["item_id"])["name"], marks, lot, None)
        except Refusal:
            raise
        except Exception:
            pass
        lid = _entry_lot_id(ctx, out["id"])
        if lid is not None:
            try:
                lrow = ctx.conn.execute(
                    select(lotmod.lot.c.number).where(
                        lotmod.lot.c.company_id == ctx.company_id, lotmod.lot.c.id == lid)
                ).scalar_one_or_none()
                if lrow is None or lotmod.normalize(lrow) != lotmod.normalize(lot or ""):
                    raise Refusal("There is no stock receipt for that document line to return goods against.",
                                  "no_original_receipt", voucher=voucher_id, line=line_no)
                out["_lot_id"] = lid
            except Refusal:
                raise
            except Exception:
                pass
    else:
        try:
            out["_lot_id"] = _entry_lot_id(ctx, out["id"])
        except Exception:
            pass
    return out


def _return_out_groups(ctx: Ctx, original_id: str, groups: list[Group]) -> list[Group]:
    """The pair's FIFO groups with the receipt's own layer group first, the rest oldest first; a return out takes
    from its own receipt before it takes from older groups."""
    own = ctx.conn.execute(select(t.layer.c.group_id).where(
        t.layer.c.entry_id == original_id)).scalar_one_or_none()
    if own is None:
        return groups
    return [g for g in groups if g.id == own] + [g for g in groups if g.id != own]


def _receipt_cost(ctx: Ctx, original: dict, qty: Decimal) -> Decimal:
    """The receipt's pro-rata cost for this return, replayed from quantities alone: each live return out against
    the receipt in sequence, then this one, through `return_cost`. Earlier costs (capped, or taken from other
    groups under FIFO) never feed it, so part returns always add up to the receipt's value."""
    e = t.entry
    rows = ctx.conn.execute(select(e.c.id, e.c.qty).where(
        e.c.against_entry_id == original["id"], e.c.direction.not_in(VALUE_ONLY)).order_by(e.c.seq)).all()
    mirrored = set(ctx.conn.execute(select(e.c.reverses_entry_id).where(
        e.c.reverses_entry_id.in_([r.id for r in rows]))).scalars()) if rows else set()
    chain_qty, chain_value = ZERO, ZERO
    for step_qty in [r.qty for r in rows if r.id not in mirrored]:
        chain_value += return_cost(original["qty"], original["value"], chain_qty, chain_value, step_qty,
                                   ctx.currency)
        chain_qty += step_qty
    return return_cost(original["qty"], original["value"], chain_qty, chain_value, qty, ctx.currency)


def _return_out_move(ctx: Ctx, original: dict, posting_date: date, qty_value: object, *,
                     lock: bool, lot: str | None = None, unit: str | None = None) -> tuple[Move, Decimal]:
    qty_in = parse_qty(qty_value)
    if unit is None:
        qty, unit_qty, unit_name = qty_in, None, None
    else:
        item_row = company_item(ctx, original["item_id"])
        converted = lotmod.convert_quantity(ctx, item_row, str(qty_value), unit)
        qty = converted.stock_quantity if converted is not None else qty_in
        unit_qty = qty_in if converted is not None else None
        unit_name = (unit or "").strip() or None if converted is not None else None
    if original["reverses_entry_id"] is not None or ctx.conn.execute(select(t.entry.c.id).where(
            t.entry.c.reverses_entry_id == original["id"])).first():
        raise Refusal("That receipt has been reversed; nothing can go back against it.", "receipt_reversed")
    if original.get("_serial") is not None:  # one unit, still on hand where it came in
        serials.quantity_one(original["_serial"], qty)
        if original["serial_id"] not in serials.on_hand(ctx, original["item_id"], original["warehouse_id"]):
            raise serials.not_on_hand(ctx, original["item_id"], original["_serial"], original["warehouse_id"])
    p = _pair(ctx, {}, original["item_id"], original["warehouse_id"], posting_date, lock=lock)
    back_qty, _ = returned_against(ctx, original["id"])
    if back_qty + qty > original["qty"]:  # never send back more than the receipt brought in
        raise Refusal(f"Only {qty_text(original['qty'] - back_qty)} of the {qty_text(original['qty'])} received can "
                      f"still go back.", "return_exceeds_receipt", received=qty_text(original["qty"]),
                      returned=qty_text(back_qty))
    if qty > p.qty:  # never negative stock
        raise _short(ctx, original["item_id"], original["warehouse_id"], qty, p.qty)
    lot_id = original.get("_lot_id")
    if (lot or "").strip():
        found = lotmod.find_lot_or_none(ctx, original["item_id"], lot or "")
        if found is not None:
            lot_id = found["id"]
    if lot_id is not None:  # a lot gives the supplier at most what it holds in this warehouse
        hand = next((h for h in lotmod.lots_on_hand(ctx, original["item_id"], original["warehouse_id"], valued=False)
                     if h.lot_id == lot_id), None)
        held = hand.qty if hand is not None else ZERO
        if qty > held:
            number = hand.number if hand is not None else lotmod.lot_number(ctx, lot_id)
            raise Refusal(f"Lot {number} of {company_item(ctx, original['item_id'])['name']} holds "
                          f"{fmt_qty(held)} in {p.wh['name']}, less than {fmt_qty(qty)}.",
                          "lot_short", lot=number, on_hand=fmt_qty(held))
    receipt_cost = _receipt_cost(ctx, original, qty)
    if p.item["method"] == "fifo":
        groups = _return_out_groups(ctx, original["id"], p.groups)
        if lot_id is not None:
            subset = [g for g in groups if p.group_lots.get(g.id) == lot_id]
            if subset:
                groups = subset
        takes = fifo_take(groups, qty, ctx.currency)
        mv = Move(p, "out", qty, sum((v for _, _, v in takes), ZERO), 1, takes=takes, against=original["id"],
                  lot_id=lot_id, unit=unit_name, unit_qty=unit_qty)
    else:
        cost = p.value if qty == p.qty else min(receipt_cost, p.value)
        mv = Move(p, "out", qty, cost, 1, against=original["id"],
                  lot_id=lot_id, unit=unit_name, unit_qty=unit_qty)
    mv.serial_id, mv.serial_number = original.get("serial_id"), original.get("_serial")
    _apply(p, mv)
    return mv, receipt_cost


def preview_return_out(ctx: Ctx, posting_date: date, voucher_id: str, line_no: int, qty: object,
                       lot: str | None = None, unit: str | None = None, serial: str | None = None) -> dict:
    original = original_receipt(ctx, voucher_id, line_no, lot, serial)
    mv, receipt_cost = _return_out_move(ctx, original, posting_date, qty, lock=False, lot=lot, unit=unit)
    out: dict = {"cost": money_text(mv.value, ctx.currency), "receipt_cost": money_text(receipt_cost, ctx.currency),
                 "ledger_lines": ledger_lines(ctx, [mv], inventory_only=True), "currency": ctx.currency,
                 "read_set": sorted({("stock_head", mv.pair.head["id"]), ("stock_ledger_entry", original["id"])})}
    rows: list[dict] = []
    if mv.lot_id is not None:
        try:
            lrow = ctx.conn.execute(
                select(lotmod.lot.c.number, lotmod.lot.c.expiry_date).where(
                    lotmod.lot.c.company_id == ctx.company_id, lotmod.lot.c.id == mv.lot_id)
            ).mappings().first()
            if lrow is not None:
                item = company_item(ctx, original["item_id"])
                picks = [lotmod.Pick(mv.lot_id, lrow["number"], lrow["expiry_date"], mv.qty)]
                rows.extend(lotmod.lot_card_rows(picks, item.get("unit") or "unit"))
        except Exception:
            pass
    if mv.unit is not None and mv.unit_qty is not None:
        try:
            item = company_item(ctx, original["item_id"])
            rows.append(lotmod.unit_card_row(
                qty_text(mv.unit_qty), mv.unit, qty_text(mv.qty), item.get("unit") or "unit"))
        except Exception:
            pass
    if rows:
        out["card_rows"] = rows
    _serial_row(ctx, out, mv)
    return out


def return_out(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, original_voucher: str,
               line_no: int, qty: object, *, trusted: Trusted | None = None,
               lot: str | None = None, unit: str | None = None, serial: str | None = None) -> dict:
    authorize(ctx, trusted, "return_out")
    original = original_receipt(ctx, original_voucher, line_no, lot, serial)
    mv, receipt_cost = _return_out_move(ctx, original, posting_date, qty, lock=True, lot=lot, unit=unit)
    check_fresh(ctx, [mv.pair], [("stock_ledger_entry", original["id"])], trusted=trusted)
    out = ledger_lines(ctx, [mv], inventory_only=True)
    eid = _entry_id(ctx, mv, posting_date, voucher_type, voucher_id)
    contribute(ctx, ("voucher", voucher_type, voucher_id), lines_net(out), trusted)
    res: dict = {"cost": money_text(mv.value, ctx.currency), "receipt_cost": money_text(receipt_cost, ctx.currency),
                 "currency": ctx.currency, "ledger_lines": out, "entry_id": eid}
    rows: list[dict] = []
    if mv.lot_id is not None:
        try:
            lrow = ctx.conn.execute(
                select(lotmod.lot.c.number, lotmod.lot.c.expiry_date).where(
                    lotmod.lot.c.company_id == ctx.company_id, lotmod.lot.c.id == mv.lot_id)
            ).mappings().first()
            if lrow is not None:
                item = company_item(ctx, original["item_id"])
                picks = [lotmod.Pick(mv.lot_id, lrow["number"], lrow["expiry_date"], mv.qty)]
                rows.extend(lotmod.lot_card_rows(picks, item.get("unit") or "unit"))
        except Exception:
            pass
    if mv.unit is not None and mv.unit_qty is not None:
        try:
            item = company_item(ctx, original["item_id"])
            rows.append(lotmod.unit_card_row(
                qty_text(mv.unit_qty), mv.unit, qty_text(mv.qty), item.get("unit") or "unit"))
        except Exception:
            pass
    if rows:
        res["card_rows"] = rows
    _serial_row(ctx, res, mv)
    return res



# ---------------------------------------------------------------- receipts (the stock plugin's own voucher)

def _receipt_amount(ctx: Ctx, item_id: str, qty_value: object, rate_value: object | None, *,
                    unit: str | None, unit_qty: object | None,
                    value: Decimal | None) -> tuple[Decimal, Decimal, Decimal | None]:
    """A receipt's stock quantity, its value, and its quantity in the line's unit: at a given value, or the
    quantity times the rate in the line's unit."""
    if value is not None:
        qty = parse_qty(qty_value)
        use_value = value
    elif unit is None:
        qty, rate = parse_qty(qty_value), parse_qty(rate_value, "rate")
        use_value = receipt_value(qty, rate, ctx.currency)
    else:
        qty_in = parse_qty(qty_value)
        rate = parse_qty(rate_value, "rate") if rate_value is not None else None
        if rate is None:
            raise Refusal("A receipt needs a rate or a value.", "rate_missing")
        item_row = company_item(ctx, item_id)
        converted = lotmod.convert_quantity(ctx, item_row, str(qty_value), unit)
        qty = converted.stock_quantity if converted is not None else qty_in
        use_value = receipt_value(qty_in, rate, ctx.currency)
        if converted is not None and unit_qty is None:
            unit_qty = qty_in
    uq = parse_qty(unit_qty) if unit_qty is not None and not isinstance(unit_qty, Decimal) else unit_qty
    return qty, use_value, uq


def _worth_something(ctx: Ctx, value: Decimal) -> None:
    if value == 0:
        raise Refusal(f"That receipt is worth less than {smallest_unit(ctx.currency)} at that rate.",
                      "receipt_below_minor_unit", unit=smallest_unit(ctx.currency))


def _receipt_move(ctx: Ctx, item_id: str, warehouse_id: str, qty_value: object, rate_value: object | None,
                  posting_date: date, *, lock: bool, lot_id: str | None = None,
                  unit: str | None = None, unit_qty: object | None = None,
                  value: Decimal | None = None, pairs: dict | None = None,
                  serial_id: str | None = None, serial_number: str | None = None, each_undone: bool = False) -> Move:
    """One receipt move at a rate or at a given value, with a lot and a unit; with a serial, one unit of it (a
    serial received again goes through `serials.receipt_numbers` first; a serial moved between warehouses keeps
    the id its issue gave). `each_undone`: see `check_date`."""
    qty, use_value, uq = _receipt_amount(ctx, item_id, qty_value, rate_value, unit=unit, unit_qty=unit_qty,
                                         value=value)
    p = _pair(ctx, {} if pairs is None else pairs, item_id, warehouse_id, posting_date, lock=lock,
              each_undone=each_undone)
    _worth_something(ctx, use_value)
    if serial_number is not None:
        serials.quantity_one(serial_number, qty)
    mv = Move(p, "in", qty, use_value, 1, layer=p.item["method"] == "fifo",
              lot_id=lot_id, unit=unit, unit_qty=uq, serial_id=serial_id, serial_number=serial_number)
    if mv.layer:
        mv.merge_into = _merge_target(p, qty, use_value, lot_id)
    _apply(p, mv)
    return mv


def _receipt_moves(ctx: Ctx, item_id: str, warehouse_id: str, qty_value: object, rate_value: object | None,
                   posting_date: date, *, lock: bool, lot_id: str | None = None,
                   unit: str | None = None, unit_qty: object | None = None,
                   value: Decimal | None = None, pairs: dict | None = None,
                   received: serials.ReceiptSerials | None = None, line_no: int = 1) -> list[Move]:
    """One receipt line as its moves, valued as `_receipt_move` values them. Without serials: its one move. With a
    list of serials (new numbers from `serials.receipt_numbers`, with their rows on a commit; or numbers already
    on hand that a move carries over, with their ids): one move of quantity 1 for each, the line's value shared
    between them at the currency's scale. The count of serials is the line's stock quantity."""
    if received is None or not received.numbers:
        mv = _receipt_move(ctx, item_id, warehouse_id, qty_value, rate_value, posting_date, lock=lock,
                           lot_id=lot_id, unit=unit, unit_qty=unit_qty, value=value, pairs=pairs)
        mv.line_no = line_no
        return [mv]
    qty, use_value, _ = _receipt_amount(ctx, item_id, qty_value, rate_value, unit=unit, unit_qty=unit_qty,
                                        value=value)
    if qty != len(received.numbers):
        raise Refusal(f"{len(received.numbers)} serials do not match the quantity {fmt_qty(qty)}.",
                      "serial_count_mismatch", count=str(len(received.numbers)), quantity=fmt_qty(qty))
    p = _pair(ctx, {} if pairs is None else pairs, item_id, warehouse_id, posting_date, lock=lock)
    _worth_something(ctx, use_value)
    return _serial_receipt_moves(ctx, p, received, use_value, line_no, lot_id=lot_id)


def receive(ctx: Ctx, voucher_id: str, item_id: str, warehouse_id: str, qty: object, rate: object,
            posting_date: date, *, trusted: Trusted | None = None) -> dict:
    """Stock received into a warehouse at a rate (voucher type `stock_receipt`): its row, and its posting, inventory
    debit and stock received not billed credit, checked whole before anything is written. Only the stock plugin's
    own card, or a trusted caller, receives stock."""
    authorize(ctx, trusted, "receive")
    mv = _receipt_move(ctx, item_id, warehouse_id, qty, rate, posting_date, lock=True)
    check_fresh(ctx, [mv.pair], trusted=trusted)
    out = ledger_lines(ctx, [mv], srnb=True)
    lines = [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"])) for ln in out]
    ledger.check_post(ctx, posting_date, "stock_receipt", voucher_id, lines)  # validate the whole posting
    eid = _entry_id(ctx, mv, posting_date, "stock_receipt", voucher_id)
    ledger.post(ctx, posting_date, "stock_receipt", voucher_id, lines)
    return {"value": money_text(mv.value, ctx.currency), "currency": ctx.currency,
            "ledger_lines": out, "entry_id": eid}


# ---------------------------------------------------------------- reversal

def _voucher_entries(ctx: Ctx, voucher_type: str, voucher_id: str) -> list[dict]:
    """The voucher's own entries (not the mirrors), by line number, then item, warehouse and sequence: the database
    returns rows in no fixed order, and the pairs of a reversal are planned in the order of these."""
    e = t.entry
    rows = ctx.conn.execute(select(e).where(e.c.company_id == ctx.company_id, e.c.voucher_type == voucher_type,
                                            e.c.voucher_id == voucher_id, e.c.reverses_entry_id.is_(None))).mappings()
    return sorted((dict(r) for r in rows),
                  key=lambda r: (r["line_no"], r["item_id"], r["warehouse_id"], r["seq"]))


def _undone_freights(ctx: Ctx, ids: set[str]) -> set[str]:
    """The landed costs among `ids` that were undone."""
    if not ids:
        return set()
    rev = t.landed_cost_reversal
    return set(ctx.conn.execute(select(rev.c.landed_cost_id).where(
        rev.c.company_id == ctx.company_id, rev.c.landed_cost_id.in_(sorted(ids)))).scalars())


def _netted_after(ctx: Ctx, item_id: str, wh_id: str, after_seq: int,
                  reversed_first: tuple[tuple[str, str], ...]) -> bool:
    """Whether every movement of the item in the warehouse after `after_seq` leaves the stock as it was before it: an
    entry of a voucher that the same commit reverses first (`reversed_first`), an entry and its reversal both after
    it, or the value entries of a freight that was undone, when what it put in and what its undo took out there add
    up to zero (in the same cost group under FIFO). Any other movement after it is a later movement of that stock."""
    e = t.entry
    later = [dict(r) for r in ctx.conn.execute(
        select(e.c.id, e.c.direction, e.c.value, e.c.against_entry_id, e.c.voucher_type, e.c.voucher_id,
               e.c.reverses_entry_id).where(
            e.c.company_id == ctx.company_id, e.c.item_id == item_id, e.c.warehouse_id == wh_id,
            e.c.seq > after_seq)).mappings()]
    ids = {r["id"] for r in later}
    mirrored = {r["reverses_entry_id"] for r in later if r["reverses_entry_id"] is not None}
    first = set(reversed_first)
    rest = [r for r in later if not ((r["voucher_type"], r["voucher_id"]) in first or r["id"] in mirrored
                                     or r["reverses_entry_id"] in ids)]
    if not rest:
        return True
    if any(r["direction"] not in ("adj", "cut") or r["voucher_type"].removesuffix(":reversal") != FREIGHT_VOUCHER
           for r in rest):
        return False
    undone = _undone_freights(ctx, {r["voucher_id"] for r in rest})
    if any(r["voucher_id"] not in undone for r in rest):
        return False
    groups = dict(ctx.conn.execute(select(t.layer.c.entry_id, t.layer.c.group_id).where(
        t.layer.c.entry_id.in_(sorted({r["against_entry_id"] for r in rest})))).all())
    sums: dict[tuple[str, str | None], Decimal] = {}
    for r in rest:
        key = (r["voucher_id"], groups.get(r["against_entry_id"]))
        sums[key] = sums.get(key, ZERO) + (r["value"] if r["direction"] == "adj" else -r["value"])
    return not any(sums.values())


def _freight_in_the_way(ctx: Ctx, item_id: str, wh_id: str, after_seq: int) -> str | None:
    """The number of a live freight whose value entry came after `after_seq` in the place, when only live freights
    stand in the way there: every other later movement leaves the stock as it was."""
    e = t.entry
    later = [dict(r) for r in ctx.conn.execute(
        select(e.c.id, e.c.direction, e.c.voucher_type, e.c.voucher_id, e.c.reverses_entry_id).where(
            e.c.company_id == ctx.company_id, e.c.item_id == item_id, e.c.warehouse_id == wh_id,
            e.c.seq > after_seq)).mappings()]
    mirrored = {r["reverses_entry_id"] for r in later if r["reverses_entry_id"] is not None}
    standing = [r for r in later if r["reverses_entry_id"] is None and r["id"] not in mirrored]
    if not standing or any(r["direction"] != "adj" or r["voucher_type"] != FREIGHT_VOUCHER for r in standing):
        return None
    if _undone_freights(ctx, {standing[0]["voucher_id"]}):
        return None
    return ctx.conn.execute(select(t.landed_cost.c.number).where(
        t.landed_cost.c.company_id == ctx.company_id,
        t.landed_cost.c.id == standing[0]["voucher_id"])).scalar_one_or_none()


def _freight_on(ctx: Ctx, entries: list[dict]) -> tuple[str, str] | None:
    """The number of the first live freight that names one of the incoming entries, and that entry; whether or not
    the freight put anything in stock (on goods all gone it went to cost of goods). A freight names only goods in."""
    ids = [x["id"] for x in entries if x["direction"] == "in"]
    if not ids:
        return None
    line = t.landed_cost_line
    named = ctx.conn.execute(select(line.c.landed_cost_id, line.c.receipt_entry_id).where(
        line.c.company_id == ctx.company_id, line.c.receipt_entry_id.in_(ids))).all()
    if not named:
        return None
    lc = t.landed_cost
    live = ctx.conn.execute(select(lc.c.id, lc.c.number).where(
        lc.c.company_id == ctx.company_id, lc.c.id.in_(sorted({r.landed_cost_id for r in named})),
        ~select(t.landed_cost_reversal.c.id).where(t.landed_cost_reversal.c.landed_cost_id == lc.c.id).exists()
    ).order_by(lc.c.number)).first()
    if live is None:
        return None
    return live.number, next(r.receipt_entry_id for r in named if r.landed_cost_id == live.id)


# The words when the undo of a freight took money back from the goods a document took: the mirror of the document
# would bring that freight back into stock. A move, a write-off and a count get their own words from their cancel.
_UNDONE_WAYS = {
    "sales_invoice": ("sale", "Issue a credit note to take the goods back."),
    "sales_delivery": ("delivery", "Record a sales return."),
    "maint_visit_issue": ("visit", ""),
}


def undone_from(ctx: Ctx, issue_ids: list[str]) -> list[dict]:
    """What the undo of a freight took back from these issues: for each, the landed cost, the quantity of the issue
    that had not come back then, and the value taken back."""
    if not issue_ids:
        return []
    u = t.landed_cost_undone
    return [dict(r) for r in ctx.conn.execute(select(u.c.landed_cost_id, u.c.issue_entry_id, u.c.qty, u.c.value).where(
        u.c.company_id == ctx.company_id, u.c.issue_entry_id.in_(issue_ids))).mappings()]


def _refuse_undone_freight(ctx: Ctx, voucher_type: str, entries: list[dict]) -> None:
    """Refuse the undo of a document whose goods carried a freight that was undone since: its mirror would bring
    that freight back. The words name the freight, and say the way on where one exists."""
    taken = undone_from(ctx, [x["id"] for x in entries if x["direction"] == "out"])
    if not taken:
        return
    number = ctx.conn.execute(select(t.landed_cost.c.number).where(
        t.landed_cost.c.company_id == ctx.company_id,
        t.landed_cost.c.id == taken[0]["landed_cost_id"])).scalar_one()
    kind, way = _UNDONE_WAYS.get(voucher_type, ("document", ""))
    text = (f"{number} was undone after this {kind}, so the {kind} can no longer be cancelled."
            if kind != "document" else f"{number} was undone after this document, so it can no longer be cancelled.")
    x = next(x for x in entries if x["id"] == taken[0]["issue_entry_id"])
    extra = {"points_to": POINTS_TO_CREDIT_NOTE} if voucher_type == "sales_invoice" else {}
    raise Refusal(f"{text} {way}".strip(), "not_latest", item=x["item_id"], warehouse=x["warehouse_id"],
                  landed_cost=number, **extra)


def _reverse_moves(ctx: Ctx, voucher_type: str, voucher_id: str, reversal_date: date, *, lock: bool,
                   reversed_first: tuple[tuple[str, str], ...] | None = None,
                   state: dict | None = None) -> list[Move]:
    """The mirror of every entry of the voucher, while its movements are the latest of each item in its warehouse.
    Movements after them that leave the stock as it was do not count: an entry with its reversal (a freight that was
    undone, a sale that was cancelled), and those of the vouchers the same commit reverses first (`reversed_first`).
    While a live freight names an entry of the voucher, or only a live freight stands in the way, the refusal names
    it. `state` carries the pairs
    and the bin figures from one plan to the next, for a preview that plans first the reversals the same commit makes
    before this one: its checks then see the stock and the bins as those mirrors leave them."""
    entries = _voucher_entries(ctx, voucher_type, voucher_id)
    if not entries:
        raise Refusal("That document moved no stock.", "nothing_to_reverse")
    e = t.entry
    if ctx.conn.execute(select(e.c.id).where(e.c.reverses_entry_id.in_([x["id"] for x in entries]))).first():
        raise Refusal("That document's stock has already been reversed.", "already_reversed")
    _refuse_undone_freight(ctx, voucher_type, entries)
    freight = _freight_on(ctx, entries)
    if freight is not None:
        x = next(x for x in entries if x["id"] == freight[1])
        raise Refusal(f"{freight[0]} added freight to these goods after this document. Undo {freight[0]} first.",
                      "not_latest", item=x["item_id"], warehouse=x["warehouse_id"], landed_cost=freight[0])
    state = {} if state is None else state
    pairs: dict = state.setdefault("pairs", {})
    binned: dict = state.setdefault("binned", {})
    in_bins: dict = state.setdefault("in_bins", {})
    moves = []
    by_pair: dict[tuple[str, str], list[dict]] = {}
    for x in entries:
        by_pair.setdefault((x["item_id"], x["warehouse_id"]), []).append(x)
    for (item_id, wh_id), rows in by_pair.items():
        p = _pair(ctx, pairs, item_id, wh_id, reversal_date, lock=lock, dated=False)  # validate the item, its kind and the warehouse
        seqs = sorted(r["seq"] for r in rows)
        # only while its movements are the latest: the pair's last contiguous run, nothing from another voucher after
        if seqs != list(range(seqs[0], seqs[-1] + 1)) or (
                seqs[-1] != p.head["last_seq"]
                and not _netted_after(ctx, item_id, wh_id, seqs[-1], reversed_first or ())):
            outgoing = all(r["direction"] == "out" for r in rows)
            freight = _freight_in_the_way(ctx, item_id, wh_id, seqs[-1])
            if freight is not None:
                raise Refusal(f"{freight} added freight to these goods after this document. Undo {freight} first.",
                              "not_latest", item=item_id, warehouse=wh_id, landed_cost=freight)
            raise Refusal("Stock has moved since this document; issue a credit note to take the goods back."
                          if outgoing else "Stock has moved since this document, so it cannot be reversed.",
                          "not_latest", item=item_id, warehouse=wh_id,
                          **({"points_to": POINTS_TO_CREDIT_NOTE} if outgoing else {}))
        check_date(ctx, reversal_date, p.head, undoes=rows[0]["posting_date"] if len(
            {r["posting_date"] for r in rows}) == 1 else None)  # an open period, not before the pair's last movement
        for r in sorted(rows, key=lambda r: r["seq"], reverse=True):  # descending sequence per pair
            keep_lot = _entry_lot_id(ctx, r["id"])
            keep_unit, keep_uqty = _entry_unit(ctx, r["id"])
            mv = Move(p, "in" if r["direction"] == "out" else "out", r["qty"], r["value"], r["line_no"],
                      reverses=r["id"], original=r, lot_id=keep_lot, unit=keep_unit, unit_qty=keep_uqty,
                      serial_id=r.get("serial_id"))
            if p.item["method"] == "fifo":
                if r["direction"] == "out":  # a reversed issue gives each take back to its group
                    mv.give_backs = [(x["group_id"], x["qty"], x["value"]) for x in ctx.conn.execute(
                        select(t.take).where(t.take.c.entry_id == r["id"], t.take.c.kind == "take")).mappings()]
                else:  # a reversed receipt or return takes its own layer out of its group
                    layer = ctx.conn.execute(select(t.layer).where(t.layer.c.entry_id == r["id"])).mappings().one()
                    mv.take_layer = layer["id"]
                    mv.takes = [(layer["group_id"], layer["qty"], layer["value"])]
            mv.bins = entry_bin_parts(ctx, r["id"])  # the original's own bins: the mirror undoes its move there
            _check_bin_parts(ctx, p, mv, binned, in_bins)
            if mv.direction == "out":  # the part no bin took in comes only from the stock outside bins
                check_outside_bins(ctx, p, mv.qty, binned, {}, from_bins=sum((b["qty"] for b in mv.bins), ZERO),
                                   way="Move it out of the bin first, then reverse.")
            _apply(p, mv)
            if mv.take_layer is not None:
                mv.takes = []  # written once, as the layer's take (_fifo_rows)
            moves.append(mv)
    return moves


def entry_bin_parts(ctx: Ctx, entry_id: str) -> list[dict]:
    """The entry-bin rows of an entry, in bin code order: each bin its goods entered or left, with the bin's code,
    its active mark and the quantity. None for an entry outside bins, or written before entries had rows."""
    eb, bn = t.entry_bin, t.bin
    held = {r["bin_id"]: Decimal(r["qty"]) for r in ctx.conn.execute(select(eb.c.bin_id, eb.c.qty).where(
        eb.c.company_id == ctx.company_id, eb.c.entry_id == entry_id)).mappings()}
    if not held:
        return []
    bins = ctx.conn.execute(select(bn.c.id, bn.c.code, bn.c.active).where(
        bn.c.company_id == ctx.company_id, bn.c.id.in_(list(held)))).mappings()
    return sorted(({"bin": r["id"], "code": r["code"], "active": r["active"], "qty": held[r["id"]]} for r in bins),
                  key=lambda r: r["code"])


def _bin_holds(ctx: Ctx, item_id: str, bin_id: str) -> Decimal:
    """What one bin holds of the item now; zero where it never held it."""
    held = ctx.conn.execute(select(t.bin_stock.c.qty).where(
        t.bin_stock.c.company_id == ctx.company_id, t.bin_stock.c.bin_id == bin_id,
        t.bin_stock.c.item_id == item_id)).scalar_one_or_none()
    return Decimal(held) if held is not None else ZERO


def _check_bin_parts(ctx: Ctx, p: Pair, mv: Move, binned: dict, in_bins: dict) -> None:
    """The per-bin holds check of a reversal's mirror that follows its original's bins, before anything is written:
    goods it puts back go only into an active bin (`bin_inactive`, in the bin rule's words), and goods it takes out
    never take a bin below zero (`bin_short`, naming the bin). `in_bins` keeps, for each bin the reversal touches,
    what it holds now plus what earlier mirrors of the reversal put in, and what they take out (with those of the
    reversals the same commit makes first, where the plan carries them); `binned`, the
    outside-bins check's figure of the pair's bins, follows what the mirrors put in. Runs at the card and again at
    the commit, under the head lock there, so a bin that moved since the card is caught before any write."""
    item_id = p.item["item_id"]
    for part in mv.bins:
        key = (item_id, part["bin"])
        if key not in in_bins:
            in_bins[key] = [_bin_holds(ctx, item_id, part["bin"]), ZERO]
        have, taken = in_bins[key]
        if mv.direction == "in":
            if not part["active"]:
                raise Refusal(f"Bin {part['code']} is not active, so goods cannot go into it.", "bin_inactive",
                              bin=part["code"])
            in_bins[key] = [have + part["qty"], taken]
            pair = (item_id, p.wh["id"])
            if pair not in binned:
                binned[pair] = _bins_hold(ctx, p)
            binned[pair] += part["qty"]
            continue
        taken += part["qty"]
        if taken > have:
            item = company_item(ctx, item_id)
            raise Refusal(f"This reversal takes {qty_text(taken)} {item['unit']} of {item['name']} out of bin "
                          f"{part['code']} of {p.wh['name']}, where they went in; the bin now holds "
                          f"{qty_text(max(have, ZERO))} {item['unit']}. Move them back into bin {part['code']} "
                          "first, then reverse.", "bin_short", item=item["name"], warehouse=p.wh["name"],
                          bin=part["code"], asked=qty_text(taken), have=qty_text(max(have, ZERO)))
        in_bins[key] = [have, taken]


def reversal_bin_rows(ctx: Ctx, moves: list[Move]) -> list[tuple[str, str]]:
    """The rows a reversal's card binds for the bins its mirrors put goods into or take them out of: for each pair
    with such a mirror, the head, every bin of the warehouse and every bin row of the item, as the bin move reads
    them. None where no mirror follows a bin."""
    from .bins import bin_quantities

    rows: set[tuple[str, str]] = set()
    for key in dict.fromkeys((mv.pair.item["item_id"], mv.pair.wh["id"]) for mv in moves if mv.bins):
        rows.update(tuple(r) for r in bin_quantities(ctx, *key)["read_set"])
    return sorted(rows)


def mirror_entry(ctx: Ctx, mv: Move, reversal_date: date, reversal_type: str, reversal_id: str, *,
                 trusted: Trusted | None = None) -> str:
    """Write one mirror of a reversal, then undo its original's move in its own bins, in the same commit: goods back
    go from the stock outside bins into each bin they left, goods out leave each bin they went into, each bin move
    naming the mirror so it gets rows of its own. The part with no bin stays outside bins, as before."""
    from .bins import bin_move

    eid = _entry_id(ctx, mv, reversal_date, reversal_type, reversal_id)
    item_id, warehouse_id = mv.pair.item["item_id"], mv.pair.wh["id"]
    for part in mv.bins:
        if mv.direction == "in":
            bin_move(ctx, item_id, warehouse_id, None, part["bin"], part["qty"], entry=eid, trusted=trusted)
        else:
            bin_move(ctx, item_id, warehouse_id, part["bin"], None, part["qty"], out=True, entry=eid,
                     trusted=trusted)
    return eid


def _contribution(ctx: Ctx, moves: list[Move]) -> list[dict]:
    """Negate each original stock contribution: receipts and returns out have inventory only; issues and returns
    in also have COGS."""
    net: dict[str, Decimal] = {}
    cogs = None
    for move in moves:
        original = move.original
        if original is None:
            raise ValueError("a reversal contribution requires the original entry")
        if not move.value:
            continue
        value = move.value if move.direction == "in" else -move.value
        account = move.pair.account
        net[account] = net.get(account, ZERO) + value
        if (original["direction"] == "out" and original["against_entry_id"] is None) or \
                (original["direction"] == "in" and original["against_entry_id"] is not None):
            cogs = cogs or role_account(ctx, "cost_of_goods_sold")
            net[cogs] = net.get(cogs, ZERO) - value
    order = ([cogs] if cogs else []) + [account for account in net if account != cogs]
    return [{"account": account, "net": money_text(net[account], ctx.currency), "currency": ctx.currency}
            for account in order if net[account] != 0]


def stock_inventory(ctx: Ctx) -> set[str]:
    return {w["account_id"] for w in warehouses(ctx)}


def _mirror_entry(mv: Move, ctx: Ctx) -> dict:
    return {"item": mv.pair.item["item_id"], "warehouse": mv.pair.wh["id"], "direction": mv.direction,
            "qty": qty_text(mv.qty), "value": money_text(mv.value, ctx.currency), "qty_after": qty_text(mv.qty_after),
            "value_after": money_text(mv.value_after, ctx.currency), "currency": ctx.currency}


def _require_delivery_reversal(ctx: Ctx, voucher_type: str, voucher_id: str) -> None:
    """All GR settlement variants use their owner, so no generic path can orphan a payable."""
    if voucher_type != "stock_goods_received":
        return
    header = ctx.conn.execute(select(t.goods_received).where(t.goods_received.c.company_id == ctx.company_id,
        t.goods_received.c.voucher_id == voucher_id)).mappings().first()
    text = "Goods received must be reversed as a delivery."
    if header is not None:
        text = f"{header['number']} must be reversed as a delivery."
        if header["settlement"] == "still_owed":
            supplier = ctx.conn.execute(select(m.party.c.name).where(m.party.c.company_id == ctx.company_id,
                m.party.c.id == header["supplier_id"])).scalar_one_or_none()
            if supplier is not None:
                text = f"{header['number']} is still owed to {supplier}; reverse it as a delivery."
    raise Refusal(text, "goods_received_reversal_required", points_to="reverse_goods_received")


def reversal_bins(moves: list[Move]) -> list[dict]:
    """The bins a reversal's mirrors touch, mirror by mirror: the item, the warehouse, the bin and its code, the
    quantity, and whether the goods go `in` to the bin or `out` of it."""
    return [{"item": mv.pair.item["item_id"], "warehouse": mv.pair.wh["id"], "bin": part["bin"],
             "code": part["code"], "qty": qty_text(part["qty"]), "direction": mv.direction}
            for mv in moves for part in mv.bins]


def preview_reverse(ctx: Ctx, voucher_type: str, voucher_id: str, reversal_date: date) -> dict:
    _require_delivery_reversal(ctx, voucher_type, voucher_id)
    moves = _reverse_moves(ctx, voucher_type, voucher_id, reversal_date, lock=False)
    pairs = {id(mv.pair): mv.pair for mv in moves}.values()
    out: dict = {"mirror_entries": [_mirror_entry(mv, ctx) for mv in moves],
                 "contribution": _contribution(ctx, moves),
                 "read_set": sorted({("stock_head", p.head["id"]) for p in pairs}
                                    | set(reversal_bin_rows(ctx, moves)))}
    touched = reversal_bins(moves)
    if touched:
        out["bins"] = touched
    rows = [{"label": "Bins", "value": said} for said in bins_words(ctx, moves)]
    if rows:
        out["card_rows"] = rows
    return out


def reverse_movements(ctx: Ctx, voucher_type: str, voucher_id: str, reversal_date: date, reversal_type: str,
                      reversal_id: str, *, trusted: Trusted | None = None) -> dict:
    authorize(ctx, trusted, "reverse_movements")
    _require_delivery_reversal(ctx, voucher_type, voucher_id)
    moves = _reverse_moves(ctx, voucher_type, voucher_id, reversal_date, lock=True)
    check_fresh(ctx, list({id(mv.pair): mv.pair for mv in moves}.values()), trusted=trusted)
    contribution = _contribution(ctx, moves)
    ids = [mirror_entry(ctx, mv, reversal_date, reversal_type, reversal_id, trusted=trusted) for mv in moves]
    contribute(ctx, ("reversal", voucher_type, voucher_id, reversal_type, reversal_id),
               {c["account"]: Decimal(c["net"]) for c in contribution}, trusted)
    return {"contribution": contribution, "entry_ids": ids}


# ---------------------------------------------------------------- reads

def stock_on_hand(ctx: Ctx, item_id: str, warehouse_id: str | None = None) -> dict:
    from .reservations import free_quantity

    item = stock_item(ctx, item_id)
    whs = [warehouse(ctx, warehouse_id)] if warehouse_id else warehouses(ctx)
    heads = {h["warehouse_id"]: h for h in stock_heads(ctx, item_id, warehouse_id)}
    found = free_quantity(ctx, item_id, warehouse_id)
    held = {row["warehouse_id"]: row for row in found["warehouses"]}
    out = []
    read_set = [["stock_item", item["id"]]]
    for w in whs:
        current_head = heads.get(w["id"])
        qty, value = (ZERO, ZERO) if current_head is None else (current_head["qty"], current_head["value"])
        if current_head is not None:
            read_set.append(["stock_head", current_head["id"]])
        pair = held.get(w["id"])
        reserved = pair["reserved"] if pair is not None else ZERO
        free = pair["free"] if pair is not None else qty
        out.append({"warehouse": w["id"], "name": w["name"], "qty": qty_text(qty),
                    "value": money_text(value, ctx.currency), "currency": ctx.currency,
                    "reserved": qty_text(reserved), "available": qty_text(free)})
    read_set += [list(row) for row in found["read_set"] if row[0] == "stock_reservation"]
    return {"warehouses": out, "read_set": read_set}


def choose_warehouse(ctx: Ctx, item_id: str, qty_value: object, warehouse_id: str | None = None,
                   lot: str | None = None, serial: str | None = None) -> dict:
    """The warehouse an issue line takes from when the owner named none: the item's default if it holds enough,
    else the company's default if it does, else the one that does; several: the engine asks; none: short. With a
    serial, the warehouse that holds it. `why` says the reason, when the owner named no warehouse: `serial`,
    `only_one` (the books have one warehouse), `item_default`, `company_default` or `enough`."""
    item = stock_item(ctx, item_id)
    qty = parse_qty(qty_value)
    wanted = serials.given(serial)
    if wanted is not None:
        serials.check_allowed(company_item(ctx, item_id)["name"], serials.tracked(ctx, item_id), wanted)
        serials.quantity_one(wanted, qty)
        state = serials.status(ctx, wanted, item_id)
        if state is None or state["status"] != "on_hand" or warehouse_id not in (None, state["warehouse_id"]):
            raise serials.not_on_hand(ctx, item_id, wanted, warehouse_id)
        chosen = {"warehouse": state["warehouse_id"], "qty": "1"}
        if warehouse_id is None:
            chosen["why"] = "serial"
        return {"chosen": chosen}
    whs = warehouses(ctx)
    if (lot or "").strip():
        marks = lotmod.item_marks(ctx, item_id)
        lotmod.check_allowed(company_item(ctx, item_id)["name"], marks, lot, None)
        held = {}
        for w in whs:
            hands = lotmod.lots_on_hand(ctx, item_id, w["id"], valued=False)
            match = next((h for h in hands if lotmod.normalize(h.number) == lotmod.normalize(lot or "")), None)
            held[w["id"]] = match.qty if match is not None else ZERO
    else:
        held = {w["id"]: on_hand(ctx, item_id, w["id"])[0] for w in whs}
    if warehouse_id is not None:
        warehouse(ctx, warehouse_id)
        candidates = [warehouse_id]
    else:
        default = next((w["id"] for w in whs if w["is_default"]), None)
        candidates = [x for x in (item["default_warehouse_id"], default) if x is not None]
    for w in candidates:
        if held[w] >= qty:
            chosen = {"warehouse": w, "qty": qty_text(held[w])}
            if warehouse_id is None:
                chosen["why"] = "only_one" if len(whs) == 1 else (
                    "item_default" if w == item["default_warehouse_id"] else "company_default")
            return {"chosen": chosen}
    enough = [w for w in whs if held[w["id"]] >= qty] if warehouse_id is None else []
    if len(enough) == 1:
        return {"chosen": {"warehouse": enough[0]["id"], "qty": qty_text(held[enough[0]["id"]]),
                           "why": "only_one" if len(whs) == 1 else "enough"}}
    if len(enough) > 1:
        options = [f"{w['name']} ({qty_text(held[w['id']])} on hand)" for w in enough]
        raise Refusal(f"More than one warehouse holds enough: {'; '.join(options)}. Which one?",
                      "warehouse_ambiguous", options=options, field="warehouse",
                      choices=[{"label": o, "ref": w["name"]} for o, w in zip(options, enough)])
    return {"short": [{"warehouse": w["id"], "qty": qty_text(held[w["id"]])} for w in whs]}


# ---------------------------------------------------------------- value-only entries

def _parse_add_value(ctx: Ctx, raw: object) -> Decimal:
    """A value above zero at the books currency scale, or the refusal naming it."""
    try:
        val = to_amount(raw, ctx.currency)
    except MoneyError:
        raise Refusal(f"The value {raw!r} is not an amount.", "bad_amount", value=raw) from None
    if val <= 0:
        raise Refusal(f"The value {raw!r} must be more than zero.", "bad_amount", value=raw)
    return val


# Incoming entries that are not receipts a value line can name.
_NOT_RECEIPTS = ("stock_opening", "stock_count", "stock_write_off")


def _receipt_entry_for_value(ctx: Ctx, entry_id: object, *, arrival: bool = False) -> tuple[dict, str]:
    """The receipt entry a value line names: an incoming entry with no against entry, no mirror, of a goods
    receipt, the goods-in pair or the internal receipt, not reversed, of an item valued by FIFO or moving
    average. With `arrival` (a freight that follows its goods) also the entry that brought them to where they are
    now: the arrival of a move, goods that came back from a customer, a product a build made."""
    e = t.entry
    row = None
    if isinstance(entry_id, str) and entry_id:
        row = ctx.conn.execute(select(e).where(
            e.c.company_id == ctx.company_id, e.c.id == entry_id)).mappings().first()
    if row is None:
        raise Refusal("There is no stock receipt entry to add value to.", "no_original_receipt",
                      entry=entry_id)
    entry = dict(row)
    if entry["direction"] != "in" or (entry["against_entry_id"] is not None and not arrival) \
            or entry["reverses_entry_id"] is not None:
        raise Refusal("There is no stock receipt entry to add value to.", "no_original_receipt",
                      entry=entry["id"])
    if entry["voucher_type"] in _NOT_RECEIPTS:
        raise Refusal("There is no stock receipt entry to add value to.", "no_original_receipt",
                      entry=entry["id"])
    if ctx.conn.execute(select(e.c.id).where(e.c.reverses_entry_id == entry["id"])).first():
        raise Refusal("That receipt has been reversed; no value can be added to it.", "receipt_reversed",
                      entry=entry["id"])
    srow = ctx.conn.execute(select(t.stock_item).where(
        t.stock_item.c.company_id == ctx.company_id,
        t.stock_item.c.item_id == entry["item_id"])).mappings().first()
    method = srow["method"] if srow is not None else ""
    if method not in ("fifo", "moving_average"):
        raise Refusal("That item's valuation method cannot take a value entry.", "cost_method_unsupported",
                      item=entry["item_id"], method=method)
    return entry, method


def _value_moves(ctx: Ctx, posting_date: date, lines: list[dict], *, lock: bool,
                 first_line: int = 1, arrival: bool = False) -> tuple[list[Move], list[dict], Decimal]:
    """Each value line as a value-only move over one shared map of pairs, so a second line of one pair sees
    the first. A line names the receipt entry and the value above zero it gains."""
    if not lines:
        raise Refusal("A value entry needs at least one line.", "bad_amount")
    pairs: dict = {}
    moves: list[Move] = []
    receipts: list[dict] = []
    total = ZERO
    for n, line in enumerate(lines, first_line):
        entry, _ = _receipt_entry_for_value(ctx, line.get("entry"), arrival=arrival)
        val = _parse_add_value(ctx, line.get("value"))
        p = _pair(ctx, pairs, entry["item_id"], entry["warehouse_id"], posting_date, lock=lock)
        mv = Move(p, "adj", ZERO, val, n, against=entry["id"])
        _apply(p, mv)
        moves.append(mv)
        receipts.append(entry)
        total += val
    return moves, receipts, total


def _value_posting_lines(ctx: Ctx, ledger_out: list[dict]) -> list[dict]:
    """The inventory lines as a card shows them: number and name, debit and credit, no party."""
    out = []
    for ln in ledger_out:
        acc = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == ln["account"])).mappings().one()
        out.append({"account_number": acc["number"], "account_name": acc["name"],
                    "debit": ln["debit"], "credit": ln["credit"], "party": ""})
    return out


def _value_card_rows(ctx: Ctx, moves: list[Move]) -> list[dict]:
    """One card row for each value line: the item and warehouse, and the value it gains."""
    rows = []
    for mv in moves:
        item = company_item(ctx, mv.pair.item["item_id"])
        rows.append({"label": f"{item['name']} in {mv.pair.wh['name']}",
                     "value": f"{money_text(mv.value, ctx.currency)} {ctx.currency}"})
    return rows


def preview_add_value(ctx: Ctx, posting_date: date, lines: list[dict], *, arrival: bool = False) -> dict:
    """What a value entry would post, without writing: the inventory debits, the rows its card binds (the
    heads and the receipt entries), and the card's rows. `arrival` as `_receipt_entry_for_value` takes it."""
    moves, receipts, total = _value_moves(ctx, posting_date, lines, lock=False, first_line=1, arrival=arrival)
    pairs = {id(mv.pair): mv.pair for mv in moves}.values()
    heads = [("stock_head", p.head["id"]) for p in pairs if p.head is not None]
    entries = [("stock_ledger_entry", r["id"]) for r in receipts]
    out = ledger_lines(ctx, moves, inventory_only=True)
    return {"total": money_text(total, ctx.currency), "currency": ctx.currency,
            "ledger_lines": out, "lines": _value_posting_lines(ctx, out),
            "read_set": sorted(heads + entries), "card_rows": _value_card_rows(ctx, moves)}


def add_value(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, lines: list[dict], *,
              trusted: Trusted | None = None, arrival: bool = False,
              other_net: dict[str, Decimal] | None = None) -> dict:
    """Raise receipt entries' value with no quantity: one value-only entry for each line, against its receipt
    entry, the pair's next sequence, the quantity after unchanged and the value after raised. The head's value
    grows; under FIFO the receipt group's value grows too, so the next take carries it. The inventory debits
    alone; the voucher's owner posts its own counter line. `other_net` is the rest of the owner's posting on the
    accounts the comparison watches (a freight's cost of goods line and its credit), so the posting must carry
    exactly those too. `arrival` as `_receipt_entry_for_value` takes it."""
    if trusted is not None:
        authorize(ctx, trusted, "add_value")
    first = next_line(ctx, voucher_type, voucher_id)
    moves, receipts, total = _value_moves(ctx, posting_date, lines, lock=True, first_line=first, arrival=arrival)
    pairs = list({id(mv.pair): mv.pair for mv in moves}.values())
    check_fresh(ctx, pairs, [("stock_ledger_entry", r["id"]) for r in receipts], trusted=trusted)
    out = ledger_lines(ctx, moves, inventory_only=True)
    ids = [_entry_id(ctx, mv, posting_date, voucher_type, voucher_id) for mv in moves]
    contribute(ctx, ("voucher", voucher_type, voucher_id), _with_other(lines_net(out), other_net), trusted)
    return {"total": money_text(total, ctx.currency), "currency": ctx.currency,
            "ledger_lines": out, "entry_ids": ids}


def _with_other(net: dict[str, Decimal], other: dict[str, Decimal] | None) -> dict[str, Decimal]:
    joined = dict(net)
    for account, value in (other or {}).items():
        joined[account] = joined.get(account, ZERO) + value
    return joined


def take_back_value(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, *,
                    trusted: Trusted | None = None, other_net: dict[str, Decimal] | None = None,
                    cuts: list[tuple[str, Decimal]] | None = None, beside: str | None = None) -> dict:
    """Take back the value a voucher's value entries added: for each live value entry, a mirror with no
    quantity, the same value and the same receipt entry, that reverses it. The head's value falls by it, and
    under FIFO the receipt group no longer counts either entry. The inventory credits alone, contributed as
    the reversal of the voucher; its owner reverses its own posting (`ledger.reverse`).

    With `cuts` (the value went on with the goods: to other places, into cost of goods), each cut is a `cut`
    entry with no quantity against the entry that brought the goods to that place, lowering its value (and its
    cost group's under FIFO), never below zero. `beside` names the type of the posting the owner makes beside
    the reversal of its own (the correction of the stock accounts against cost of goods), so the comparison
    reads both."""
    authorize(ctx, trusted, "take_back_value")
    if cuts is not None:
        return _cut_value(ctx, voucher_type, voucher_id, posting_date, cuts, trusted=trusted, other_net=other_net,
                          beside=beside)
    e = t.entry
    rows = [dict(r) for r in ctx.conn.execute(select(e).where(
        e.c.company_id == ctx.company_id, e.c.voucher_type == voucher_type, e.c.voucher_id == voucher_id,
        e.c.direction == "adj", e.c.reverses_entry_id.is_(None)).order_by(e.c.line_no)).mappings()]
    taken = set(ctx.conn.execute(select(e.c.reverses_entry_id).where(
        e.c.reverses_entry_id.in_([r["id"] for r in rows]))).scalars()) if rows else set()
    live = [r for r in rows if r["id"] not in taken]
    if not live:
        raise Refusal("That document added no stock value to take back.", "nothing_to_reverse")
    pairs: dict = {}
    moves = []
    for n, r in enumerate(live, 1):
        p = _pair(ctx, pairs, r["item_id"], r["warehouse_id"], posting_date, lock=True, undoes=r["posting_date"])
        mv = Move(p, "adj", ZERO, r["value"], n, against=r["against_entry_id"], reverses=r["id"], original=r)
        _apply(p, mv)
        moves.append(mv)
    check_fresh(ctx, list(pairs.values()), [("stock_ledger_entry", r["id"]) for r in live], trusted=trusted)
    out = ledger_lines(ctx, moves, inventory_only=True)
    reversal_type = voucher_type + ":reversal"
    ids = [_entry_id(ctx, mv, posting_date, reversal_type, voucher_id) for mv in moves]
    contribute(ctx, ("reversal", voucher_type, voucher_id, reversal_type, voucher_id),
               _with_other(lines_net(out), other_net), trusted)
    return {"ledger_lines": out, "entry_ids": ids}


def _cut_value(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, cuts: list[tuple[str, Decimal]], *,
               trusted: Trusted | None, other_net: dict[str, Decimal] | None, beside: str | None) -> dict:
    e = t.entry
    pairs: dict = {}
    moves = []
    for n, (against, value) in enumerate(cuts, 1):
        row = ctx.conn.execute(select(e).where(e.c.company_id == ctx.company_id, e.c.id == against)).mappings().one()
        p = _pair(ctx, pairs, row["item_id"], row["warehouse_id"], posting_date, lock=True)
        if value <= 0 or value > p.value:
            raise Refusal("The stock this card read has changed since it was shown, so nothing was saved; ask again "
                          "for a fresh card.", "stale", table=t.head.name)
        mv = Move(p, "cut", ZERO, value, n, against=against)
        _apply(p, mv)
        moves.append(mv)
    check_fresh(ctx, list(pairs.values()), [("stock_ledger_entry", a) for a, _ in cuts], trusted=trusted)
    out = ledger_lines(ctx, moves, inventory_only=True)
    reversal_type = voucher_type + ":reversal"
    ids = [_entry_id(ctx, mv, posting_date, reversal_type, voucher_id) for mv in moves]
    contribute(ctx, ("reversal", voucher_type, voucher_id, beside or reversal_type, voucher_id),
               _with_other(lines_net(out), other_net), trusted)
    return {"ledger_lines": out, "entry_ids": ids}


# ---------------------------------------------------------------- verification

def verify_stock(ctx: Ctx) -> list[str]:
    """Problems, none when the stock books agree: each inventory account against the combined value of every
    warehouse mapped to it; each head against its entries; every entry with value against its voucher's posting
    (a zero-value entry needs none). An empty company has nothing to agree, which is not vacuous: the callers assert
    there is stock first."""
    problems = []
    e = t.entry
    by_account: dict[str, Decimal] = {}
    for w in warehouses(ctx):
        for h in ctx.conn.execute(select(t.head).where(t.head.c.company_id == ctx.company_id,
                                                       t.head.c.warehouse_id == w["id"])).mappings():
            rows = ctx.conn.execute(select(e).where(e.c.company_id == ctx.company_id, e.c.item_id == h["item_id"],
                                                    e.c.warehouse_id == w["id"]).order_by(e.c.seq)).mappings().all()
            qty = sum([r["qty"] if r["direction"] == "in" else
                       (-r["qty"] if r["direction"] == "out" else ZERO) for r in rows], ZERO)
            value = sum([r["value"] if r["direction"] == "in" or (
                r["direction"] == "adj" and r["reverses_entry_id"] is None) else -r["value"]
                         for r in rows], ZERO)
            if [r["seq"] for r in rows] != list(range(1, len(rows) + 1)) or (qty, value) != (h["qty"], h["value"]) \
                    or (rows and rows[-1]["seq"] != h["last_seq"]):
                problems.append(f"head {h['id']} does not match its entries")
            by_account[w["account_id"]] = by_account.get(w["account_id"], ZERO) + h["value"]
        by_account.setdefault(w["account_id"], ZERO)
    for account, value in by_account.items():
        # the inventory account with every account merged into it
        balance = sum((ledger.balance(ctx, aid, date.max) for aid in accounts.merged_ids(ctx, account)), ZERO)
        if balance != value:
            problems.append(f"inventory account {account} holds {balance}, its warehouses {value}")
    for r in ctx.conn.execute(select(e).where(e.c.company_id == ctx.company_id)).mappings():
        if r["value"] == 0:
            continue
        if r["direction"] == "cut":  # the posting of a cut is the undo of its landed cost
            base = r["voucher_type"].removesuffix(":reversal")
            ok = _reversal_posting_id(ctx, base, r["voucher_id"]) is not None
        elif r["reverses_entry_id"] is None:
            ok = _posting_id(ctx, r["voucher_type"], r["voucher_id"]) is not None
        else:
            orig = ctx.conn.execute(select(e).where(e.c.id == r["reverses_entry_id"])).mappings().one()
            ok = _reversal_posting_id(ctx, orig["voucher_type"], orig["voucher_id"]) is not None
        if not ok:
            problems.append(f"stock entry {r['id']} has value and no posting")
    for item_id, kind in ctx.conn.execute(select(t.stock_item.c.item_id, m.item.c.kind).join(
            m.item, (m.item.c.company_id == t.stock_item.c.company_id) & (m.item.c.id == t.stock_item.c.item_id))
            .where(t.stock_item.c.company_id == ctx.company_id)):
        if kind != "stock":
            problems.append(f"stock item {item_id} is a {kind} in the core item list")
    return problems
