"""Close a bank statement for a day, and explain its difference.

`reconcile_account` reads all that the rule of a bank statement needs of one
account (`outstanding.py`): its books lines, its old items, every bank line of
every file and of the connection, the pairs, the closings and the lines that a
person set against each other. The rule works out the pairs and the list "not
at the bank yet" each time; the card shows them, and its approval writes the
pairs, the marks "the same as line n", the old items, and the closing when the
statement closes. It never posts a ledger line. `explain_difference` makes the
same plan for a day and gives the same words, the whole list, without a card.
"""
from __future__ import annotations

import calendar
import contextlib
import datetime as dt
import json as _json
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import document_numbers, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.accounts import merged_ids
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import MoneyError, fmt, to_amount
from erpclaw_core.payables import paying_account

from . import outstanding as o
from . import rule_match
from . import tables as t

CARD_CAP = 20
RULE_CAP = 10
CARD_ROWS = 80  # rows of the rule on one card: a card holds at most 100 lines, with the rules and the company
CALLER = "bank"
BOOKS_LINE = "No ledger lines post; matching only links lines and stores the checkpoint."
OLD_REF = "old."
LOOK_OUT = 60   # days: a payment that is not at the bank after this long has a heading of its own
LOOK_IN = 10    # days: the same for a deposit
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class ExplicitPair(Input):
    line_no: int = Field(description="A statement line number.")
    books_ref: str = Field(min_length=1, max_length=200,
                           description="A books line ref like 12.1, or an old item like old.1.")
    statement: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="The file of the line, when it is not the statement of this card.")


class OldItem(Input):
    date: dt.date | None = Field(default=None, description="The day of a check from before the start, YYYY-MM-DD.")
    number: str | None = Field(default=None, min_length=1, max_length=40, description="Its number, e.g. 881.")
    amount: str | None = Field(default=None, min_length=1, max_length=80,
                               description="Its signed amount as exact decimal text, e.g. -400.00.")
    books_ref: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="Or a books line ref like 12.1 that was not at the bank on the start day.")


class SameLine(Input):
    line_no: int = Field(description="A statement line number that came twice.")
    statement: str | None = Field(default=None, min_length=1, max_length=200,
                                  description="Its file, when it is not the statement of this card.")
    same_as: int | None = Field(default=None,
                                description="The line number it repeats. Empty takes the mark back.")
    same_as_statement: str | None = Field(default=None, min_length=1, max_length=200,
                                          description="The file of that line, when it is not this statement.")


class ReconcileAccount(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account to reconcile, by name or number.")
    statement: str = Field(min_length=1, max_length=200,
                           description="The imported statement name, e.g. january.csv.")
    statement_date: date = Field(description="The statement date, YYYY-MM-DD.")
    closing_balance: str = Field(min_length=1, max_length=80,
                                 description="The closing balance on the statement as exact decimal text, e.g. 5008.00.")
    matches: list[ExplicitPair] | None = Field(
        default=None,
        description="Pairs the owner stated; each pairs a statement line number with a books line ref like 12.1. "
                    "Several refs for one line are a group; another amount is a part.")
    old_items: list[OldItem] | None = Field(
        default=None, max_length=50,
        description="Checks from before the start (day, number, amount), or books lines that were not at the bank "
                    "on the start day.")
    same_lines: list[SameLine] | None = Field(
        default=None, max_length=50, description="Lines that came twice, each with the line it repeats.")


class ExplainDifference(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account to reconcile, by name or number.")
    statement: str = Field(min_length=1, max_length=200,
                           description="The imported statement name, e.g. january.csv.")
    closing_balance: str = Field(min_length=1, max_length=80,
                                 description="The closing balance on the statement as exact decimal text, e.g. 5008.00.")
    statement_date: date | None = Field(
        default=None,
        description="The statement date, YYYY-MM-DD. Leave this out unless the person names it.")


def _lines_word(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


def _days_word(count: int) -> str:
    return "1 day" if count == 1 else f"{count} days"


def _day(d: date) -> str:
    return f"{d.day} {d:%b}"


def _at(value):
    """A stored moment, aware in UTC: file books give it back without its zone."""
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _signed_shown(shown: str, value: Decimal) -> str:
    return f"+{shown}" if value > 0 else shown


# ---------------------------------------------------------------- what is read of one account


@dataclass
class Info:
    """What the card says of one books line."""
    text: str           # the ref a person names: "12.1", or "old.1" for an old item
    number: str         # the document number, or "" when there is none
    party: str
    posting_id: str
    line_no: int
    entry_id: str | None
    created_at: object = None
    voucher: tuple | None = None


@dataclass
class Read:
    account: dict
    acc: o.Account
    info: dict                           # books ref -> Info
    by_text: dict                        # "12.1" -> books ref
    lines: dict                          # bank line id -> row
    statements: dict                     # statement id -> row
    runs: list                           # closings, as rows
    old_rows: list
    against_rows: list
    links: list
    opening: Decimal
    new_items: list = field(default_factory=list)   # (ref, OldItem row values) named on this card
    new_unseen: list = field(default_factory=list)  # books refs named as not at the bank on the start day
    marks: list = field(default_factory=list)       # (bank line id, the line it repeats or None)


def read_account(ctx: Ctx, account: dict) -> Read:
    """All that the rule reads of one bank account and of the accounts merged into it."""
    ids = merged_ids(ctx, account["id"])
    le, p = m.ledger_entry, m.posting
    rows = ctx.conn.execute(
        select(le.c.id, le.c.posting_id, le.c.line_no, le.c.party_id, le.c.functional_debit,
               le.c.functional_credit, p.c.seq, p.c.posting_date, p.c.voucher_type, p.c.voucher_id,
               p.c.created_at, p.c.reverses_posting_id)
        .join(p, p.c.id == le.c.posting_id)
        .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(ids))
        .order_by(p.c.seq, le.c.line_no)).mappings().all()
    parties = {}
    party_ids = sorted({r["party_id"] for r in rows if r["party_id"]})
    if party_ids:
        parties = dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
            m.party.c.company_id == ctx.company_id, m.party.c.id.in_(party_ids))).all())
    numbers = document_numbers.numbers_for(
        ctx, CALLER, {(r["voucher_type"], r["voucher_id"]) for r in rows if r["voucher_type"] != ledger.OPENING})
    opening = Decimal(0)
    books: list[o.BooksLine] = []
    info: dict = {}
    by_posting: dict = defaultdict(list)
    for r in rows:
        amount = Decimal(r["functional_debit"]) - Decimal(r["functional_credit"])
        if r["voucher_type"] == ledger.OPENING:
            opening += amount
            continue
        by_posting[r["posting_id"]].append((r["line_no"], amount))
    for r in rows:
        if r["voucher_type"] == ledger.OPENING:
            continue
        ref = (r["posting_id"], r["line_no"])
        amount = Decimal(r["functional_debit"]) - Decimal(r["functional_credit"])
        undoes = None
        if r["reverses_posting_id"] is not None:  # the k-th line of this amount undoes the k-th line of the other
            place = [n for n, a in by_posting[r["posting_id"]] if a == amount].index(r["line_no"])
            theirs = [n for n, a in by_posting.get(r["reverses_posting_id"], ()) if a == -amount]
            if place < len(theirs):
                undoes = (r["reverses_posting_id"], theirs[place])
        number = numbers.get((r["voucher_type"], r["voucher_id"]), "")
        if not number and not _ID.fullmatch(r["voucher_id"]):
            number = r["voucher_id"]  # a journal or a transfer posts under its number itself
        books.append(o.BooksLine(ref, r["posting_date"], amount, _at(r["created_at"]), undoes, False, number))
        info[ref] = Info(f"{r['seq']}.{r['line_no']}", number, parties.get(r["party_id"], ""), r["posting_id"],
                         r["line_no"], r["id"], _at(r["created_at"]), (r["voucher_type"], r["voucher_id"]))
    old_rows = [dict(r) for r in ctx.conn.execute(select(t.old_item).where(
        t.old_item.c.company_id == ctx.company_id, t.old_item.c.account_id.in_(ids)).order_by(
        t.old_item.c.created_at, t.old_item.c.id)).mappings()]
    not_seen = set()
    count = 0
    for r in old_rows:
        if r["posting_id"] is not None:
            not_seen.add((r["posting_id"], r["books_line_no"]))
            continue
        count += 1
        ref = (r["id"], 0)
        books.append(o.BooksLine(ref, r["day"], Decimal(r["amount"]), _at(r["created_at"]), None, True,
                                 r["number"] or ""))
        info[ref] = Info(f"{OLD_REF}{count}", r["number"] or "", "", r["id"], 0, None, _at(r["created_at"]))
    statements = [dict(r) for r in ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.account_id.in_(ids)).order_by(
        t.statement.c.created_at, t.statement.c.id)).mappings()]
    order = {s["id"]: n for n, s in enumerate(statements)}
    line_rows = []
    if statements:
        line_rows = [dict(r) for r in ctx.conn.execute(select(t.statement_line).where(
            t.statement_line.c.company_id == ctx.company_id,
            t.statement_line.c.statement_id.in_(list(order)))).mappings()]
    line_rows.sort(key=lambda r: (order[r["statement_id"]], r["line_no"]))
    links = []
    if line_rows:
        links = [dict(r) for r in ctx.conn.execute(select(t.link).where(
            t.link.c.company_id == ctx.company_id,
            t.link.c.statement_line_id.in_([r["id"] for r in line_rows])).order_by(t.link.c.id)).mappings()]
    pairs: dict = defaultdict(list)
    for x in links:
        ref = (x["posting_id"], x["books_line_no"])
        if ref in info:  # a pair always names a line of this account; anything else is left out of the sum
            pairs[x["statement_line_id"]].append(o.Pair(ref, Decimal(x["allocated_amount"]), x["pair_kind"]))
    added = {s["id"]: _at(s["created_at"]) for s in statements}
    bank = tuple(o.BankLine(r["id"], r["statement_id"], r["line_no"], r["line_date"], Decimal(r["amount"]),
                            _at(r["added_at"]) or added[r["statement_id"]], tuple(pairs.get(r["id"], ())),
                            r["same_as_line_id"], r["description"] or "") for r in line_rows)
    runs = [dict(r) for r in ctx.conn.execute(select(t.run).where(
        t.run.c.company_id == ctx.company_id, t.run.c.account_id.in_(ids)).order_by(
        t.run.c.statement_date, t.run.c.created_at, t.run.c.id)).mappings()]
    closings = tuple(o.Closing(r["statement_id"], r["statement_date"], Decimal(r["closing_balance"]),
                               _at(r["created_at"]), r["lines_to"] is None,
                               (r["start_day"], _at(r["start_at"])) if r["start_day"] is not None else None,
                               _at(r["lines_to"])) for r in runs)
    against_rows = [dict(r) for r in ctx.conn.execute(select(t.set_against).where(
        t.set_against.c.company_id == ctx.company_id, t.set_against.c.account_id.in_(ids))).mappings()]
    against = {}
    for r in against_rows:
        a, b = (r["posting_id_a"], r["books_line_no_a"]), (r["posting_id_b"], r["books_line_no_b"])
        if a in info and b in info:
            against[a], against[b] = b, a
    stmts = tuple(o.Statement(s["id"], added[s["id"]], s["status"] == "reconciled") for s in statements)
    acc = o.Account(opening, setup.books_start(ctx), tuple(books), bank, stmts, closings, against,
                    frozenset(not_seen))
    return Read(account, acc, info, {i.text: ref for ref, i in info.items()}, {r["id"]: r for r in line_rows},
                {s["id"]: s for s in statements}, runs, old_rows, against_rows, links, opening)


# ---------------------------------------------------------------- the plan of one card


@dataclass
class ReconcilePlan:
    account: dict
    statement: dict
    statement_date: date
    closing: Decimal
    read: Read
    acc: o.Account
    rule: o.Plan
    start: Decimal
    books_total: Decimal
    books_count: int
    statement_total: Decimal
    statement_lines: int
    gone: list
    added: list


def _statements_for(ctx: Ctx, account_id: str, name: str) -> list[dict]:
    rows = ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.account_id == account_id,
        t.statement.c.name == name).order_by(
        t.statement.c.created_at.desc(), t.statement.c.id.desc())).mappings().all()
    return [dict(r) for r in rows]


def _closing(ctx: Ctx, value: str, field: str = "closing_balance") -> Decimal:
    try:
        return to_amount(value, ctx.currency, allow_negative=True)
    except MoneyError:
        raise Refusal(f"The closing balance is not a plain amount in {ctx.currency}.",
                      "bad_amount", field=field) from None


def _statement(ctx: Ctx, account: dict, name: str) -> dict:
    found = _statements_for(ctx, account["id"], name)
    if not found:
        raise Refusal(f"I can't find statement {name} for "
                      f"{account['number']} {account['name']}. Import it first?",
                      "statement_unknown", field="statement")
    drafts = [s for s in found if s["status"] == "draft"]
    return drafts[0] if drafts else found[0]


def _line_id(ctx: Ctx, read: Read, statement: dict, name: str | None, line_no: int, where: str) -> str:
    sid = statement["id"]
    if name is not None and name != statement["name"]:
        named = [s for s in read.statements.values() if s["name"] == name]
        if not named:
            raise Refusal(f"I can't find statement {name} for {read.account['number']} {read.account['name']}.",
                          "statement_unknown", field=where)
        named.sort(key=lambda s: s["created_at"], reverse=True)
        sid = next((s for s in named if s["status"] == "draft"), named[0])["id"]
    for r in read.lines.values():
        if r["statement_id"] == sid and r["line_no"] == line_no:
            return r["id"]
    raise Refusal(f"Line {line_no} is not in {name or statement['name']}.", "match_unknown", field=where)


def _refusal(exc: o.Refused, where: str) -> Refusal:
    return Refusal(str(exc), exc.code, field=where)


def _with_inputs(ctx: Ctx, read: Read, statement: dict, inp: ReconcileAccount) -> o.Account:
    """The account as the card's own inputs change it: old items named, lines marked as twice."""
    acc = read.acc
    count = sum(1 for i in read.info.values() if i.text.startswith(OLD_REF))
    moment = now()
    for index, item in enumerate(inp.old_items or []):
        where = f"old_items.{index}"
        try:
            if item.books_ref is not None:
                ref = read.by_text.get(item.books_ref)
                if ref is None or ref[1] == 0:
                    raise Refusal(f"No books line {item.books_ref}.", "match_unknown", field=where)
                o.check_not_seen(acc)
                read.new_unseen.append(ref)
                acc = replace(acc, not_seen=acc.not_seen | {ref})
                continue
            if item.date is None or item.amount is None:
                raise Refusal("An old item has a day and an amount.", "old_item_incomplete", field=where)
            try:
                amount = to_amount(item.amount, ctx.currency, allow_negative=True)
            except MoneyError:
                raise Refusal(f"{item.amount} is not a plain amount in {ctx.currency}.", "bad_amount",
                              field=where) from None
            if amount == 0:
                raise Refusal("An old item has an amount.", "bad_amount", field=where)
            o.check_old_item(acc, item.date)
        except o.Refused as exc:
            raise _refusal(exc, where) from None
        count += 1
        ref = ("new", index)
        read.info[ref] = Info(f"{OLD_REF}{count}", item.number or "", "", "", 0, None, moment)
        read.by_text[read.info[ref].text] = ref
        read.new_items.append((ref, {"day": item.date, "number": item.number, "amount": amount}))
        acc = replace(acc, books=acc.books + (o.BooksLine(ref, item.date, amount, moment, None, True,
                                                          item.number or ""),))
    for index, mark in enumerate(inp.same_lines or []):
        where = f"same_lines.{index}"
        bid = _line_id(ctx, read, statement, mark.statement, mark.line_no, where)
        other = None
        if mark.same_as is not None:
            other = _line_id(ctx, read, statement, mark.same_as_statement or mark.statement, mark.same_as, where)
        try:
            if other is None:
                o.check_take_back_same(acc, bid)
            else:
                o.check_same(acc, bid, other)
        except o.Refused as exc:
            raise _refusal(exc, where) from None
        read.marks.append((bid, other))
        acc = replace(acc, bank=tuple(replace(ln, same=other, pairs=() if other is not None else ln.pairs)
                                      if ln.id == bid else ln for ln in acc.bank))
    return acc


def _matches(ctx: Ctx, read: Read, statement: dict, pairs: list[ExplicitPair]) -> list:
    """(bank line id, [books refs], the index of its first pair in the input, its line number, its first ref)."""
    grouped: dict = {}
    first: dict = {}
    for index, pair in enumerate(pairs):
        where = f"matches.{index}"
        bid = _line_id(ctx, read, statement, pair.statement, pair.line_no, where)
        ref = read.by_text.get(pair.books_ref)
        if ref is None:
            raise Refusal(f"Line {pair.line_no} cannot be matched to books line {pair.books_ref}.",
                          "match_unknown", field=where)
        grouped.setdefault(bid, [])
        first.setdefault(bid, (index, pair.line_no, pair.books_ref))
        if ref not in grouped[bid]:
            grouped[bid].append(ref)
    return [(bid, refs, *first[bid]) for bid, refs in grouped.items()]


def _start(read: Read, acc: o.Account, when: date) -> tuple[Decimal, o.Closing | None]:
    """The start of the card: the bank's balance of the latest closing before the day, else the opening."""
    before = [r for r in acc.closings if r.day < when]
    if not before:
        return read.opening, None
    last = max(before, key=lambda r: (r.day, r.entered))
    return last.closing, last


def _make(ctx: Ctx, read: Read, acc: o.Account, statement: dict, when: date, closing: Decimal,
          matches: list) -> ReconcilePlan:
    try:
        rule = o.plan(acc, statement["id"], when, closing, [(bid, refs) for bid, refs, *_ in matches])
    except o.Refused as exc:
        for bid, refs, index, line_no, books_ref in matches:  # name the pair that the rule refuses
            try:
                o.plan(acc, statement["id"], when, closing, [(bid, refs)])
            except o.Refused as one:
                text = (f"Line {line_no} cannot be matched to books line {books_ref}."
                        if one.code == "match_unknown" else f"Line {line_no}: {one}")
                raise Refusal(text, one.code, field=f"matches.{index}") from None
        raise _refusal(exc, "matches") from None
    gone, added = o.writes(acc, rule)
    had = {(ln.id, x.ref): (x.amount, x.kind) for ln in acc.bank for x in ln.pairs}
    stay = {(bid, ref) for bid, ref, amount, kind in added if had.get((bid, ref)) == (amount, kind)}
    gone = [x for x in gone if x not in stay]  # a pair that the card makes again as it was stays as it is
    start, since = _start(read, acc, when)
    balance = o.books_balance(acc, when)
    count = sum(1 for b in acc.books if not b.old_item and b.day <= when  # since that closing, or entered after it
                and (since is None or b.day > since.day or b.entered > since.entered))
    own = [ln for ln in acc.bank if ln.statement == statement["id"]]
    return ReconcilePlan(read.account, statement, when, closing, read, acc, rule, start, balance - start, count,
                         sum((ln.amount for ln in own), Decimal(0)), len(own), gone, added)


def _plan(ctx: Ctx, inp: ReconcileAccount) -> ReconcilePlan:
    account = paying_account(ctx, inp.account, field="account")
    statement = _statement(ctx, account, inp.statement)
    if inp.statement_date > ctx.today:
        raise Refusal("A statement can't be dated in the future.", "future_date",
                      field="statement_date")
    ledger.find_period(ctx, inp.statement_date)  # a closing posts nothing, so a locked month takes it too
    closing = _closing(ctx, inp.closing_balance)
    if statement["status"] != "draft":
        raise Refusal(f"{statement['name']} is already reconciled.",
                      "statement_already_reconciled", field="statement")
    read = read_account(ctx, account)
    acc = _with_inputs(ctx, read, statement, inp)
    matches = _matches(ctx, read, statement, list(inp.matches or []))
    return _make(ctx, read, acc, statement, inp.statement_date, closing, matches)


# ---------------------------------------------------------------- the words (one set for the card and the answer)


class _Say:
    """Rows of words with their figures: on a card through `Shown.line`, in an answer as lines of text.

    A card holds at most `CARD_ROWS` of these rows (a card has a bound on its lines). The rows that are always
    shown (the figures, the open lines, the gap) are kept; of the others a card shows what `room` leaves, and the
    rows after them are counted, not shown. `explain_difference` gives them all."""

    def __init__(self, sh: Shown | None, card: bool, room: int | None = None):
        self.sh, self.card, self.rows, self.figures, self.left_out = sh, card, [], [], 0
        self.room, self.used, self.kept, self.keeping = room, 0, 0, False

    @contextlib.contextmanager
    def keep(self):
        """Rows that a card always shows."""
        before, self.keeping = self.keeping, True
        try:
            yield
        finally:
            self.keeping = before

    def _full(self) -> bool:
        if not self.card:
            return False
        if len(self.rows) >= CARD_ROWS:
            return True
        return not self.keeping and self.room is not None and self.used >= self.room

    def amount(self, value: Decimal, of: str = "") -> str:
        if self._full():
            return fmt(value, self.sh.currency)  # a row that is not shown records no figure
        if self.card:
            return self.sh.amount(value)
        shown = self.sh.amount(value, "value", of or None)
        self.figures.append(shown)
        return shown

    def signed(self, value: Decimal, of: str = "") -> str:
        return _signed_shown(self.amount(value, of), value)

    def line(self, label: str, text: str) -> None:
        if self._full():
            self.left_out += 1
            return
        if self.keeping:
            self.kept += 1
        else:
            self.used += 1
        if self.card:
            self.sh.line(label, text)
        self.rows.append((label, text))

    def finish(self) -> None:
        if self.left_out:
            self.sh.line("More", f"{self.left_out} more rows; explain_difference gives them all")

    def capped(self, label: str, items: list, words, amount=lambda item: item[1]) -> None:
        """Each item as a row; on a card a list longer than the cap ends with the count and the total (none
        when `amount` is None)."""
        shown = items if not self.card or len(items) <= CARD_CAP else items[:CARD_CAP]
        for item in shown:
            self.line(label, words(item))
        if len(shown) < len(items):
            rest = items[len(shown):]
            if amount is None:
                self.line(label, f"and {len(rest)} more")
                return
            total = sum((amount(item) for item in rest), Decimal(0))
            self.line(label, f"and {len(rest)} more, {self.signed(total)}")


class _Count(_Say):
    """A card's rows counted, not shown: how many rows the card always shows, so the others know their room."""

    def __init__(self, currency: str):
        super().__init__(None, True)
        self.currency = currency

    def amount(self, value: Decimal, of: str = "") -> str:
        return fmt(value, self.currency)

    def line(self, label: str, text: str) -> None:
        if self.keeping:
            self.kept += 1


class _Names:
    def __init__(self, plan: ReconcilePlan):
        self.plan, self.read = plan, plan.read
        self.books = {b.ref: b for b in plan.acc.books}
        self.bank = {ln.id: ln for ln in plan.acc.bank}

    def doc(self, ref) -> str:
        """A books line by its document: "SPAY-2026-00002", "old check 881", or its ref."""
        b, i = self.books[ref], self.read.info[ref]
        if b.old_item:
            return f"old check {i.number}" if i.number else f"old item {i.text}"
        if b.undoes is not None:  # an undo may carry the number of what it undoes
            return f"Undo of {self.doc(b.undoes)}"
        if i.number:
            return i.number
        return i.text

    def named(self, ref) -> str:
        """A books line by its document and its ref: "JRN-31 (31.2)"."""
        doc, text = self.doc(ref), self.read.info[ref].text
        return text if doc == text else f"{doc} ({text})"

    def line(self, bid, big: bool = True, text: bool = True) -> str:
        ln = self.bank[bid]
        words = f"{'Line' if big else 'line'} {ln.no}"
        if ln.statement != self.plan.statement["id"]:
            words += f" of {self.read.statements[ln.statement]['name']}"
        if text and ln.text:
            words += f" {ln.text}"
        return words


    def lines(self, first, second) -> str:
        """Two bank lines in one breath: "Lines 5 and 9", with the file of each when it is not this statement."""
        one, two = self.bank[first], self.bank[second]
        if one.statement == two.statement == self.plan.statement["id"]:
            return f"Lines {one.no} and {two.no}"
        return f"{self.line(first, text=False)} and {self.line(second, big=False, text=False)}"


def _after(plan: ReconcilePlan) -> dict:
    """Bank line id -> {books ref: amount}: the pairs once the card is approved."""
    out: dict = {ln.id: {x.ref: x.amount for x in ln.pairs} for ln in plan.acc.bank}
    for bid, ref in plan.gone:
        out[bid].pop(ref, None)
    for bid, ref, amount, _ in plan.added:
        out[bid][ref] = amount
    return out


def _holders(plan: ReconcilePlan) -> dict:
    """Books ref -> the bank lines that hold it after the card's pairs."""
    out: dict = defaultdict(list)
    for bid, pairs in _after(plan).items():
        for ref in pairs:
            out[ref].append(bid)
    return out


def _entries_from_lines(plan: ReconcilePlan, n: _Names) -> list:
    """Books lines that an entry from a bank line made: (books ref, bank line id)."""
    out = []
    for ln in plan.acc.bank:
        for x in ln.pairs:
            i = plan.read.info[x.ref]
            if x.kind == "entry" or (x.kind is None and i.created_at is not None and i.created_at > ln.added
                                     and n.books[x.ref].day == ln.day and x.amount == ln.amount):
                out.append((x.ref, ln.id))
    return out


def _words(plan: ReconcilePlan, say: _Say) -> None:
    p, acc, n = plan.rule, plan.acc, _Names(plan)
    when = plan.statement_date
    with say.keep():
        say.line("Statement", plan.statement["name"])
        say.line("Period", f"{when:%b %Y}")
        say.line("Start", say.amount(plan.start, "start"))
        say.line("Books total", f"{say.signed(plan.books_total, 'books_total')}, {_lines_word(plan.books_count)}")
        say.line("Statement total",
                 f"{say.signed(plan.statement_total, 'statement_total')}, {_lines_word(plan.statement_lines)}")
        say.line("Closing", say.amount(plan.closing, "closing"))
        say.line("Difference", say.amount(p.difference, "difference"))
    holders = _holders(plan)

    # the list, the oldest first; old lines under a heading of their own
    order = {b.ref: k for k, b in enumerate(acc.books)}
    unseen = sorted(p.unseen, key=lambda x: (n.books[x[0]].day, order[x[0]]))

    def old(item) -> bool:
        b, age = n.books[item[0]], (when - n.books[item[0]].day).days
        return (b.amount < 0 and age > LOOK_OUT) or (b.amount > 0 and age > LOOK_IN)

    def listed(item) -> str:
        ref, amount = item
        b = n.books[ref]
        return f"{_day(b.day)} {n.doc(ref)} {say.signed(amount)}, {_days_word((when - b.day).days)}"

    def looked(item) -> str:
        words = listed(item)
        ref, amount = item
        b = n.books[ref]
        for other, ids in holders.items():
            if other == ref or n.books[other].amount != b.amount:
                continue
            for bid in ids:
                ln = n.bank[bid]
                if abs((ln.day - b.day).days) <= o.NAMED:
                    party = plan.read.info[other].party
                    to = (" to " if b.amount < 0 else " from ") + party if party else ""
                    return f"{words}. The same amount{to} was at the bank on {_day(ln.day)}"
        return words

    say.capped("Not at the bank yet", [x for x in unseen if not old(x)], listed)
    say.capped("Look at these", [x for x in unseen if old(x)], looked)
    total = sum((a for _, a in p.unseen), Decimal(0))
    with say.keep():
        say.line("Total of the list", f"{say.signed(total, 'not_at_the_bank_yet')}, {_lines_word(len(p.unseen))}")

    def early(item) -> str:
        ref, amount = item
        b = n.books[ref]
        ids = [i for i in holders.get(ref, ()) if n.bank[i].day <= when]
        ln = n.bank[ids[0]] if ids else None
        where = f"{n.line(ln.id, text=False)} {say.signed(amount)} of {_day(ln.day)}" if ln else say.signed(amount)
        return f"{where} is in the books on {_day(b.day)}"

    say.capped("At the bank, later in the books", sorted(p.early, key=lambda x: (n.books[x[0]].day, order[x[0]])),
               early)

    # the pairs of this card, and the ones that need a look
    def paired(item) -> str:
        bid, ref, amount, kind = item
        ln = n.bank[bid]
        words = f"{n.line(bid, text=False)} {say.signed(ln.amount)} with {n.named(ref)}"
        if amount != ln.amount:
            words += f", {say.signed(amount)} of it"
        return words

    undo_of = {b.undoes: b for b in acc.books if b.undoes is not None}
    looks = []
    for bid, ref, amount, kind in plan.added:
        ln, b = n.bank[bid], n.books[ref]
        if abs((ln.day - b.day).days) > o.NEAR:
            looks.append(("far", bid, ref))
        if ref in undo_of:
            looks.append(("undone", bid, ref))
        elif b.undoes is not None:
            looks.append(("undo", bid, ref))

    def look(item) -> str:
        why, bid, ref = item
        ln, b = n.bank[bid], n.books[ref]
        words = f"{n.line(bid, text=False)} {say.signed(ln.amount)}{' ' + ln.text if ln.text else ''}"
        if why == "far":
            party = plan.read.info[ref].party
            words += (f" of {_day(ln.day)} with {n.named(ref)}{', ' + party if party else ''}, of {_day(b.day)}, "
                      f"{abs((ln.day - b.day).days)} days apart")
        elif why == "undone":
            words += f" with {n.named(ref)}, which was undone on {_day(undo_of[ref].day)}"
        else:
            words += f" with the undo of {n.doc(b.undoes)} ({plan.read.info[ref].text})"
        return f"{words}. If this is not the same money, make the entry for {n.line(bid, big=False, text=False)}"

    say.capped("Look at this pair", looks, look, lambda item: n.bank[item[1]].amount)

    # open lines: the card names before it asks
    left = {b.ref: b.amount for b in acc.books}
    for pairs in _after(plan).values():
        for ref, amount in pairs.items():
            left[ref] -= amount
    with say.keep():
        shown = p.open[:CARD_CAP] if say.card else p.open
        listed = {bid for bid, _ in shown}
        for bid, rest in shown:
            _open_rows(plan, say, n, bid, rest, p.names.get(bid, {}), left, p.names, listed)
        if say.card and len(p.open) > CARD_CAP:
            more = p.open[CARD_CAP:]
            say.line("Open line", f"and {len(more)} more, {say.signed(sum((a for _, a in more), Decimal(0)))}")
    say.capped("Before the books", [(x, n.bank[x[0]].amount) for x in p.before],
               lambda item: f"{n.line(item[0][0], text=False)} of {_day(n.bank[item[0][0]].day)} "
                            f"{say.signed(n.bank[item[0][0]].amount)} is from before the first day of your books. "
                            "It counts as seen")
    def twice(item) -> str:
        x, y = item
        a, b = n.bank[x], n.bank[y]
        days = "of the same day" if a.day == b.day else f"of {_day(a.day)} and {_day(b.day)}"
        return (f"{n.line(x, text=False)} {say.signed(a.amount)}{' ' + a.text if a.text else ''} and "
                f"{n.line(y, big=False, text=False)} {say.signed(b.amount)}{' ' + b.text if b.text else ''} {days}. "
                f"If one came twice, say '{n.line(y, big=False, text=False)} is the same as "
                f"{n.line(x, big=False, text=False)}'")

    if not p.closes:
        say.capped("May have come twice", p.twins, twice, lambda item: n.bank[item[1]].amount)
    say.capped("Undone, but paired", [(undone, ids[0]) for _, undone, ids, _ in o.held_after_undo(acc, when) if ids],
               lambda item: f"{n.doc(item[0])} was undone, but {n.line(item[1], big=False)} holds it. Book what "
                            f"{n.line(item[1], big=False, text=False)} was",
               lambda item: n.books[item[0]].amount)
    full = [(ref, a) for ref, a in unseen if a == n.books[ref].amount and ref not in acc.against]
    against = []
    for ref, a in full:
        for other, b in full:
            if b == -a and a < 0 and (ref, other) not in against:
                against.append((ref, other))
                break
    say.capped("Set against each other", against,
               lambda item: f"{n.doc(item[0])} {say.signed(n.books[item[0]].amount)} and {n.doc(item[1])} "
                            f"{say.signed(n.books[item[1]].amount)} can be set against each other",
               lambda item: n.books[item[0]].amount)
    with say.keep():
        _ends(plan, say, n, p, acc)
    say.capped("Pair", [(x, x[2]) for x in plan.added], lambda item: paired(item[0]))


def _ends(plan: ReconcilePlan, say: _Say, n: _Names, p, acc) -> None:
    """The start day and the gap: rows that a card always shows."""
    if p.start is not None:
        say.line("Start day", f"Books lines up to {_day(p.start)} count as seen. The bank and the books agree on that "
                              "day. If one of them was not at the bank then, name it")
    if p.difference != 0 and not p.open:
        old_closings = [r for r in acc.closings if r.old]
        made = _entries_from_lines(plan, n)
        if old_closings:
            last = max(old_closings, key=lambda r: r.day)
            month = f"{last.day:%B}"
            say.line("Gap", f"{month} was closed before the update. Open {month} again first")
            if made:
                say.line("Gap", "These entries were made from a bank line: " + ", ".join(
                    f"{n.doc(ref)} {say.signed(n.books[ref].amount)} ({n.line(bid, big=False, text=False)})"
                    for ref, bid in made[:5]) + (f" and {len(made) - 5} more" if len(made) > 5 else "")
                    + ". If one was in the books already, undo it")
        elif not any(not r.old for r in acc.closings):
            kind = "check" if p.difference > 0 else "deposit"
            say.line("Gap", f"{say.amount(abs(p.difference))} is missing. Look for a {kind} from before "
                            f"{_day(acc.first)}")
        else:
            say.line("Gap", "A line is missing in the bank file, or the closing balance is not right. "
                            "Import the file again")


def _open_rows(plan: ReconcilePlan, say: _Say, n: _Names, bid, rest: Decimal, h: dict, left: dict,
               names: dict | None = None, listed: set | None = None) -> None:
    ln = n.bank[bid]
    def head() -> str:  # its figure is recorded only for a row that shows it
        return f"{n.line(bid, text=False)} {say.signed(rest)}"
    said = False
    for ref in h.get("same", ()):
        said = True
        say.line("Open line", f"{head()}: the books have {n.named(ref)} of {_day(n.books[ref].day)}. Say 'pair "
                              f"{n.line(bid, big=False, text=False)} with {plan.read.info[ref].text}'")
    for ref in h.get("undone", ()):
        said = True
        say.line("Open line", f"{n.doc(ref)} {say.signed(n.books[ref].amount)} was undone. If the bank paid it, "
                              f"record it again, then pair it. If the bank gives the money back, pair "
                              f"{n.line(bid, big=False, text=False)} with it")
    for ref in h.get("off", ()):
        said = True
        other = plan.acc.against.get(ref)
        off = max(n.books[ref].day, n.books[other].day) if other is not None else n.books[ref].day
        say.line("Open line", f"{n.doc(ref)} was taken off the list on {_day(off)}. Undo that entry, then pair")
    for ref, holder in h.get("held", ()):
        said = True
        say.line("Open line", f"{head()}{' ' + ln.text if ln.text else ''}: the books have {n.doc(ref)}, but "
                              f"{n.line(holder, big=False)} holds it. If {n.line(bid, big=False, text=False)} is "
                              f"{n.doc(ref)}, make the entry for {n.line(holder, big=False)}")
    for group in h.get("group", ()):
        said = True
        docs = [n.doc(r) for r in group]
        words = ", ".join(docs[:-1]) + f" and {docs[-1]}" if len(docs) > 1 else docs[0]
        say.line("Open line", f"{head()}: {words} add up to it. Pair them only if this is their money")
    for ref, other, first in h.get("joint", ()):
        said = True  # one row for the two lines: the line that comes first says it, the other says nothing,
        # unless the first line does not hold this pair among the few that it names, or is not on the card
        if not first:
            kept = (names or {}).get(other, {}).get("joint", ())
            if (ref, bid, True) in kept and (listed is None or other in listed):
                continue
        both = n.lines(bid, other) if first else n.lines(other, bid)
        say.line("Open line", f"{both} add up to {n.doc(ref)}, {say.amount(abs(n.books[ref].amount))}. "
                              "Pair both to it only if this is their money")
    if said:
        return
    for ref in h.get("part", ()):
        said = True
        have = left.get(ref, n.books[ref].amount)
        words = f"{head()}: the books have {say.signed(have)} ({plan.read.info[ref].text})."
        if abs(have) < abs(rest):
            words += f" Pair it as a part, then book the rest of {say.signed(rest - have)}"
        else:  # the bank line may be one part of a larger books line, or other money
            words += (f" If this line is a part of it, pair it as a part; {say.signed(have - rest)} of it stays on "
                      "the list. Else make the entry from this line")
        say.line("Open line", words)
    if not said:
        words = f"{head()}: nothing in the books has this amount. Make the entry from this line"
        if h.get("larger"):  # no amount and no document: it is only a hint
            words += ". If it is one part of a larger payment, pair it as a part"
        say.line("Open line", words)


def _rule_proposals(ctx: Ctx, plan: ReconcilePlan) -> list[tuple[int, str, str, str]]:
    """Each open line's rule proposal as (line number, rule name, kind, card value). Empty when no line meets a
    rule. Only lines of this statement."""
    out: list[tuple[int, str, str, str]] = []
    for bid, rest in plan.rule.open:
        line = plan.read.lines[bid]
        if line["statement_id"] != plan.statement["id"]:
            continue
        found = rule_match.propose(ctx, {"amount": line["amount"], "description": line["description"],
                                         "line_no": line["line_no"], "id": line["id"]})
        if not isinstance(found, dict):
            continue
        rule_name = found.get("rule")
        kind = found.get("entry_kind")
        if not isinstance(rule_name, str) or not rule_name.strip():
            continue
        if kind not in ("expense", "transfer", "payment"):
            continue
        if kind == "payment":
            party_id = found.get("party_id")
            if not isinstance(party_id, str) or not party_id:
                continue
            row = ctx.conn.execute(select(m.party.c.name).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.id == party_id)).first()
            if row is None:
                continue
            prep = "from" if line["amount"] >= 0 else "to"
            out.append((line["line_no"], rule_name.strip(), kind,
                        f"line {line['line_no']}: payment {prep} {row[0]}"))
            continue
        account_id = found.get("account_id")
        if not isinstance(account_id, str) or not account_id:
            continue
        row = ctx.conn.execute(select(m.account.c.number, m.account.c.name).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.id == account_id)).first()
        if row is None:
            continue
        out.append((line["line_no"], rule_name.strip(), kind,
                    f"line {line['line_no']}: {kind} to {row[0]} {row[1]}"))
    return out


def preview_reconcile_account(ctx: Ctx, inp: ReconcileAccount) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    if "Read_as" in plan.account:
        sh.filled("account", f"{plan.account['number']} {plan.account['name']}", "read_as",
                  plan.account["Read_as"])
    count = _Count(ctx.currency)
    _words(plan, count)
    say = _Say(sh, card=True, room=max(0, CARD_ROWS - count.kept))
    names = _Names(plan)

    def old_item(entry) -> str:
        ref, item = entry
        number = f" {item['number']}" if item["number"] else ""
        return f"{plan.read.info[ref].text}: check{number} of {_day(item['day'])} {say.signed(item['amount'])}"

    def mark(entry) -> str:
        bid, other = entry
        if other is None:
            return f"{names.line(bid, text=False)} is its own line again"
        return f"{names.line(bid, text=False)} is the same as {names.line(other, big=False, text=False)}"

    say.capped("Old item", plan.read.new_items, old_item, lambda entry: entry[1]["amount"])
    say.capped("Not at the bank on the start day", plan.read.new_unseen, names.named, None)
    say.capped("Same as", plan.read.marks, mark, None)
    _words(plan, say)
    say.finish()
    found_rules = _rule_proposals(ctx, plan)
    for _, rule_name, _, value in found_rules[:RULE_CAP]:
        sh.line(f"Rule {rule_name} proposes", value)
    if len(found_rules) > RULE_CAP:
        sh.line("Rule proposes", f"and {len(found_rules) - RULE_CAP} more")
    sh.book(BOOKS_LINE)
    sh.title(f"Reconcile {plan.account['number']} {plan.account['name']}")
    p = plan.rule
    parts: list = [
        plan.account["id"], plan.statement["id"], plan.statement_date.isoformat(), plan.closing, p.difference,
        p.closes, [(str(b), str(r), a, k) for b, r, a, k in plan.added], [(str(b), str(r)) for b, r in plan.gone],
        [(str(b), a) for b, a in p.open], [(str(r), a) for r, a in p.unseen], [(str(r), a) for r, a in p.early],
        p.start.isoformat() if p.start else None, str(p.upto) if p.upto is not None else None,
        [(str(r), item["day"].isoformat(), item["number"], item["amount"]) for r, item in plan.read.new_items],
        [str(r) for r in plan.read.new_unseen], [(b, x) for b, x in plan.read.marks], say.rows,
    ]
    if found_rules:
        parts.append([(no, rule, kind, value) for no, rule, kind, value in found_rules])
    return Preview(sh.card(), state_token(*parts))


def read_set_reconcile_account(ctx: Ctx, inp: ReconcileAccount) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    read = plan.read
    refs = {r for r, _ in plan.rule.unseen} | {r for r, _ in plan.rule.early} | {r for _, r, _, _ in plan.added} \
        | {r for _, r in plan.gone}
    entries = sorted({read.info[r].entry_id for r in refs if read.info[r].entry_id})
    return ([("company", ctx.company_id), ("account", plan.account["id"])]
            + [("bank_statement", sid) for sid in read.statements]
            + [("bank_statement_line", lid) for lid in read.lines]
            + [("bank_line_link", x["id"]) for x in read.links]
            + [("bank_reconcile_run", r["id"]) for r in read.runs]
            + [("bank_old_item", r["id"]) for r in read.old_rows]
            + [("bank_set_against", r["id"]) for r in read.against_rows]
            + [("ledger_entry", e) for e in entries])


def _commit_text(plan: ReconcilePlan, sh: Shown) -> tuple[str, list[str]]:
    p = plan.rule
    head = f"{plan.account['number']} {plan.account['name']}"
    if p.closes:
        total = sum((a for _, a in p.unseen), Decimal(0))
        shown = sh.amount(total, "value", "not_at_the_bank_yet")
        when = plan.statement_date
        return (f"{head} closed to {when.day} {when:%b %Y}. Not at the bank yet: {_lines_word(len(p.unseen))}, "
                f"{_signed_shown(shown, total)}", [shown])
    shown = sh.amount(p.difference, "value", "difference")
    count = len(p.open)
    return (f"{head} stays open: difference {shown}, {count} bank line{'' if count == 1 else 's'} without a pair",
            [shown])


def _set_status(ctx: Ctx, line_ids: set) -> None:
    """A bank line is matched only when its pairs hold all of it."""
    for line_id in sorted(line_ids):
        row = ctx.conn.execute(select(t.statement_line.c.amount, t.statement_line.c.status).where(
            t.statement_line.c.company_id == ctx.company_id, t.statement_line.c.id == line_id)).first()
        held = sum((Decimal(a) for a in ctx.conn.execute(select(t.link.c.allocated_amount).where(
            t.link.c.company_id == ctx.company_id, t.link.c.statement_line_id == line_id)).scalars()), Decimal(0))
        status = "matched" if Decimal(row.amount) - held == 0 else "unmatched"
        if status != row.status:
            ctx.conn.execute(t.statement_line.update().where(
                t.statement_line.c.company_id == ctx.company_id, t.statement_line.c.id == line_id).values(
                status=status))


def commit_reconcile_account(ctx: Ctx, inp: ReconcileAccount, key: str) -> Result:
    plan = _plan(ctx, inp)
    read, p = plan.read, plan.rule
    moment = now()
    real: dict = {}
    for ref, item in read.new_items:
        item_id = new_id()
        real[ref] = (item_id, 0)
        ctx.conn.execute(t.old_item.insert().values(
            id=item_id, company_id=ctx.company_id, account_id=plan.account["id"], currency=ctx.currency,
            day=item["day"], number=item["number"], amount=item["amount"], posting_id=None, books_line_no=None,
            operation_key=None, created_at=moment))
    for ref in read.new_unseen:
        b = next(x for x in plan.acc.books if x.ref == ref)
        ctx.conn.execute(t.old_item.insert().values(
            id=new_id(), company_id=ctx.company_id, account_id=plan.account["id"], currency=ctx.currency,
            day=b.day, number=None, amount=b.amount, posting_id=ref[0], books_line_no=ref[1],
            operation_key=None, created_at=moment))
    touched: set = set()
    by_line: dict = defaultdict(list)
    for x in read.links:
        by_line[x["statement_line_id"]].append(x)
    gone = list(plan.gone)
    for bid, other in read.marks:
        if other is not None:
            gone += [(bid, (x["posting_id"], x["books_line_no"])) for x in by_line[bid]]
        ctx.conn.execute(t.statement_line.update().where(
            t.statement_line.c.company_id == ctx.company_id, t.statement_line.c.id == bid).values(
            same_as_line_id=other))
        touched.add(bid)
    done: set = set()
    for bid, ref in gone:
        for x in by_line[bid]:
            if (x["posting_id"], x["books_line_no"]) == ref and x["id"] not in done:
                done.add(x["id"])
                audit(ctx, "reconcile_account", "bank_line_link", x["id"],
                      detail={k: (v if v is None or isinstance(v, (str, int)) else str(v)) for k, v in x.items()})
                ctx.conn.execute(t.link.delete().where(t.link.c.company_id == ctx.company_id,
                                                       t.link.c.id == x["id"]))
                touched.add(bid)
    had = {(x["statement_line_id"], (x["posting_id"], x["books_line_no"])) for x in read.links}
    gone_now = set(gone)
    for bid, ref, amount, kind in plan.added:
        if (bid, ref) in had and (bid, ref) not in gone_now:
            continue  # the pair stands as it was
        posting_id, line_no = real.get(ref, ref)
        ctx.conn.execute(t.link.insert().values(
            id=new_id(), company_id=ctx.company_id, statement_line_id=bid, currency=ctx.currency,
            posting_id=posting_id, books_line_no=line_no, allocated_amount=amount,
            clearance_date=plan.statement_date, pair_kind=kind))
        touched.add(bid)
    _set_status(ctx, touched)
    if p.closes:
        start, upto = o.closing_record(plan.acc, p, moment)
        ctx.conn.execute(t.run.insert().values(
            id=new_id(), company_id=ctx.company_id, account_id=plan.account["id"],
            statement_id=plan.statement["id"], currency=ctx.currency,
            statement_date=plan.statement_date, closing_balance=plan.closing,
            difference=p.difference, start_day=start[0] if start else None, start_at=start[1] if start else None,
            lines_to=upto, operation_key=key, created_at=moment))
        ctx.conn.execute(t.statement.update().where(
            t.statement.c.id == plan.statement["id"]).values(status="reconciled"))
    audit(ctx, "reconcile_account", "bank_statement", plan.statement["id"],
          detail={"name": plan.statement["name"], "difference": format(p.difference, "f"), "closed": p.closes})
    sh = Shown(ctx.currency)
    text, _ = _commit_text(plan, sh)
    return Result(text, {"statement": plan.statement["name"], "difference": format(p.difference, "f"),
                         "closed": p.closes, "unmatched": len(p.open),
                         "not_at_the_bank_yet": len(p.unseen)})


def reconcile_account_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    stored = _json.loads(row["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


RECONCILE_ACCOUNT_CONTRACT = WriteContract(
    "reconcile_account", "bank", "write",
    "Close an imported statement of one bank account for a statement date and closing balance. The card shows "
    "the pairs, what is not at the bank yet and each open line; it closes when the difference is 0.00 and no bank "
    "line up to the day is open.",
    ReconcileAccount, preview=preview_reconcile_account, commit=commit_reconcile_account,
    find_by_operation_key=reconcile_account_by_key, read_set=read_set_reconcile_account,
    moves_money=False, policy_class="routine", amounts=())


# ---------------------------------------------------------------- explain


def _explain_day(ctx: Ctx, read: Read, statement: dict) -> date:
    """The day of the closing; else the end day of the file; else the end of the month of its last line, not
    after today."""
    run = next((r for r in read.runs if r["statement_id"] == statement["id"]), None)
    if run is not None:
        return run["statement_date"]
    if statement["format"] in ("ofx", "qbo"):
        return statement["statement_date"]
    days = [r["line_date"] for r in read.lines.values() if r["statement_id"] == statement["id"]]
    last = max(days) if days else statement["statement_date"]
    end = date(last.year, last.month, calendar.monthrange(last.year, last.month)[1])
    return min(end, ctx.today)


def run_explain_difference(ctx: Ctx, inp: ExplainDifference) -> Result:
    account = paying_account(ctx, inp.account, field="account")
    statement = _statement(ctx, account, inp.statement)
    closing = _closing(ctx, inp.closing_balance)
    read = read_account(ctx, account)
    when = inp.statement_date if inp.statement_date is not None else _explain_day(ctx, read, statement)
    plan = _make(ctx, read, read.acc, statement, when, closing, [])
    sh = Shown(ctx.currency)
    say = _Say(sh, card=False)
    _words(plan, say)
    p = plan.rule
    text = (f"{account['number']} {account['name']} against {statement['name']} on {when.day} {when:%b %Y}: "
            + ("it closes." if p.closes else "it stays open.") + "\n"
            + "\n".join(f"{label}: {value}" for label, value in say.rows))
    names = _Names(plan)
    data = {"statement_date": when.isoformat(), "closes": p.closes,
            "start": format(plan.start, "f"), "books_total": format(plan.books_total, "f"),
            "statement_total": format(plan.statement_total, "f"), "closing": format(closing, "f"),
            "difference": format(p.difference, "f"),
            "not_at_the_bank_yet": [{"ref": read.info[r].text, "document": names.doc(r),
                                     "date": names.books[r].day.isoformat(), "amount": format(a, "f")}
                                    for r, a in p.unseen],
            "later_in_the_books": [{"ref": read.info[r].text, "amount": format(a, "f")} for r, a in p.early],
            "unmatched": [{"line_no": names.bank[b].no, "statement": read.statements[names.bank[b].statement]["name"],
                           "date": names.bank[b].day.isoformat(), "amount": format(a, "f"),
                           "description": names.bank[b].text} for b, a in p.open],
            "rows": [{"label": label, "value": value} for label, value in say.rows]}
    return Result(text, data, say.figures, sh.amounts)


EXPLAIN_DIFFERENCE_CONTRACT = Contract(
    "explain_difference", "bank", "read",
    "Explain the difference between a statement and the books of one bank account on a day: the same plan and "
    "words as the card, with the whole list of what is not at the bank yet and each open line.",
    ExplainDifference, run=run_explain_difference, amounts=("value",))
