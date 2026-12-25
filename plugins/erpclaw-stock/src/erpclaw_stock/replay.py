"""Where the goods of a delivery are now: the stock entries read again, unit by unit, in the order of cause.

A freight finds its goods here. One read of the entries of the item in every warehouse (and of the products made
of it) follows each delivery line as a parcel: an issue takes the oldest parcel of its cost group (FIFO, by its
recorded takes, oldest group first) or of its queue of warehouse, lot and serial (moving average); an issue
against an entry (a supplier return, a take-apart) takes the units that entry brought first; a move carries its
parcels to the arrival of the same line, lot and serial; a customer return brings back the parcels its sale took.
A build or a take-apart makes one mixed parcel of each entry it brings in: the units of a delivery that its
issues took land in the entries of the delivery's item if it brings that item in (by quantity), else in all of
its entries by value. So a part that a take-apart gives back holds the mix of the kits it took, and a later
issue of that part takes its share of each delivery. An entry and its mirror count as nothing. Nothing is
stored: the answer is worked out again each time it is asked.

A build is known by its rows: one voucher with goods out and other goods in, that is not a move, not a count and
not a return. The replay loads an item's products (a voucher where a loaded item goes out and no loaded item comes
in), never the other parts of a product, so one common part does not load the whole shop.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.money import MINOR_UNITS

from . import tables as t

COUNT = "stock_count"
MOVE = "stock_move"
ZERO = Fraction(0)


@dataclass
class Place:
    """Units of one delivery line held now: the entry that brought them to this place, its item and warehouse, and
    the place of that entry in the order the entries were written."""

    arrival: str
    item_id: str
    warehouse_id: str
    qty: Fraction
    order: int


@dataclass
class Found:
    """One delivery line: what it received, and the places that hold its units now: the place that received them
    first, then the others in the order their entries were written."""

    entry: dict
    received: Fraction
    places: list[Place] = field(default_factory=list)

    @property
    def held(self) -> Fraction:
        return min(sum((p.qty for p in self.places), ZERO), self.received)


def fraction_to_money(value: Fraction, currency: str) -> Decimal:
    """An exact fraction rounded half up at the currency's scale, as a Decimal."""
    places = MINOR_UNITS.get(currency, 2)
    scaled = value * 10 ** places
    sign = -1 if scaled < 0 else 1
    whole = (abs(scaled.numerator) * 2 + scaled.denominator) // (2 * scaled.denominator)
    return Decimal(sign * whole).scaleb(-places)


def fraction_to_qty(value: Fraction) -> Decimal:
    """A quantity at the stock's four places, rounded half up."""
    whole = (value.numerator * 2 * 10 ** 4 + value.denominator) // (2 * value.denominator)
    return Decimal(whole).scaleb(-4)


def _columns():
    e = t.entry
    return (e.c.id, e.c.item_id, e.c.warehouse_id, e.c.seq, e.c.direction, e.c.qty, e.c.voucher_type,
            e.c.voucher_id, e.c.line_no, e.c.against_entry_id, e.c.reverses_entry_id, e.c.lot_id, e.c.serial_id)


def _loaded_items(ctx: Ctx, items: set[str]) -> set[str]:
    """The items and the products made of them, by builds: a voucher where a loaded item goes out and no loaded
    item comes in brings its incoming items in. A take-apart brings a loaded part back, so it loads nothing."""
    e, out = t.entry, t.entry.alias("part_out")
    loaded = set(items)
    while True:
        vouchers = select(out.c.voucher_id).where(
            out.c.company_id == ctx.company_id, out.c.item_id.in_(sorted(loaded)), out.c.direction == "out",
            out.c.against_entry_id.is_(None), out.c.reverses_entry_id.is_(None),
            out.c.voucher_type.not_in((MOVE, COUNT)))
        rows = ctx.conn.execute(select(e.c.voucher_id, e.c.item_id).where(
            e.c.company_id == ctx.company_id, e.c.voucher_id.in_(vouchers), e.c.direction == "in",
            e.c.against_entry_id.is_(None), e.c.reverses_entry_id.is_(None))).all()
        by_voucher: dict[str, set[str]] = {}
        for voucher_id, item_id in rows:
            by_voucher.setdefault(voucher_id, set()).add(item_id)
        new = {item for got in by_voucher.values() if not got & loaded for item in got}
        if not new:
            return loaded
        loaded |= new


def _kept(rows: list[dict]) -> list[dict]:
    """The entries that moved goods: no value-only entry, no mirror, and nothing a mirror undid."""
    mirrored = {r["reverses_entry_id"] for r in rows if r["reverses_entry_id"] is not None}
    return [r for r in rows if r["direction"] != "adj" and r["reverses_entry_id"] is None
            and r["id"] not in mirrored]


class _Replay:
    def __init__(self, ctx: Ctx, items: set[str]):
        self.ctx = ctx
        e = t.entry
        self.items = _loaded_items(ctx, items)
        rows = [dict(r) for r in ctx.conn.execute(select(*_columns()).where(
            e.c.company_id == ctx.company_id, e.c.item_id.in_(sorted(self.items)))).mappings()]
        self.entries = _kept(rows)
        self.by_id = {r["id"]: r for r in self.entries}
        self.group_of: dict[str, str] = {}
        self.takes: dict[str, list[tuple[str, Fraction]]] = {}
        methods = dict(ctx.conn.execute(select(t.stock_item.c.item_id, t.stock_item.c.method).where(
            t.stock_item.c.company_id == ctx.company_id, t.stock_item.c.item_id.in_(sorted(self.items)))).all())
        self.methods = methods
        fifo_items = sorted(item for item, method in methods.items() if method == "fifo")
        if fifo_items:
            seq = {r["id"]: r["seq"] for r in rows}
            age: dict[str, int] = {}  # a group is as old as its own first layer
            for layer_id, entry_id, group_id in ctx.conn.execute(
                    select(t.layer.c.id, t.layer.c.entry_id, t.layer.c.group_id).where(
                        t.layer.c.company_id == ctx.company_id, t.layer.c.item_id.in_(fifo_items))).all():
                self.group_of[entry_id] = group_id
                if layer_id == group_id:
                    age[group_id] = seq.get(entry_id, 0)
            for entry_id, group_id, qty in ctx.conn.execute(
                    select(t.take.c.entry_id, t.take.c.group_id, t.take.c.qty).join(
                        e, e.c.id == t.take.c.entry_id).where(
                        t.take.c.company_id == ctx.company_id, t.take.c.kind == "take",
                        e.c.item_id.in_(fifo_items))).all():
                if entry_id in self.by_id:
                    self.takes.setdefault(entry_id, []).append((group_id, Fraction(qty)))
            for got in self.takes.values():  # the order the issue took them in: oldest group first
                got.sort(key=lambda take: (age.get(take[0], 0), take[0]))
        self.pools: dict[tuple, list[list]] = {}  # place key -> parcels [kind, arrival, qty], oldest first
        self.pool_order: list[tuple] = []
        self.taken: dict[str, list[list]] = {}  # issue entry -> the parcels it took, for its returns
        self.carried: dict[str, list[list]] = {}  # move arrival -> the parcels its out took
        self.parts: dict[str, list[tuple[str, tuple, Fraction]]] = {}  # build voucher -> (item, kind, qty) used
        self.values: dict[str, Fraction] = {}  # entry of a build that it brought in -> its value, read when asked
        self._links()

    # ------------------------------------------------------------ how the vouchers tie entries together

    def _links(self) -> None:
        by_voucher: dict[tuple[str, str], list[dict]] = {}
        for r in self.entries:
            by_voucher.setdefault((r["voucher_type"], r["voucher_id"]), []).append(r)
        self.move_in_of: dict[str, str] = {}  # move out -> its arrival
        self.build_of: dict[str, str] = {}  # entry of a build -> the voucher
        self.mates: dict[str, list[dict]] = {}  # build voucher -> the entries it brought in
        self.after: dict[str, list[str]] = {}
        for (voucher_type, voucher_id), rows in by_voucher.items():
            if voucher_type == COUNT:
                continue
            outs = [r for r in rows if r["direction"] == "out"]  # a take-apart sends its product back to its build
            ins = [r for r in rows if r["direction"] == "in" and r["against_entry_id"] is None]
            if not outs or not ins:
                continue
            out_items = {r["item_id"] for r in outs}
            moved = [r for r in ins if r["item_id"] in out_items]
            if voucher_type == MOVE or moved:
                free = list(moved)
                for out in outs:
                    match = next((r for r in free if (r["item_id"], r["line_no"], r["lot_id"], r["serial_id"]) ==
                                  (out["item_id"], out["line_no"], out["lot_id"], out["serial_id"])), None)
                    if match is None:
                        match = next((r for r in free if (r["item_id"], r["line_no"]) ==
                                      (out["item_id"], out["line_no"])), None)
                    if match is not None:
                        free.remove(match)
                        self.move_in_of[out["id"]] = match["id"]
                        self.after.setdefault(out["id"], []).append(match["id"])
                ins = [r for r in ins if r["item_id"] not in out_items]
                outs = [r for r in outs if r["id"] not in self.move_in_of]
            if outs and ins:
                for r in outs + ins:
                    self.build_of[r["id"]] = voucher_id
                self.mates[voucher_id] = ins
                for out in outs:
                    self.after.setdefault(out["id"], []).extend(r["id"] for r in ins)
        for r in self.entries:
            if r["against_entry_id"] in self.by_id:
                self.after.setdefault(r["against_entry_id"], []).append(r["id"])

    def _order(self) -> list[dict]:
        """The entries in the order of cause: each place by its sequence, an arrival after its issue, a return after
        its sale, a product after its parts. A circle can come only from damaged data, and stops the replay."""
        chains: dict[tuple[str, str], list[dict]] = {}
        for r in self.entries:
            chains.setdefault((r["item_id"], r["warehouse_id"]), []).append(r)
        nexts: dict[str, list[str]] = {key: list(v) for key, v in self.after.items()}
        for rows in chains.values():
            rows.sort(key=lambda r: r["seq"])
            for a, b in zip(rows, rows[1:]):
                nexts.setdefault(a["id"], []).append(b["id"])
        waiting = {r["id"]: 0 for r in self.entries}
        for targets in nexts.values():
            for target in targets:
                if target in waiting:
                    waiting[target] += 1
        ready = deque(sorted((key for key, n in waiting.items() if n == 0),
                             key=lambda key: (self.by_id[key]["seq"], key)))
        out = []
        while ready:
            key = ready.popleft()
            out.append(self.by_id[key])
            for target in nexts.get(key, []):
                if target in waiting:
                    waiting[target] -= 1
                    if waiting[target] == 0:
                        ready.append(target)
        if len(out) != len(self.entries):
            raise Refusal("The stock entries of this item go in a circle, so the freight cannot find its goods. "
                          "The stock books need a repair first.", "stock_replay_circle")
        return out

    # ------------------------------------------------------------ the parcels

    def _key(self, r: dict) -> tuple:
        if self.methods.get(r["item_id"]) == "fifo":
            return ("group", self.group_of.get(r["id"], "entry:" + r["id"]))
        return ("queue", r["item_id"], r["warehouse_id"], r["lot_id"], r["serial_id"])

    def _put(self, key: tuple, parcels: list[list]) -> None:
        if key not in self.pools:
            self.pools[key] = []
            self.pool_order.append(key)
        self.pools[key].extend(parcels)

    def _take_from(self, pool: list[list], qty: Fraction, first: str | None = None) -> tuple[list[list], Fraction]:
        """Take from the oldest parcel on; `first`: the units that this arrival brought go before the others."""
        out = []
        order = [p for p in pool if p[1] == first] + [p for p in pool if p[1] != first] if first else list(pool)
        for parcel in order:
            if qty <= 0:
                break
            part = min(parcel[2], qty)
            if part <= 0:
                continue
            out.append([parcel[0], parcel[1], part])
            parcel[2] -= part
            qty -= part
        pool[:] = [p for p in pool if p[2] > 0]
        return out, qty

    def _take(self, r: dict) -> list[list]:
        qty = Fraction(r["qty"])
        first = r["against_entry_id"]
        out: list[list] = []
        if self.methods.get(r["item_id"]) == "fifo" and r["id"] in self.takes:
            for group_id, part in self.takes[r["id"]]:
                got, _ = self._take_from(self.pools.get(("group", group_id), []), part, first)
                out.extend(got)
            return out
        key = self._key(r) if self.methods.get(r["item_id"]) != "fifo" else None
        candidates = []
        if key is not None:
            candidates.append(key)
            candidates += [k for k in self.pool_order if k[0] == "queue" and k[1:4] == key[1:4] and k != key]
        candidates += [k for k in self.pool_order if k not in candidates and self._pool_place(k) ==
                       (r["item_id"], r["warehouse_id"])]
        for k in candidates:
            if qty <= 0:
                break
            got, qty = self._take_from(self.pools.get(k, []), qty, first)
            out.extend(got)
        return out

    def _pool_place(self, key: tuple) -> tuple[str, str] | None:
        if key[0] == "queue":
            return key[1], key[2]
        for parcel in self.pools.get(key, []):
            arrival = self.by_id.get(parcel[1])
            if arrival is not None:
                return arrival["item_id"], arrival["warehouse_id"]
        return None

    def _arrive(self, r: dict) -> list[list]:
        qty = Fraction(r["qty"])
        if r["against_entry_id"] is not None and r["against_entry_id"] in self.taken:
            got, rest = self._take_from(self.taken[r["against_entry_id"]], qty)
            parcels = [[kind, r["id"], part] for kind, _, part in got]
            if rest > 0:
                parcels.append([("base", r["id"]), r["id"], rest])
            return parcels
        if r["id"] in self.carried:
            return [[kind, r["id"], part] for kind, _, part in self.carried.pop(r["id"])]
        voucher = self.build_of.get(r["id"])
        if voucher is not None:
            return self._built(r, voucher)
        return [[("base", r["id"]), r["id"], qty]]

    def _built(self, r: dict, voucher: str) -> list[list]:
        """An incoming entry of a build or a take-apart: one parcel, whose content `content` works out from what
        the issues of the voucher took."""
        return [[("made", voucher, r["id"]), r["id"], Fraction(r["qty"])]]

    def _toward(self, voucher: str, made: dict, item_id: str) -> Fraction:
        """The part of the units of a delivery of `item_id` that a voucher's issues took which lands in its entry
        `made`: all of it in the entries of that item if the voucher brings the item back (by quantity), else in
        each entry by its value (by quantity if they have none)."""
        mates = self.mates.get(voucher, [])
        same = [m for m in mates if m["item_id"] == item_id]
        if same:
            if made["item_id"] != item_id:
                return ZERO
            return Fraction(made["qty"]) / sum((Fraction(m["qty"]) for m in same), ZERO)
        if len(mates) == 1:
            return Fraction(1)
        missing = [m["id"] for m in mates if m["id"] not in self.values]
        if missing:
            e = t.entry
            for entry_id, value in self.ctx.conn.execute(select(e.c.id, e.c.value).where(
                    e.c.company_id == self.ctx.company_id, e.c.id.in_(missing))).all():
                self.values[entry_id] = Fraction(value)
        whole = sum((self.values.get(m["id"], ZERO) for m in mates), ZERO)
        if whole:
            return self.values.get(made["id"], ZERO) / whole
        return Fraction(made["qty"]) / sum((Fraction(m["qty"]) for m in mates), ZERO)

    def run(self) -> None:
        for r in self._order():
            if r["direction"] == "in":
                parcels = self._arrive(r)
                self._put(self._key(r), parcels)
                continue
            got = self._take(r)
            if r["id"] in self.move_in_of:
                self.carried[self.move_in_of[r["id"]]] = got
            elif r["id"] in self.build_of:
                voucher = self.build_of[r["id"]]
                self.parts.setdefault(voucher, []).extend((r["item_id"], kind, part) for kind, _, part in got)
                self.taken[r["id"]] = [list(parcel) for parcel in got]  # a take-apart brings parts back against it
            else:
                self.taken[r["id"]] = got

    # ------------------------------------------------------------ what a delivery line holds

    def content(self, kind: tuple, memo: dict, depth: int = 0) -> dict[str, Fraction]:
        """The units of each delivery line in one unit of this kind of parcel."""
        if kind in memo:
            return memo[kind]
        if kind[0] == "base":
            memo[kind] = {kind[1]: Fraction(1)}
            return memo[kind]
        if depth > 200:
            raise Refusal("The stock entries of this item go in a circle, so the freight cannot find its goods. "
                          "The stock books need a repair first.", "stock_replay_circle")
        _, voucher, entry_id = kind
        made = self.by_id[entry_id]
        total: dict[str, Fraction] = {}
        toward: dict[str, Fraction] = {}
        for _, part_kind, used in self.parts.get(voucher, []):
            for delivery, units in self.content(part_kind, memo, depth + 1).items():
                item_id = self.by_id[delivery]["item_id"] if delivery in self.by_id else None
                if item_id not in toward:
                    toward[item_id] = self._toward(voucher, made, item_id)
                if toward[item_id]:
                    total[delivery] = total.get(delivery, ZERO) + used * units * toward[item_id]
        qty = Fraction(made["qty"])
        memo[kind] = {delivery: units / qty for delivery, units in total.items()} if qty else {}
        return memo[kind]

    def held(self, wanted: set[str]) -> dict[str, dict[str, Fraction]]:
        """For each wanted delivery entry, the units held now by each arrival entry."""
        memo: dict = {}
        out: dict[str, dict[str, Fraction]] = {key: {} for key in wanted}
        for key in self.pool_order:
            for kind, arrival, qty in self.pools[key]:
                for delivery, units in self.content(kind, memo).items():
                    if delivery in out and units:
                        out[delivery][arrival] = out[delivery].get(arrival, ZERO) + qty * units
        return out


def _written(ctx: Ctx, arrivals: set[str]) -> dict[str, int]:
    """Each arrival's place in the order its entry was written: by the time it was written, then its line, its
    direction and its sequence in the place, and its id last, so two reads give the same order."""
    if not arrivals:
        return {}
    e = t.entry
    rows = ctx.conn.execute(select(e.c.id, e.c.created_at, e.c.line_no, e.c.direction, e.c.seq).where(
        e.c.company_id == ctx.company_id, e.c.id.in_(sorted(arrivals)))).all()
    rows = sorted(rows, key=lambda r: (r.created_at, r.line_no, r.direction, r.seq, r.id))
    return {r.id: n for n, r in enumerate(rows)}


def find_goods(ctx: Ctx, deliveries: list[dict]) -> dict[str, Found]:
    """Each delivery entry (by id) with the places that hold its units now. One replay for all of their items."""
    if not deliveries:
        return {}
    replay = _Replay(ctx, {d["item_id"] for d in deliveries})
    replay.run()
    held = replay.held({d["id"] for d in deliveries})
    written = _written(ctx, {arrival for got in held.values() for arrival, qty in got.items() if qty > 0})
    out = {}
    for d in deliveries:
        found = Found(d, Fraction(d["qty"]))
        for arrival, qty in held[d["id"]].items():
            if qty <= 0:
                continue
            row = replay.by_id[arrival]
            found.places.append(Place(arrival, row["item_id"], row["warehouse_id"], qty, written[arrival]))
        found.places.sort(key=lambda p: (p.arrival != d["id"], p.order))
        out[d["id"]] = found
    return out
