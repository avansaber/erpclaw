"""Staged provider events and the poll's working shapes.

A read turns one provider list into a page of findings. The check stages
those findings and settles links from them. The card provider's reads share
the shapes above and the helpers below: the company day and the list pager.
Its minor-unit amounts follow its own rules, in `stripe_currencies`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import Answer, refusal_for
from erpclaw_core.dates import day_of_timestamp


@dataclass(frozen=True)
class Finding:
    """One staged provider event: a payment, refund, dispute or payout."""

    kind: str  # paid, refund, dispute_opened, dispute_lost, dispute_won, payout, payout_failed
    object_id: str  # the provider's id of the session, refund, dispute or payout
    charge_id: str | None  # the provider's charge, for card events
    invoice: str | None  # the invoice number the provider holds, from its metadata
    currency: str  # upper case
    amount: Decimal  # positive, at the currency's scale
    fee: Decimal | None  # the provider's fee, at the scale of its own currency
    occurred_on: date  # the company day of the provider's time
    arrival_on: date | None  # a payout's arrival day
    # the fee's own currency when the provider took it in another than the result's (upper case), else None
    fee_currency: str | None = None
    # the provider's id of the pay link a payment came through, when the provider names one, else None
    payment_link: str | None = None


@dataclass(frozen=True)
class Watch:
    """What the reads match against: this provider's links and paid charges."""

    invoices: tuple[str, ...]  # invoice numbers of this provider's links
    charges: tuple[str, ...]  # charge ids of this provider's paid findings
    links: tuple[tuple[str, str | None, str], ...] = ()  # invoice, provider id, state
    held: tuple[str, ...] = ()  # the provider's ids of the objects the check holds apart; the reads skip them


@dataclass(frozen=True)
class Page:
    """One resource read: its findings, counts, next cursor and balance."""

    findings: tuple[Finding, ...]
    seen: dict[str, int]  # resource name to objects the answers held
    cursor: str  # the resource's next cursor, Unix seconds as text
    balance: dict[str, Decimal] | None = None  # currency to amount
    link_updates: tuple[dict, ...] = ()  # provider link states, when the read gives them
    unshown: tuple[str, ...] = ()  # why each balance currency the books cannot show is left out of `balance`


_PLUGIN = "payments"
_KEY = "stripe_restricted_key"
_HOST = "api.stripe.com"


def answer_bad() -> Refusal:
    """The shared unreadable-answer refusal: the answer lacked a needed key."""
    refused = refusal_for(Answer(200, None, _HOST, datetime.now(timezone.utc)))
    assert refused is not None
    return refused


def company_day(ctx, stamp: int) -> date:
    """The company day of a Unix time, in the company's time zone."""
    if isinstance(stamp, bool) or not isinstance(stamp, int):
        raise answer_bad()
    try:
        return day_of_timestamp(ctx, stamp)
    except (OverflowError, OSError, ValueError):
        raise answer_bad() from None


def _stripe_call(path: str, params: dict | None, tag: str | None):
    from erpclaw_core import connector_call

    return connector_call.call(
        _PLUGIN, _KEY, "GET", f"https://{_HOST}{path}", auth="bearer", params=params, replay_tag=tag
    )


def _checked_data(ans):
    status = ans.status
    if status == 403:
        # A bad key is refused with 401 or 403; both read as the shared key refusal.
        ans = Answer(401, ans.data, ans.host, ans.fetched_at)
        status = 401
    if 400 <= status <= 499:
        refused = refusal_for(ans)
        assert refused is not None
        raise refused
    if not 200 <= status <= 299:
        raise answer_bad()
    data = ans.data
    if not isinstance(data, dict):
        raise answer_bad()
    return data


def stripe_get(path: str, params: dict | None, tag: str | None) -> dict:
    """One GET against the card provider's host: the checked answer body."""
    return _checked_data(_stripe_call(path, params, tag))


def stripe_pages(path: str, base: dict, tag: str | None) -> list:
    """Every object of one card-provider list: one call per page, `starting_after`
    while `has_more`. Every page of one read carries the same tag; a list without
    a tag passes None."""
    objects: list = []
    after: str | None = None
    while True:
        params = dict(base)
        if after is not None:
            params["starting_after"] = after
        data = stripe_get(path, params, tag)
        items = data.get("data")
        more = data.get("has_more")
        if not isinstance(items, list) or not isinstance(more, bool):
            raise answer_bad()
        for item in items:
            if not isinstance(item, dict):
                raise answer_bad()
        objects.extend(items)
        if more and items:
            last_id = items[-1].get("id")
            if not isinstance(last_id, str) or not last_id:
                raise answer_bad()
            after = last_id
        else:
            break
    return objects
