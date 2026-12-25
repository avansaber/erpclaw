"""What other apps ask of the pay runs: what a posting pays or owes, and what the cash basis needs to count wages
when they are paid."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import settlement as s
from . import tables as t
from .moves import every_move


class PostingIn(ServiceModel):
    posting_id: str


class PaidPart(ServiceModel):
    kind: str  # run, opening, journal or over
    owed: str  # the run's number, "opening", the journal's number; empty for more than owed
    account: str  # the account's number
    amount: str


class PostingRuns(ServiceModel):
    runs: list[str]  # the pay runs a standing link names the posting as a payment of
    paid: list[PaidPart]  # every standing answer of the posting as a payment, runs first
    owed_by: list[str]  # the entries whose standing answer names the posting as the wages they paid


class CashIn(ServiceModel):
    pass


class Answer(ServiceModel):
    payment: str  # the posting that paid
    owed: str | None  # the posting that owed the wages (a run's, an opening balance, wages booked by hand); none
    #                   for more than owed
    account: str
    amount: str


class Moved(ServiceModel):
    journal: str  # the posting of the move journal
    sources: list[str]  # the posting whose line it took
    lines: list[str]  # that line
    undone: bool


class CashRuns(ServiceModel):
    answers: list[Answer]
    map_accounts: list[str]  # each account that any version of a payroll map names
    moves: list[Moved]


def _number(accounts: dict[str, dict], account_id: str) -> str:
    return accounts[s.live(accounts, account_id)]["number"]


def links_of_posting(ctx: Ctx, inp: PostingIn) -> dict:
    """What the posting paid, by the standing answers that name it as a payment, and the entries whose answers name
    it as the wages they paid."""
    accounts = s.accounts_of(ctx)
    rows = s.links(ctx, t.pay_run_payment.c.posting_id == inp.posting_id)
    paid = [{"kind": "run", "owed": r["run_number"], "account": _number(accounts, r["account_id"]),
             "amount": r["amount"]} for r in rows]
    paid += [{"kind": r["kind"], "owed": "opening" if r["kind"] == "opening" else r["owed_number"] or "",
              "account": _number(accounts, r["account_id"]), "amount": r["amount"]}
             for r in s.answers(ctx, t.wage_payment.c.posting_id == inp.posting_id)]
    owed_by = [r["entry"] for r in s.answers(ctx, t.wage_payment.c.owed_posting_id == inp.posting_id)]
    return {"runs": list(dict.fromkeys(r["run_number"] for r in rows)), "paid": paid,
            "owed_by": list(dict.fromkeys(owed_by))}


def cash_runs(ctx: Ctx, inp: CashIn) -> dict:
    """Every standing answer of a wage payment (to a run's posting, an opening balance, wages booked by hand, or
    more than owed), the accounts of every version of the payroll maps, and every move of a line."""
    link, run, line = t.pay_run_payment, t.pay_run, t.pay_map_line
    found = [{"payment": r.posting_id, "owed": r.run_posting, "account": r.account_id, "amount": r.amount}
             for r in ctx.conn.execute(select(link.c.posting_id, link.c.account_id, link.c.amount,
                                              run.c.posting_id.label("run_posting"))
                                       .join(run, (run.c.company_id == link.c.company_id) & (run.c.id == link.c.run_pk))
                                       .where(link.c.company_id == ctx.company_id, link.c.status == s.LINKED)
                                       .order_by(link.c.created_at, link.c.id))]
    answer = t.wage_payment
    found += [{"payment": r.posting_id, "owed": r.owed_posting_id, "account": r.account_id, "amount": r.amount}
              for r in ctx.conn.execute(select(answer.c.posting_id, answer.c.owed_posting_id, answer.c.account_id,
                                               answer.c.amount)
                                        .where(answer.c.company_id == ctx.company_id, answer.c.status == s.LINKED)
                                        .order_by(answer.c.created_at, answer.c.id))]
    mapped = sorted(set(ctx.conn.execute(select(line.c.account_id).where(
        line.c.company_id == ctx.company_id)).scalars()))
    moves = [{"journal": x["journal"], "sources": x["sources"], "lines": x["lines"], "undone": x["undone"]}
             for x in every_move(ctx)]
    return {"answers": found, "map_accounts": mapped, "moves": moves}


SERVICES = [Service("links_of_posting", "read", PostingIn, PostingRuns, links_of_posting),
            Service("cash_runs", "read", CashIn, CashRuns, cash_runs)]
