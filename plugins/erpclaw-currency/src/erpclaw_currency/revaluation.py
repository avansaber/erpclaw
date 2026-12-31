"""Revalue open foreign balances at a period's closing rate, with the reversal and the lock in the same card.

The balances come from the ledger, by account, party and currency, over the
receivable and payable accounts: each group's foreign balance (its lines in
that currency) and its books balance (those lines' books figures, the home
lines a payment posts beside them on the same account and party for its
realised gain, and the differences of earlier runs still standing on the
date). So a second run counts the first, and a group a payment settled is
left alone. The target is the foreign balance times the closing rate; the
difference posts as home-currency lines on the receivable or payable with the
party against the unrealised exchange account, dated the period's last day,
and the mirror posting is dated the next day. The same commit locks the books
through the date, so no later posting dated on or before it can change what
was revalued.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, principals
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.dates import display_day
from erpclaw_core.money import quantize
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result

from . import tables as t
from .rates import Code, LookupRateIn, _normalize_rate, lookup_rate_fn

NAME = "revalue_open_balances"
RUN_TYPE = "currency_revaluation"
REVERSAL_TYPE = "currency_revaluation_undo"
RIGHT = "close_period"
ZERO = Decimal(0)


class ClosingRate(Input):
    currency: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$",
                           description="The currency code the rate is for, e.g. EUR.")
    rate: str = Field(min_length=1, max_length=40,
                      description="Units of books currency for one unit of the currency on the date, e.g. 1.09.")


class RevalueOpenBalances(Input):
    as_of: dt.date | None = Field(
        default=None,
        description="The last day of a period, YYYY-MM-DD, e.g. 2026-11-30. "
                    "Defaults to the last day of the last period that has ended.")
    rates: list[ClosingRate] = Field(
        default_factory=list, max_length=20,
        description="A closing rate per currency, only when the owner gives one; "
                    "otherwise the rate stored for the date is used.")


@dataclass
class Group:
    account: dict
    party: dict
    currency: str
    foreign: Decimal
    books: Decimal
    rate: str = ""
    rate_date: str | None = None
    target: Decimal = ZERO

    @property
    def difference(self) -> Decimal:
        return self.target - self.books


@dataclass
class Plan:
    as_of: dt.date
    reversal_date: dt.date
    groups: list[Group]
    rates: dict[str, tuple[str, str | None]] = field(default_factory=dict)  # currency: (rate, stored from)
    filled_as_of: bool = False
    periods: list[dict] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((abs(g.difference) for g in self.groups), ZERO)

    @property
    def net(self) -> Decimal:
        """The net gain (above zero) or loss (below zero) of the run: what it credits the unrealised account."""
        return sum((g.difference for g in self.groups), ZERO)


def _periods(ctx: Ctx) -> list[dict]:
    fp = m.fiscal_period
    return [dict(r) for r in ctx.conn.execute(select(fp).where(
        fp.c.company_id == ctx.company_id).order_by(fp.c.start_date)).mappings()]


def _period_end(ctx: Ctx, rows: list[dict], as_of: dt.date | None) -> tuple[dt.date, bool]:
    """The run's date: the one sent, which must not be in the future and must end a period (the refusals and words
    of `lock_periods`: the run locks the books through it, and no action unlocks a period), or the last day of the
    last period that has ended."""
    no_period_ended = Refusal("The books freeze through the end of a period, and no period has ended yet.",
                              "freeze_not_period_end")
    if as_of is None:
        ended = [r["end_date"] for r in rows if r["end_date"] < ctx.today]
        if not ended:
            raise no_period_ended
        return ended[-1], True
    if as_of > ctx.today:
        raise Refusal(f"{as_of:%d %b %Y} is in the future; the books lock only through today or an earlier day.",
                      "future_date")
    if not any(r["end_date"] == as_of for r in rows):
        holding = next((r for r in rows if r["start_date"] <= as_of <= r["end_date"]), None)
        if holding is None:
            raise Refusal(f"There is no accounting period for {as_of.isoformat()}.", "no_period")
        before = [r for r in rows if r["end_date"] < holding["start_date"]]
        choices = []  # only period ends that are not in the future
        if holding["end_date"] <= ctx.today:
            choices.append(f"through {holding['end_date']:%d %B %Y}, the end of that period")
        if before and before[-1]["end_date"] <= ctx.today:
            choices.append(f"through {before[-1]['end_date']:%d %B %Y}")
        if not choices:
            raise no_period_ended
        raise Refusal(f"The books freeze through the end of a period: {', or '.join(choices)}.",
                      "freeze_not_period_end")
    return as_of, False


def _controls(ctx: Ctx) -> dict[str, dict]:
    """The receivable and payable leaves, by id."""
    return {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type.in_(("receivable", "payable")),
        m.account.c.is_group.is_(False))).mappings()}


def _standing_runs(ctx: Ctx, as_of: dt.date) -> dict[tuple[str, str, str], Decimal]:
    """What earlier runs still add to each group on the date: a run's difference from its date until its
    reversal's date. Its postings are home lines, so the stored rows name their currency."""
    run, line = t.currency_revaluation_run, t.currency_revaluation_line
    rows = ctx.conn.execute(select(line.c.account_id, line.c.party_id, line.c.currency, line.c.difference).join(
        run, (run.c.id == line.c.run_id) & (run.c.company_id == line.c.company_id)).where(
        run.c.company_id == ctx.company_id, run.c.as_of <= as_of, run.c.reversal_date > as_of)).mappings()
    standing: dict[tuple[str, str, str], Decimal] = {}
    for r in rows:
        key = (r["account_id"], r["party_id"], r["currency"])
        standing[key] = standing.get(key, ZERO) + Decimal(str(r["difference"]))
    return standing


def balances(ctx: Ctx, as_of: dt.date) -> dict[tuple[str, str, str], tuple[Decimal, Decimal]]:
    """Each foreign group's (foreign balance, books balance) on the date, read from the ledger."""
    controls = _controls(ctx)
    if not controls:
        return {}
    e, p = m.ledger_entry, m.posting
    rows = ctx.conn.execute(select(
        e.c.posting_id, e.c.account_id, e.c.party_id, e.c.currency, e.c.debit, e.c.credit,
        e.c.functional_debit, e.c.functional_credit, p.c.voucher_type).join(
        p, (p.c.id == e.c.posting_id) & (p.c.company_id == e.c.company_id)).where(
        e.c.company_id == ctx.company_id, e.c.account_id.in_(list(controls)), e.c.party_id.is_not(None),
        p.c.posting_date <= as_of).order_by(p.c.seq, e.c.line_no)).mappings().all()
    by_posting: dict[str, list[dict]] = {}
    for r in rows:
        by_posting.setdefault(r["posting_id"], []).append(dict(r))
    groups: dict[tuple[str, str, str], tuple[Decimal, Decimal]] = {}

    def add(key, foreign: Decimal, books: Decimal) -> None:
        f, b = groups.get(key, (ZERO, ZERO))
        groups[key] = (f + foreign, b + books)

    for lines in by_posting.values():
        if lines[0]["voucher_type"] in (RUN_TYPE, REVERSAL_TYPE):
            continue  # counted from the stored rows below
        foreign_of: dict[tuple[str, str], set[str]] = {}
        for ln in lines:
            if ln["currency"] != ctx.currency:
                foreign_of.setdefault((ln["account_id"], ln["party_id"]), set()).add(ln["currency"])
        for ln in lines:
            books = ln["functional_debit"] - ln["functional_credit"]
            if ln["currency"] != ctx.currency:
                add((ln["account_id"], ln["party_id"], ln["currency"]), ln["debit"] - ln["credit"], books)
                continue
            # a home line beside foreign lines of one currency on the same account and party is their gain
            currencies = foreign_of.get((ln["account_id"], ln["party_id"]), set())
            if len(currencies) == 1:
                add((ln["account_id"], ln["party_id"], next(iter(currencies))), ZERO, books)
    for key, difference in _standing_runs(ctx, as_of).items():
        add(key, ZERO, difference)
    return groups


# The core's rule for an exchange rate that a person names (the card asks, counts at the stored rate of that day
# too, and warns when the two are far apart) reads the rates a preview took under the first key of the context; the
# core marks the preview it makes again at the stored rates with the second.
NAMED_RATES, AT_STORED_RATES = "named_rates", "named_rates_stored"


def _take_named_rate(ctx: Ctx, code: str, as_of: dt.date, named: str) -> str:
    """A closing rate the person named, noted for the core's rule; in the preview the core makes again at the
    stored rates, the rate stored for that day (none stored refuses there, as a revaluation with no rate does)."""
    rate = named
    if ctx.extra.get(AT_STORED_RATES):
        rate = lookup_rate_fn(ctx, LookupRateIn(currency=code, date=as_of))["rate"]
    ctx.extra.setdefault(NAMED_RATES, []).append({"currency": code, "rate": rate})
    return rate


def _closing_rate(ctx: Ctx, inp: RevalueOpenBalances, code: str, as_of: dt.date) -> tuple[str, str | None]:
    sent = [r for r in inp.rates if r.currency == code]
    if sent:
        return _take_named_rate(ctx, code, as_of, _normalize_rate(sent[-1].rate)), None
    try:
        found = lookup_rate_fn(ctx, LookupRateIn(currency=code, date=as_of))
    except Refusal as exc:
        if exc.code == "no_rate":
            raise Refusal(exc.message, "no_rate", next_action="set_exchange_rate",
                          next_fields={"currency": code}) from None
        raise
    return found["rate"], found["rate_date"]


def plan(ctx: Ctx, inp: RevalueOpenBalances) -> Plan:
    """Everything the run writes, from the books: the preview shows it and the commit writes it again."""
    periods = _periods(ctx)
    as_of, filled = _period_end(ctx, periods, inp.as_of)
    for sent in inp.rates:
        _normalize_rate(sent.rate)
    controls = _controls(ctx)
    found = [(key, fb) for key, fb in balances(ctx, as_of).items() if fb[0] != 0]
    rates: dict[str, tuple[str, str | None]] = {}
    groups: list[Group] = []
    party_ids = sorted({key[1] for key, _ in found})
    parties = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id.in_(party_ids))).mappings()} if party_ids else {}
    for (account_id, party_id, code), (foreign, books) in found:
        if code not in rates:
            rates[code] = _closing_rate(ctx, inp, code, as_of)
        rate = rates[code][0]
        g = Group(controls[account_id], parties[party_id], code, foreign, books, rate, rates[code][1],
                  quantize(foreign * Decimal(rate), ctx.currency))
        if g.difference != 0:
            groups.append(g)
    if not groups:
        raise Refusal(f"Every open foreign balance already stands at its closing rate on {display_day(as_of)}; "
                      "nothing is posted.", "nothing_to_revalue")
    groups.sort(key=lambda g: (g.account["number"], g.party["name"], g.party["id"], g.currency))
    period = ledger.open_period(ctx, as_of)
    reversal_date = period["end_date"] + dt.timedelta(days=1)
    ledger.open_period(ctx, reversal_date)
    return Plan(as_of, reversal_date, groups, {c: rates[c] for c in sorted({g.currency for g in groups})},
                filled, periods)


def _lines(ctx: Ctx, plan_: Plan, *, reverse: bool) -> list[ledger.Line]:
    """Per group, the debit line first: the control line with its party, and the unrealised account. The reversal
    is the same lines in the same order, each on the other side."""
    unrealised = ledger.account_by_type(ctx, "exchange_gain_loss_unrealised")
    lines: list[ledger.Line] = []
    for g in plan_.groups:
        if g.difference > 0:
            lines.append(ledger.Line(g.account["id"], debit=g.difference, party_id=g.party["id"]))
            lines.append(ledger.Line(unrealised["id"], credit=g.difference))
        else:
            lines.append(ledger.Line(unrealised["id"], debit=-g.difference))
            lines.append(ledger.Line(g.account["id"], credit=-g.difference, party_id=g.party["id"]))
    if reverse:
        lines = [ledger.Line(ln.account_id, debit=ln.credit, credit=ln.debit, party_id=ln.party_id)
                 for ln in lines]
    return lines


def _owed(g: Group, value: Decimal) -> Decimal:
    """A books figure as the owner reads it: what is owed, positive on either side."""
    return -value if g.account["account_type"] == "payable" else value


def _signed(value: Decimal) -> str:
    return "+" if value > 0 else "-"


def preview(ctx: Ctx, inp: RevalueOpenBalances) -> Preview:
    p = plan(ctx, inp)
    lines = _lines(ctx, p, reverse=False)
    ledger.check_post(ctx, p.as_of, RUN_TYPE, None, lines)
    ledger.check_post(ctx, p.reversal_date, REVERSAL_TYPE, None, _lines(ctx, p, reverse=True))
    unrealised = ledger.account_by_type(ctx, "exchange_gain_loss_unrealised")
    sh = Shown(ctx.currency)
    sh.title("Revalue open balances")
    sh.line("As of", display_day(p.as_of))
    for code, (rate, since) in p.rates.items():
        source = f" (stored from {display_day(since)})" if since else " (sent)"
        sh.line(f"Rate {code}", f"1 {code} = {rate} {ctx.currency}{source}")
    for g in p.groups:
        change = _owed(g, g.difference)
        moved = sh.amount(abs(change))
        own = sh.amount(abs(g.foreign))
        old = sh.amount(_owed(g, g.books))
        new = sh.amount(_owed(g, g.target))
        sh.line(g.party["name"], f"{_signed(change)}{moved} {ctx.currency}: {own} {g.currency} on "
                                 f"{g.account['number']} {g.account['name']}, {old} to {new} {ctx.currency}")
    accounts = {g.account["id"]: g.account for g in p.groups}
    accounts[unrealised["id"]] = unrealised
    names = {g.party["id"]: g.party["name"] for g in p.groups}
    for day, posting in ((p.as_of, lines), (p.reversal_date, _lines(ctx, p, reverse=True))):
        for ln in posting:
            acc = accounts[ln.account_id]
            who = f" ({names[ln.party_id]})" if ln.party_id else ""
            side, value = ("debit", ln.debit) if ln.debit else ("credit", ln.credit)
            sh.book(f"{display_day(day)}: {acc['number']} {acc['name']}{who}: {side} {sh.amount(value)} {ctx.currency}")
    sh.warning(f"This also locks the books through {display_day(p.as_of)}.")
    if p.filled_as_of:
        iso = p.as_of.isoformat()
        sh.filled("as_of", iso, "last_period_end",
                  f"{iso}: you did not send as_of, so the last day of the last period that has ended is used.")
    token = state_token(
        p.as_of.isoformat(), ctx.currency,
        *[f"{c}:{r}" for c, (r, _) in p.rates.items()],
        *[f"{g.account['id']}:{g.party['id']}:{g.currency}:{g.foreign}:{g.books}:{g.target}" for g in p.groups],
        *[f"{r['id']}:{r['status']}" for r in p.periods])
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=p.total))


def read_set(ctx: Ctx, inp: RevalueOpenBalances) -> list[tuple[str, str]]:
    """The company (its postings), every period (the lock reads them all) and each revalued account and party."""
    p = plan(ctx, inp)
    rows = [("company", ctx.company_id)] + [("fiscal_period", r["id"]) for r in p.periods]
    rows += sorted({("account", g.account["id"]) for g in p.groups} | {("party", g.party["id"]) for g in p.groups})
    return rows


def _approver(ctx: Ctx) -> dict:
    from erpclaw_core.approvals import approver

    who = approver(ctx)
    if who is None:
        raise Refusal("Revaluing open balances needs an approved card.", "not_approved")
    return who


def commit(ctx: Ctx, inp: RevalueOpenBalances, key: str) -> Result:
    principals.require(ctx.conn, _approver(ctx), ctx.company_id, RIGHT)
    p = plan(ctx, inp)
    number = next_number(ctx, "RV", p.as_of)
    posted = ledger.post(ctx, p.as_of, RUN_TYPE, number, _lines(ctx, p, reverse=False),
                         memo=f"Exchange revaluation {number}", operation_key=key)
    reversed_ = ledger.post(ctx, p.reversal_date, REVERSAL_TYPE, number, _lines(ctx, p, reverse=True),
                            memo=f"Exchange revaluation {number}, reversed")
    run_id = new_id()
    ctx.conn.execute(t.currency_revaluation_run.insert().values(
        id=run_id, company_id=ctx.company_id, number=number, as_of=p.as_of, reversal_date=p.reversal_date,
        posting_id=posted.posting_id, reversal_posting_id=reversed_.posting_id))
    for no, g in enumerate(p.groups, 1):
        ctx.conn.execute(t.currency_revaluation_line.insert().values(
            id=new_id(), company_id=ctx.company_id, run_id=run_id, line_no=no, account_id=g.account["id"],
            party_id=g.party["id"], currency=g.currency, foreign_balance=g.foreign, old_books=g.books,
            closing_rate=Decimal(g.rate), new_books=g.target, difference=g.difference,
            posting_id=posted.posting_id, reversal_posting_id=reversed_.posting_id))
    ledger.lock_through(ctx, p.as_of)
    audit(ctx, NAME, RUN_TYPE, posted.posting_id,
          detail={"number": number, "as_of": p.as_of.isoformat(), "groups": len(p.groups)})
    sh = Shown(ctx.currency)
    # gains and losses are not one kind: the answer says what they come to together
    if p.net > 0:
        shown = f"{sh.amount(p.net, 'net_gain', number)} {ctx.currency}"
        result = f"a net gain of {shown}"
    elif p.net < 0:
        shown = f"{sh.amount(-p.net, 'net_loss', number)} {ctx.currency}"
        result = f"a net loss of {shown}"
    else:
        shown = f"{sh.amount(p.net, 'net_gain', number)} {ctx.currency}"
        result = f"gains and losses that come to {shown}"
    count = f"{len(p.groups)} balance" if len(p.groups) == 1 else f"{len(p.groups)} balances"
    text = (f"Revalued {count} as of {display_day(p.as_of)} ({number}), {result}, reversed on "
            f"{display_day(p.reversal_date)}. The books are locked through {display_day(p.as_of)}.")
    return Result(text, {"number": number, "as_of": p.as_of.isoformat(),
                         "reversal_date": p.reversal_date.isoformat(), "total": format(p.total, "f"),
                         "net_gain": format(p.net, "f")},
                  [shown], sh.amounts)


def find_by_key(ctx: Ctx, key: str) -> Result | None:
    return committed_result(ctx, key, contract=NAME)


CONTRACT = WriteContract(
    NAME, "currency", "write",
    "Revalue open foreign receivables and payables at the closing rate of a period's last day, "
    "post the difference to unrealized exchange gain or loss, reverse it the next day, and lock the books "
    "through that day.",
    RevalueOpenBalances, preview=preview, commit=commit, read_set=read_set, find_by_operation_key=find_by_key,
    moves_money=True, policy_class="ask", amounts=("total", "net_gain", "net_loss"))
