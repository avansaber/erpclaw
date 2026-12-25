"""The rule of a bank statement over plain data: the known cases, each played step by step.

The books here live in memory. Each step calls the pure functions of `erpclaw_bank.outstanding` and writes what they
return, as the card and its approval will: the pairs, the closing with its start day and the time of its lines, a
mark, an old item, two lines set against each other. After every case the closed sums still hold, and no closing
counts an open bank line.

Books refs, bank line ids and statement ids are counted from 1 in the order they come in.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from erpclaw_bank import outstanding as o
from erpclaw_bank.outstanding import Account, BankLine, BooksLine, Closing, Pair, Refused, Statement

D = Decimal


def day(text: str) -> date:
    return date.fromisoformat(text)


class Books:
    """Books of one bank account in memory, written only with what the rule returns."""

    def __init__(self, opening="0", first="2026-01-01"):
        self.opening, self.first = D(opening), day(first)
        self.books: list[BooksLine] = []
        self.lines: list[BankLine] = []
        self.statements: list[Statement] = []
        self.closings: dict[int, Closing] = {}
        self.against: dict[int, int] = {}
        self.not_seen: set[int] = set()
        self.clock = 0

    # ---- what the rule reads
    def account(self) -> Account:
        return Account(self.opening, self.first, tuple(self.books), tuple(self.lines), tuple(self.statements),
                       tuple(self.closings.values()), dict(self.against), frozenset(self.not_seen))

    def line(self, bid: int) -> BankLine:
        return self.lines[bid - 1]

    def _set_line(self, bid: int, **changes) -> None:
        self.lines[bid - 1] = replace(self.lines[bid - 1], **changes)

    def rest(self, bid: int) -> Decimal:
        return o.rest_of(self.account(), bid)

    def balance(self, when: str) -> Decimal:
        return o.books_balance(self.account(), when)

    def names(self) -> list[str]:
        """The names of the standing books lines: not undone, no undo, no old item."""
        undone = {b.undoes for b in self.books if b.undoes is not None}
        return sorted(b.name for b in self.books if b.ref not in undone and b.undoes is None and not b.old_item)

    def ref_named(self, name: str) -> int:
        return next(b.ref for b in self.books if b.name == name)

    # ---- the books
    def post(self, when, amount, name="", undoes=None) -> int:
        self.clock += 1
        ref = len(self.books) + 1
        self.books.append(BooksLine(ref, day(when), D(str(amount)), self.clock, undoes, False, name or f"N{ref}"))
        return ref

    def rename(self, ref: int, name: str) -> None:
        self.books[ref - 1] = replace(self.books[ref - 1], name=name)

    def old_item(self, when, amount, name="") -> int:
        o.check_old_item(self.account(), when)
        self.clock += 1
        ref = len(self.books) + 1
        self.books.append(BooksLine(ref, day(when), D(str(amount)), self.clock, None, True, name))
        return ref

    def file(self, rows) -> int:
        self.clock += 1
        sid = len(self.statements) + 1
        self.statements.append(Statement(sid, self.clock))
        for no, row in enumerate(rows, 1):
            bid = len(self.lines) + 1
            self.lines.append(BankLine(bid, sid, no, day(row[0]), D(str(row[1])), self.clock,
                                       text=row[2] if len(row) > 2 else ""))
        return sid

    def zero_line(self, bid: int) -> None:
        self._set_line(bid, amount=D(0))

    def _link(self, bid, ref, amount, kind) -> None:
        self._set_line(bid, pairs=self.line(bid).pairs + (Pair(ref, amount, kind),))

    def _unlink(self, bid, ref) -> None:
        self._set_line(bid, pairs=tuple(x for x in self.line(bid).pairs if x.ref != ref))

    # ---- the card and its approval
    def card(self, sid, when, closing, matches=()) -> o.Plan:
        acc = self.account()
        p = o.plan(acc, sid, when, closing, matches)
        gone, added = o.writes(acc, p)
        self.clock += 1
        for bid, ref in gone:
            self._unlink(bid, ref)
        for bid, ref, amount, kind in added:
            self._link(bid, ref, amount, kind)
        if p.closes:
            start, upto = o.closing_record(acc, p, self.clock)
            self.closings[sid] = Closing(sid, day(when), D(str(closing)), self.clock, False, start, upto)
            self.statements[sid - 1] = replace(self.statements[sid - 1], closed=True)
        return p

    def closed_by_the_rule_before(self, sid, when, closing, pairs) -> None:
        """A statement as the earlier engine left it: its pairs without a kind, and closed when the books balance was typed."""
        self.clock += 1
        for bid, ref, amount in pairs:
            self._link(bid, ref, D(str(amount)), None)
        if closing is not None:
            self.closings[sid] = Closing(sid, day(when), D(str(closing)), self.clock, True)
            self.statements[sid - 1] = replace(self.statements[sid - 1], closed=True)

    # ---- what a person does
    def undo(self, ref, when) -> int:
        acc = self.account()
        b = self.books[ref - 1]
        r = self.post(when, -b.amount, name=f"undo of {b.name}", undoes=ref)
        if ref in self.against:
            self.against.pop(self.against.pop(ref), None)
        for bid in o.undo_unpairs(acc, ref):
            self._unlink(bid, ref)
        return r

    def book_line(self, bid) -> int:
        amount, gone = o.entry_from_line(self.account(), bid)
        for ref in gone:
            self._unlink(bid, ref)
        ref = self.post(self.line(bid).day.isoformat(), amount, name="line entry")
        self._link(bid, ref, amount, "entry")
        return ref

    def mark(self, bid, same) -> None:
        o.check_same(self.account(), bid, same)
        self._set_line(bid, pairs=(), same=same)

    def unmark(self, bid) -> None:
        o.check_take_back_same(self.account(), bid)
        self._set_line(bid, same=None)

    def again(self, sid) -> list[int]:
        out = o.opens_with(self.account(), sid)
        for s in out:
            del self.closings[s]
            self.statements[s - 1] = replace(self.statements[s - 1], closed=False)
        return out

    def set_against(self, a, b) -> None:
        o.check_set_against(self.account(), a, b)
        self.against[a], self.against[b] = b, a

    def take_off(self, ref, when, name) -> int:
        n = self.post(when, -self.books[ref - 1].amount, name=name)
        self.set_against(ref, n)
        return n

    def not_at_bank(self, ref) -> None:
        o.check_not_seen(self.account())
        self.not_seen.add(ref)

    # ---- what must always hold
    def broken(self) -> list:
        acc, bad = self.account(), []
        for r in acc.closings:
            if r.old:
                continue
            if o.difference(acc, r.day, r.closing, r.upto) != 0:
                bad.append(("closed sum", r.statement))
            for ln in acc.bank:
                rest = o.rest_of(acc, ln.id)
                if ln.day <= r.day and ln.added <= r.upto and rest != 0 and ln.same is None \
                        and not (ln.day < acc.first and rest == ln.amount):
                    bad.append(("closed with an open line", r.statement, ln.id))
        for ln in acc.bank:
            if ln.same is not None and ln.pairs:
                bad.append(("a repeat holds a pair", ln.id))
        used: dict = {}
        for ln in acc.bank:
            for x in ln.pairs:
                used[x.ref] = used.get(x.ref, D(0)) + x.amount
        for ref, total in used.items():
            amount = self.books[ref - 1].amount
            if abs(total) > abs(amount) or (total > 0) != (amount > 0):
                bad.append(("books line over", ref))
            if ref in self.against:
                bad.append(("paired and set against", ref))
        return bad


def closes(p) -> bool:
    return isinstance(p, o.Plan) and p.closes


def unseen(b: Books, p: o.Plan) -> dict[str, Decimal]:
    return {b.books[r - 1].name: a for r, a in p.unseen}


def paired(p: o.Plan) -> set[tuple[int, int]]:
    return {(bid, ref) for bid, ref, _, _ in p.pairs}


CASES = []


def case(fn):
    CASES.append(pytest.param(fn, id=fn.__name__))
    return fn


# ---------------------------------------------------------------- checks on their way, undos, old closings


@case
def a_check_of_the_last_days_is_on_its_way(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-10-30", -100, "check")
    p = b.card(b.file([("2026-10-05", 1000)]), "2026-10-31", 1000)
    assert closes(p) and unseen(b, p) == {"check": D(-100)}


@case
def a_deposit_of_the_last_day_is_on_its_way(b):
    b.post("2026-10-05", 1000, "d1"); b.post("2026-10-31", 50, "d2")
    assert closes(b.card(b.file([("2026-10-05", 1000)]), "2026-10-31", 1000))


@case
def two_payments_of_one_day_the_bank_in_the_other_order(b):
    b.post("2026-10-28", -30, "thirty"); b.post("2026-10-28", -70, "seventy")
    p = b.card(b.file([("2026-10-29", -70), ("2026-10-29", -30)]), "2026-10-31", -100)
    assert paired(p) == {(1, 2), (2, 1)} and all(len(ln.pairs) == 1 for ln in b.lines)


@case
def the_check_takes_no_part_of_the_card_payment(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-10-30", -100, "check"); b.post("2026-10-30", -70, "card")
    assert closes(b.card(b.file([("2026-10-05", 1000), ("2026-10-30", -70)]), "2026-10-31", 930))
    assert closes(b.card(b.file([("2026-11-04", -100)]), "2026-11-30", 830))


@case
def one_check_is_always_on_its_way(b):
    b.post("2026-10-01", 1000, "deposit")
    rows, closing = [("2026-10-01", 1000)], D(1000)
    for m, (paid, cleared) in enumerate((("2026-10-30", "2026-11-05"), ("2026-11-29", "2026-12-04"),
                                         ("2026-12-30", "2027-01-05"))):
        b.post(paid, -100 * (m + 1), f"check {m + 1}")
        assert closes(b.card(b.file(rows), ("2026-10-31", "2026-11-30", "2026-12-31")[m], closing))
        rows = [(cleared, -100 * (m + 1))]
        closing -= 100 * (m + 1)


@case
def october_is_closed_after_november(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-10-30", -100, "check")
    october = b.file([("2026-10-05", 1000), ("2026-10-31", -15)])
    assert not b.card(october, "2026-10-31", 985).closes
    b.book_line(2)
    assert closes(b.card(b.file([("2026-11-04", -100)]), "2026-11-30", 885))
    assert closes(b.card(october, "2026-10-31", 985))


@case
def a_returned_check_its_undo_and_wages_of_the_day_after(b):
    a = b.post("2026-10-05", 100, "receipt"); b.undo(a, "2026-10-07")
    b.post("2026-10-08", -150, "wages")
    p = b.card(b.file([("2026-10-05", 100), ("2026-10-07", -100), ("2026-10-08", -150)]), "2026-10-31", -150)
    assert closes(p) and paired(p) == {(1, 1), (2, 2), (3, 3)}


@case
def a_deposit_slip_of_two_checks_and_one_comes_back(b):
    a = b.post("2026-10-05", 100, "ann"); b.post("2026-10-05", 100, "wendell")
    b.undo(a, "2026-10-09")
    p = b.card(b.file([("2026-10-05", 200), ("2026-10-09", -100)]), "2026-10-31", 100)
    assert closes(p) and {kind for *_, kind in p.pairs} == {"group", "equal"}


@case
def a_receipt_booked_twice_one_undone_the_bank_shows_one(b):
    a = b.post("2026-10-05", 100, "wrong customer"); b.post("2026-10-06", 100, "right customer")
    b.undo(a, "2026-10-06")
    p = b.card(b.file([("2026-10-05", 100)]), "2026-10-31", 100)
    assert closes(p) and paired(p) == {(1, 2)} and len(p.aside) == 2


@case
def a_payment_booked_and_undone_that_the_bank_never_saw(b):
    b.post("2026-10-02", 500, "deposit")
    a = b.post("2026-10-05", -100, "void check"); b.undo(a, "2026-10-09")
    assert closes(b.card(b.file([("2026-10-02", 500)]), "2026-10-31", 500))


@case
def the_check_of_october_comes_back_after_october_is_closed(b):
    a = b.post("2026-10-05", 100, "ann")
    october = b.file([("2026-10-05", 100)])
    assert closes(b.card(october, "2026-10-31", 100))
    b.undo(a, "2026-11-03")
    assert closes(b.card(b.file([("2026-11-03", -100)]), "2026-11-30", 0))
    assert b.statements[october - 1].closed and b.line(1).pairs


@case
def a_closed_receipt_moves_to_another_customer(b):
    a = b.post("2026-10-05", 100, "wrong customer"); b.post("2026-11-02", 40, "other")
    october = b.file([("2026-10-05", 100)])
    assert closes(b.card(october, "2026-10-31", 100))
    b.undo(a, "2026-11-03"); b.post("2026-11-03", 100, "right customer")
    assert closes(b.card(b.file([("2026-11-02", 40)]), "2026-11-30", 140))
    assert b.statements[october - 1].closed


@case
def in_the_books_on_1_november_at_the_bank_on_31_october(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-11-01", -60, "card")
    p = b.card(b.file([("2026-10-05", 1000), ("2026-10-31", -60)]), "2026-10-31", 940)
    assert closes(p) and p.early == [(2, D(-60))]
    november = b.file([("2026-11-09", 5)]); b.post("2026-11-09", 5, "interest")
    assert closes(b.card(november, "2026-11-30", 945))


@case
def the_first_statement_with_a_check_from_before_the_start(b):
    b.opening, b.first = D(1000), day("2026-10-01")
    b.post("2026-10-05", 200, "deposit")
    october = b.file([("2026-10-05", 200)])
    assert not b.card(october, "2026-10-31", 1500).closes
    b.old_item("2026-09-20", -300, "check 881")
    p = b.card(october, "2026-10-31", 1500)
    assert closes(p) and unseen(b, p) == {"check 881": D(-300)}
    assert closes(b.card(b.file([("2026-11-04", -300)]), "2026-11-30", 1200))


@case
def the_first_statement_in_october_with_books_since_january(b):
    for m in range(1, 10):
        b.post(f"2026-{m:02}-10", 100 * m, f"month {m}")
    b.post("2026-10-05", 50, "deposit")
    p = b.card(b.file([("2026-10-05", 50)]), "2026-10-31", 4550)
    assert closes(p) and p.start == day("2026-10-04")
    assert b.closings[1].start == (day("2026-10-04"), b.clock)


@case
def a_typed_closing_balance_does_not_hide_a_fee(b):
    b.post("2026-10-05", 1000, "deposit")
    p = b.card(b.file([("2026-10-05", 1000), ("2026-10-30", -15)]), "2026-10-31", 1000)
    assert not p.closes and p.difference == 0 and p.open == [(2, D(-15))]


@case
def one_bank_line_holds_a_returned_check_and_its_fee(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-10-20", -500, "returned")
    october = b.file([("2026-10-05", 1000), ("2026-10-20", -512)])
    p = b.card(october, "2026-10-31", 488)
    assert not p.closes and p.names[2]["part"] == [2]
    p = b.card(october, "2026-10-31", 488, [(2, [2])])
    assert not p.closes and p.open == [(2, D(-12))] and (2, 2, D(-500), "part") in p.pairs
    entry = b.book_line(2)
    assert b.books[entry - 1].amount == D(-12)
    assert closes(b.card(october, "2026-10-31", 488)) and b.balance("2026-10-31") == 488


@case
def payroll_of_900_in_two_transfers(b):
    b.post("2026-10-15", -900, "payroll")
    october = b.file([("2026-10-15", -400), ("2026-10-16", -500)])
    assert not b.card(october, "2026-10-31", -900).closes
    p = b.card(october, "2026-10-31", -900, [(1, [1]), (2, [1])])
    assert closes(p) and [(bid, ref, kind) for bid, ref, _, kind in p.pairs] == [(1, 1, "part"), (2, 1, "named")]


@case
def two_equal_checks_of_one_day_one_on_its_way(b):
    b.post("2026-10-30", -100, "check 1"); b.post("2026-10-30", -100, "check 2")
    assert closes(b.card(b.file([("2026-10-31", -100)]), "2026-10-31", -100))
    assert closes(b.card(b.file([("2026-11-12", -100)]), "2026-11-30", -200))


@case
def a_lost_check_on_the_list_is_undone(b):
    b.post("2026-10-05", 1000, "deposit"); c = b.post("2026-10-06", -100, "lost check")
    assert closes(b.card(b.file([("2026-10-05", 1000)]), "2026-10-31", 1000))
    b.undo(c, "2026-11-20"); b.post("2026-11-05", 7, "x")
    assert closes(b.card(b.file([("2026-11-05", 7)]), "2026-11-30", 1007))


@case
def a_draft_with_parts_of_the_rule_before(b):
    b.post("2026-10-05", 1000, "deposit")
    b.post("2026-10-28", -30, "thirty"); b.post("2026-10-28", -70, "seventy"); b.post("2026-10-30", -100, "check")
    october = b.file([("2026-10-05", 1000), ("2026-10-29", -70), ("2026-10-29", -30)])
    # the earlier engine paired the oldest line in parts: -70 took thirty and 40 of seventy; the draft stayed open
    b.closed_by_the_rule_before(october, "2026-10-31", None, [(1, 1, 1000), (2, 2, -30), (2, 3, -40), (3, 3, -30)])
    p = b.card(october, "2026-10-31", 900)
    assert closes(p) and {(2, 3), (3, 2)} <= paired(p)
    assert closes(b.card(b.file([("2026-11-04", -100)]), "2026-11-30", 800))


@case
def october_closed_with_the_books_balance_typed_and_the_check_in_november(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-10-30", -100, "check")
    october = b.file([("2026-10-05", 1000)])
    b.closed_by_the_rule_before(october, "2026-10-31", 900, [(1, 1, 1000)])  # the bank said 1000
    november = b.file([("2026-11-14", -100)])
    b.card(november, "2026-11-30", 900)
    assert closes(b.card(november, "2026-11-30", 900, [(2, [2])]))


@case
def a_bank_connection_runs_into_november(b):
    b.post("2026-10-05", 1000, "deposit")
    assert closes(b.card(b.file([("2026-10-05", 1000), ("2026-11-02", -40)]), "2026-10-31", 1000))
    november = b.file([("2026-11-20", -5)])
    p = b.card(november, "2026-11-30", 955)
    assert not p.closes and p.open == [(2, D(-40)), (3, D(-5))]
    b.book_line(2); b.book_line(3)
    assert closes(b.card(november, "2026-11-30", 955))


@case
def a_fee_dated_back_into_a_closed_october(b):
    b.post("2026-10-05", 1000, "deposit")
    assert closes(b.card(b.file([("2026-10-05", 1000)]), "2026-10-31", 1000))
    november = b.file([("2026-10-31", -15)])
    p = b.card(november, "2026-11-30", 985)
    assert not p.closes and p.open == [(2, D(-15))]
    b.book_line(2)
    assert closes(b.card(november, "2026-11-30", 985))


@case
def a_fee_nobody_booked_and_an_equal_line_of_the_next_month(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-11-12", -12, "fee of November")
    october = b.file([("2026-10-05", 1000), ("2026-10-20", -12)])
    p = b.card(october, "2026-10-31", 988)
    assert p.open == [(2, D(-12))] and p.names[2]["same"] == [2]
    b.book_line(2)
    assert closes(b.card(october, "2026-10-31", 988))
    assert closes(b.card(b.file([("2026-11-12", -12)]), "2026-11-30", 976))


@case
def october_closed_by_the_rule_before_with_a_wrong_part(b):
    b.post("2026-10-05", 1000, "deposit"); b.post("2026-10-28", -100, "check"); b.post("2026-10-29", -60, "card")
    october = b.file([("2026-10-05", 1000), ("2026-10-29", -60)])
    b.closed_by_the_rule_before(october, "2026-10-31", 840, [(1, 1, 1000), (2, 2, -60)])  # the bank said 940
    november = b.file([("2026-11-14", -100)])
    p = b.card(november, "2026-11-30", 840)
    assert not p.closes and p.names[3]["held"] == [(2, 2)]  # the books have the check, but line 2 holds it
    assert b.again(october) == [october]
    assert closes(b.card(october, "2026-10-31", 940))
    assert closes(b.card(november, "2026-11-30", 840))


# ---------------------------------------------------------------- lines before the books, repeats, old items, lines set against


@case
def a_line_from_before_the_first_day_of_the_books(b):
    b.opening, b.first = D(5000), day("2026-10-01")
    b.post("2026-10-05", -100, "card")
    p = b.card(b.file([("2026-09-01", -4200, "RENT SEPTEMBER"), ("2026-10-05", -100, "CARD")]), "2026-10-31", 4900)
    assert closes(p) and p.before == [(1, [])] and b.names() == ["card"]


@case
def a_line_of_30_september_in_the_books_on_1_october(b):
    b.opening, b.first = D(5000), day("2026-10-01")
    b.post("2026-10-01", -60, "card")
    feed = b.file([("2026-09-30", -60, "CARD")])
    p = b.card(feed, "2026-10-31", 4940)
    assert not p.closes and p.before == [(1, [1])]
    assert closes(b.card(feed, "2026-10-31", 4940, [(1, [1])]))


@case
def no_first_day_was_given_so_it_is_the_day_of_the_setup(b):
    b.first = day("2026-12-20")
    b.post("2026-10-05", 1000, "receipt")
    october = b.file([("2026-10-05", 1000, "DEPOSIT"), ("2026-10-20", -15, "SERVICE FEE")])
    b.card(october, "2026-10-31", 985)
    b.book_line(2)
    assert closes(b.card(october, "2026-10-31", 985))
    assert b.rest(1) == 0 and b.names() == ["line entry", "receipt"]


@case
def one_line_came_by_file_and_by_connection(b):
    b.opening = D(1000)
    b.post("2026-01-05", -30, "card")
    january = b.file([("2026-01-05", -30, "CARD"), ("2026-01-05", -30, "CARD")])
    p = b.card(january, "2026-01-31", 970)
    assert not p.closes and p.twins == [(1, 2)]
    b.mark(2, 1)
    assert closes(b.card(january, "2026-01-31", 970)) and b.balance("2026-01-31") == 970
    with pytest.raises(Refused):
        b.unmark(2)


@case
def a_second_copy_takes_a_check_on_its_way_and_the_mark_is_taken_back(b):
    b.opening = D(1000)
    b.post("2026-01-05", -300, "bill"); b.post("2026-01-06", -300, "check")
    january = b.file([("2026-01-05", -300, "BILL"), ("2026-01-05", -300, "BILL")])
    b.card(january, "2026-01-31", 700)
    b.mark(2, 1); b.unmark(2)
    b.card(january, "2026-01-31", 700)
    b.mark(1, 2)
    p = b.card(january, "2026-01-31", 700)
    assert closes(p) and unseen(b, p) == {"check": D(-300)}


@case
def an_invented_old_check_cannot_hide_a_missing_deposit(b):
    b.opening = D(1000)
    b.post("2026-01-10", -50, "card 1"); b.post("2026-02-10", -50, "card 2")
    assert closes(b.card(b.file([("2026-01-10", -50, "CARD")]), "2026-01-31", 950))
    february = b.file([("2026-02-10", -50, "CARD")])
    assert not b.card(february, "2026-02-28", 1100).closes
    with pytest.raises(Refused) as no:
        b.old_item("2025-12-20", -200, "old check that is none")
    assert no.value.code == "old_item_late"
    assert not b.card(february, "2026-02-28", 1100).closes


def _a_fee_takes_check_101(b) -> None:
    b.opening = D(1000)
    b.post("2026-01-30", -15, "check 101")
    assert closes(b.card(b.file([("2026-01-31", -15, "SERVICE FEE")]), "2026-01-31", 985))


def _holds(b, p, bid, text) -> bool:
    return any(b.line(i).text == text for _, i in p.names.get(bid, {}).get("held", ()))


@case
def a_fee_nobody_booked_takes_check_101_and_the_check_comes(b):
    _a_fee_takes_check_101(b)
    february = b.file([("2026-02-05", -15, "CHECK 101")])
    p = b.card(february, "2026-02-28", 970)
    assert not p.closes and p.names[2]["held"] == [(1, 1)] and _holds(b, p, 2, "SERVICE FEE")
    # the card says: if line 2 is check 101, make the entry for line 1 SERVICE FEE (the closed line holds the pair)
    b.rename(b.book_line(2), "fee")
    assert closes(b.card(february, "2026-02-28", 970)) and b.names() == ["check 101", "fee"]


def _tools(b, rows, amount, text) -> None:
    b.opening = D(1000)
    for i, a in enumerate(rows):
        b.post("2026-01-30", a, f"n{i + 1}")
    january = b.file([("2026-01-31", amount, text)])
    closing = 1000 + amount
    p = b.card(january, "2026-01-31", closing)
    if not p.closes:
        assert len(p.names[1]["group"]) == 1  # proposed, never paired
        b.rename(b.book_line(1), text)
        assert closes(b.card(january, "2026-01-31", closing))
    february = b.file([("2026-02-05", a, "CHECK") for a in rows] if amount < 0
                      else [("2026-02-05", amount, "DEPOSIT SLIP")])
    p = b.card(february, "2026-02-28", closing + amount)
    for ln in [x for x in b.lines if x.statement == february]:
        if b.rest(ln.id) != 0:
            b.rename(b.book_line(ln.id), text if _holds(b, p, ln.id, text) else "booked again")
    assert closes(b.card(february, "2026-02-28", closing + amount))
    assert b.names() == sorted([text, "n1", "n2"])


@case
def a_purchase_nobody_booked_and_two_checks_on_their_way(b):
    _tools(b, (-100, -200), -300, "HARDWARE")


@case
def a_transfer_nobody_booked_and_the_receipts_of_one_day(b):
    _tools(b, (100, 200), 300, "TRANSFER IN")


@case
def the_check_that_a_fee_holds_is_undone(b):
    _a_fee_takes_check_101(b)
    u = b.undo(1, "2026-02-10")
    [(undo, undone, holders, _)] = o.held_after_undo(b.account(), "2026-02-28")
    assert (undo, undone, holders) == (u, 1, [1])
    b.take_off(u, "2026-02-10", "fee")
    x = b.post("2026-02-12", 5, "x")
    february = b.file([("2026-02-12", 5)])
    b.undo(x, "2026-02-12"); b.zero_line(2)  # a February file with nothing in it
    p = b.card(february, "2026-02-28", 985)
    assert closes(p) and b.names() == ["fee"] and p.unseen == []


@case
def a_wire_less_its_fee_in_one_bank_line(b):
    b.post("2026-01-05", 1000, "wire"); b.post("2026-01-05", -15, "wire fee")
    january = b.file([("2026-01-05", 985, "WIRE IN")])
    assert not b.card(january, "2026-01-31", 985).closes
    p = b.card(january, "2026-01-31", 985, [(1, [1, 2])])
    assert closes(p) and p.pairs == [(1, 1, D(1000), "named"), (1, 2, D(-15), "named")]


@case
def the_rent_is_undone_by_mistake_and_a_new_check_of_the_same_amount_stays(b):
    b.opening = D(5000)
    a = b.post("2026-01-05", -500, "rent")
    assert closes(b.card(b.file([("2026-01-05", -500, "RENT")]), "2026-01-31", 4500))
    u = b.undo(a, "2026-02-10")
    b.post("2026-03-20", -500, "new check"); b.post("2026-03-02", 7, "x")
    p = b.card(b.file([("2026-03-02", 7)]), "2026-03-31", 4507)
    assert closes(p) and unseen(b, p) == {"undo of rent": D(500), "new check": D(-500)}
    n = b.post("2026-04-02", -500, "rent again"); b.post("2026-04-03", 7, "y")
    b.set_against(u, n)
    p = b.card(b.file([("2026-04-03", 7)]), "2026-04-30", 4514)
    assert closes(p) and unseen(b, p) == {"new check": D(-500)}


@case
def january_is_opened_again_to_put_a_pair_right(b):
    _a_fee_takes_check_101(b)
    february = b.file([("2026-02-05", -15, "CHECK 101")])
    assert b.again(1) == [1]
    b.card(february, "2026-02-28", 970, [(2, [1])])
    assert not b.card(1, "2026-01-31", 985).closes
    b.rename(b.book_line(1), "fee")
    assert closes(b.card(1, "2026-01-31", 985))
    assert closes(b.card(february, "2026-02-28", 970))
    assert b.names() == ["check 101", "fee"] and b.books[b.ref_named("fee") - 1].day == day("2026-01-31")


@case
def a_payment_is_undone_and_the_bank_pays_it_later(b):
    b.opening = D(1000)
    a = b.post("2026-01-20", -300, "check 7"); b.undo(a, "2026-01-25")
    january = b.file([("2026-02-03", -300, "CHECK 7")])
    p = b.card(january, "2026-02-28", 700)
    assert not p.closes and p.names[1]["undone"] == [1]
    n = b.post("2026-02-03", -300, "check 7 again")
    p = b.card(january, "2026-02-28", 700, [(1, [n])])
    assert closes(p) and p.unseen == []


@case
def a_receipt_is_undone_because_the_bank_gives_the_check_back(b):
    b.opening = D(1000)
    a = b.post("2026-01-30", 100, "receipt"); b.undo(a, "2026-01-31")
    january = b.file([("2026-01-30", 100, "DEPOSIT")])
    b.card(january, "2026-01-31", 1100)
    assert closes(b.card(january, "2026-01-31", 1100, [(1, [a])]))
    p = b.card(b.file([("2026-02-02", -100, "RETURNED")]), "2026-02-28", 1000)
    assert closes(p) and b.names() == [] and p.unseen == []


@case
def an_old_check_never_comes_then_the_bank_pays_it(b):
    b.opening, b.first = D(5000), day("2026-01-01")
    item = b.old_item("2025-12-20", -400, "old check 1042")
    b.post("2026-01-05", 1, "x")
    assert closes(b.card(b.file([("2026-01-05", 1)]), "2026-01-31", 5401))
    b.post("2026-06-05", -1, "y"); june = b.file([("2026-06-05", -1)])
    e = b.take_off(item, "2026-06-30", "unclaimed check")
    p = b.card(june, "2026-06-30", 5400)
    assert closes(p) and p.unseen == []
    b.post("2026-07-05", 0, "z"); july = b.file([("2026-07-05", 0)])
    b.undo(e, "2026-07-10")
    p = b.card(july, "2026-07-31", 5400)
    assert closes(p) and unseen(b, p) == {"old check 1042": D(-400)}
    e = b.take_off(item, "2026-08-01", "unclaimed check")
    august = b.file([("2026-08-20", -400, "CHECK 1042")])
    p = b.card(august, "2026-08-31", 5000)
    assert not p.closes and p.names[4]["off"] == [item]
    b.undo(e, "2026-08-20")
    p = b.card(august, "2026-08-31", 5000, [(4, [item])])
    assert closes(p) and p.unseen == [] and b.balance("2026-08-31") == 5000


@case
def a_bill_booked_twice_and_put_right_are_set_against_each_other(b):
    b.opening = D(1000)
    b.post("2026-01-05", -200, "bill"); twice = b.post("2026-01-06", -200, "bill again")
    assert closes(b.card(b.file([("2026-01-05", -200, "BILL")]), "2026-01-31", 800))
    back = b.post("2026-02-10", 200, "correction"); b.post("2026-02-11", 5, "x")
    b.set_against(twice, back)
    p = b.card(b.file([("2026-02-11", 5)]), "2026-02-28", 805)
    assert closes(p) and p.unseen == []


@case
def december_is_closed_then_november_comes_with_an_old_check(b):
    b.opening, b.first = D(1000), day("2026-11-01")
    b.post("2026-12-05", 10, "x")
    december = b.file([("2026-12-05", 10)])
    assert closes(b.card(december, "2026-12-31", 1010))
    november = b.file([("2026-11-04", -300, "CHECK 881")])
    assert not b.card(november, "2026-11-30", 1000).closes
    with pytest.raises(Refused):
        b.old_item("2026-10-20", -300, "old check 881")
    assert b.again(december) == [december]
    i = b.old_item("2026-10-20", -300, "old check 881")
    assert closes(b.card(november, "2026-11-30", 1000, [(2, [i])]))
    assert closes(b.card(december, "2026-12-31", 1010))
    assert all(s.closed for s in b.statements)


@case
def an_october_draft_with_a_fee_and_november_does_not_close_over_it(b):
    b.opening = D(1000)
    october = b.file([("2026-10-20", -15, "SERVICE FEE")])
    b.post("2026-11-05", 10, "x"); november = b.file([("2026-11-05", 10)])
    p = b.card(november, "2026-11-30", 995)
    assert not p.closes and p.open == [(1, D(-15))]
    b.book_line(1)
    assert closes(b.card(november, "2026-11-30", 995))
    assert closes(b.card(october, "2026-10-31", 985))


@case
def books_since_june_and_a_check_of_september_comes_in_november(b):
    b.first = day("2026-06-01")
    b.post("2026-07-10", 1000, "receipt"); c = b.post("2026-09-20", -300, "check 881")
    b.post("2026-09-25", -200, "wages")
    october = b.file([("2026-10-05", 5)])
    x = b.post("2026-10-05", 5, "x"); b.undo(x, "2026-10-05"); b.zero_line(1)
    assert not b.card(october, "2026-10-31", 800).closes
    b.not_at_bank(c)
    assert closes(b.card(october, "2026-10-31", 800))
    p = b.card(b.file([("2026-11-04", -300, "CHECK 881")]), "2026-11-30", 500, [(2, [c])])
    assert closes(p) and b.names() == ["check 881", "receipt", "wages"]


@pytest.mark.parametrize("play", CASES)
def test_known_case(play):
    books = Books()
    play(books)
    assert books.broken() == []


def test_there_are_46_known_cases():
    assert len(CASES) == 46


def test_money_is_never_a_float():
    with pytest.raises(TypeError):
        o.money(0.1)


def test_a_repeat_is_named_when_the_texts_differ_only_in_case_and_spacing():
    b = Books(opening="1000")
    b.post("2026-01-05", -30, "coffee")
    january = b.file([("2026-01-05", -30, "Coffee Shop"), ("2026-01-06", -30, "COFFEE  SHOP"),
                      ("2026-01-06", -30, "TEA HOUSE")])
    p = b.card(january, "2026-01-31", 940)
    assert not p.closes and p.twins == [(1, 2)]
