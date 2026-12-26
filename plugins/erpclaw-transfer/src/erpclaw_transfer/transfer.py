"""Move money between two bank or cash accounts of one company.

A transfer is a typed two-line journal (voucher type ``transfer``), numbered
``TR-{year}-{seq}``: line 1 debits the destination, line 2 credits the source.
Both sides are bank-role leaves of this company. Home currency only.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import MoneyError, to_amount, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.previews import require_bank_or_clearing

NAME = "record_transfer"
VOUCHER_TYPE = "transfer"


class RecordTransfer(Input):
    source: str = Field(min_length=1, max_length=200,
                        description=(
                            "The bank or cash account the money leaves, as the owner named it: "
                            "its name in the owner's words (e.g. bank, cash), or its number if "
                            "the owner said one. Never send the number and the name together."))
    destination: str = Field(min_length=1, max_length=200,
                             description=(
                                 "The bank or cash account the money goes to, as the owner named it: "
                                 "its name in the owner's words (e.g. bank, cash), or its number if "
                                 "the owner said one. Never send the number and the name together."))
    amount: str = Field(min_length=1, max_length=80,
                        description="The amount as exact decimal text, e.g. 1000.00.")
    date: dt.date | None = Field(default=None, description="The transfer date, YYYY-MM-DD. Defaults to today.")


def _live_bank_labels(ctx: Ctx) -> list[str]:
    """Every live bank or cash leaf of this company, by number, as "number name"."""
    rows = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type.in_(("bank", "cash")),
        m.account.c.is_group.is_(False)).order_by(m.account.c.number)).mappings()
    return [f"{r['number']} {r['name']}" for r in rows if not r["frozen"]]


def _resolve_account(ctx: Ctx, said: str, field: str) -> dict:
    """The account the owner named, or the bank accounts as choices when none fits."""
    try:
        return find_account(ctx, said)
    except Refusal as exc:
        if exc.code != "account_unknown":
            raise
        labels = _live_bank_labels(ctx)
        raise Refusal(f"I can't find a bank or cash account called '{said}'.", "account_unknown",
                      options=labels, field=field,
                      choices=[{"label": label, "ref": label} for label in labels]) from None


def _require_bank(account: dict) -> None:
    """A bank or cash leaf that is not frozen, or the refusal naming it. A clearing account is taken when the owner
    named it; it is never one of the choices."""
    if account["account_type"] == "provider_clearing":
        require_bank_or_clearing(account)
        return
    if account["is_group"] or account["account_type"] not in ("bank", "cash") or account["frozen"]:
        raise Refusal(f"{account['number']} {account['name']} is not a bank or cash account.",
                      "account_not_bank")


def _parse_amount(ctx: Ctx, value: str) -> Decimal:
    """The transfer amount: exact, positive, at the books' scale."""
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError as exc:
        raise Refusal(f"An amount is not valid: {exc}.", "bad_amount") from None
    if amount <= 0:
        raise Refusal("The transfer amount must be more than zero.", "bad_amount")
    return amount


@dataclass
class TransferPlan:
    source: dict
    destination: dict
    amount: Decimal
    when: dt.date
    period_id: str
    lines: list[ledger.Line]


def _plan(ctx: Ctx, inp: RecordTransfer) -> TransferPlan:
    """Everything the transfer will write, worked out from the books: preview shows it, the read set names its
    rows, and commit writes it again under its locks."""
    source = _resolve_account(ctx, inp.source, "source")
    destination = _resolve_account(ctx, inp.destination, "destination")
    _require_bank(source)
    _require_bank(destination)
    if source["id"] == destination["id"]:
        raise Refusal("The money already sits there; name two accounts.", "same_account")
    amount = _parse_amount(ctx, inp.amount)
    when = inp.date or ctx.today
    if when > ctx.today:
        raise Refusal("A transfer can't be dated in the future.", "future_date")
    period = ledger.open_period(ctx, when)
    lines = [ledger.Line(destination["id"], debit=amount), ledger.Line(source["id"], credit=amount)]
    ledger.check_post(ctx, when, VOUCHER_TYPE, None, lines)
    return TransferPlan(source, destination, amount, when, period["id"], lines)


def transfer_card(ctx: Ctx, source: dict, destination: dict, amount: Decimal, when: dt.date,
                  filled_date: bool) -> Preview:
    """The transfer card for a plan, for the record card and the transfer
    service alike: the same lines, books and token from the same accounts,
    amount and date."""
    src = f"{source['number']} {source['name']}"
    dst = f"{destination['number']} {destination['name']}"
    sh = Shown(ctx.currency)
    sh.title("Record a transfer")
    sh.line("From", src)
    sh.line("To", dst)
    sh.line("Date", f"{when:%d %b %Y}")
    sh.line("Amount", f"{sh.amount(amount)} {ctx.currency}")
    sh.book(f"{dst}: debit {sh.amount(amount)} {ctx.currency}")
    sh.book(f"{src}: credit {sh.amount(amount)} {ctx.currency}")
    if filled_date:
        iso = when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    return Preview(sh.card(), state_token(source["id"], destination["id"], amount, when))


def preview_transfer(ctx: Ctx, inp: RecordTransfer) -> Preview:
    plan = _plan(ctx, inp)
    preview = transfer_card(ctx, plan.source, plan.destination, plan.amount, plan.when, inp.date is None)
    preview.needs = ApprovalNeeds(amount=plan.amount)
    return preview


def read_set_transfer(ctx: Ctx, inp: RecordTransfer) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("company", ctx.company_id), ("fiscal_period", plan.period_id),
            ("account", plan.source["id"]), ("account", plan.destination["id"])]


def _transfer_result(ctx: Ctx, *, number: str, source: dict, destination: dict, amount: Decimal,
                     when: dt.date) -> Result:
    sh = Shown(ctx.currency)
    shown = f"{sh.amount(amount, 'amount', number)} {ctx.currency}"
    text = (f"Moved {shown} from {source['number']} {source['name']} "
            f"to {destination['number']} {destination['name']} on {when:%d %b %Y} ({number}).")
    return Result(text, {"number": number, "amount": str(amount)}, [shown], sh.amounts)


def write_transfer(ctx: Ctx, when: dt.date, amount: Decimal, lines: list[ledger.Line], *,
                   operation_key: str | None, memo: str | None = None, audit_action: str = "record_transfer",
                   audit_extra: dict | None = None) -> tuple[str, str]:
    """Number checked lines, post them as a transfer and write the audit row: (posting id, number). The record
    card (with its operation key and no memo) and the transfer service (with no key: one card may make many
    transfers, and the caller's card outcome is the replay guard) both write through here."""
    number = next_number(ctx, "TR", when)
    posted = ledger.post(ctx, when, VOUCHER_TYPE, number, lines, memo=memo, operation_key=operation_key)
    detail = {"number": number, "amount": str(amount)}
    if audit_extra:
        detail.update(audit_extra)
    audit(ctx, audit_action, VOUCHER_TYPE, posted.posting_id, detail=detail)
    return posted.posting_id, number


def commit_transfer(ctx: Ctx, inp: RecordTransfer, key: str) -> Result:
    plan = _plan(ctx, inp)
    _, number = write_transfer(ctx, plan.when, plan.amount, plan.lines, operation_key=key)
    return _transfer_result(ctx, number=number, source=plan.source, destination=plan.destination,
                            amount=plan.amount, when=plan.when)


def transfer_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed transfer by its operation key, rebuilt from its posting; None when it never committed."""
    post = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER_TYPE,
        m.posting.c.operation_key == key)).mappings().first()
    if post is None:
        return None
    post = dict(post)
    entries = [dict(r) for r in ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == post["id"]).order_by(m.ledger_entry.c.line_no)).mappings()]
    if len(entries) != 2:
        return None
    accounts = {dict(r)["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.id.in_([entries[0]["account_id"], entries[1]["account_id"]]))).mappings()}
    destination, source = accounts[entries[0]["account_id"]], accounts[entries[1]["account_id"]]
    return _transfer_result(ctx, number=post["voucher_id"], source=source, destination=destination,
                            amount=to_decimal(entries[0]["debit"]), when=post["posting_date"])


CONTRACT = WriteContract(
    NAME, "transfer", "write",
    "Move money between two bank or cash accounts.",
    RecordTransfer, preview=preview_transfer, commit=commit_transfer,
    read_set=read_set_transfer, find_by_operation_key=transfer_by_key,
    moves_money=True, policy_class="money_out", amounts=("amount",))
