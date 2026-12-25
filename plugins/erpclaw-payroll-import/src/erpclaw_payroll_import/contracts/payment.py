"""Say what a posted entry paid, and take such an answer back. Nothing posts and no money moves.

A part of a wage payment paid a pay run, the opening balance, wages booked by hand, or more than was owed. A link
to a run is kept with the run; the other answers are kept on their own, an opening balance or wages booked by hand
with the posting that owed them, more than owed with none. An answer lives with its entry: from the entry's day
until the day of its undo, so an entry that stood at least one day can still be answered after its undo."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from decimal import Decimal, InvalidOperation

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (ApprovalNeeds, Input, Preview, Result, Shown, WriteContract,
                                    state_token)
from erpclaw_core.money import canonical, quantize, to_decimal
from erpclaw_core.outcomes import committed_result

from .. import settlement as s
from .. import tables as t
from ..moves import NEW_ACCOUNT_LINE, Move, Moves, kept_moves
from .run import PLAIN_AMOUNT, _run_row

NO_MONEY_WORDS = "Nothing is posted and no money moves."


REST = "more_than_owed"


class LinkPayment(Input):
    run: str | None = Field(default=None, min_length=1, max_length=60, description=(
        "Pay run number the entry paid, e.g. PR-2026-00001. Leave out when it paid no pay run."))
    owed: str | None = Field(default=None, min_length=1, max_length=30, description=(
        "When the entry paid no pay run: opening for wages owed in the opening balance, or the number of the "
        "journal entry that booked the wages by hand, e.g. JE-2026-00003."))
    entry: str = Field(min_length=1, max_length=30, description=(
        "The posted journal entry that paid, e.g. JE-2026-00004; an entry made from a bank line has one too."))
    account: str = Field(min_length=1, max_length=200, description=(
        "The liability account that the entry paid, by number or name."))
    amount: str | None = Field(default=None, min_length=1, max_length=30, description=(
        "The amount paid of the run or of what was owed, as exact text."))
    rest: Literal["more_than_owed"] | None = Field(default=None, description=(
        "more_than_owed when the rest of the entry on this account paid more than was owed: it is then no cost, "
        "and the cash report names it. Only when the person says so."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A link takes the date of the entry that paid, so it takes no date."""
        return True


class UnlinkPayment(Input):
    run: str | None = Field(default=None, min_length=1, max_length=60, description=(
        "Pay run number, e.g. PR-2026-00001."))
    owed: str | None = Field(default=None, min_length=1, max_length=30, description=(
        "In place of a run: opening, or the number of the journal entry of wages booked by hand."))
    rest: Literal["more_than_owed"] | None = Field(default=None, description=(
        "In place of a run: more_than_owed, to take back that answer."))
    entry: str = Field(min_length=1, max_length=30, description="The linked journal entry's number.")
    account: str | None = Field(default=None, min_length=1, max_length=200, description=(
        "Only the link on this account. Left out: every link of the entry to it."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Taking a link back posts nothing, so it takes no date."""
        return True


@dataclass
class LinkPlan:
    run: dict | None
    owed: dict | None  # the posting that owed the wages when no run: an opening balance or wages booked by hand
    entry: dict
    account: dict
    amount: Decimal  # of the run or of what was owed; 0 when only the rest is answered
    open_after: Decimal
    debit: Decimal  # what the entry took off the account
    before: Decimal  # what of it other answers name already
    rest: Decimal  # more than owed
    left_after: Decimal  # what of it still has no answer

    @property
    def owner(self) -> str:
        """Who was owed, in words."""
        if self.run is not None:
            return self.run["number"]
        if self.owed is None:
            return ""
        return "The opening balance" if self.owed["voucher_type"] == "opening" else self.owed["voucher_id"]


def _entry(ctx: Ctx, said: str) -> dict:
    number = said.strip().upper()
    row = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "journal",
        m.posting.c.voucher_id == number)).mappings().first()
    if row is None:
        raise Refusal(f"There is no journal entry {said.strip()} in this company. Give the number of a journal "
                      "entry, such as the one made from the bank line.", "pay_unknown_entry", field="entry")
    return dict(row)


def _standing_under(moves: Moves, posting_id: str) -> list[Move]:
    """The standing moves of the entry's lines and of the lines of their journals, first to last."""
    found = []
    for move in moves.of_entry.get(posting_id, []):
        found += [move, *_standing_under(moves, move.posting_id)]
    return sorted(found, key=lambda move: move.seq)


def _took_to(ctx: Ctx, move: Move, account: dict, accounts: dict[str, dict]) -> bool:
    """Whether the move took a debit onto the account."""
    le = m.ledger_entry
    row = ctx.conn.execute(select(le.c.account_id, le.c.functional_debit).where(
        le.c.company_id == ctx.company_id, le.c.posting_id == move.posting_id,
        le.c.line_no == NEW_ACCOUNT_LINE)).one()
    return to_decimal(row.functional_debit) > 0 and s.live(accounts, row.account_id) == account["id"]


def _check_moved_onto(ctx: Ctx, moves: Moves, entry: dict, account: dict, accounts: dict[str, dict]) -> None:
    """Refuse an entry that a standing move corrected onto the account, or the journal of such a move, with the way
    to an entry that can be linked: undo the moves and the entry, and record it again."""
    source_of = {move.posting_id: source for source, found in moves.of_entry.items() for move in found}
    first = entry["id"]
    while first in source_of:
        first = source_of[first]
    standing = _standing_under(moves, first)
    onto = next((move.number for move in standing if _took_to(ctx, move, account, accounts)), None)
    if onto is None:
        return
    p = m.posting
    source = ctx.conn.execute(select(p.c.voucher_type, p.c.voucher_id).where(
        p.c.company_id == ctx.company_id, p.c.id == first)).one()
    if source.voucher_type != "journal":
        return  # a bill or expense line was moved: that document is not what paid from the bank
    number, origin = entry["voucher_id"], source.voucher_id
    why = (f"so the books do not show {number} as a payment of it" if first == entry["id"]
           else f"so no money paid {number}")
    undo = ", then undo ".join([*(move.number for move in reversed(standing)), origin])
    raise Refusal(f"{onto} moved a line of {origin} to {_named(account)}, {why}. Undo {undo}, and record it again "
                  f"against {_named(account)}. Then link the new entry.", "pay_entry_moved", field="entry")


def _check_moved(ctx: Ctx, entry: dict, account: dict, accounts: dict[str, dict]) -> None:
    """Refuse an entry that is itself a recategorize journal, which no money paid, and an entry while a standing
    recategorize holds any of its lines on another account: the books no longer show what it paid."""
    moves = kept_moves(ctx)
    number = entry["voucher_id"]
    if entry["id"] in moves.journals:
        _check_moved_onto(ctx, moves, entry, account, accounts)
        raise Refusal(f"{number} moved a line of another entry to another account, so no money paid it. Name the "
                      "entry that paid from the bank.", "pay_entry_moved", field="entry")
    standing = moves.of_entry.get(entry["id"])
    if not standing:
        return
    le, p = m.ledger_entry, m.posting
    for move in standing:
        for row in ctx.conn.execute(select(le.c.account_id, le.c.functional_credit).join(
                p, p.c.id == le.c.posting_id).where(
                le.c.company_id == ctx.company_id, p.c.voucher_type == "journal", p.c.voucher_id == move.number)):
            if s.live(accounts, row.account_id) == account["id"] and to_decimal(row.functional_credit) > 0:
                raise Refusal(f"{number} no longer pays {_named(account)}: {move.number} moved that line to another "
                              f"account. Link an entry that debits it, or reverse {move.number} first.",
                              "pay_entry_moved", field="entry")
    first = standing[0].number
    raise Refusal(f"{first} moved a line of {number} to another account, so the books no longer show what {number} "
                  f"paid. Reverse {first} first, then link {number}.", "pay_entry_moved", field="entry")


def _paid_amount(ctx: Ctx, said: str) -> Decimal:
    text = said.strip()
    value = Decimal(text) if PLAIN_AMOUNT.fullmatch(text) else None
    try:
        good = value is not None and value > 0 and quantize(value, ctx.currency) == value
    except InvalidOperation:
        good = False
    if not good:
        raise Refusal(f"The amount is not an amount in {ctx.currency} above zero.", "pay_bad_amount",
                      field="amount")
    return value


def _named(account: dict) -> str:
    return f"{account['number']} {account['name']}"


def _owed_posting(ctx: Ctx, said: str, entry: dict, account: dict, accounts: dict[str, dict],
                  reversed_entry: bool) -> tuple[dict, Decimal]:
    """The posting that owed the wages, opening or a journal entry of wages booked by hand, and what it has open on
    the account. For an entry that is reversed, the other payments are not counted: its answer ends with its
    undo."""
    p = m.posting
    named = said.strip().upper()
    if named == "OPENING":
        rows = [dict(r) for r in ctx.conn.execute(select(p).where(
            p.c.company_id == ctx.company_id, p.c.voucher_type == "opening").order_by(p.c.posting_date, p.c.seq))
            .mappings()]
        kind = "the opening balance"
    else:
        rows = [dict(r) for r in ctx.conn.execute(select(p).where(
            p.c.company_id == ctx.company_id, p.c.voucher_type == "journal", p.c.voucher_id == named)).mappings()]
        if not rows:
            raise Refusal(f"There is no journal entry {said.strip()} in this company. Name the entry that booked "
                          "the wages, or opening for the opening balance.", "pay_unknown_owed", field="owed")
        kind = rows[0]["voucher_id"]
    found = []
    for row in rows:
        if row["id"] == entry["id"] or s.is_reversed(ctx, row["id"]):
            continue
        credit = s.owed_on(ctx, accounts, row["id"]).get(account["id"], s.ZERO)
        if credit <= 0:
            continue
        taken = s.ZERO if reversed_entry else s.total(s.answered_to(ctx, row["id"]), accounts, account["id"])
        found.append((row, credit - taken))
    if not found:
        raise Refusal(f"{kind[0].upper()}{kind[1:]} owes nothing on {_named(account)}, so the entry did not pay "
                      "it there. Name a pay run, or what else was owed.", "pay_owed_account", field="owed")
    return max(found, key=lambda pair: pair[1])


def _plan(ctx: Ctx, inp: LinkPayment) -> LinkPlan:
    if inp.run is not None and inp.owed is not None:
        raise Refusal("Name the pay run the entry paid, or what else was owed, not both. Link each part on its own "
                      "card.", "pay_run_or_owed", field="owed")
    if inp.run is None and inp.owed is None and inp.rest is None:
        raise Refusal("Say what the entry paid: a pay run (run), the opening balance or wages booked by hand "
                      "(owed), or more than was owed (rest).", "pay_say_what", field="run")
    if inp.run is None and inp.owed is None and inp.amount is not None:
        raise Refusal("The rest is all of the entry on that account that has no answer yet, so it takes no amount. "
                      "Leave out amount, or name the pay run (run) or what else was owed (owed) that it paid.",
                      "pay_bad_amount", field="amount")
    run = None
    if inp.run is not None:
        run = _run_row(ctx, inp.run)
        if run["status"] == "reversed":
            raise Refusal(f"{run['number']} is reversed, so nothing is linked to it. Link the payment to the run "
                          "that replaced it.", "pay_run_reversed")
    entry = _entry(ctx, inp.entry)
    number = entry["voucher_id"]
    undo = ctx.conn.execute(select(m.posting.c.posting_date).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.reverses_posting_id == entry["id"])).scalar()
    if undo is not None and undo <= entry["posting_date"]:
        raise Refusal(f"{number} is reversed, so it pays nothing. Link the entry that replaced it.",
                      "pay_entry_reversed")
    accounts = s.accounts_of(ctx)
    account = accounts[s.live(accounts, find_account(ctx, inp.account)["id"])]
    owed_row, open_ = None, s.ZERO
    if run is not None:
        owed = s.owed_by(ctx, accounts, run["id"])
        if account["id"] not in owed:
            names = ", ".join(accounts[a]["number"] for a in owed)
            way = f"Name one of its accounts: {names}." if owed else "It owes nothing on a liability account."
            raise Refusal(f"{run['number']} owes nothing on {_named(account)}. {way}", "pay_run_account",
                          field="account")
        open_ = owed[account["id"]] - (s.ZERO if undo is not None else s.total(
            s.paying(ctx, run["id"]), accounts, account["id"]))
    if inp.run is not None or inp.owed is not None:
        if inp.amount is None:
            raise Refusal(f"Say the amount that {number} paid of it.", "pay_bad_amount", field="amount")
        amount = _paid_amount(ctx, inp.amount)
    else:
        amount = s.ZERO
    of_entry = s.links(ctx, t.pay_run_payment.c.posting_id == entry["id"])
    answered = s.answers(ctx, t.wage_payment.c.posting_id == entry["id"])
    if run is not None and any(r["run_pk"] == run["id"] and s.live(accounts, r["account_id"]) == account["id"]
                               for r in of_entry):
        raise Refusal(f"{number} is already linked to {run['number']} on {_named(account)}. Take that link back "
                      "first, then link the new amount.", "pay_link_exists")
    le = m.ledger_entry
    debit = sum((to_decimal(r.functional_debit) - to_decimal(r.functional_credit) for r in ctx.conn.execute(
        select(le.c.account_id, le.c.functional_debit, le.c.functional_credit).where(
            le.c.company_id == ctx.company_id, le.c.posting_id == entry["id"]))
        if s.live(accounts, r.account_id) == account["id"]), s.ZERO)
    if debit <= 0:
        _check_moved_onto(ctx, kept_moves(ctx), entry, account, accounts)
        raise Refusal(f"{number} does not debit {_named(account)}, so it does not pay it. Name an entry that "
                      "does, or record one first.", "pay_not_debited", field="entry")
    _check_moved(ctx, entry, account, accounts)
    if inp.owed is not None:
        owed_row, open_ = _owed_posting(ctx, inp.owed, entry, account, accounts, undo is not None)
        if any(r["owed_posting_id"] == owed_row["id"] and s.live(accounts, r["account_id"]) == account["id"]
               for r in answered):
            raise Refusal(f"{number} already paid {_owed_words(owed_row)} on {_named(account)}. Take that answer "
                          "back first, then give the new amount.", "pay_link_exists")
    if amount > open_:
        said = canonical(open_, ctx.currency)
        whom = run["number"] if run is not None else _owed_words(owed_row)
        whom = whom[0].upper() + whom[1:]
        if open_ <= 0:
            raise Refusal(f"{whom} has nothing open on {_named(account)}: it is paid.", "pay_over_open",
                          field="amount")
        raise Refusal(f"{whom} has {said} open on {_named(account)}, and "
                      f"{canonical(amount, ctx.currency)} is more. Link {said} or less.", "pay_over_open",
                      field="amount")
    before = s.total(of_entry, accounts, account["id"]) + s.total(answered, accounts, account["id"])
    left = debit - before
    if amount > left:
        said = canonical(left, ctx.currency)
        if left <= 0:
            raise Refusal(f"{number} has nothing left on {_named(account)}: all of it is linked. Name another "
                          "entry.", "pay_over_entry", field="entry")
        raise Refusal(f"{number} has {said} left on {_named(account)}, and {canonical(amount, ctx.currency)} is "
                      f"more. Link {said} or less.", "pay_over_entry", field="amount")
    rest = s.ZERO
    if inp.rest is not None:
        rest = left - amount
        if any(r["kind"] == "over" and s.live(accounts, r["account_id"]) == account["id"] for r in answered):
            raise Refusal(f"{number} already has the answer more than owed on {_named(account)}. Take that answer "
                          "back first.", "pay_link_exists")
        if rest <= 0:
            raise Refusal(f"Nothing of {number} on {_named(account)} is left after this, so no part of it was more "
                          "than owed. Leave out rest.", "pay_no_rest", field="rest")
        if amount and amount < open_:
            whom = run["number"] if run is not None else _owed_words(owed_row)
            raise Refusal(f"{whom[0].upper()}{whom[1:]} still owes {canonical(open_ - amount, ctx.currency)} on "
                          f"{_named(account)} after {canonical(amount, ctx.currency)}, so the rest is not more than "
                          f"owed. Link all that it owes, or leave out rest.", "pay_rest_owed", field="rest")
    return LinkPlan(run, owed_row, entry, account, amount, open_ - amount, debit, before, rest,
                    left - amount - rest)


def _owed_words(owed: dict) -> str:
    return "the opening balance" if owed["voucher_type"] == "opening" else f"the wages of {owed['voucher_id']}"


def _rest_words(plan: LinkPlan, shown: Shown) -> str:
    """The words of the card for a rest that was more than owed."""
    number = plan.entry["voucher_id"]
    words = f"{number} took {shown.amount(plan.debit)} off {_named(plan.account)}."
    if plan.before:
        words += f" {shown.amount(plan.before)} of it has an answer already."
    if plan.amount:
        words += f" {plan.owner} owes {shown.amount(plan.amount)}."
    other = "The other " if plan.before or plan.amount else "All of it, "
    return (words + f" {other}{shown.amount(plan.rest)}: more than owed. It is no cost. The cash report "
            "names it.")


def _open_words(plan: LinkPlan, shown: Shown, currency: str = "") -> str:
    unit = f" {currency}" if currency else ""
    return (f"{shown.amount(plan.left_after)}{unit} of {plan.entry['voucher_id']} on {_named(plan.account)} has no "
            "answer yet. The cash report asks what it paid.")


def _run_named(run: dict) -> str:
    return f"{run['number']} ({run['provider']} run {run['run_id']})"


def preview_link(ctx: Ctx, inp: LinkPayment) -> Preview:
    plan = _plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Link a payment to a pay run" if plan.run is not None else "Say what a wage payment paid")
    if plan.run is not None:
        shown.line("Pay run", _run_named(plan.run))
    elif plan.owed is not None:
        shown.line("Wages owed", plan.owner if plan.owed["voucher_type"] == "opening"
                   else f"booked by hand in {plan.owner}")
    shown.line("Entry", plan.entry["voucher_id"])
    shown.line("Date", plan.entry["posting_date"].isoformat())
    shown.line("Account", _named(plan.account))
    if plan.amount:
        shown.line("Amount", shown.amount(plan.amount, "amount", plan.owner))
        shown.line("Open after", shown.amount(plan.open_after))
    if plan.rest:
        shown.line("More than owed", shown.amount(plan.rest, "amount", plan.entry["voucher_id"]))
        shown.line("Rest", _rest_words(plan, shown))
    elif plan.left_after > 0:
        shown.line("No answer yet", _open_words(plan, shown))
    if plan.run is not None and plan.entry["posting_date"] < plan.run["pay_date"]:
        shown.line("Early payment", f"The entry is dated before the pay date {plan.run['pay_date'].isoformat()}.")
    paid_on = plan.entry["posting_date"]
    if (paid_on.year, paid_on.month) < (ctx.today.year, ctx.today.month):
        shown.line("Cash report", f"The cash report counts this on {paid_on.day} {paid_on:%b %Y}, the day it was "
                                  f"paid, so its report of {paid_on:%B %Y} changes.")
    shown.line("Money", NO_MONEY_WORDS)
    owner = plan.run["id"] if plan.run is not None else (plan.owed["id"] if plan.owed is not None else "")
    return Preview(shown.card(), state_token(owner, plan.entry["id"], plan.account["id"], str(plan.amount),
                                             str(plan.open_after), str(plan.rest), str(plan.left_after)),
                   needs=ApprovalNeeds(amount=plan.amount + plan.rest))


def read_set_link(ctx: Ctx, inp: LinkPayment) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    rows = [("company", ctx.company_id), ("posting", plan.entry["id"]), ("account", plan.account["id"])]
    link, answer = t.pay_run_payment, t.wage_payment
    if plan.run is not None:
        rows.append(("pay_run", plan.run["id"]))
        rows += [("pay_run_payment", r["id"]) for r in s.links(ctx, link.c.run_pk == plan.run["id"])]
    if plan.owed is not None:
        rows.append(("posting", plan.owed["id"]))
        rows += [("wage_payment", r["id"]) for r in s.answers(ctx, answer.c.owed_posting_id == plan.owed["id"])]
    rows += [("pay_run_payment", r["id"]) for r in s.links(ctx, link.c.posting_id == plan.entry["id"])]
    rows += [("wage_payment", r["id"]) for r in s.answers(ctx, answer.c.posting_id == plan.entry["id"])]
    return list(dict.fromkeys(rows))


def _answer(ctx: Ctx, plan: LinkPlan, kind: str, owed_id: str | None, amount: Decimal, key: str) -> None:
    ctx.conn.execute(t.wage_payment.insert().values(
        id=new_id(), company_id=ctx.company_id, posting_id=plan.entry["id"], owed_posting_id=owed_id, kind=kind,
        account_id=plan.account["id"], amount=canonical(amount, ctx.currency), status=s.LINKED, operation_key=key,
        created_at=now()))


def commit_link(ctx: Ctx, inp: LinkPayment, key: str) -> Result:
    ledger.lock_chain(ctx)  # one link or reversal at a time, so the open amounts hold to the commit
    plan = _plan(ctx, inp)
    amount = canonical(plan.amount, ctx.currency)
    entry = plan.entry["voucher_id"]
    shown = Shown(ctx.currency)
    said = shown.amount(plan.amount, "amount", plan.owner) if plan.amount else ""
    texts, data = [], {"entry": entry, "account": plan.account["number"]}
    if plan.run is not None:
        ctx.conn.execute(t.pay_run_payment.insert().values(
            id=new_id(), company_id=ctx.company_id, run_pk=plan.run["id"], posting_id=plan.entry["id"],
            account_id=plan.account["id"], amount=amount, status=s.LINKED, operation_key=key, created_at=now()))
        number = plan.run["number"]
        audit(ctx, "link_pay_run_payment", "pay_run", plan.run["id"],
              detail={"number": number, "entry": entry, "account": plan.account["number"], "amount": amount})
        texts.append(f"Linked {said} {ctx.currency} of {entry} to pay run {number} on {_named(plan.account)}. Open "
                     f"on that account: {shown.amount(plan.open_after)} {ctx.currency}.")
        data.update(run=number, amount=amount, open=canonical(plan.open_after, ctx.currency))
    elif plan.owed is not None:
        kind = "opening" if plan.owed["voucher_type"] == "opening" else "journal"
        _answer(ctx, plan, kind, plan.owed["id"], plan.amount, key)
        words = _owed_words(plan.owed)
        texts.append(f"{entry} paid {said} {ctx.currency} of {words} on {_named(plan.account)}. Still open there: "
                     f"{shown.amount(plan.open_after)} {ctx.currency}.")
        data.update(owed="opening" if kind == "opening" else plan.owed["voucher_id"], amount=amount,
                    open=canonical(plan.open_after, ctx.currency))
    if plan.rest:
        _answer(ctx, plan, "over", None, plan.rest, key)
        other = "The other " if plan.amount or plan.before else "All of it, "
        texts.append(f"{other}{shown.amount(plan.rest, "amount", entry)} {ctx.currency}: more than owed. It is no "
                     "cost. The cash report names it.")
        data["more_than_owed"] = canonical(plan.rest, ctx.currency)
    if plan.left_after > 0:
        texts.append(_open_words(plan, shown, ctx.currency))
        data["no_answer"] = canonical(plan.left_after, ctx.currency)
    if plan.run is None:
        audit(ctx, "link_pay_run_payment", "posting", plan.entry["id"],
              detail={"entry": entry, "account": plan.account["number"], "amount": amount,
                      "more_than_owed": canonical(plan.rest, ctx.currency)})
    return Result(" ".join(texts), data, [x for x in (said,) if x], shown.amounts)


@dataclass
class UnlinkPlan:
    run: dict | None
    entry: dict
    rows: list[dict]
    accounts: dict[str, dict]
    open_after: dict[str, Decimal]  # per account of a taken link to a run or to what was owed
    what: str  # what the taken answers named, in words

    @property
    def amount(self) -> Decimal:
        return sum((to_decimal(r["amount"]) for r in self.rows), s.ZERO)


def _unlink_plan(ctx: Ctx, inp: UnlinkPayment) -> UnlinkPlan:
    if sum(x is not None for x in (inp.run, inp.owed, inp.rest)) != 1:
        raise Refusal("Name the answer to take back: one pay run (run), the opening balance or wages booked by hand "
                      "(owed), or more than owed (rest).", "pay_say_what", field="run")
    entry = _entry(ctx, inp.entry)
    accounts = s.accounts_of(ctx)
    answer = t.wage_payment
    run = None
    if inp.run is not None:
        run = _run_row(ctx, inp.run)
        link = t.pay_run_payment
        rows = s.links(ctx, link.c.run_pk == run["id"], link.c.posting_id == entry["id"])
        what = run["number"]
    elif inp.owed is not None:
        named = inp.owed.strip().upper()
        rows = [r for r in s.answers(ctx, answer.c.posting_id == entry["id"], answer.c.kind != "over")
                if (r["kind"] == "opening") == (named == "OPENING") and (named == "OPENING"
                                                                        or r["owed_number"] == named)]
        what = "the opening balance" if named == "OPENING" else f"the wages of {named}"
    else:
        rows = s.answers(ctx, answer.c.posting_id == entry["id"], answer.c.kind == "over")
        what = "more than owed"
    if inp.account is not None:
        wanted = s.live(accounts, find_account(ctx, inp.account)["id"])
        rows = [r for r in rows if s.live(accounts, r["account_id"]) == wanted]
    if not rows:
        on = f" on {inp.account.strip()}" if inp.account is not None else ""
        raise Refusal(f"{entry['voucher_id']} is not linked to {what}{on}.", "pay_no_link", field="entry")
    taken = {r["id"] for r in rows}
    open_after: dict[str, Decimal] = {}
    if run is not None:
        owed, kept = s.owed_by(ctx, accounts, run["id"]), [r for r in s.paying(ctx, run["id"]) if r["id"] not in taken]
        open_after = {a: owed.get(a, s.ZERO) - s.total(kept, accounts, a)
                      for a in (s.live(accounts, r["account_id"]) for r in rows)}
    elif inp.owed is not None:
        for r in rows:
            a = s.live(accounts, r["account_id"])
            kept = [x for x in s.answered_to(ctx, r["owed_posting_id"]) if x["id"] not in taken]
            open_after[a] = s.owed_on(ctx, accounts, r["owed_posting_id"]).get(a, s.ZERO) - s.total(kept, accounts, a)
    return UnlinkPlan(run, entry, rows, accounts, open_after, what)


def preview_unlink(ctx: Ctx, inp: UnlinkPayment) -> Preview:
    plan = _unlink_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Take back the link of a payment")
    if plan.run is not None:
        shown.line("Pay run", _run_named(plan.run))
    else:
        shown.line("Answer", plan.what[0].upper() + plan.what[1:])
    shown.line("Entry", plan.entry["voucher_id"])
    shown.line("Date", plan.entry["posting_date"].isoformat())
    for row in plan.rows:
        account = plan.accounts[s.live(plan.accounts, row["account_id"])]
        shown.line("Account", _named(account))
        shown.line("Amount", shown.amount(to_decimal(row["amount"])))
        if account["id"] in plan.open_after:
            shown.line("Open after", shown.amount(plan.open_after[account["id"]]))
    shown.line("Total taken back", shown.amount(plan.amount, "amount", plan.run["number"] if plan.run else None))
    shown.line("Money", NO_MONEY_WORDS)
    owner = plan.run["id"] if plan.run is not None else plan.what
    return Preview(shown.card(), state_token(owner, plan.entry["id"],
                                             *[f"{r['id']} {r['amount']}" for r in plan.rows]),
                   needs=ApprovalNeeds(amount=plan.amount))


def read_set_unlink(ctx: Ctx, inp: UnlinkPayment) -> list[tuple[str, str]]:
    plan = _unlink_plan(ctx, inp)
    table = "pay_run_payment" if plan.run is not None else "wage_payment"
    head = [("company", ctx.company_id)] + ([("pay_run", plan.run["id"])] if plan.run is not None else [])
    return head + [("posting", plan.entry["id"])] + [(table, r["id"]) for r in plan.rows]


def commit_unlink(ctx: Ctx, inp: UnlinkPayment, key: str) -> Result:
    ledger.lock_chain(ctx)
    plan = _unlink_plan(ctx, inp)
    ids = [r["id"] for r in plan.rows]
    if plan.run is not None:
        ctx.conn.execute(t.pay_run_payment.update().where(
            t.pay_run_payment.c.company_id == ctx.company_id, t.pay_run_payment.c.id.in_(ids)).values(
            status=s.TAKEN_BACK))
    else:
        ctx.conn.execute(t.wage_payment.update().where(
            t.wage_payment.c.company_id == ctx.company_id, t.wage_payment.c.id.in_(ids)).values(
            status=s.TAKEN_BACK))
    entry = plan.entry["voucher_id"]
    amount = canonical(plan.amount, ctx.currency)
    shown = Shown(ctx.currency)
    if plan.run is not None:
        number = plan.run["number"]
        audit(ctx, "unlink_pay_run_payment", "pay_run", plan.run["id"],
              detail={"number": number, "entry": entry, "amount": amount})
        said = shown.amount(plan.amount, "amount", number)
        return Result(f"Took back the link of {entry} to pay run {number}: {said} {ctx.currency}.",
                      {"run": number, "entry": entry, "amount": amount}, [said], shown.amounts)
    audit(ctx, "unlink_pay_run_payment", "posting", plan.entry["id"],
          detail={"answer": plan.what, "entry": entry, "amount": amount})
    said = shown.amount(plan.amount, "amount", entry)
    return Result(f"Took back the answer of {entry}, {plan.what}: {said} {ctx.currency}. The cash report asks again "
                  "what it paid.", {"answer": plan.what, "entry": entry, "amount": amount}, [said], shown.amounts)


CONTRACTS = [
    WriteContract("link_pay_run_payment", "payroll_import", "write",
                  "Say what a posted entry paid on one liability account: a pay run and an amount, the opening "
                  "balance or wages booked by hand (owed), and whether the rest was more than owed (rest).",
                  LinkPayment, preview=preview_link, commit=commit_link, read_set=read_set_link,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="link_pay_run_payment"),
                  moves_money=False, policy_class="ask", amounts=("amount",),
                  no_date_reason={"en": "A link takes the date of the entry that paid."}),
    WriteContract("unlink_pay_run_payment", "payroll_import", "write",
                  "Take back the link of an entry to a pay run, or another answer of what it paid.",
                  UnlinkPayment, preview=preview_unlink, commit=commit_unlink, read_set=read_set_unlink,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="unlink_pay_run_payment"),
                  moves_money=False, policy_class="ask", amounts=("amount",),
                  no_date_reason={"en": "Taking a link back posts nothing."}),
]
