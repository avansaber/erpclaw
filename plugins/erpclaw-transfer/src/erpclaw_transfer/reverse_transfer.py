"""Undo a transfer by its number: the exact mirror of its posting.

The transfer is the `transfer` posting whose voucher id is its number: one the owner recorded, or one another app
made through the transfer service (a transfer from a bank line, a payout). The mirror swaps every debit and
credit, dated today unless the owner said a date, never before the transfer; the ledger refuses a second undo.

While a move journal has taken a line of the transfer to another account, the undo is refused, naming that
journal: the mirror would put the line back on its old account while the moved amount stays on the new one, so
the old account would go below zero by it.

A transfer paired with a bank line leaves that line in the same commit when the month is open: the line is open
again with its rest. A closed statement stays closed, and the undo waits on the list of the next card. A payout the payments plugin posted as this transfer reads undone
from the same commit.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.plugins import call_service, manifest_of

from .transfer import VOUCHER_TYPE

NAME = "reverse_transfer"
CALLER = "transfer"
BANK_WORDS = ("If a bank line is paired with it: in an open month that line is open again. A closed statement "
              "stays closed, and this undo waits on the list.")


class ReverseTransfer(Input):
    transfer: str = Field(min_length=1, max_length=30,
                          description="The transfer number the owner named, e.g. TR-2026-00001.")
    date: dt.date | None = Field(default=None, description="The reversal date, only if the owner said one (ISO).")


@dataclass
class UndoPlan:
    number: str
    original: dict
    mirror: list[ledger.Line]
    when: dt.date
    accounts: dict[str, dict]


def _reversal_of(ctx: Ctx, voucher_type: str, voucher_id: str) -> str | None:
    """The id of the reversal of the voucher's posting, or None while it stands."""
    p = m.posting
    original = ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
        p.c.voucher_id == voucher_id)).scalar()
    return None if original is None else ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.reverses_posting_id == original)).scalar()


def _check_moves(ctx: Ctx, label: str, posting_id: str) -> None:
    """Refuse while a move journal that still stands took a line of the posting to another account."""
    try:
        moved = call_service(ctx, CALLER, "transactions.move_journals", {"posting_id": posting_id})["journals"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    standing = [n for n in moved if _reversal_of(ctx, "journal", n) is None]
    if standing:
        raise Refusal(f"A line of {label} was moved to another account by journal {', '.join(standing)}. Reverse "
                      f"{standing[0]} first, then undo {label}.", "moved_by_journal", options=standing)


def _plan(ctx: Ctx, inp: ReverseTransfer) -> UndoPlan:
    number = inp.transfer.strip().upper()
    original = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER_TYPE,
        m.posting.c.voucher_id == number)).mappings().first()
    if original is None:
        raise Refusal(f"I can't find transfer '{inp.transfer}'.", "transfer_unknown", field="transfer")
    original = dict(original)
    when = inp.date or ctx.today
    if when > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date", field="date")
    if _reversal_of(ctx, VOUCHER_TYPE, number) is not None:
        raise Refusal(f"{number} is already reversed.", "already_reversed")
    _check_moves(ctx, number, original["id"])
    mirror = ledger.check_reverse(ctx, original["id"], when)
    ids = sorted({ln.account_id for ln in mirror})
    accounts = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(ids))).mappings()}
    return UndoPlan(number, original, mirror, when, accounts)


def preview_reverse_transfer(ctx: Ctx, inp: ReverseTransfer) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Undo a transfer")
    sh.line("Transfer", plan.number)
    sh.line("Dated", f"{plan.original['posting_date']:%d %b %Y}")
    total = sum((ln.debit for ln in plan.mirror), ledger.ZERO)
    sh.line("Amount", f"{sh.amount(total)} {ctx.currency}")
    sh.line("Reversal date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    if manifest_of("bank") is not None:
        sh.line("Bank line", BANK_WORDS)
    for ln in plan.mirror:
        acc = plan.accounts[ln.account_id]
        side, value = ("debit", ln.debit) if ln.debit > 0 else ("credit", ln.credit)
        sh.book(f"{acc['number']} {acc['name']}: {side} {sh.amount(value)} {ln.currency or ctx.currency}")
    sh.book(f"The original entries stay; reversing entries are added on {plan.when:%d %b %Y}.")
    lines = json.dumps([[ln.account_id, str(ln.debit), str(ln.credit)] for ln in plan.mirror])
    # the approval amount: the reversed transfer's total in the books currency
    books = sum((ln.functional_debit if ln.functional_debit is not None else ln.debit
                 for ln in plan.mirror), ledger.ZERO)
    return Preview(sh.card(), state_token(NAME, plan.original["id"], plan.when, lines),
                   needs=ApprovalNeeds(amount=books))


def read_set_reverse_transfer(ctx: Ctx, inp: ReverseTransfer) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return ([("company", ctx.company_id), ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
             ("posting", plan.original["id"])] + [("account", a) for a in sorted(plan.accounts)])


def _unlink_bank_line(ctx: Ctx, number: str) -> None:
    """The reversed transfer leaves every bank line link, in the approved commit. A host without the bank plugin
    skips this (no bank links); books with the bank plugin off have none to remove."""
    from erpclaw_core.approvals import committing

    if manifest_of("bank") is None or committing(ctx) is None:
        return
    try:
        call_service(ctx, CALLER, "bank.unlink_voucher",
                     {"voucher_type": VOUCHER_TYPE, "voucher_id": number, "number": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise


def _undo_provider_rows(ctx: Ctx, number: str) -> None:
    """A payout the results card posted as this transfer reads undone, in the approved commit. A host without the
    payments plugin skips this; books with it off have no such row."""
    from erpclaw_core.approvals import committing

    if manifest_of("payments") is None or committing(ctx) is None:
        return
    try:
        call_service(ctx, CALLER, "payments.document_undone", {"voucher_type": VOUCHER_TYPE, "number": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise


def _result(ctx: Ctx, number: str, total, when: dt.date) -> Result:
    sh = Shown(ctx.currency)
    shown = f"{sh.amount(total, 'amount', number)} {ctx.currency}"
    return Result(f"Undid transfer {number} ({shown}), reversed on {when:%d %b %Y}; the original entries are kept.",
                  {"number": number, "amount": format(total, "f")}, [shown], sh.amounts)


def commit_reverse_transfer(ctx: Ctx, inp: ReverseTransfer, key: str) -> Result:
    plan = _plan(ctx, inp)
    ledger.lock_chain(ctx)
    posted = ledger.reverse(ctx, plan.original["id"], plan.when)
    _unlink_bank_line(ctx, plan.number)
    _undo_provider_rows(ctx, plan.number)
    total = sum((ln.debit for ln in plan.mirror), ledger.ZERO)
    audit(ctx, NAME, VOUCHER_TYPE, plan.original["id"],
          detail={"number": plan.number, "amount": format(total, "f"), "posting_id": posted.posting_id})
    return _result(ctx, plan.number, total, plan.when)


def reverse_transfer_by_key(ctx: Ctx, key: str) -> Result | None:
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
    "Undo a transfer by its number: the exact mirror of its posting, dated today unless the owner said a date.",
    ReverseTransfer, preview=preview_reverse_transfer, commit=commit_reverse_transfer,
    find_by_operation_key=reverse_transfer_by_key, read_set=read_set_reverse_transfer,
    amounts=("amount",), moves_money=True, policy_class="ask")
