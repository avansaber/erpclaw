"""The wage part of the cash view: wages count when they are paid.

A pay run, and wages booked by hand, owe wages on liability accounts; the payment, on any day, touches no expense
account. So the payment says what it paid, by answers that a person gives on the link card: a part of a payment
paid a pay run, the opening balance (old wages), wages booked by hand, or more than was owed. Each part of a payment
on a wage account needs one.

The wage accounts are the liability accounts where a pay run (standing or reversed) owed wages, that a version of
the payroll map names, or where wages on the cost accounts of the runs were booked by hand.

An answer lives with its payment: from the day of the payment until the day of its undo. On each evening a run, the
opening balance or wages by hand gets at most what it owes on each account; the rest is "Wages paid, more than
owed", left out by name and no cost. A run and wages by hand count their cost lines by the share that is paid (with
what a run paid from the bank at its import); old wages count on their own cost account when the earlier books were
on the cash basis, else they are left out by name. An entry by hand that booked wages, was never paid and was taken
back counts nothing. One payment may hold other debits beside its wage part: they count on their own account and
day. So the wage lines of these payments and of what they paid stand on no wage account: they become the cost of the
run, old wages, or "more than owed", and the change of money still equals the profit and all left out.

The report refuses only what it cannot tell: while a part of a payment that stands on one of the two evenings has no
answer, naming the entry, its day, the open part and the account; and a line of such an entry that stands moved, an
entry with a credit on another account, another type of posting on a wage account, an answer on wages that are
reversed, an entry and its reversal when the period holds one of them only, and a run paid at its import and
reversed in another period. In books that never held a pay run nothing of this applies.
"""
from __future__ import annotations

import datetime as dt
import importlib
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import or_, select

from erpclaw_core import document_numbers
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.money import fmt, share_of, to_decimal
from erpclaw_core.plugins import call_service

PAY_RUN = "payroll_run"
REVERSAL = ":reversal"
ZERO = Decimal("0")
CALLER = "reports"
CODE = "cash_basis_pay_run"
CHUNK = 500
OLD_WAGES = "Old wages"
OVER = "Wages paid, more than owed"
WAYS = "a pay run, the opening balance, wages booked by hand, or more than was owed"


@dataclass
class _Post:
    id: str
    day: dt.date
    kind: str  # run, journal, opening, or other (every type that is no journal)
    voucher_type: str
    voucher_id: str
    lines: list  # (live account, debit, credit, ledger entry id), in the order of the posting
    of: str | None  # the posting it reverses


@dataclass
class _Answer:
    pay: str
    owed: str | None  # None: more than owed
    account: str
    amount: Decimal


@dataclass
class Wages:
    """What the wage part puts into the view of one period."""
    lines_off: set = field(default_factory=set)  # postings whose lines on wage accounts the dated rule does not read
    cost_off: set = field(default_factory=set)  # postings whose income and cost lines it does not read
    wage: set = field(default_factory=set)  # the wage accounts
    out: dict = field(default_factory=dict)  # per account or named amount: credit less debit, as the view keeps it


def _day(value) -> dt.date:
    return value if isinstance(value, dt.date) else dt.date.fromisoformat(str(value))


def _said(day: dt.date) -> str:
    return f"{day.day} {day:%b %Y}"


def _chunks(ids):
    ids = sorted(set(ids))
    for k in range(0, len(ids), CHUNK):
        yield ids[k:k + CHUNK]


def _shares(amounts: list[Decimal], part: Decimal, whole: Decimal, currency: str) -> list[Decimal]:
    out, run, before = [], ZERO, ZERO
    for amount in amounts:
        run += amount
        now = share_of(run, part, whole, ZERO, currency)
        out.append(now - before)
        before = now
    return out


def _old_wages_account(ctx: Ctx) -> str | None:
    """The cost account of old wages, when the newest answer about the earlier books says that they were on the cash
    basis (`cash`) and names it (`wage_account_id`); None for no, no answer, no account named, or books whose core
    does not ask the question yet."""
    try:
        module = importlib.import_module("erpclaw_core.earlier_books")
    except ModuleNotFoundError:
        return None
    answer = module.earlier_books(ctx)
    if answer is None or not answer.cash:
        return None
    return answer.wage_account_id


def _cash_runs(ctx: Ctx) -> dict:
    try:
        return call_service(ctx, CALLER, "payroll_import.cash_runs", {})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
    raise Refusal("Profit and loss on a cash basis needs the payroll import app, which is off in these books. "
                  "Nothing was changed.", "plugin_not_enabled", plugin="payroll_import")


def _load(ctx: Ctx, books, where) -> dict[str, _Post]:
    """The postings that match, with their lines, as the live accounts they end on."""
    le, p = m.ledger_entry, m.posting
    out: dict[str, _Post] = {}
    for row in ctx.conn.execute(
            select(p.c.id, p.c.posting_date, p.c.voucher_type, p.c.voucher_id, p.c.reverses_posting_id, le.c.id
                   .label("line_id"), le.c.account_id, le.c.functional_debit, le.c.functional_credit)
            .join(le, le.c.posting_id == p.c.id).where(p.c.company_id == ctx.company_id, where)
            .order_by(p.c.posting_date, p.c.seq, le.c.line_no)).all():
        post = out.get(row.id)
        if post is None:
            base = row.voucher_type.removesuffix(REVERSAL)
            kind = "run" if base == PAY_RUN else base if base in ("journal", "opening") else "other"
            post = out[row.id] = _Post(row.id, _day(row.posting_date), kind, row.voucher_type, row.voucher_id, [],
                                       row.reverses_posting_id)
        post.lines.append((books.live(row.account_id), to_decimal(row.functional_debit),
                           to_decimal(row.functional_credit), row.line_id))
    return out


def _postings(ctx: Ctx, books, accounts: set, ids: set) -> dict[str, _Post]:
    """Every posting with a line on one of the accounts (merged ones too) or named by id, and every reversal of
    them."""
    le, p = m.ledger_entry, m.posting
    targets = books.targets
    wanted = set(accounts) | {a for a, live in targets.items() if live in accounts}
    found: set[str] = set(ids)
    for chunk in _chunks(wanted):
        found |= set(ctx.conn.execute(select(le.c.posting_id).where(
            le.c.company_id == ctx.company_id, le.c.account_id.in_(chunk))).scalars())
    out: dict[str, _Post] = {}
    for chunk in _chunks(found):
        out.update(_load(ctx, books, or_(p.c.id.in_(chunk), p.c.reverses_posting_id.in_(chunk))))
    return out


def _name(ctx: Ctx, post: _Post) -> str:
    base = post.voucher_type.removesuffix(REVERSAL)
    numbers, _ = document_numbers.numbers_and_off(ctx, CALLER, {(base, post.voucher_id)})
    name = numbers.get((base, post.voucher_id))
    if name is not None:
        return name
    try:
        uuid.UUID(post.voucher_id)
    except ValueError:
        return post.voucher_id  # a journal posts under its own number
    return "the opening balance" if base == "opening" else f"{base} {post.voucher_id[:8]}"


def wages(ctx: Ctx, books, start: dt.date, end: dt.date) -> Wages | None:
    """The wage part of the view of the window; None when the books never held a pay run."""
    p = m.posting
    if ctx.conn.execute(select(p.c.id).where(p.c.company_id == ctx.company_id, p.c.voucher_type == PAY_RUN)
                        .limit(1)).first() is None:
        return None
    found = _cash_runs(ctx)
    answers = [_Answer(x["payment"], x["owed"], books.live(x["account"]), to_decimal(x["amount"]))
               for x in found["answers"]]
    moves = {x["journal"]: x for x in found["moves"]}
    runs_of = _load(ctx, books, p.c.voucher_type.in_([PAY_RUN, PAY_RUN + REVERSAL]))
    root = {aid: a["root_type"] for aid, a in books.by_id.items()}

    def is_money(a):
        return books.kind(a) == "money"

    def is_pl(a):
        return root[a] in ("income", "expense")

    def is_owing(a):
        return root[a] == "liability"

    runs = [x for x in runs_of.values() if x.of is None]
    cost = {a for x in runs for a, d, _, _ in x.lines if d > 0 and is_pl(a)}
    wage = {a for x in runs for a, _, c, _ in x.lines if c > 0 and is_owing(a)}
    wage |= {books.live(a) for a in found["map_accounts"] if is_owing(books.live(a))}
    P = _postings(ctx, books, cost, {x.id for x in runs_of.values()})
    for x in P.values():  # where wages of the same cost accounts were booked by hand
        if x.kind == "journal" and x.of is None and x.id not in moves \
                and any(a in cost and d > 0 for a, d, _, _ in x.lines):
            wage |= {a for a, _, c, _ in x.lines if c > 0 and is_owing(a)}
    P.update(_postings(ctx, books, wage, {i for x in answers for i in (x.pay, x.owed) if i}))
    rev = {x.of: x for x in P.values() if x.of is not None}
    standing_moves = [x for x in moves.values() if not x["undone"]]
    moved = {src for x in standing_moves for src in x["sources"]}

    def label(x: _Post) -> str:
        return f"{_name(ctx, x)} of {_said(x.day)}"

    def number(a: str) -> str:
        acc = books.by_id[a]
        return f"{acc['number']} {acc['name']}"

    def refuse(words: str):
        raise Refusal(f"{words} Nothing was changed.", CODE)

    def stands(pid: str, day: dt.date) -> bool:
        x = P[pid]
        return x.day <= day and (pid not in rev or rev[pid].day > day)

    def net_credit(x: _Post) -> dict[str, Decimal]:
        out: dict[str, Decimal] = {}
        for a, d, c, _ in x.lines:
            out[a] = out.get(a, ZERO) + c - d
        return out

    def is_payment(x: _Post) -> bool:
        """Money left a bank or cash account, and at least one debit is on a wage account."""
        return all((is_money(a) if c > 0 else not is_money(a)) for a, _, c, _ in x.lines) and any(
            a in wage and d > 0 for a, d, _, _ in x.lines)

    by_pay: dict[str, list[_Answer]] = {}
    by_owed: dict[str, list[_Answer]] = {}
    for x in answers:
        by_pay.setdefault(x.pay, []).append(x)
        if x.owed is not None:
            by_owed.setdefault(x.owed, []).append(x)
    for x in answers:
        if x.pay in P and P[x.pay].day <= end and x.owed is not None and x.owed in rev:
            refuse(f"{label(P[x.pay])} is linked to wages of {label(P[x.owed])}, which is reversed. Take back that "
                   "link.")

    owed: dict[str, _Post] = {}

    def owes(x: _Post):
        """A posting that books wages: they count as they are paid."""
        for a, d, c, _ in x.lines:
            if not ((is_pl(a) and d >= 0 and c == 0) or ((is_money(a) or a in wage) and d == 0)):
                refuse(f"{label(x)} books wages and also books on {number(a)}, so the cash basis cannot count them "
                       "when they are paid. Undo it with its own date and record it in the right form.")
        if x.id in moved:
            refuse(f"A line of {label(x)}, which books wages, stands moved to another account. Undo the move.")
        owed[x.id] = x

    for x in runs:
        if x.id in rev:
            second = rev[x.id]
            if any(is_money(a) for a, _, _, _ in x.lines) and x.day <= end and \
                    not (second.day < start or (x.day >= start and second.day <= end)):
                refuse(f"{label(x)} paid wages from the bank at its import and was reversed on {_said(second.day)}. "
                       "The cash basis shows it only for a period that holds both days or neither.")
        elif x.day <= end or any(y.pay in P and P[y.pay].day <= end for y in by_owed.get(x.id, [])):
            owes(x)
    for i, said in by_owed.items():  # wages booked by hand dated after the period but paid in it
        if i in P and P[i].kind == "journal" and any(a.pay in P and P[a.pay].day <= end for a in said):
            owes(P[i])

    cost_off: set[str] = set()
    payments: dict[str, dict[str, Decimal]] = {}
    for x in sorted(P.values(), key=lambda y: (y.day, y.id)):
        if x.day > end or x.kind == "run" or not any(a in wage for a, _, _, _ in x.lines):
            continue
        first = P[x.of] if x.of is not None else x
        second = rev.get(first.id)
        if second is not None:
            if x.id != first.id:
                continue  # the pair is read at its first entry
            if first.kind == "journal" and first.id not in moves and all(
                    (is_pl(a) and d > 0) or (a in wage and c > 0) for a, d, c, _ in first.lines):
                if first.id in moved:
                    refuse(f"A line of {label(first)}, which books wages, stands moved to another account. Undo the "
                           "move.")
                cost_off |= {first.id, second.id}  # wages booked by hand, never paid, taken back: nothing
                continue
            if second.day < start or (first.day >= start and second.day <= end):
                continue  # it stands on neither of the two evenings
            if first.kind != "journal" or not is_payment(first):
                refuse(f"{label(first)} is on a wage account and was reversed on {_said(second.day)}, and the "
                       "period does not hold both days.")
        if x.kind == "opening":
            for a, v in net_credit(x).items():
                if a in wage and v < 0:
                    refuse(f"{label(x)} brings a debit on {number(a)}, a wage account.")
            if x.id in moved:
                refuse(f"A line of {label(x)} stands moved to another account. Undo the move.")
            owed[x.id] = x
            continue
        if x.kind != "journal":
            account = next(a for a, _, _, _ in x.lines if a in wage)
            refuse(f"{label(x)} is on {number(account)}, a wage account, and is no journal entry, so the cash basis "
                   "cannot tell what it paid or owed.")
        if x.id in moves:
            refuse(f"{label(x)} moved a line of another entry, and is on a wage account. Undo the move.")
        if x.id in moved:
            refuse(f"A line of {label(x)} stands moved to another account, so the books no longer show what it paid. "
                   "Undo the move.")
        if not is_payment(x):
            for a, d, _, _ in x.lines:
                if d > 0 and a in wage:
                    refuse(f"{label(x)} takes {fmt(d, ctx.currency)} off {number(a)} and is no plain payment of wages: it books on an "
                           "account that is no bank or cash account. Undo it with its own date and record it in the "
                           "right form.")
            owes(x)  # wages booked by hand: they count when they are paid
            cost_off.add(x.id)
            continue
        debits: dict[str, Decimal] = {}
        for a, d, _, _ in x.lines:
            if a in wage:
                debits[a] = debits.get(a, ZERO) + d
        for a, d in debits.items():
            said = sum((y.amount for y in by_pay.get(x.id, []) if y.account == a), ZERO)
            if said < d:
                took = f"{label(x)} took {fmt(d, ctx.currency)} off {number(a)}."
                if said:
                    refuse(f"{took} The books know what {fmt(said, ctx.currency)} of it paid. Ask the owner what the "
                           f"other {fmt(d - said, ctx.currency)} paid: {WAYS}. Then link it.")
                refuse(f"{took} The books do not know what it paid. Ask the owner what it paid: {WAYS}. Then link "
                       "it.")
        payments[x.id] = debits

    paid_off = set(payments) | {rev[i].id for i in payments if i in rev} | {
        q for i, y in P.items() if i in rev and is_payment(y) for q in (i, rev[i].id)}
    _cost_side(P, rev, moves, moved, cost, start, end, cost_off | paid_off, is_money, is_pl, label, refuse)

    def evening(day: dt.date):
        """What each posting that owes wages got by the evening, and the money that was more than owed."""
        got, named = {}, ZERO
        for pid, x in owed.items():
            net, on = net_credit(x), {}
            for y in by_owed.get(pid, []):
                if y.pay in P and stands(y.pay, day):
                    on[y.account] = on.get(y.account, ZERO) + y.amount
            got[pid] = ZERO
            if x.kind != "opening" and x.day <= day:  # paid at its import
                got[pid] = sum((c for a, _, c, _ in x.lines if is_money(a)), ZERO)
            for a, v in on.items():
                fits = min(v, max(net.get(a, ZERO), ZERO))
                got[pid] += fits
                named += v - fits
        for i, debits in payments.items():
            if stands(i, day):
                named += sum(debits.values(), ZERO) - sum(
                    (y.amount for y in by_pay.get(i, []) if y.owed is not None and y.account in debits), ZERO)
        return got, named

    (before, named0), (after, named1) = evening(start - dt.timedelta(days=1)), evening(end)
    out: dict[str, Decimal] = {}
    old = [pid for pid, x in owed.items() if x.kind == "opening" and after[pid] != before[pid]]
    if old:
        account = _old_wages_account(ctx)
        key = books.live(account) if account is not None else OLD_WAGES
        out[key] = -sum((after[pid] - before[pid] for pid in old), ZERO)
    for pid, x in owed.items():
        if after[pid] == before[pid] or x.kind == "opening":
            continue
        lines = [(a, d - c) for a, d, c, _ in x.lines if is_pl(a)]
        whole = sum((c for a, _, c, _ in x.lines if is_owing(a) or is_money(a)), ZERO)
        if not whole:
            continue
        amounts = [v for _, v in lines]
        for (a, _), was, now in zip(lines, _shares(amounts, before[pid], whole, ctx.currency),
                                    _shares(amounts, after[pid], whole, ctx.currency)):
            out[a] = out.get(a, ZERO) - (now - was)
    if named1 != named0:
        out[OVER] = out.get(OVER, ZERO) - (named1 - named0)
    lines_off = {x.id for x in P.values() if x.kind == "run"} | paid_off | cost_off | set(owed)
    cost_off = cost_off | {x.id for x in P.values() if x.kind == "run"} | {
        i for i, x in owed.items() if x.kind != "opening"}
    return Wages(lines_off, cost_off, wage, out)


def _cost_side(P, rev, moves, moved, cost, start, end, skip, is_money, is_pl, label, refuse) -> None:
    """A journal of the period on a cost account of the runs must be paid from a bank or cash account, or be a move
    of a line of such a journal of the same day. An entry by hand on such an account against any other account is
    refused: it would count on its own day, whether money moved or not."""
    standing = {x["journal"]: x for x in moves.values() if not x["undone"]}
    for x in sorted(P.values(), key=lambda y: (y.day, y.id)):
        if x.kind != "journal" or x.id in skip or not start <= x.day <= end \
                or not any(a in cost for a, _, _, _ in x.lines):
            continue
        first = P[x.of] if x.of is not None and x.of in P else x
        if first.id in rev and start <= first.day and rev[first.id].day <= end:
            continue  # the entry and its reversal are both in the period
        if first.id in moves and first.id in rev:
            refuse(f"The move {label(first)} was undone on {_said(rev[first.id].day)}, and the period does not hold "
                   "both days.")
        source = first
        while source.id in moves and moves[source.id]["sources"] and moves[source.id]["sources"][0] in P:
            source = P[moves[source.id]["sources"][0]]
        if source.id != first.id and (source.day != first.day or source.id in skip):
            refuse(f"{label(x)} moved a line of {label(source)} onto a wage cost account.")
        accounts = [a for a, _, _, _ in source.lines]
        if source.kind != "journal" or not any(is_money(a) for a in accounts) \
                or not all(is_money(a) or is_pl(a) for a in accounts):
            refuse(f"{label(x)} books wages, not paid from a bank or cash account, so the cash basis cannot tell when "
                   "they were paid. Undo it with its own date and record it in the right form.")
        money_lines = {line for a, _, _, line in source.lines if is_money(a)}
        if any(source.id in y["sources"] and money_lines & set(y["lines"]) for y in standing.values()):
            refuse(f"The bank side of {label(source)} stands moved to another account. Undo the move.")
