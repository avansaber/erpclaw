"""Link a posted entry to the pay run it pays, and take such a link back. Nothing posts and no money moves."""
from __future__ import annotations

from dataclasses import dataclass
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


class LinkPayment(Input):
    run: str = Field(min_length=1, max_length=60, description="Pay run number, e.g. PR-2026-00001.")
    entry: str = Field(min_length=1, max_length=30, description=(
        "The posted journal entry that paid, e.g. JE-2026-00004; an entry made from a bank line has one too."))
    account: str = Field(min_length=1, max_length=200, description=(
        "The liability account of the run that the entry paid, by number or name."))
    amount: str = Field(min_length=1, max_length=30, description="The amount paid, as exact text.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A link takes the date of the entry that paid, so it takes no date."""
        return True


class UnlinkPayment(Input):
    run: str = Field(min_length=1, max_length=60, description="Pay run number, e.g. PR-2026-00001.")
    entry: str = Field(min_length=1, max_length=30, description="The linked journal entry's number.")
    account: str | None = Field(default=None, min_length=1, max_length=200, description=(
        "Only the link on this account. Left out: every link of the entry to the run."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Taking a link back posts nothing, so it takes no date."""
        return True


@dataclass
class LinkPlan:
    run: dict
    entry: dict
    account: dict
    amount: Decimal
    open_after: Decimal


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


def _plan(ctx: Ctx, inp: LinkPayment) -> LinkPlan:
    run = _run_row(ctx, inp.run)
    if run["status"] == "reversed":
        raise Refusal(f"{run['number']} is reversed, so nothing is linked to it. Link the payment to the run "
                      "that replaced it.", "pay_run_reversed")
    entry = _entry(ctx, inp.entry)
    number = entry["voucher_id"]
    if s.is_reversed(ctx, entry["id"]):
        raise Refusal(f"{number} is reversed, so it pays nothing. Link the entry that replaced it.",
                      "pay_entry_reversed")
    accounts = s.accounts_of(ctx)
    account = accounts[s.live(accounts, find_account(ctx, inp.account)["id"])]
    owed = s.owed_by(ctx, accounts, run["id"])
    if account["id"] not in owed:
        names = ", ".join(accounts[a]["number"] for a in owed)
        way = f"Name one of its accounts: {names}." if owed else "It owes nothing on a liability account."
        raise Refusal(f"{run['number']} owes nothing on {_named(account)}. {way}", "pay_run_account",
                      field="account")
    amount = _paid_amount(ctx, inp.amount)
    of_entry = s.links(ctx, t.pay_run_payment.c.posting_id == entry["id"])
    if any(r["run_pk"] == run["id"] and s.live(accounts, r["account_id"]) == account["id"] for r in of_entry):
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
    open_ = owed[account["id"]] - s.total(s.paying(ctx, run["id"]), accounts, account["id"])
    if amount > open_:
        said = canonical(open_, ctx.currency)
        if open_ <= 0:
            raise Refusal(f"{run['number']} has nothing open on {_named(account)}: it is paid.", "pay_over_open",
                          field="amount")
        raise Refusal(f"{run['number']} has {said} open on {_named(account)}, and "
                      f"{canonical(amount, ctx.currency)} is more. Link {said} or less.", "pay_over_open",
                      field="amount")
    left = debit - s.total(of_entry, accounts, account["id"])
    if amount > left:
        said = canonical(left, ctx.currency)
        if left <= 0:
            raise Refusal(f"{number} has nothing left on {_named(account)}: all of it is linked. Name another "
                          "entry.", "pay_over_entry", field="entry")
        raise Refusal(f"{number} has {said} left on {_named(account)}, and {canonical(amount, ctx.currency)} is "
                      f"more. Link {said} or less.", "pay_over_entry", field="amount")
    return LinkPlan(run, entry, account, amount, open_ - amount)


def _run_named(run: dict) -> str:
    return f"{run['number']} ({run['provider']} run {run['run_id']})"


def preview_link(ctx: Ctx, inp: LinkPayment) -> Preview:
    plan = _plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Link a payment to a pay run")
    shown.line("Pay run", _run_named(plan.run))
    shown.line("Entry", plan.entry["voucher_id"])
    shown.line("Date", plan.entry["posting_date"].isoformat())
    shown.line("Account", _named(plan.account))
    shown.line("Amount", shown.amount(plan.amount, "amount", plan.run["number"]))
    shown.line("Open after", shown.amount(plan.open_after))
    if plan.entry["posting_date"] < plan.run["pay_date"]:
        shown.line("Early payment", f"The entry is dated before the pay date {plan.run['pay_date'].isoformat()}.")
    shown.line("Money", NO_MONEY_WORDS)
    return Preview(shown.card(), state_token(plan.run["id"], plan.entry["id"], plan.account["id"],
                                             str(plan.amount), str(plan.open_after)),
                   needs=ApprovalNeeds(amount=plan.amount))


def read_set_link(ctx: Ctx, inp: LinkPayment) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    rows = [("company", ctx.company_id), ("pay_run", plan.run["id"]), ("posting", plan.entry["id"]),
            ("account", plan.account["id"])]
    link = t.pay_run_payment
    return rows + [("pay_run_payment", r["id"]) for r in s.links(
        ctx, (link.c.run_pk == plan.run["id"]) | (link.c.posting_id == plan.entry["id"]))]


def commit_link(ctx: Ctx, inp: LinkPayment, key: str) -> Result:
    ledger.lock_chain(ctx)  # one link or reversal at a time, so the open amounts hold to the commit
    plan = _plan(ctx, inp)
    link_id = new_id()
    amount = canonical(plan.amount, ctx.currency)
    ctx.conn.execute(t.pay_run_payment.insert().values(
        id=link_id, company_id=ctx.company_id, run_pk=plan.run["id"], posting_id=plan.entry["id"],
        account_id=plan.account["id"], amount=amount, status=s.LINKED, operation_key=key, created_at=now()))
    number, entry = plan.run["number"], plan.entry["voucher_id"]
    audit(ctx, "link_pay_run_payment", "pay_run", plan.run["id"],
          detail={"number": number, "entry": entry, "account": plan.account["number"], "amount": amount})
    shown = Shown(ctx.currency)
    said = shown.amount(plan.amount, "amount", number)
    return Result(f"Linked {said} {ctx.currency} of {entry} to pay run {number} on {_named(plan.account)}. Open "
                  f"on that account: {shown.amount(plan.open_after)} {ctx.currency}.",
                  {"run": number, "entry": entry, "account": plan.account["number"], "amount": amount,
                   "open": canonical(plan.open_after, ctx.currency)}, [said], shown.amounts)


@dataclass
class UnlinkPlan:
    run: dict
    entry: dict
    rows: list[dict]
    accounts: dict[str, dict]
    open_after: dict[str, Decimal]  # per account of a taken link

    @property
    def amount(self) -> Decimal:
        return sum((to_decimal(r["amount"]) for r in self.rows), s.ZERO)


def _unlink_plan(ctx: Ctx, inp: UnlinkPayment) -> UnlinkPlan:
    run = _run_row(ctx, inp.run)
    entry = _entry(ctx, inp.entry)
    accounts = s.accounts_of(ctx)
    link = t.pay_run_payment
    rows = s.links(ctx, link.c.run_pk == run["id"], link.c.posting_id == entry["id"])
    if inp.account is not None:
        wanted = s.live(accounts, find_account(ctx, inp.account)["id"])
        rows = [r for r in rows if s.live(accounts, r["account_id"]) == wanted]
    if not rows:
        on = f" on {inp.account.strip()}" if inp.account is not None else ""
        raise Refusal(f"{entry['voucher_id']} is not linked to {run['number']}{on}.", "pay_no_link", field="entry")
    owed, paying = s.owed_by(ctx, accounts, run["id"]), s.paying(ctx, run["id"])
    taken = {r["id"] for r in rows}
    kept = [r for r in paying if r["id"] not in taken]
    open_after = {a: owed.get(a, s.ZERO) - s.total(kept, accounts, a)
                  for a in (s.live(accounts, r["account_id"]) for r in rows)}
    return UnlinkPlan(run, entry, rows, accounts, open_after)


def preview_unlink(ctx: Ctx, inp: UnlinkPayment) -> Preview:
    plan = _unlink_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Take back the link of a payment")
    shown.line("Pay run", _run_named(plan.run))
    shown.line("Entry", plan.entry["voucher_id"])
    shown.line("Date", plan.entry["posting_date"].isoformat())
    for row in plan.rows:
        account = plan.accounts[s.live(plan.accounts, row["account_id"])]
        shown.line("Account", _named(account))
        shown.line("Amount", shown.amount(to_decimal(row["amount"])))
        shown.line("Open after", shown.amount(plan.open_after[account["id"]]))
    shown.line("Total taken back", shown.amount(plan.amount, "amount", plan.run["number"]))
    shown.line("Money", NO_MONEY_WORDS)
    return Preview(shown.card(), state_token(plan.run["id"], plan.entry["id"],
                                             *[f"{r['id']} {r['amount']}" for r in plan.rows]),
                   needs=ApprovalNeeds(amount=plan.amount))


def read_set_unlink(ctx: Ctx, inp: UnlinkPayment) -> list[tuple[str, str]]:
    plan = _unlink_plan(ctx, inp)
    return ([("company", ctx.company_id), ("pay_run", plan.run["id"]), ("posting", plan.entry["id"])]
            + [("pay_run_payment", r["id"]) for r in plan.rows])


def commit_unlink(ctx: Ctx, inp: UnlinkPayment, key: str) -> Result:
    ledger.lock_chain(ctx)
    plan = _unlink_plan(ctx, inp)
    link = t.pay_run_payment
    ctx.conn.execute(link.update().where(
        link.c.company_id == ctx.company_id, link.c.id.in_([r["id"] for r in plan.rows])).values(
        status=s.TAKEN_BACK))
    number, entry = plan.run["number"], plan.entry["voucher_id"]
    amount = canonical(plan.amount, ctx.currency)
    audit(ctx, "unlink_pay_run_payment", "pay_run", plan.run["id"],
          detail={"number": number, "entry": entry, "amount": amount})
    shown = Shown(ctx.currency)
    said = shown.amount(plan.amount, "amount", number)
    return Result(f"Took back the link of {entry} to pay run {number}: {said} {ctx.currency}.",
                  {"run": number, "entry": entry, "amount": amount}, [said], shown.amounts)


CONTRACTS = [
    WriteContract("link_pay_run_payment", "payroll_import", "write",
                  "Link a posted entry to the pay run it pays, for one liability account and an amount.",
                  LinkPayment, preview=preview_link, commit=commit_link, read_set=read_set_link,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="link_pay_run_payment"),
                  moves_money=False, policy_class="ask", amounts=("amount",),
                  no_date_reason={"en": "A link takes the date of the entry that paid."}),
    WriteContract("unlink_pay_run_payment", "payroll_import", "write",
                  "Take back the link of an entry to a pay run.",
                  UnlinkPayment, preview=preview_unlink, commit=commit_unlink, read_set=read_set_unlink,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="unlink_pay_run_payment"),
                  moves_money=False, policy_class="ask", amounts=("amount",),
                  no_date_reason={"en": "Taking a link back posts nothing."}),
]
