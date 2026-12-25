"""Undo a journal entry by its number: the exact mirror of its posting.

The entry is the `journal` posting whose voucher id is its number: one the owner booked, one another app made
through the entry service (an expense from a bank line), or a move of one line to another account. The mirror
swaps every debit and credit, dated today unless the owner said a date, never before the original; the ledger
refuses a second undo and the undo of an undo.

While a move journal has taken a line of the entry to another account, the undo is refused, naming that journal:
the mirror would put the line back on its old account while the moved amount stays on the new one, so the old
account would go below zero by it. Undoing the move journal first lifts the refusal.

While a freight that still stands uses a bill whose line the entry moved, the undo is refused, naming the freight:
the freight took the line's amount off the account the line is on now. Undoing the freight first lifts the
refusal.

While a disposal of an asset still stands that counts a line of the entry as the proceeds of the sale, or whose
asset's cost the entry is, the undo is refused, naming the asset. Reversing the disposal first lifts the refusal.

While an answer of a wage payment names the entry as the wages it paid (wages booked by hand), the undo is refused,
naming the payment. Taking that answer back first lifts the refusal. An entry that paid a pay run or other wages can
be undone: its answer ends with the undo, and the card says what is owed again from that day.

An entry paired with a bank line leaves that line in the same commit when the month is open: the line is open
again with its rest. A closed statement stays closed, and the undo waits on the list of the next card.

The card and the result give the books' figures. An entry in another currency (a move of a foreign line) shows
each figure in its own money with the books' figure after it, "800.00 EUR (868.00 USD)"; only the books' figure
is a figure of the card.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import document_numbers, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import fmt
from erpclaw_core.plugins import call_service, manifest_of

NAME = "reverse_journal"
CALLER = "journal"
VOUCHER = "journal"
BANK_WORDS = ("If a bank line is paired with it: in an open month that line is open again. A closed statement "
              "stays closed, and this undo waits on the list.")


class ReverseJournal(Input):
    journal: str = Field(min_length=1, max_length=30,
                         description="The journal entry number the owner named, e.g. JE-2026-00001.")
    date: dt.date | None = Field(default=None, description="The reversal date, only if the owner said one (ISO).")


@dataclass
class UndoPlan:
    number: str
    original: dict
    mirror: list[ledger.Line]
    when: dt.date
    accounts: dict[str, dict]
    paid: list[dict] = field(default_factory=list)  # what the entry paid of wages, by its standing answers


def _reversal_of(ctx: Ctx, voucher_type: str, voucher_id: str) -> str | None:
    """The id of the reversal of the voucher's posting, or None while it stands."""
    p = m.posting
    original = ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
        p.c.voucher_id == voucher_id)).scalar()
    return None if original is None else ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.reverses_posting_id == original)).scalar()


def check_moves(ctx: Ctx, caller: str, label: str, posting_id: str) -> None:
    """Refuse while a move journal that still stands took a line of the posting to another account."""
    try:
        moved = call_service(ctx, caller, "transactions.move_journals", {"posting_id": posting_id})["journals"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    standing = [n for n in moved if _reversal_of(ctx, VOUCHER, n) is None]
    if standing:
        raise Refusal(f"A line of {label} was moved to another account by journal {', '.join(standing)}. Reverse "
                      f"{standing[0]} first, then undo {label}.", "moved_by_journal", options=standing)


MOVED_LINE = 2  # the line of a move journal that holds the moved amount on the new account


def check_freights(ctx: Ctx, number: str, posting_id: str) -> None:
    """Refuse while a live freight uses the bill whose line the journal moved (straight, or by an earlier move):
    the freight took that line's amount off the account the line is on now, so the line stays there until the
    freight is undone. No refusal when the transactions or the stock app is off in these books."""
    try:
        chain = call_service(ctx, CALLER, "transactions.line_chain",
                             {"posting_id": posting_id, "line": MOVED_LINE})["lines"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    if not chain or chain[0]["posting_id"] == posting_id:
        return  # not a move of a line
    source = ctx.conn.execute(select(m.posting.c.voucher_type, m.posting.c.voucher_id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.id == chain[0]["posting_id"])).one()
    if source.voucher_type != "supplier_bill":
        return
    key = (source.voucher_type, source.voucher_id)
    bill = document_numbers.numbers_for(ctx, CALLER, {key}).get(key, source.voucher_id)
    try:
        freights = call_service(ctx, CALLER, "stock.landed_costs_of_bill", {"bill": bill})["numbers"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    if not freights:
        return
    names = ", ".join(freights)
    raise Refusal(f"{names} {'uses' if len(freights) == 1 else 'use'} the freight of {bill}, so {number}, which "
                  f"moved a line of it, cannot be undone. Undo {names} first, then undo {number}.",
                  "held_by_freight", freights=freights)


def check_disposals(ctx: Ctx, number: str, posting_id: str) -> None:
    """Refuse while a disposal that still stands counts the entry: a line of it as the proceeds of a sale, or the
    entry as the asset's cost. The mirror would take that figure away a second time. No refusal when the fixed
    assets app is off in these books."""
    try:
        held = call_service(ctx, CALLER, "fixed_assets.disposals_of_posting", {"posting_id": posting_id})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    assets = held["proceeds"] or held["cost"]
    if not assets:
        return
    names = ", ".join(assets)
    one = len(assets) == 1
    named = f"asset {names}" if one else f"assets {names}"
    why = (f"is counted as the proceeds of the sale of {named}" if held["proceeds"]
           else f"is the cost of {named}, which {'is' if one else 'are'} disposed of")
    raise Refusal(f"{number} {why}, so it cannot be undone. Reverse the {'disposal' if one else 'disposals'} of "
                  f"{names} first, then undo the journal.", "held_by_disposal")


def check_pay_links(ctx: Ctx, number: str, posting_id: str) -> list[dict]:
    """Refuse while an answer of a wage payment names the entry as the wages it paid: that payment would read as
    paying wages that are gone. Else give what the entry paid of wages by its standing answers, for the card: the
    answer ends with the undo, so that is owed again from its day. No refusal and nothing to say when the payroll
    import app is off in these books."""
    try:
        found = call_service(ctx, CALLER, "payroll_import.links_of_posting", {"posting_id": posting_id})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return []
    payments = found["owed_by"]
    if payments:
        names = ", ".join(payments)
        one = len(payments) == 1
        raise Refusal(f"{number} booked wages that {names} {'pays' if one else 'pay'}, so it cannot be undone. Take "
                      f"back the {'answer' if one else 'answers'} of {names} that {'names' if one else 'name'} "
                      f"{number} first, then undo the journal.", "held_by_pay_run")
    return found["paid"]


def _pay_lines(number: str, paid: list[dict], when: dt.date, sh: Shown) -> None:
    """One "Wages" line for each run or other wages the entry paid: from the day of the undo it is owed again. Each
    line is added right after its figure, so the card ties each figure to its own line."""
    owed: dict[tuple[str, str], Decimal] = {}
    for part in paid:
        owed[part["kind"], part["owed"]] = owed.get((part["kind"], part["owed"]), Decimal(0)) + Decimal(
            part["amount"])
    day = f"{when.day} {when:%b %Y}"
    for (kind, name), amount in owed.items():
        figure = sh.amount(amount)
        if kind == "run":
            words = f"{number} paid {name}. From {day} this pay run owes {figure} again."
        elif kind == "opening":
            words = f"{number} paid wages of the opening balance. From {day} they are owed {figure} again."
        elif kind == "journal":
            words = f"{number} paid the wages of {name}. From {day} they are owed {figure} again."
        else:
            words = f"{number} paid {figure} more than was owed. From {day} the cash report no longer names it."
        sh.line("Wages", words)


def _plan(ctx: Ctx, inp: ReverseJournal) -> UndoPlan:
    number = inp.journal.strip().upper()
    original = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
        m.posting.c.voucher_id == number)).mappings().first()
    if original is None:
        raise Refusal(f"I can't find journal entry '{inp.journal}'.", "journal_unknown", field="journal")
    original = dict(original)
    when = inp.date or ctx.today
    if when > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date", field="date")
    if _reversal_of(ctx, VOUCHER, number) is not None:
        raise Refusal(f"{number} is already reversed.", "already_reversed")
    check_moves(ctx, CALLER, number, original["id"])
    check_freights(ctx, number, original["id"])
    check_disposals(ctx, number, original["id"])
    paid = check_pay_links(ctx, number, original["id"])
    mirror = ledger.check_reverse(ctx, original["id"], when)
    ids = sorted({ln.account_id for ln in mirror})
    accounts = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(ids))).mappings()}
    return UndoPlan(number, original, mirror, when, accounts, paid)


def _side(ln: ledger.Line) -> tuple[str, Decimal, Decimal]:
    """The line's side, its figure in its own money and its figure in the books' money."""
    if ln.debit > 0:
        return "debit", ln.debit, ln.functional_debit
    return "credit", ln.credit, ln.functional_credit


def _total(ctx: Ctx, plan: UndoPlan) -> tuple[Decimal, str, Decimal]:
    """The entry's figure in the books' money, and its currency and figure in it: the one currency every line is
    in, else the books' own."""
    books = sum((ln.functional_debit for ln in plan.mirror), ledger.ZERO)
    currencies = {ln.currency or ctx.currency for ln in plan.mirror}
    if len(currencies) != 1 or ctx.currency in currencies:
        return books, ctx.currency, books
    return books, currencies.pop(), sum((ln.debit for ln in plan.mirror), ledger.ZERO)


def _figure(sh: Shown, ctx: Ctx, books: Decimal, currency: str, own: Decimal,
            what: str | None = None, of: str | None = None) -> str:
    """A figure in the books' money; in another currency, its own figure first: "800.00 EUR (868.00 USD)".
    Only the books' figure is recorded: the card's and the result's figures are in the books' money."""
    shown = f"{sh.amount(books, what, of)} {ctx.currency}"
    return shown if currency == ctx.currency else f"{fmt(own, currency)} {currency} ({shown})"


def preview_reverse_journal(ctx: Ctx, inp: ReverseJournal) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Undo a journal entry")
    sh.line("Journal", plan.number)
    sh.line("Dated", f"{plan.original['posting_date']:%d %b %Y}")
    if plan.original["memo"]:
        sh.line("Memo", plan.original["memo"])
    sh.line("Reversal date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    sh.line("Amount", _figure(sh, ctx, *_total(ctx, plan)))
    if manifest_of("bank") is not None:
        sh.line("Bank line", BANK_WORDS)
    _pay_lines(plan.number, plan.paid, plan.when, sh)
    for ln in plan.mirror:
        acc = plan.accounts[ln.account_id]
        side, own, books = _side(ln)
        sh.book(f"{acc['number']} {acc['name']}: {side} {_figure(sh, ctx, books, ln.currency or ctx.currency, own)}")
    sh.book(f"The original entries stay; reversing entries are added on {plan.when:%d %b %Y}.")
    lines = json.dumps([[ln.account_id, str(ln.debit), str(ln.credit)] for ln in plan.mirror]
                       + [[x["kind"], x["owed"], x["account"], x["amount"]] for x in plan.paid])
    # the approval amount: the reversed entry's total in the books currency
    return Preview(sh.card(), state_token(NAME, plan.original["id"], plan.when, lines),
                   needs=ApprovalNeeds(amount=_total(ctx, plan)[0]))


def read_set_reverse_journal(ctx: Ctx, inp: ReverseJournal) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return ([("company", ctx.company_id), ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
             ("posting", plan.original["id"])] + [("account", a) for a in sorted(plan.accounts)])


def unlink_bank_line(ctx: Ctx, caller: str, voucher_type: str, voucher_id: str, number: str) -> None:
    """The reversed voucher leaves every bank line link, in the approved commit. A host without the bank plugin
    skips this (no bank links); books with the bank plugin off have none to remove."""
    from erpclaw_core.approvals import committing

    if manifest_of("bank") is None or committing(ctx) is None:
        return
    try:
        call_service(ctx, caller, "bank.unlink_voucher",
                     {"voucher_type": voucher_type, "voucher_id": voucher_id, "number": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise


def _result(ctx: Ctx, number: str, books: Decimal, currency: str, own: Decimal, when: dt.date) -> Result:
    sh = Shown(ctx.currency)
    shown = _figure(sh, ctx, books, currency, own, "amount", number)
    data = {"number": number, "amount": format(books, "f")}
    undid = f"Undid journal {number} ({shown})"
    if currency != ctx.currency:  # the figure has its own brackets
        data.update(transaction_currency=currency, transaction_amount=format(own, "f"))
        undid = f"Undid journal {number}: {shown}"
    return Result(f"{undid}, reversed on {when:%d %b %Y}; the original entries are kept.",
                  data, [shown], sh.amounts)


def commit_reverse_journal(ctx: Ctx, inp: ReverseJournal, key: str) -> Result:
    ledger.lock_chain(ctx)  # before the plan's checks, so no link can be made between them and the reversal
    plan = _plan(ctx, inp)
    posted = ledger.reverse(ctx, plan.original["id"], plan.when)
    unlink_bank_line(ctx, CALLER, VOUCHER, plan.number, plan.number)
    books, currency, own = _total(ctx, plan)
    audit(ctx, NAME, "posting", plan.original["id"],
          detail={"number": plan.number, "amount": format(books, "f"), "posting_id": posted.posting_id})
    return _result(ctx, plan.number, books, currency, own, plan.when)


def reverse_journal_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed undo by its operation key, from its outcome row (the reversal posting carries no key)."""
    o = m.operation_outcome
    row = ctx.conn.execute(select(o.c.result_json).where(
        o.c.key == key, o.c.company_id == ctx.company_id, o.c.status == "committed")).scalar()
    if row is None:
        return None
    r = json.loads(row)
    return Result(r.get("text") or "", r.get("data") or {})


CONTRACT = WriteContract(
    NAME, CALLER, "write",
    "Undo a journal entry by its number: the exact mirror of every line, dated today unless the owner said a date.",
    ReverseJournal, preview=preview_reverse_journal, commit=commit_reverse_journal,
    find_by_operation_key=reverse_journal_by_key, read_set=read_set_reverse_journal,
    amounts=("amount",), moves_money=True, policy_class="ask")
