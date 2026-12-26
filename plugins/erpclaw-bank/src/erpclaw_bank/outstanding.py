"""The rule of a bank statement, as pure functions over plain data.

No database and no card here. The card, the closing, the undo and the entry
from a bank line read the rows, build an `Account`, and call these functions.

Words. A *books line* is one ledger line of the bank account (or an old item:
a check from before the start, typed by a person). A *bank line* is one line
of a bank file or of a bank connection. *The list* is "not at the bank yet".
A *closing* is a statement that was closed.

The sum, for one account and one day D::

    closing = books balance(D) - not at the bank yet(D) + at the bank, later in the books(D)

The list is worked out from the pairs each time; nothing stores it. Closed
means: the difference is 0.00 and no bank line of the account up to D is
open.

All money is exact `Decimal` (never a float). Days are `datetime.date`.
Moments (`entered`, `added`, `upto`, the moment of the start day) are any
values that compare in time order: the engine passes times, a model may pass
a counter.

Order of the input: books lines in the order of entry, statements in the
order they came in, bank lines in the order of their statements and lines.
The order breaks ties between equal choices.
"""
from __future__ import annotations

import collections
import itertools
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Hashable, Mapping, Sequence

from .matcher import UNDONE_COST, pair_one_amount
from .repeats import may_repeat

ZERO = Decimal(0)
NEAR = 3        # days: a pair of equal amounts, and a deposit slip
FAR = 60        # days: a books line up to this many days before its bank line, when it is the one line of its amount
FAR_ON = 31     # days: the same for a books line that was entered after its bank line
NAMED = 180     # days: the card names a books line of the same amount this far before and after a bank line
BACK = 31       # days: how far before the first bank line the start day is looked for
GROUP_MAX = 12  # books lines that the card looks at for a group it proposes
GROUP_WAYS = 3  # groups that the card proposes at most
PART_NEAR = Decimal("0.2")  # another amount is near when the difference is at most this share of the larger one
PART_WAYS = 3   # near amounts that the card names at most

# The kinds of a pair (`bank_line_link.pair_kind`). None is a pair of the earlier rule.
KINDS = ("equal", "group", "far", "named", "part", "entry")
ENGINE_KINDS = (None, "equal", "group", "far")  # pairs of the engine: worked out again on each card
LAST_DAY = date(2100, 1, 1)


class Refused(ValueError):
    """A step that the rule does not allow. `code` names the reason."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- the plain data


@dataclass(frozen=True)
class BooksLine:
    """One ledger line of the bank account, or an old item (`old_item`), which is not in the ledger."""
    ref: Hashable
    day: date
    amount: Decimal
    entered: Any
    undoes: Hashable | None = None  # the ref of the line that this line undoes
    old_item: bool = False
    name: str = ""


@dataclass(frozen=True)
class Pair:
    """A part of a bank line that stands for a part of a books line (`bank_line_link`)."""
    ref: Hashable
    amount: Decimal
    kind: str | None = None


@dataclass(frozen=True)
class BankLine:
    id: Hashable
    statement: Hashable
    no: int
    day: date
    amount: Decimal
    added: Any                       # when the line came in
    pairs: tuple[Pair, ...] = ()
    same: Hashable | None = None     # a person said: this line is the same as that bank line
    text: str = ""


@dataclass(frozen=True)
class Statement:
    id: Hashable
    added: Any                       # when the file came in
    closed: bool = False


@dataclass(frozen=True)
class Closing:
    """A closed statement (`bank_reconcile_run`). `old`: closed by the earlier rule (its `lines_to` is empty)."""
    statement: Hashable
    day: date
    closing: Decimal
    entered: Any
    old: bool = False
    start: tuple[date, Any] | None = None  # books lines up to this day, entered before this moment, count as seen
    upto: Any = None                       # bank lines that came in after this moment do not count for it


@dataclass(frozen=True)
class Account:
    """All that the rule reads of one bank account."""
    opening: Decimal                 # the balance before the first books line given
    first: date                      # the first day of the books
    books: tuple[BooksLine, ...] = ()
    bank: tuple[BankLine, ...] = ()
    statements: tuple[Statement, ...] = ()
    closings: tuple[Closing, ...] = ()
    against: Mapping[Hashable, Hashable] = field(default_factory=dict)  # set against each other, both ways
    not_seen: frozenset = frozenset()  # books lines that were not at the bank on the start day


@dataclass
class Plan:
    """What a card shows and what its approval writes. Nothing is written by making it."""
    closes: bool
    difference: Decimal
    pairs: list                      # (bank line id, books ref, amount, kind): the pairs the card writes
    open: list                       # (bank line id, rest): bank lines without a full pair
    unseen: list                     # (books ref, rest): not at the bank yet
    early: list                      # (books ref, amount): at the bank, later in the books
    start: date | None = None        # the start day that the first closing finds
    names: dict = field(default_factory=dict)   # bank line id -> what the card names for it (see `names_for`)
    drop: list = field(default_factory=list)    # (bank line id, books ref): pairs that the card takes away
    aside: list = field(default_factory=list)   # (books ref, rest): an undone line and its undo, both not at the bank
    upto: Any = None                 # set when the sum fits without the bank lines that came in later
    before: list = field(default_factory=list)  # (bank line id, [books refs]): lines from before the books
    twins: list = field(default_factory=list)   # (bank line id, bank line id): may have come twice


def money(value) -> Decimal:
    """Exact decimal from text, a whole number or a Decimal. A float is refused: it is not exact."""
    if isinstance(value, float):
        raise TypeError("money is exact decimal text, never a float")
    return value if isinstance(value, Decimal) else Decimal(str(value))


def day_of(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


# ---------------------------------------------------------------- the working copy


class _Books:
    """An account with its pairs in lists that a plan may change for a moment. Never the caller's data."""

    def __init__(self, acc: Account):
        self.acc = acc
        self.first = acc.first
        self.books: dict = {b.ref: b for b in acc.books}
        self.bank: dict = {ln.id: ln for ln in acc.bank}
        self.stmts: dict = {s.id: s for s in acc.statements}
        self.stmt_order = {s.id: n for n, s in enumerate(acc.statements)}
        self.bank_order = {ln.id: n for n, ln in enumerate(acc.bank)}
        self.books_order = {b.ref: n for n, b in enumerate(acc.books)}
        self.runs = list(acc.closings)
        self.against = dict(acc.against)
        self.not_seen = acc.not_seen
        self.undone: dict = {}
        for b in acc.books:
            if b.undoes is not None:
                self.undone[b.undoes] = b.ref
        self.links: dict = {ln.id: [[x.ref, x.amount, x.kind] for x in ln.pairs] for ln in acc.bank}
        self.linked: dict = collections.defaultdict(list)
        for ln in acc.bank:
            for x in ln.pairs:
                self.linked[x.ref].append(ln.id)

    def closed(self, sid) -> bool:
        st = self.stmts.get(sid)
        return st is not None and st.closed

    def balance(self, when: date) -> Decimal:
        return self.acc.opening + sum((b.amount for b in self.books.values()
                                       if b.day <= when and not b.old_item), ZERO)

    def rest(self, ln: BankLine) -> Decimal:
        return ln.amount - sum((x[1] for x in self.links[ln.id]), ZERO)

    def loose(self, ln: BankLine, x) -> bool:
        """A part that the earlier rule made in a statement that is still a draft: a guess, not a pair."""
        return x[2] is None and not self.closed(ln.statement) and not (
            x[1] == ln.amount and x[1] == self.books[x[0]].amount)

    def seen(self, ref, by: date = LAST_DAY, upto=None) -> Decimal:
        """What the bank has shown of a books line up to a day, in the bank lines that had come in by `upto`."""
        total = ZERO
        for i in self.linked.get(ref, ()):
            ln = self.bank[i]
            if ln.day > by or (upto is not None and ln.added > upto):
                continue
            for x in self.links[i]:
                if x[0] == ref and not self.loose(ln, x):
                    total += x[1]
        return total

    def link(self, bid, ref, amount, kind) -> None:
        self.links[bid].append([ref, amount, kind])
        self.linked[ref].append(bid)

    def unlink(self, bid, ref) -> None:
        self.links[bid] = [x for x in self.links[bid] if x[0] != ref]
        self.linked[ref] = [i for i in self.linked[ref] if i != bid]

    # ---- what counts as seen without a pair
    def closed_once(self) -> bool:
        return any(not r.old for r in self.runs)

    def covered(self, b: BooksLine, by: date, extra: date | None = None) -> bool:
        """Counts as seen: up to the start day (found at the first closing of the account), or up to the day of a
        statement that the earlier rule closed. Never an old item, nor a line that a person named as not seen."""
        if b.old_item or b.ref in self.not_seen:
            return False
        if extra is not None and b.day <= extra:
            return True
        for r in self.runs:
            if r.old:
                if b.entered < r.entered and b.day <= r.day <= by:
                    return True
            elif r.start is not None and b.day <= r.start[0] and b.entered < r.start[1]:
                return True
        return False

    def settled(self, b: BooksLine) -> bool:
        """Up to the start day the bank and the books agreed, so the line cannot be paired."""
        return not b.old_item and b.ref not in self.not_seen and any(
            r.start is not None and b.day <= r.start[0] and b.entered < r.start[1] for r in self.runs)

    def outside(self, ln: BankLine, rest: Decimal) -> bool:
        """A bank line that asks for nothing: a repeat, or a line from before the first day of the books."""
        return ln.same is not None or (ln.day < self.first and rest == ln.amount)

    def counted(self, ln: BankLine) -> bool:
        """A closing counts this bank line."""
        return any(r.day >= ln.day and (r.old or ln.added <= r.upto) for r in self.runs)

    def breaks_closed(self, ln: BankLine, b: BooksLine) -> bool:
        """This pair would change the sum of a closing."""
        for r in self.runs:
            if r.day < ln.day or (not r.old and ln.added > r.upto):
                continue
            if b.day > r.day or not self.covered(b, r.day):
                return True
        return False

    # ---- the sum
    def off(self, ref, when: date) -> bool:
        """Set against another line: both leave the list on the later of their two days."""
        other = self.against.get(ref)
        return other is not None and when >= max(self.books[ref].day, self.books[other].day)

    def state(self, when: date, extra=None, new_pairs=(), upto=None):
        more: dict = collections.defaultdict(lambda: ZERO)
        for bid, ref, amount, _ in new_pairs:
            ln = self.bank[bid]
            if ln.day <= when and (upto is None or ln.added <= upto):
                more[ref] += amount
        unseen, early, aside = [], [], []
        for b in self.books.values():
            if self.off(b.ref, when):
                continue
            got = self.seen(b.ref, when, upto) + more[b.ref]
            if b.day > when:
                if got != 0:
                    early.append((b.ref, got))
                continue
            left = b.amount - got
            if left == 0 or self.covered(b, when, extra):
                continue
            other = self.undone.get(b.ref, b.undoes)
            if other is not None and self.books[other].day <= when and left == b.amount:
                o = self.books[other]
                if (self.seen(other, when, upto) + more[other] == 0 and not self.covered(o, when, extra)
                        and not self.off(other, when)):
                    aside.append((b.ref, left))  # neither is at the bank: they cancel each other
                    continue
            unseen.append((b.ref, left))
        return unseen, early, aside

    def differ(self, when: date, closing: Decimal, extra=None, new_pairs=(), upto=None):
        unseen, early, aside = self.state(when, extra, new_pairs, upto)
        books = self.balance(when) - sum((x for _, x in unseen), ZERO) + sum((x for _, x in early), ZERO)
        return closing - books, unseen, early, aside

    # ---- which bank lines
    def own(self, when: date, upto=None) -> list:
        """The bank lines of the account up to the day that no closing counts yet, of all its files. No repeats."""
        return sorted((ln for ln in self.bank.values() if ln.same is None and ln.day <= when
                       and (upto is None or ln.added <= upto) and not self.counted(ln)),
                      key=lambda x: (x.day, self.stmt_order.get(x.statement, -1), x.no))

    # ---- the card
    def plan(self, sid, when: date, closing: Decimal, matches) -> Plan:
        mine = self.stmts[sid].added
        if any(ln.added > mine and ln.day <= when and ln.same is None for ln in self.bank.values()):
            p = self._plan(when, closing, matches, mine)  # a file that came later holds lines up to the day: the
            if p.closes:                                  # closing balance of this file may not know them
                return p
        return self._plan(when, closing, matches, None)

    def _plan(self, when, closing, matches, upto) -> Plan:
        own = self.own(when, upto)
        drop = [(ln.id, x[0]) for ln in self.bank.values() if self.links[ln.id] and not self.counted(ln)
                for x in self.links[ln.id] if self.loose(ln, x) or x[2] in ENGINE_KINDS]
        for bid, refs in matches:  # pairs of the engine are worked out again; a pair that a person names stays,
            if self.counted(self.bank[bid]):  # and takes the place of the pairs the line had
                raise Refused("line_counted", "A closed statement counts this bank line: open it again first.")
            drop += [(bid, x[0]) for x in self.links[bid] if x[0] not in refs and (bid, x[0]) not in drop]
        saved = [(bid, ref, next(x for x in self.links[bid] if x[0] == ref)) for bid, ref in drop]
        for bid, ref in drop:
            self.unlink(bid, ref)
        try:
            return self._work(when, closing, matches, upto, own, drop)
        finally:
            for bid, ref, x in saved:
                self.link(bid, *x)

    def _work(self, when, closing, matches, upto, own, drop) -> Plan:
        rest = {ln.id: self.rest(ln) for ln in own}
        left = {b.ref: ZERO if b.ref in self.against else b.amount - self.seen(b.ref) for b in self.books.values()}
        fixed: list = []

        def take(out, bid, ref, amount, kind):
            out.append((bid, ref, amount, kind))
            rest[bid] -= amount
            left[ref] -= amount

        for bid, refs in matches:
            if bid not in rest:
                continue
            refs = [r for r in refs if not any(x[0] == r for x in self.links[bid])]
            if not refs or rest[bid] == 0:
                continue
            for r in refs:
                if r not in self.books:
                    raise Refused("match_unknown", f"No books line {r}.")
            if any(self.breaks_closed(self.bank[bid], self.books[r]) for r in refs):
                raise Refused("changes_closing", "This pair would change a closed statement.")
            if any(self.settled(self.books[r]) for r in refs):
                raise Refused("seen_at_start", "This books line counts as seen on the start day.")
            if all(left[r] != 0 for r in refs) and sum((left[r] for r in refs), ZERO) == rest[bid]:
                for r in refs:  # money in and money out can stand together: a wire less its fee
                    take(fixed, bid, r, left[r], "named")
                continue
            for r in refs:
                a, b = rest[bid], left[r]
                if a == 0 or b == 0 or (a > 0) != (b > 0):
                    raise Refused("match_unknown", "This books line does not fit this bank line.")
                take(fixed, bid, r, a if abs(a) <= abs(b) else b, "part")
        rest0, left0 = dict(rest), dict(left)
        blocked: set = set()
        while True:
            rest, left = dict(rest0), dict(left0)
            out: list = []
            self._pair(own, rest, left, blocked, out, when)
            got = {ref for _, ref, _, _ in out}
            again = False
            for o, r in self.undone.items():  # an undone line and its undo: the engine pairs both, or none
                if o in blocked or self.seen(o) != 0 or self.seen(r) != 0 or left0[o] == 0 or left0[r] == 0:
                    continue
                if any(x[1] in (o, r) for x in fixed) or self.covered(self.books[o], when):
                    continue
                if (r in got) != (o in got) and not (o in got and self.books[r].day > when):
                    blocked |= {o, r}
                    again = True
            if not again:
                break
        pairs = fixed + out
        d, unseen, early, aside = self.differ(when, closing, None, pairs, upto)
        opened = [(ln.id, rest[ln.id]) for ln in own if rest[ln.id] != 0 and not self.outside(ln, rest[ln.id])]
        base = None
        if d != 0 and not self.runs and not opened and self.bank:
            base, found = self._start_day(when, closing, pairs, upto, unseen)
            if found is not None:
                d, unseen, early, aside = found
        p = Plan(d == 0 and not opened, d, pairs, opened, unseen, early, base, {}, drop, aside, upto)
        paired = collections.defaultdict(list)
        for i, r, _, _ in pairs:
            paired[r].append(i)
        for bid, a in opened:
            p.names[bid] = self.names_for(self.bank[bid], a, left, paired, opened)
        for ln in own:  # lines from before the books: named the same way, and counted as seen
            if ln.day < self.first and rest[ln.id] == ln.amount:
                p.names[ln.id] = self.names_for(ln, ln.amount, left, paired)
                p.before.append((ln.id, [b.ref for b in self.books.values() if left[b.ref] == ln.amount
                                         and b.day >= self.first and abs((ln.day - b.day).days) <= NEAR]))
        p.twins = self.twins(when, upto)
        return p

    def _start_day(self, when, closing, pairs, upto, unseen):
        """The first closing of the account looks for a start day: the latest day before the first bank line on
        which the sum fits, at most `BACK` days back. Books that are older than the bank files need it."""
        first = min(ln.day for ln in self.bank.values() if ln.same is None)
        back = sorted({self.books[r].day for r, _ in unseen
                       if first - timedelta(days=BACK) <= self.books[r].day < first}
                      | {first - timedelta(days=1)}, reverse=True)
        for extra in back:
            if any(self._by(a, extra) != self._by(b, extra) for a, b in self.against.items()):
                continue  # never between two lines that are set against each other
            found = self.differ(when, closing, extra, pairs, upto)
            if found[0] == 0:
                return extra, found
        if any((first - self.books[r].day).days > BACK for r, _ in unseen):
            return back[0], self.differ(when, closing, back[0], pairs, upto)  # the view of the day before the
        return None, None                                                      # first bank line

    def _by(self, ref, extra) -> bool:
        b = self.books[ref]
        return b.day <= extra and not b.old_item

    def twins(self, when, upto) -> list:
        """Bank lines that may have come twice, by the one rule of the import (`repeats.may_repeat`): the same
        amount, the same text, at most 3 days apart."""
        by = collections.defaultdict(list)
        for ln in self.bank.values():
            if ln.same is None:
                by[ln.amount].append(ln)
        mine = {ln.id for ln in self.own(when, upto)}
        out = []
        for ls in by.values():
            ls.sort(key=lambda x: (x.day, self.bank_order[x.id]))
            out += [(x.id, y.id) for n, x in enumerate(ls) for y in ls[n + 1:]
                    if (x.id in mine or y.id in mine) and may_repeat(x.day, x.amount, x.text, y.day, y.amount, y.text)]
        return out

    def _pair(self, own, rest, left, blocked, out, when) -> None:
        """The pairs of the engine, in this order: equal amounts near the day; a deposit slip of one day; one
        equal amount further apart, only when it is the one line of this amount on both sides."""
        def take(bid, ref, kind):
            a = left[ref]
            out.append((bid, ref, a, kind))
            rest[bid] -= a
            left[ref] = ZERO

        first = min((ln.day for ln in self.bank.values() if ln.same is None), default=None) if not self.runs else None

        def books(before):
            """Books lines the engine may pair: none that counts as seen, none older than the first bank line of the
            account. A bank line from before the first day of the books takes only a standing books line that is
            also from before that day."""
            out_ = []
            for r, a in left.items():
                b = self.books[r]
                if a == 0 or r in blocked or self.covered(b, when):
                    continue
                if before:
                    if b.day < self.first and r not in self.undone and b.undoes is None:
                        out_.append(b)
                elif not (first is not None and (first - b.day).days > NEAR and not b.old_item):
                    out_.append(b)
            return out_

        def others(a):
            """Open bank lines of this amount in all files of the account, also after the day."""
            return sum(1 for ln in self.bank.values() if (rest[ln.id] if ln.id in rest else self.rest(ln)) == a
                       and not self.outside(ln, a) and not self.counted(ln))

        def equal(lines, candidates, back, on, kind):
            by = collections.defaultdict(lambda: ([], []))
            for ln in lines:
                if rest[ln.id] != 0:
                    by[rest[ln.id]][0].append((ln.id, ln.day))
            for b in candidates:
                if kind != "equal" and b.day > when:
                    continue  # its own bank line may still come: only a person pairs it
                if left[b.ref] in by:
                    cost = UNDONE_COST if b.ref in self.undone or b.undoes is not None else 0
                    by[left[b.ref]][1].append((b.ref, b.day, cost))
            for a, (ls, bs) in by.items():
                if ls and bs:
                    bs.sort(key=lambda x: (x[1], self.books_order[x[0]]))
                    got = [(i, r) for i, r in pair_one_amount(ls, bs, back, on)
                           if not self.breaks_closed(self.bank[i], self.books[r])]
                    if kind == "far" and (len(got) < len(ls) or len(bs) > 1 or others(a) > len(ls)):
                        continue  # not the one line of this amount on both sides: a person says which one
                    for bid, ref in got:
                        take(bid, ref, kind)

        new = [ln for ln in own if ln.day >= self.first]
        old = [ln for ln in own if ln.day < self.first]
        equal(new, books(False), NEAR, NEAR, "equal")
        equal(old, books(True), NEAR, NEAR, "equal")
        for ln in new:  # a deposit slip: all receipts of one day
            a = rest[ln.id]
            if a <= 0:
                continue
            c = [b for b in books(False) if 0 < left[b.ref] < a and abs((ln.day - b.day).days) <= NEAR
                 and not self.breaks_closed(ln, b)]
            for d in sorted({b.day for b in c}, key=lambda d: (abs((ln.day - d).days), d)):
                g = [b for b in c if b.day == d]
                if len(g) > 1 and sum((left[b.ref] for b in g), ZERO) == a:
                    for b in g:
                        take(ln.id, b.ref, "group")
                    break
        equal(new, books(False), FAR, FAR_ON, "far")

    def names_for(self, ln: BankLine, a: Decimal, left, paired, opened=()) -> dict:
        """What the card names for a bank line with an open rest `a`, before it says "nothing in the books".

        same: books lines of this amount, free. undone: the same, but undone with an undo that the bank showed
        neither. part: other amounts of the same sign near the day and near in size (the difference is at most a
        fifth of the larger amount), the nearest first, three at most. larger: larger lines of the same sign near
        the day, named without an amount. held: (books ref, bank line id) where another
        bank line holds a books line of this amount. off: lines of this amount that are set against another line.
        group: up to three groups of books lines that add up to it (only proposed, never paired).
        joint: (books ref, the other bank line id, whether this line is the one that says it): a free books line
        that this open line and one other open line of the same sign, at most `NEAR` days apart, add up to. Only
        named, never paired; three at most.
        """
        near = lambda b, n: abs((ln.day - b.day).days) <= n
        free = lambda r: self.seen(r) == 0 and r not in paired
        h: dict = {"same": [], "part": [], "larger": [], "undone": [], "held": [], "off": [], "group": [],
                   "joint": []}
        cancel = {x for o, r in self.undone.items() if free(o) and free(r) for x in (o, r)}
        c = []
        for b in self.books.values():
            if b.amount == a and b.ref in self.against and near(b, NAMED * 2):
                h["off"].append(b.ref)
            if left[b.ref] == 0 or self.settled(b) or (b.ref in cancel and b.undoes is not None):
                continue
            if left[b.ref] == a and near(b, NAMED):
                h["undone" if b.ref in cancel else "same"].append(b.ref)
            elif (left[b.ref] > 0) == (a > 0) and near(b, NEAR) and b.ref not in cancel:
                if abs(left[b.ref] - a) <= PART_NEAR * max(abs(left[b.ref]), abs(a)):
                    h["part"].append(b.ref)
                if abs(left[b.ref]) > abs(a):
                    h["larger"].append(b.ref)
                if abs(left[b.ref]) < abs(a):
                    c.append(b)
        h["part"] = sorted(h["part"], key=lambda r: abs(left[r] - a))[:PART_WAYS]
        holders = collections.defaultdict(list)
        for x in self.bank.values():
            for r, *_ in self.links[x.id]:
                holders[r].append(x.id)
        for r, ls in paired.items():
            holders[r] += [i for i in ls if i not in holders[r]]
        for r, ls in holders.items():
            b = self.books[r]
            for i in ls:
                if i != ln.id and near(b, NAMED) and (b.amount == a or self.bank[i].amount == a):
                    h["held"].append((r, i))
        for d in sorted({b.day for b in c}):
            g = [b.ref for b in c if b.day == d]
            if len(g) > 1 and sum((left[r] for r in g), ZERO) == a:
                h["group"].append(g)
        if not h["group"] and 2 <= len(c) <= GROUP_MAX:
            ways: dict = {}
            for n in range(2, len(c) + 1):
                for g in itertools.combinations(c, n):
                    if sum((left[b.ref] for b in g), ZERO) == a:
                        ways.setdefault(tuple(sorted((b.day, left[b.ref]) for b in g)), [b.ref for b in g])
                        if len(ways) > GROUP_WAYS:
                            break
                if len(ways) > GROUP_WAYS:
                    break
            h["group"] = list(ways.values())[:GROUP_WAYS]
        for other, rest in opened:
            x = self.bank[other]
            if other == ln.id or x.same is not None or (rest > 0) != (a > 0) or abs(x.day - ln.day).days > NEAR:
                continue
            for b in self.books.values():
                if (left[b.ref] == b.amount == a + rest and free(b.ref) and not self.settled(b)
                        and b.ref not in cancel and b.ref not in self.against
                        and near(b, NEAR) and abs((x.day - b.day).days) <= NEAR):
                    h["joint"].append((b.ref, other, self.bank_order[ln.id] < self.bank_order[other]))
        h["joint"] = h["joint"][:GROUP_WAYS]
        return h


# ---------------------------------------------------------------- the functions that later parts call


def _matches(matches) -> list:
    return [(bid, list(refs)) for bid, refs in matches]


def books_balance(acc: Account, when) -> Decimal:
    return _Books(acc).balance(day_of(when))


def rest_of(acc: Account, line_id) -> Decimal:
    """What is open of a bank line: its amount less its pairs."""
    w = _Books(acc)
    return w.rest(w.bank[line_id])


def status_of(acc: Account, line_id) -> str:
    """"matched" only when the rest is 0.00."""
    return "matched" if rest_of(acc, line_id) == 0 else "unmatched"


def seen(acc: Account, ref, by=LAST_DAY, upto=None) -> Decimal:
    return _Books(acc).seen(ref, day_of(by), upto)


def the_list(acc: Account, when, upto=None):
    """(not at the bank yet, at the bank but later in the books, an undone line with its undo) on one day.

    Each is a list of (books ref, amount), in the order of the books lines."""
    return _Books(acc).state(day_of(when), None, (), upto)


def difference(acc: Account, when, closing, upto=None) -> Decimal:
    """closing less (books balance less the list plus the lines at the bank that are later in the books)."""
    return _Books(acc).differ(day_of(when), money(closing), None, (), upto)[0]


def lines_to_work(acc: Account, when, upto=None) -> list:
    """The bank lines up to the day that no closing counts yet, of every file. The ids, oldest first."""
    return [ln.id for ln in _Books(acc).own(day_of(when), upto)]


def counted(acc: Account, line_id) -> bool:
    """A closing counts this bank line: its pairs stay, and it can not be marked or booked."""
    w = _Books(acc)
    return w.counted(w.bank[line_id])


def changes_closing(acc: Account, line_id, ref) -> bool:
    """A pair of this bank line with this books line would change the sum of a closing."""
    w = _Books(acc)
    return w.breaks_closed(w.bank[line_id], w.books[ref])


def counts_as_seen(acc: Account, ref, when) -> bool:
    w = _Books(acc)
    return w.covered(w.books[ref], day_of(when))


def plan(acc: Account, statement, when, closing, matches=()) -> Plan:
    """The card of one statement for the day `when` with the bank's closing balance.

    matches: (bank line id, [books refs]) that a person names. Several refs are a group; an amount that is not
    equal to the rest is a part. Raises `Refused` for a pair that the rule does not allow.
    """
    return _Books(acc).plan(statement, day_of(when), money(closing), _matches(matches))


def writes(acc: Account, p: Plan) -> tuple[list, list]:
    """What the approval of a card writes to the pairs: (pairs to delete, pairs to add).

    Deleted: the pairs the card takes away, and a part of the earlier rule in another draft that holds a books
    line this card pairs. Added: (bank line id, books ref, amount, kind)."""
    w = _Books(acc)
    gone = list(p.drop)
    dropped = set(gone)
    for bid, ref in p.drop:
        w.unlink(bid, ref)
    for bid, ref, _, _ in p.pairs:
        for i in list(w.linked.get(ref, ())):
            if i != bid and (i, ref) not in dropped and any(
                    x[0] == ref and w.loose(w.bank[i], x) for x in w.links[i]):
                w.unlink(i, ref)
                gone.append((i, ref))
                dropped.add((i, ref))
    return gone, list(p.pairs)


def closing_record(acc: Account, p: Plan, now) -> tuple[tuple[date, Any] | None, Any]:
    """What a closing stores: (start day with its moment, `lines_to`). Later closings keep the first start day."""
    start = next((r.start for r in acc.closings if r.start), None)
    if start is None and p.start is not None:
        start = (p.start, now)
    return start, (p.upto if p.upto is not None else now)


def opens_with(acc: Account, statement) -> list:
    """The closings that open again with this one: of its day and of later days, because they stand on it."""
    d = next(r.day for r in acc.closings if r.statement == statement)
    return [r.statement for r in sorted((r for r in acc.closings if r.day >= d), key=lambda r: r.day)]


def check_same(acc: Account, line_id, same) -> None:
    """A person marks a bank line as the same as another one (same amount). It then asks for nothing."""
    w = _Books(acc)
    ln, o = w.bank[line_id], w.bank.get(same)
    if o is None or line_id == same or ln.amount != o.amount or o.same is not None or any(
            x.same == line_id for x in w.bank.values()):
        raise Refused("not_same", "Not the same line: the other line has another amount, or is a repeat itself.")
    if w.counted(ln):
        raise Refused("line_counted", "A closed statement counts this bank line: open it again first.")


def check_take_back_same(acc: Account, line_id) -> None:
    w = _Books(acc)
    if w.counted(w.bank[line_id]):
        raise Refused("line_counted", "A closed statement counts this bank line: open it again first.")


def check_old_item(acc: Account, when) -> None:
    """A check from before the start: only with a day before the first day of the books, before the first closing."""
    if day_of(when) >= acc.first:
        raise Refused("old_item_day", "An old item is from before the first day of the books.")
    if _Books(acc).closed_once():
        raise Refused("old_item_late", "An old item is named before the first closing of the account.")


def check_not_seen(acc: Account) -> None:
    """A books line that counts as seen on the start day was not at the bank then: before the first closing only."""
    if _Books(acc).closed_once():
        raise Refused("not_seen_late", "This is named before the first closing of the account.")


def check_set_against(acc: Account, a, b) -> None:
    """Two lines of the list with opposite amounts, both open in full, no bank line on either."""
    w = _Books(acc)
    x, y = w.books[a], w.books[b]
    listed = dict(w.state(LAST_DAY)[0])
    if a == b or x.amount != -y.amount or listed.get(a) != x.amount or listed.get(b) != y.amount:
        raise Refused("not_opposite", "Both lines must be on the list in full, with opposite amounts.")
    if w.seen(a) != 0 or w.seen(b) != 0:
        raise Refused("held", "A bank line holds one of them.")


def undo_unpairs(acc: Account, ref) -> list:
    """The bank lines whose pair with this books line goes when it is undone: those that no closing counts.
    A pair that a closing counts stays."""
    w = _Books(acc)
    return [bid for bid in dict.fromkeys(w.linked.get(ref, ())) if not w.counted(w.bank[bid])]


def entry_from_line(acc: Account, line_id) -> tuple[Decimal, list]:
    """The entry from a bank line: (its amount, the books refs whose pairs of the engine give way).
    It is the rest of the line once those pairs are gone, never the whole line when a person paired a part."""
    w = _Books(acc)
    ln = w.bank[line_id]
    if any(not r.old and r.day >= ln.day and ln.added <= r.upto for r in w.runs):
        raise Refused("line_counted", "A closed statement counts this bank line: open it again first.")
    gone = [x[0] for x in w.links[line_id] if x[2] in ENGINE_KINDS]
    for ref in gone:
        w.unlink(line_id, ref)
    return w.rest(ln), gone


def held_after_undo(acc: Account, when) -> list:
    """Undone entries that a bank line of a closing holds, whose undo is on the list: (the undo, the undone entry,
    the bank lines, the lines of the list with the opposite amount). The card says: book what that line was."""
    w = _Books(acc)
    listed = dict(w.state(day_of(when))[0])
    now = dict(w.state(LAST_DAY)[0])
    listed = {r: a for r, a in listed.items() if now.get(r) == a}
    out = []
    for o, r in w.undone.items():
        if listed.get(r) == w.books[r].amount and w.seen(o) != 0:
            out.append((r, o, list(w.linked[o]),
                        [x for x, a in listed.items() if a == -listed[r] and a == w.books[x].amount]))
    return out


__all__: Sequence[str] = (
    "Account", "BankLine", "BooksLine", "Closing", "Pair", "Plan", "Refused", "Statement",
    "books_balance", "changes_closing", "check_not_seen", "check_old_item", "check_same", "check_set_against",
    "check_take_back_same", "closing_record", "counted", "counts_as_seen", "difference", "entry_from_line",
    "held_after_undo", "lines_to_work", "money", "opens_with", "plan", "rest_of", "seen", "status_of",
    "the_list", "undo_unpairs", "writes",
)
