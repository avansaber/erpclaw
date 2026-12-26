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

The same read follows the money of one freight too (`follow_money`), for its undo: its value entries put it into
the cost group (FIFO) or the place (moving average) of the goods they valued; an issue takes its part by value
(the value that left over the value of the pool, all of it when the pool is empty), except goods that go back
against their receipt or their build under moving average, which leave at that entry's fixed cost and take only the
freight that was in that cost; a move carries it to its arrival; a customer return brings it back by quantity; a
build carries it into its products by value, and marks it as money that a build brought in; a take-apart gives it
back to the parts it drew it from. What is left in each pool, and what left with each issue, is the answer.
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
FREIGHT = "stock_landed_cost"
VALUE_ONLY = ("adj", "cut")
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
    return (e.c.id, e.c.item_id, e.c.warehouse_id, e.c.seq, e.c.direction, e.c.qty, e.c.value, e.c.voucher_type,
            e.c.voucher_id, e.c.line_no, e.c.against_entry_id, e.c.reverses_entry_id, e.c.lot_id, e.c.serial_id)


def _loaded_items(ctx: Ctx, items: set[str], aparts: bool = False) -> set[str]:
    """The items and the products made of them, by builds: a voucher where a loaded item goes out and no loaded
    item comes in brings its incoming items in. A take-apart brings a loaded part back, so it loads nothing for
    the goods of a delivery; for the money of a freight (`aparts`) a take-apart of a loaded product loads every part
    it brings back, as the money comes back to all of them."""
    e, out = t.entry, t.entry.alias("part_out")
    loaded = set(items)
    while True:
        if aparts:
            back = select(out.c.voucher_id).where(
                out.c.company_id == ctx.company_id, out.c.item_id.in_(sorted(loaded)), out.c.direction == "out",
                out.c.against_entry_id.is_not(None), out.c.reverses_entry_id.is_(None),
                out.c.voucher_type.not_in((MOVE, COUNT)))
            parts = set(ctx.conn.execute(select(e.c.item_id).where(
                e.c.company_id == ctx.company_id, e.c.voucher_id.in_(back), e.c.direction == "in",
                e.c.against_entry_id.is_(None), e.c.reverses_entry_id.is_(None))).scalars()) - loaded
            if parts:
                loaded |= parts
                continue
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


def _split_back(costs: list[Fraction], before: Fraction, value: Fraction) -> list[Fraction]:
    """The parts of a take-apart, exact: the costs of the parts share the running total out (`before`, what the
    earlier take-aparts of the build took, plus `value`), never more than each cost; the last part that cost
    something takes the rest."""
    whole = sum(costs, ZERO)
    paying = [n for n, cost in enumerate(costs) if cost > 0]
    last = paying[-1] if paying else len(costs) - 1

    def running(cost: Fraction, out: Fraction) -> Fraction:
        if out >= whole:
            return cost
        return cost * out / whole if out > 0 else ZERO

    parts = [ZERO if n == last or cost == 0 else running(cost, before + value) - running(cost, before)
             for n, cost in enumerate(costs)]
    parts[last] = value - sum(parts, ZERO)
    return parts


def _kept(rows: list[dict], directions: tuple[str, ...] = ("in", "out")) -> list[dict]:
    """The entries that moved goods (or, asked, the value-only ones): no mirror, and nothing a mirror undid."""
    mirrored = {r["reverses_entry_id"] for r in rows if r["reverses_entry_id"] is not None}
    return [r for r in rows if r["direction"] in directions and r["reverses_entry_id"] is None
            and r["id"] not in mirrored]


@dataclass
class Pot:
    """Money of one freight: the part that was put on these goods, and the part that a build brought into them."""

    free: Fraction = ZERO
    built: Fraction = ZERO

    @property
    def whole(self) -> Fraction:
        return self.free + self.built

    def add(self, other: "Pot", ratio: Fraction = Fraction(1), *, built: bool | None = None) -> None:
        if built is None:
            self.free += other.free * ratio
            self.built += other.built * ratio
        elif built:
            self.built += other.whole * ratio
        else:
            self.free += other.whole * ratio

    def take(self, ratio: Fraction) -> "Pot":
        ratio = min(max(ratio, ZERO), Fraction(1))
        out = Pot(self.free * ratio, self.built * ratio)
        self.free -= out.free
        self.built -= out.built
        return out


@dataclass
class Spot:
    """Money of the freight that a pool holds now: its item and warehouse, its FIFO cost group (none under moving
    average), the entry that brought goods there (a cut goes against it), and the money, by the order the pools
    first got goods."""

    item_id: str
    warehouse_id: str
    group: str | None
    against: str
    pot: Pot
    order: int


@dataclass
class Money:
    """Where the money of one freight is now: in pools (`held`), or gone with issues (`gone`, by issue entry, with
    the quantity of each issue that has not come back, `rest`). `builds`: each build voucher that carried the money
    into its products, with the product entries that got it."""

    held: list[Spot]
    gone: dict[str, Pot]
    rest: dict[str, Fraction]
    builds: dict[str, list[str]]
    entries: dict[str, dict]


class _Replay:
    def __init__(self, ctx: Ctx, items: set[str], money_of: str | None = None):
        self.ctx = ctx
        e = t.entry
        self.items = _loaded_items(ctx, items, aparts=money_of is not None)
        rows = [dict(r) for r in ctx.conn.execute(select(*_columns()).where(
            e.c.company_id == ctx.company_id, e.c.item_id.in_(sorted(self.items)))).mappings()]
        self.entries = _kept(rows)
        self.money_of = money_of
        self.value_rows = _kept(rows, VALUE_ONLY) if money_of is not None else []
        self.by_id = {r["id"]: r for r in self.entries}
        self.by_id.update({r["id"]: r for r in self.value_rows})
        self.group_of: dict[str, str] = {}
        self.group_entry: dict[str, str] = {}  # a cost group -> the entry of its own first layer
        self.takes: dict[str, list[tuple[str, Fraction, Fraction]]] = {}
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
                    self.group_entry[group_id] = entry_id
            for entry_id, group_id, qty, value in ctx.conn.execute(
                    select(t.take.c.entry_id, t.take.c.group_id, t.take.c.qty, t.take.c.value).join(
                        e, e.c.id == t.take.c.entry_id).where(
                        t.take.c.company_id == ctx.company_id, t.take.c.kind == "take",
                        e.c.item_id.in_(fifo_items))).all():
                if entry_id in self.by_id:
                    self.takes.setdefault(entry_id, []).append((group_id, Fraction(qty), Fraction(value)))
            for got in self.takes.values():  # the order the issue took them in: oldest group first
                got.sort(key=lambda take: (age.get(take[0], 0), take[0]))
        self.pools: dict[tuple, list[list]] = {}  # place key -> parcels [kind, arrival, qty], oldest first
        self.pool_order: list[tuple] = []
        self.taken: dict[str, list[list]] = {}  # issue entry -> the parcels it took, for its returns
        self.carried: dict[str, list[list]] = {}  # move arrival -> the parcels its out took
        self.parts: dict[str, list[tuple[str, tuple, Fraction]]] = {}  # build voucher -> (item, kind, qty) used
        self.values: dict[str, Fraction] = {}  # entry of a build that it brought in -> its value, read when asked
        # the money of one freight, when asked (`follow_money`)
        self.worth: dict[tuple, list[Fraction]] = {}  # pool -> quantity, value
        self.pots: dict[tuple, Pot] = {}  # pool -> money in it
        self.pot_order: dict[tuple, int] = {}
        self.last_in: dict[tuple, str] = {}  # pool -> the latest entry that brought goods there
        self.gone: dict[str, Pot] = {}  # issue -> money that left with it
        self.rest: dict[str, Fraction] = {}  # issue -> quantity that has not come back
        self.carried_money: dict[str, Pot] = {}  # move arrival -> money its out took
        self.build_pot: dict[str, Pot] = {}  # build or take-apart voucher -> money its issues took
        self.drawn: dict[str, dict[int, Pot]] = {}  # build voucher -> line of a part -> money it drew there
        self.apart_out: dict[str, dict] = {}  # take-apart voucher -> its product's entry out
        self.apart_so_far: dict[str, list] = {}  # build voucher -> value and money its take-aparts took so far
        self.apart_as_of: dict[str, tuple[Fraction, Fraction]] = {}  # take-apart voucher -> the same, before it
        self.costs: dict[str, tuple[list[int], list[Fraction]]] = {}  # build voucher -> lines of parts, their cost
        self.arrived: dict[str, Fraction] = {}  # product entry -> money that its build brought into it
        self.money_builds: dict[str, list[str]] = {}  # build voucher -> product entries that got money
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
        every = self.entries + self.value_rows
        for r in every:
            chains.setdefault((r["item_id"], r["warehouse_id"]), []).append(r)
        nexts: dict[str, list[str]] = {key: list(v) for key, v in self.after.items()}
        for rows in chains.values():
            rows.sort(key=lambda r: r["seq"])
            for a, b in zip(rows, rows[1:]):
                nexts.setdefault(a["id"], []).append(b["id"])
        waiting = {r["id"]: 0 for r in every}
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
        if len(out) != len(every):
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
            for group_id, part, _ in self.takes[r["id"]]:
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
            if r["direction"] in VALUE_ONLY:
                self._value_money(r)
                continue
            if r["direction"] == "in":
                if self.money_of is not None:
                    self._money_in(r)
                parcels = self._arrive(r)
                self._put(self._key(r), parcels)
                continue
            if self.money_of is not None:
                self._money_out(r)
            got = self._take(r)
            if r["id"] in self.move_in_of:
                self.carried[self.move_in_of[r["id"]]] = got
            elif r["id"] in self.build_of:
                voucher = self.build_of[r["id"]]
                self.parts.setdefault(voucher, []).extend((r["item_id"], kind, part) for kind, _, part in got)
                self.taken[r["id"]] = [list(parcel) for parcel in got]  # a take-apart brings parts back against it
            else:
                self.taken[r["id"]] = got

    # ------------------------------------------------------------ the money of one freight

    def _pool(self, r: dict) -> tuple:
        """Where the value of an entry lies: its cost group under FIFO, its place under moving average."""
        if self.methods.get(r["item_id"]) == "fifo":
            return ("group", self.group_of.get(r["id"], "entry:" + r["id"]), r["item_id"], r["warehouse_id"])
        return ("place", None, r["item_id"], r["warehouse_id"])

    def _worth(self, pool: tuple) -> list[Fraction]:
        if pool not in self.worth:
            self.worth[pool] = [ZERO, ZERO]
        return self.worth[pool]

    def _pot(self, pool: tuple) -> Pot:
        if pool not in self.pots:
            self.pots[pool] = Pot()
            self.pot_order[pool] = len(self.pot_order)
        return self.pots[pool]

    def _value_money(self, r: dict) -> None:
        """A value-only entry: it raises (`adj`) or lowers (`cut`) the value of the pool of the entry it values;
        the freight's own value entries put its money there."""
        against = self.by_id.get(r["against_entry_id"])
        if against is None:
            return
        pool = self._pool(against)
        value = Fraction(r["value"])
        self._worth(pool)[1] += value if r["direction"] == "adj" else -value
        if r["direction"] == "adj" and r["voucher_type"] == FREIGHT and r["voucher_id"] == self.money_of:
            self._pot(pool).free += value

    def _money_in(self, r: dict) -> None:
        pool = self._pool(r)
        worth = self._worth(pool)
        worth[0] += Fraction(r["qty"])
        worth[1] += Fraction(r["value"])
        self.last_in[pool] = r["id"]
        got = Pot()
        against = r["against_entry_id"]
        if against is not None and against in self.gone and self.rest.get(against, ZERO) > 0:
            part = min(Fraction(r["qty"]) / self.rest[against], Fraction(1))
            got = self.gone[against].take(part)
            self.rest[against] -= Fraction(r["qty"])
        elif r["id"] in self.carried_money:
            got = self.carried_money.pop(r["id"])
        elif r["id"] in self.build_of:
            got = self._built_money(r, self.build_of[r["id"]])
        if got.whole:
            self._pot(pool).add(got)

    def _apart_of(self, voucher: str) -> str | None:
        """The build a take-apart takes its products back from, if the voucher is a take-apart."""
        if not hasattr(self, "_aparts"):
            self._aparts: dict[str, str] = {}
            for row in self.entries:
                if row["id"] in self.build_of and row["direction"] == "out" and row["against_entry_id"] in self.by_id:
                    self._aparts[row["voucher_id"]] = self.by_id[row["against_entry_id"]]["voucher_id"]
        return self._aparts.get(voucher)

    def _built_money(self, made: dict, voucher: str) -> Pot:
        """The part of the money that a build's or a take-apart's issues took which lands in one entry it brings in:
        a build, by value, as money a build brought in; a take-apart, what it gives this part above what it would
        give it without the freight (`_apart_money`)."""
        pot = self.build_pot.get(voucher)
        if pot is None or not pot.whole:
            return Pot()
        mates = self.mates.get(voucher, [])
        build = self._apart_of(voucher)
        if build is None:
            share = self._by_value(made, mates)
            got = Pot()
            got.add(pot, share, built=True)
            if got.whole:
                self.arrived[made["id"]] = self.arrived.get(made["id"], ZERO) + got.whole
                self.money_builds.setdefault(voucher, []).append(made["id"])
            return got
        return self._apart_money(made, voucher, build, pot, mates)

    def _build_costs(self, build: str) -> tuple[list[int], list[Fraction]]:
        """The lines of the parts that a build used, and what each line cost: the value of its issues."""
        if build not in self.costs:
            e = t.entry
            by_line: dict[int, Fraction] = {}
            for line_no, value in self.ctx.conn.execute(select(e.c.line_no, e.c.value).where(
                    e.c.company_id == self.ctx.company_id, e.c.voucher_id == build, e.c.direction == "out",
                    e.c.reverses_entry_id.is_(None))).all():
                by_line[line_no] = by_line.get(line_no, ZERO) + Fraction(value)
            lines = sorted(by_line)
            self.costs[build] = lines, [by_line[line] for line in lines]
        return self.costs[build]

    def _apart_money(self, made: dict, voucher: str, build: str, pot: Pot, mates: list[dict]) -> Pot:
        """A take-apart gives each part a share of its product's value: each part at most what the build used of
        it, by the running total of the take-aparts of that build, and the last part the rest. The money of the
        freight that comes back to this part is its share with the freight, less its share in the books without
        it: the build's costs less the money each part line drew, the earlier take-aparts less the money they took,
        this one less the money it took. It keeps the mark of the money its line drew."""
        lines, costs = self._build_costs(build)
        own = sorted({m["line_no"] for m in mates})
        n = own.index(made["line_no"]) if made["line_no"] in own else len(costs)
        out = self.apart_out.get(voucher)
        if n >= len(costs) or out is None:
            return Pot()
        before, taken = self.apart_as_of.get(voucher, (ZERO, ZERO))
        drawn = self.drawn.get(build, {})
        value = Fraction(out["value"])
        with_it = _split_back(costs, before, value)
        without = _split_back([cost - drawn[line].whole if line in drawn else cost for line, cost in zip(lines, costs)],
                              before - taken, value - pot.whole)
        share = with_it[n] - without[n]
        got = Pot()
        line = drawn.get(lines[n])
        if line is not None and line.built > 0:
            got.built = share
        else:
            got.free = share
        return got

    def _by_value(self, made: dict, mates: list[dict]) -> Fraction:
        missing = [m["id"] for m in mates if m["id"] not in self.values]
        for m in mates:
            if m["id"] in missing and "value" in m:
                self.values[m["id"]] = Fraction(m["value"])
        whole = sum((self.values.get(m["id"], ZERO) for m in mates), ZERO)
        if whole:
            return self.values.get(made["id"], ZERO) / whole
        return Fraction(made["qty"]) / sum((Fraction(m["qty"]) for m in mates), ZERO)

    def _leaves(self, r: dict, pool: tuple, qty: Fraction, value: Fraction) -> Pot:
        """The money that an issue takes out of one pool, and the pool's worth after it."""
        worth = self._worth(pool)
        before = worth[1]
        worth[0] -= qty
        worth[1] -= value
        pot = self.pots.get(pool)
        if pot is None or not pot.whole:
            return Pot()
        if worth[0] <= 0:
            return pot.take(Fraction(1))
        against = self.by_id.get(r["against_entry_id"])
        if self.methods.get(r["item_id"]) != "fifo" and against is not None and against["direction"] == "in":
            # it leaves at the fixed cost of its receipt or its build, with only the freight that was in that cost
            own = self.arrived.get(against["id"], ZERO) * qty / Fraction(against["qty"])
            money = pot.whole
            kept = max(before - value, ZERO) - max(before - money - (value - own), ZERO)
            left = min(max(money - kept, ZERO), money)
            return pot.take(left / money)
        return pot.take(value / before if before > 0 else ZERO)

    def _money_out(self, r: dict) -> None:
        taken = Pot()
        if self.methods.get(r["item_id"]) == "fifo" and r["id"] in self.takes:
            for group_id, qty, value in self.takes[r["id"]]:
                pool = ("group", group_id, r["item_id"], r["warehouse_id"])
                taken.add(self._leaves(r, pool, qty, value))
        else:
            taken.add(self._leaves(r, self._pool(r), Fraction(r["qty"]), Fraction(r["value"])))
        if r["id"] in self.move_in_of:
            self.carried_money[self.move_in_of[r["id"]]] = taken
        elif r["id"] in self.build_of:
            voucher = self.build_of[r["id"]]
            self.build_pot.setdefault(voucher, Pot()).add(taken)
            build = self._apart_of(voucher) if r["against_entry_id"] is not None else None
            if build is not None:  # a take-apart: what the earlier ones of its build took
                so_far = self.apart_so_far.setdefault(build, [ZERO, ZERO])
                self.apart_out[voucher] = r
                self.apart_as_of[voucher] = (so_far[0], so_far[1])
                so_far[0] += Fraction(r["value"])
                so_far[1] += taken.whole
            else:
                drawn = self.drawn.setdefault(voucher, {}).setdefault(r["line_no"], Pot())
                drawn.add(taken)
        else:
            self.gone[r["id"]] = taken
            self.rest[r["id"]] = Fraction(r["qty"])

    def money(self) -> Money:
        held = []
        for pool, pot in self.pots.items():
            if not pot.whole:
                continue
            kind, group, item_id, warehouse_id = pool
            against = self.group_entry.get(group) if kind == "group" else None
            against = against or self.last_in.get(pool)
            if against is None:
                continue
            held.append(Spot(item_id, warehouse_id, group if kind == "group" else None, against, pot,
                             self.pot_order[pool]))
        written = _written(self.ctx, {spot.against for spot in held})
        held.sort(key=lambda spot: (written[spot.against], spot.order))
        gone = {key: pot for key, pot in self.gone.items() if pot.whole}
        return Money(held, gone, {key: self.rest[key] for key in gone}, self.money_builds, self.by_id)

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


def follow_money(ctx: Ctx, landed_id: str, items: set[str]) -> Money:
    """Where the money of one freight is now: one replay of the items it valued and of the products made of them."""
    replay = _Replay(ctx, items, money_of=landed_id)
    replay.run()
    return replay.money()
