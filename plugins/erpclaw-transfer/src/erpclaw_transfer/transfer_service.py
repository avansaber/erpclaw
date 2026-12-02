"""A transfer as a service for other plugins.

A plugin that moves money from its own card (a payout from a clearing
account to the bank, a transfer from a bank line) plans and writes
through here instead of posting a transfer voucher itself. Either side
may be a bank account or a clearing account; the card keeps to bank
accounts. The preview runs every check the write runs and binds its
rows through the read set it returns; the write re-plans under the
caller's approved commit.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Money, Service, ServiceModel
from erpclaw_core.makers import card_plugin
from erpclaw_core.previews import PostingLine, PreviewBase, require_bank_or_clearing

from .transfer import VOUCHER_TYPE, transfer_card, write_transfer


class TransferIn(ServiceModel):
    source_id: str
    destination_id: str
    amount: Money
    date: dt.date
    memo: str | None = Field(default=None, max_length=200)


class PreviewTransferOut(PreviewBase):
    source: str
    destination: str
    date: str
    amount: str
    currency: str
    memo: str | None = None


class MakeTransferOut(ServiceModel):
    id: str
    number: str
    lines: list[PostingLine] = []


@dataclass
class TransferPlan:
    source: dict
    destination: dict
    amount: Decimal
    when: dt.date
    memo: str | None
    period_id: str
    lines: list[ledger.Line]


def _account(ctx: Ctx, account_id: str, field: str) -> dict:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal("An account of the transfer is not in these books.", "no_account", field=field)
    return dict(row)


def _plan(ctx: Ctx, inp: TransferIn) -> TransferPlan:
    source = _account(ctx, inp.source_id, "source_id")
    destination = _account(ctx, inp.destination_id, "destination_id")
    require_bank_or_clearing(source)
    require_bank_or_clearing(destination)
    if source["id"] == destination["id"]:
        raise Refusal("The money already sits there; name two accounts.", "same_account")
    if inp.amount.currency != ctx.currency:
        raise Refusal(f"The transfer is in {ctx.currency}; the amount is in {inp.amount.currency}.",
                      "currency_mismatch", field="amount")
    if inp.amount.value <= 0:
        raise Refusal("The transfer amount must be more than zero.", "bad_amount", field="amount")
    if inp.date > ctx.today:
        raise Refusal("A transfer can't be dated in the future.", "future_date")
    period = ledger.open_period(ctx, inp.date)
    lines = [ledger.Line(destination["id"], debit=inp.amount.value),
             ledger.Line(source["id"], credit=inp.amount.value)]
    ledger.check_post(ctx, inp.date, VOUCHER_TYPE, None, lines)
    return TransferPlan(source, destination, inp.amount.value, inp.date, inp.memo or None,
                        period["id"], lines)


def _lines(plan: TransferPlan) -> list[dict]:
    by_id = {plan.source["id"]: plan.source, plan.destination["id"]: plan.destination}
    return [{"account_number": by_id[ln.account_id]["number"], "account_name": by_id[ln.account_id]["name"],
             "debit": format(ln.debit, "f"), "credit": format(ln.credit, "f"), "party": ""}
            for ln in plan.lines]


def _read_set(ctx: Ctx, plan: TransferPlan) -> list[tuple[str, str]]:
    return [("company", ctx.company_id), ("fiscal_period", plan.period_id),
            ("account", plan.source["id"]), ("account", plan.destination["id"])]


def _card_rows(ctx: Ctx, plan: TransferPlan) -> list[dict]:
    card = transfer_card(ctx, plan.source, plan.destination, plan.amount, plan.when, False).card
    return [{"label": label, "value": text} for label, text in card.lines]


def preview_transfer_service(ctx: Ctx, inp: TransferIn) -> dict:
    """What the transfer would post, without writing and without taking a number."""
    plan = _plan(ctx, inp)
    return {"source": f"{plan.source['number']} {plan.source['name']}",
            "destination": f"{plan.destination['number']} {plan.destination['name']}",
            "date": plan.when.isoformat(), "amount": format(plan.amount, "f"),
            "currency": ctx.currency, "memo": plan.memo,
            "lines": _lines(plan), "read_set": [[t, k] for t, k in _read_set(ctx, plan)],
            "card_rows": _card_rows(ctx, plan)}


def make_transfer(ctx: Ctx, inp: TransferIn) -> dict:
    """Plan the transfer again and post it, in the caller's approved commit."""
    plan = _plan(ctx, inp)
    posting_id, number = write_transfer(ctx, plan.when, plan.amount, plan.lines, operation_key=None,
                                        memo=plan.memo, audit_action="make_transfer",
                                        audit_extra={"caller": card_plugin(ctx)})
    return {"id": posting_id, "number": number, "lines": _lines(plan)}


SERVICES = [
    Service("preview_transfer", "read", TransferIn, PreviewTransferOut, preview_transfer_service),
    Service("make_transfer", "write", TransferIn, MakeTransferOut, make_transfer),
]
