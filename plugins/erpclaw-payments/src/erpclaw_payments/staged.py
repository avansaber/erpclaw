"""The staged payment results: the gate read and the daily line's service.

`list_provider_results` lists what the check staged and counts what a
card could post today, and apart from it the refunds to record by hand,
the results the check held for the owner's check (`held`) and the paid
pay links whose posting the owner undid (`posting_undone`). The
`due_work` service counts those, the unconfirmed pay links, and each
provider whose last check could not finish. Both name each pay link made
before the currency fix that still asks Stripe for the wrong amount
(`old_links`). Both read only; neither calls out.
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

from . import held as kept
from . import old_links, payouts
from . import posting_undone as undone
from . import tables as t
from .settings import PROVIDER_WORDS, PROVIDERS

KIND_WORDS = {"paid": "payment for", "refund": "refund for",
               "dispute_opened": "dispute opened on", "dispute_lost": "chargeback on",
               "payout": "payout arriving", "payout_failed": "failed payout to reverse, due"}

# Each kind's place in one check of a provider: the check reads the payments first, then the
# refunds, then the disputes, then the payouts, and stages each finding as it reads it.
KIND_PLACE = (("paid", 0), ("refund", 1), ("dispute_opened", 2), ("dispute_lost", 2), ("payout", 3),
              ("payout_failed", 3))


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
    and no payout that is not final today (`payouts.final_on`): one that
    arrives after today, or that the provider can still fail."""
    if row["kind"] == "dispute_opened":
        return False
    if row["kind"] == "payout" and not payouts.is_final(row["arrival_on"], today):
        return False
    return True


def postable(rows: list[dict], today) -> list[dict]:
    """The staged findings a card could post today."""
    return [row for row in rows if can_post_today(row, today)]


def paid_charges(ctx: Ctx) -> set[tuple[str, str]]:
    """Each provider and charge id that a paid result staged or posted names."""
    return {(provider, charge) for provider, charge in ctx.conn.execute(select(
        t.finding.c.provider, t.finding.c.charge_id).where(
            t.finding.c.company_id == ctx.company_id, t.finding.c.kind == "paid",
            t.finding.c.state.in_(("staged", "posted")), t.finding.c.charge_id.is_not(None))).all()}


def to_record_by_hand(row: dict, paid: set[tuple[str, str]]) -> bool:
    """Whether a staged row is a refund the results card never posts: it names no invoice, and no paid result
    of its charge is staged or posted (`paid`, from `paid_charges`). The owner records it by hand or closes it."""
    return (row["kind"] == "refund" and not (row["invoice_number"] or "").strip()
            and (row["provider"], row["charge_id"]) not in paid)


def _counts(ctx: Ctx, rows: list[dict], today) -> tuple[int, int]:
    """How many staged rows a card could post today, and how many refunds are to record by hand."""
    paid = paid_charges(ctx)
    hand = [row for row in rows if to_record_by_hand(row, paid)]
    return len([row for row in postable(rows, today) if not to_record_by_hand(row, paid)]), len(hand)


def _by_hand_words(count: int) -> str:
    return "1 refund to record by hand" if count == 1 else f"{count} refunds to record by hand"


def _held_words(count: int) -> str:
    return "1 payment result needs your check" if count == 1 else f"{count} payment results need your check"


def _undone_words(count: int) -> str:
    return "1 pay link needs your check" if count == 1 else f"{count} pay links need your check"


def held_text(row: dict) -> str:
    """One held row in words: its invoice, when it names one, and its words."""
    return f"{row['invoice']}: {row['words']}" if row.get("invoice") else row["words"]


def _target(row: dict) -> str:
    if row["invoice_number"] is not None:
        return row["invoice_number"]
    arrival = row["arrival_on"]
    return arrival.isoformat() if arrival is not None else "the provider"


def result_text(row: dict) -> str:
    """One staged result in words: its kind, its invoice or arrival day, and its amount. A refund that names
    no invoice names its own id."""
    if row["kind"] == "refund" and row["invoice_number"] is None and row.get("object_id"):
        head = f"refund {row['object_id']}"
    else:
        head = f"{KIND_WORDS[row['kind']]} {_target(row)}"
    return f"{head} {fmt(row['amount'], row['currency'])} {row['currency']}"


def result_amount(row: dict) -> Amount:
    """One staged result's amount: an invoice's value, or a payout by its arrival day."""
    value = canonical(row["amount"], row["currency"])
    if row["kind"] in ("payout", "payout_failed"):
        arrival = row["arrival_on"]
        return Amount(what="payout", of=arrival.isoformat() if arrival is not None else None,
                      value=value, currency=row["currency"])
    return Amount(what="value", of=row["invoice_number"], value=value, currency=row["currency"])


def run_list(ctx: Ctx, inp: ResultsInput) -> Result:
    """List the staged findings with the count a card could post today, and apart from it the refunds to
    record by hand."""
    rows = staged(ctx, inp.provider)
    results = [{"provider": row["provider"], "kind": row["kind"], "invoice": row["invoice_number"],
                "amount": canonical(row["amount"], row["currency"]), "currency": row["currency"],
                "arrival": row["arrival_on"].isoformat() if row["arrival_on"] is not None else None}
               for row in rows]
    count, hand = _counts(ctx, rows, ctx.today)
    held = kept.waiting(ctx, inp.provider)
    if not rows:
        text = "No staged payment results."
    else:
        noun = "1 staged payment result" if len(rows) == 1 else f"{len(rows)} staged payment results"
        counted = f"{count} to post" + (f", {_by_hand_words(hand)}" if hand else "")
        text = (f"{noun} ({counted}): "
                + "; ".join(result_text(row) for row in rows) + ".")
    data: dict = {"results": results, "count": count}
    if held:
        # Held apart, never posted: each stays until the owner records it by hand and closes it.
        need = "1 needs your check" if len(held) == 1 else f"{len(held)} need your check"
        text += f" {need}: " + " ".join(held_text(row) for row in held)
        data["held"] = [{"provider": row["provider"], "id": row["object"], "invoice": row.get("invoice"),
                         "words": row["words"]} for row in held]
    wrong = old_links.waiting(ctx) if inp.provider in (None, "stripe") else []
    pay_links: list[dict] = []
    if wrong:
        # Made before the currency fix: each asks Stripe for the wrong amount until the owner closes it.
        text += " " + " ".join(link["words"] for link in wrong)
        pay_links += [{"provider": link["provider"], "invoice": link["invoice"], "link": link["link"],
                       "words": link["words"]} for link in wrong]
    links = undone.waiting(ctx, provider=inp.provider)
    if links:
        # Paid at the provider, its posting undone: never posted again by itself, so each waits for the owner.
        text += f" {_undone_words(len(links))}: " + " ".join(undone.words(paid) for paid in links)
        pay_links += [{"provider": paid.provider, "invoice": paid.invoice, "id": paid.finding["object_id"],
                       "undone_on": paid.on.isoformat(), "words": undone.words(paid)} for paid in links]
    if pay_links:
        data["pay_links"] = pay_links
    return Result(text=text, data=data, amounts=[result_amount(row) for row in rows])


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
    could post, the refunds to record by hand, the results the check held
    for the owner's check, the paid pay links whose posting was undone, the
    pay links to confirm, and each provider whose last check could not
    finish; then the words of each pay link that asks Stripe for the wrong
    amount. Local only."""
    as_of = inp.date or ctx.today
    results, hand = _counts(ctx, staged(ctx), as_of)
    held = len(kept.waiting(ctx))
    paid_undone = len(undone.waiting(ctx))
    wrong = old_links.waiting(ctx)
    failed = kept.failed_checks(ctx)
    links = ctx.conn.execute(select(func.count()).select_from(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.state == "unknown")).scalar() or 0
    parts: list[str] = []
    if results == 1:
        parts.append("1 payment result to post")
    elif results:
        parts.append(f"{results} payment results to post")
    if hand:
        parts.append(_by_hand_words(hand))
    if held:
        parts.append(_held_words(held))
    if paid_undone:
        parts.append(_undone_words(paid_undone))
    if links == 1:
        parts.append("1 pay link to confirm")
    elif links:
        parts.append(f"{links} pay links to confirm")
    parts += [f"the last {PROVIDER_WORDS[name]} check could not finish" for name in failed]
    sentences = [", ".join(parts) + "."] if parts else []
    sentences += [link["words"] for link in wrong]
    summary = " ".join(sentences) if sentences else "No payment results to post."
    return {"count": results + hand + held + paid_undone + links + len(failed) + len(wrong), "summary": summary}


DUE_WORK = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work_fn)

CONTRACTS = [LIST_CONTRACT]
SERVICES = [DUE_WORK]
# A kind with no batch: the daily line shows the count and prepares no card for it.
DECLARES = {"tool_areas": {"list_provider_results": ToolPlace(area="payments", place=50)},
            "due_work": [DueWork(service="due_work", batches=[])]}
