"""The staged payment results: the gate read and the daily line's service.

`list_provider_results` lists what the check staged and counts what a
card could post today. The `due_work` service counts that and the
unconfirmed pay links. Both read only; neither calls out.
"""
from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import Field
from sqlalchemy import case, func, select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Amount, Contract, Input, Result, Service, ServiceModel
from erpclaw_core.declarations import DueWork, ToolPlace
from erpclaw_core.money import canonical, fmt

from . import tables as t
from .settings import PROVIDERS

KIND_WORDS = {"paid": "payment for", "refund": "refund for",
               "dispute_opened": "dispute opened on", "dispute_lost": "chargeback on",
               "payout": "payout arriving"}

# Each kind's place in one check of a provider: the check reads the payments first, then the
# refunds, then the disputes, then the payouts, and stages each finding as it reads it.
KIND_PLACE = (("paid", 0), ("refund", 1), ("dispute_opened", 2), ("dispute_lost", 2), ("payout", 3))


class ResultsInput(Input):
    provider: Literal["stripe", "paypal"] | None = Field(
        default=None,
        description=("Which provider's results to list: stripe or paypal. "
                     "Leave empty for every provider."))


def staged_order() -> tuple:
    """The staged findings' order, the same on every run of the same books.

    The check that staged them first; inside one check, the order that check
    stages in: the providers in their order, and for each provider its
    payments, refunds, disputes and payouts. Then the day each happened, and
    last the provider's own id, which is unique for a provider in the books,
    so no two rows tie. The row id is random and never decides the order."""
    return (t.finding.c.staged_at,
            case(*[(t.finding.c.provider == name, place) for place, name in enumerate(PROVIDERS)],
                 else_=len(PROVIDERS)),
            case(*[(t.finding.c.kind == kind, place) for kind, place in KIND_PLACE],
                 else_=len(KIND_PLACE)),
            t.finding.c.occurred_on, t.finding.c.provider, t.finding.c.object_id)


def staged(ctx: Ctx, provider: str | None = None) -> list[dict]:
    """The staged findings, oldest first, for one provider or every provider, in `staged_order`."""
    query = select(t.finding).where(
        t.finding.c.company_id == ctx.company_id,
        t.finding.c.state == "staged")
    if provider is not None:
        query = query.where(t.finding.c.provider == provider)
    rows = ctx.conn.execute(query.order_by(*staged_order())).mappings().all()
    return [dict(row) for row in rows]


def can_post_today(row: dict, today) -> bool:
    """Whether one staged finding could post today: no opened dispute,
    and no payout that arrives after today."""
    if row["kind"] == "dispute_opened":
        return False
    if row["kind"] == "payout" and row["arrival_on"] is not None and row["arrival_on"] > today:
        return False
    return True


def postable(rows: list[dict], today) -> list[dict]:
    """The staged findings a card could post today."""
    return [row for row in rows if can_post_today(row, today)]


def _target(row: dict) -> str:
    if row["invoice_number"] is not None:
        return row["invoice_number"]
    arrival = row["arrival_on"]
    return arrival.isoformat() if arrival is not None else "the provider"


def result_text(row: dict) -> str:
    """One staged result in words: its kind, its invoice or arrival day, and its amount."""
    return (f"{KIND_WORDS[row['kind']]} {_target(row)} "
            f"{fmt(row['amount'], row['currency'])} {row['currency']}")


def result_amount(row: dict) -> Amount:
    """One staged result's amount: an invoice's value, or a payout by its arrival day."""
    value = canonical(row["amount"], row["currency"])
    if row["kind"] == "payout":
        arrival = row["arrival_on"]
        return Amount(what="payout", of=arrival.isoformat() if arrival is not None else None,
                      value=value, currency=row["currency"])
    return Amount(what="value", of=row["invoice_number"], value=value, currency=row["currency"])


def run_list(ctx: Ctx, inp: ResultsInput) -> Result:
    """List the staged findings with the count a card could post today."""
    rows = staged(ctx, inp.provider)
    results = [{"provider": row["provider"], "kind": row["kind"], "invoice": row["invoice_number"],
                "amount": canonical(row["amount"], row["currency"]), "currency": row["currency"],
                "arrival": row["arrival_on"].isoformat() if row["arrival_on"] is not None else None}
               for row in rows]
    count = len(postable(rows, ctx.today))
    if not rows:
        text = "No staged payment results."
    else:
        noun = "1 staged payment result" if len(rows) == 1 else f"{len(rows)} staged payment results"
        text = (f"{noun} ({count} to post): "
                + "; ".join(result_text(row) for row in rows) + ".")
    return Result(text=text, data={"results": results, "count": count},
                  amounts=[result_amount(row) for row in rows])


LIST_CONTRACT = Contract(
    "list_provider_results", "payments", "read",
    ("List staged payments, refunds, disputes and payouts waiting for their card, "
     "and count what a card could post today."),
    ResultsInput, run=run_list, amounts=("value", "payout"))


class DueWorkIn(ServiceModel):
    date: dt.date | None = None


class DueWorkOut(ServiceModel):
    count: int
    summary: str


def due_work_fn(ctx: Ctx, inp: DueWorkIn) -> dict:
    """Due payment work for the daily line: the staged results a card
    could post, and the pay links to confirm. Local only."""
    as_of = inp.date or ctx.today
    results = len(postable(staged(ctx), as_of))
    links = ctx.conn.execute(select(func.count()).select_from(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.state == "unknown")).scalar() or 0
    parts: list[str] = []
    if results == 1:
        parts.append("1 payment result to post")
    elif results:
        parts.append(f"{results} payment results to post")
    if links == 1:
        parts.append("1 pay link to confirm")
    elif links:
        parts.append(f"{links} pay links to confirm")
    summary = ", ".join(parts) + "." if parts else "No payment results to post."
    return {"count": results + links, "summary": summary}


DUE_WORK = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work_fn)

CONTRACTS = [LIST_CONTRACT]
SERVICES = [DUE_WORK]
# A kind with no batch: the daily line shows the count and prepares no card for it.
DECLARES = {"tool_areas": {"list_provider_results": ToolPlace(area="payments", place=50)},
            "due_work": [DueWork(service="due_work", batches=[])]}
