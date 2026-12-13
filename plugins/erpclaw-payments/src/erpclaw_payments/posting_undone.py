"""A paid pay link whose payment's posting the owner undid.

The provider's payment really happened, so its link is never reopened by itself: it stays paid, since a reopened
link could take the money a second time. Whether its posting stands is read from the books each time: the link's
paid result posted a sales payment (`posted_ref`), and that payment is now reversed, by the owner and not by a
refund the results card posted. Every place the link shows says what is true, "paid at the provider; its posting
was undone on <day>", with the owner's three ways on:

- post it again: the results card for the invoice posts the payment again, and its fee, which stands, not again;
- refund it at the provider: the books hold no payment, so its refund posts nothing and closes (`results`);
- close the link (`close_provider_result` for the paid result's id) and make a new one: the payment stays undone
  in the books and nothing posts.

While none of them is taken, the invoice takes no new pay link and the results card, its list and the daily line
show the link with these words. Read only: nothing here writes or calls out.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.db import metadata
from erpclaw_core.money import to_decimal

from . import providers
from . import tables as t
from .held import CLOSE_TOOL

POST_TOOL = "post_provider_results"
FEE_VOUCHER = "provider_fee"
OPEN, REFUNDED, CLOSED = "open", "refunded", "closed"


@dataclass(frozen=True)
class Undone:
    """A paid result whose posted payment was undone: its link, the reversed payment and the day of its reversal,
    and the day the provider refunded it when a refund of it closed with nothing posted."""

    link: dict
    finding: dict
    payment: str
    on: dt.date
    refunded_on: dt.date | None = None

    @property
    def state(self) -> str:
        """closed when the owner closed the link, refunded when the provider refunded it, else open."""
        if self.finding["state"] == "closed":
            return CLOSED
        return REFUNDED if self.refunded_on is not None else OPEN

    @property
    def invoice(self) -> str:
        return self.link["invoice_number"]

    @property
    def provider(self) -> str:
        return self.link["provider"]


def day(value: dt.date) -> str:
    return f"{value:%d %b %Y}"


def _reversed_on(ctx: Ctx, number: str) -> dt.date | None:
    """The day the sales payment with this number was reversed, or None while it stands."""
    payments = metadata.tables["sales_payment"]
    pay = ctx.conn.execute(select(payments.c.id, payments.c.status).where(
        payments.c.company_id == ctx.company_id, payments.c.number == number)).first()
    if pay is None or pay.status != "cancelled":
        return None
    original, reversal = m.posting.alias("paid_posting"), m.posting.alias("paid_reversal")
    return ctx.conn.execute(select(reversal.c.posting_date).select_from(original.join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id))).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == "sales_payment",
        original.c.voucher_id == pay.id)).scalar_one_or_none()


def _refunds(ctx: Ctx, paid: dict) -> list[dict]:
    """The provider's refunds of the paid result's charge, in any state."""
    if not paid.get("charge_id"):
        return []
    return [dict(row) for row in ctx.conn.execute(select(t.finding).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.provider == paid["provider"],
        t.finding.c.kind == "refund", t.finding.c.charge_id == paid["charge_id"]).order_by(
        t.finding.c.occurred_on, t.finding.c.staged_at)).mappings()]


def _link(ctx: Ctx, link_id: str | None) -> dict | None:
    if not link_id:
        return None
    row = ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.id == link_id)).mappings().first()
    return dict(row) if row is not None else None


def of_paid(ctx: Ctx, paid: dict, link: dict | None = None) -> Undone | None:
    """The paid result's undone posting, or None: while its payment stands, before it posted, when a refund the
    results card posted reversed it, or when its link is not a paid one."""
    number = paid.get("posted_ref")
    if paid["kind"] != "paid" or not number:
        return None
    on = _reversed_on(ctx, number)
    if on is None:
        return None
    refunds = _refunds(ctx, paid)
    if any(row["state"] == "posted" and row["posted_ref"] == number for row in refunds):
        return None
    link = link if link is not None else _link(ctx, paid.get("link_id"))
    if link is None or link["state"] != "paid":
        return None
    closed = [row["occurred_on"] for row in refunds if row["state"] == "closed"]
    return Undone(link, dict(paid), number, on, max(closed) if closed else None)


def _paid_rows(ctx: Ctx, **where) -> list[dict]:
    query = select(t.finding).where(t.finding.c.company_id == ctx.company_id, t.finding.c.kind == "paid",
                                    t.finding.c.posted_ref.is_not(None))
    for column, value in where.items():
        query = query.where(t.finding.c[column] == value)
    return [dict(row) for row in ctx.conn.execute(query.order_by(t.finding.c.staged_at, t.finding.c.id)).mappings()]


def of_link(ctx: Ctx, link: dict) -> Undone | None:
    """The paid link's undone posting, or None."""
    if link["state"] != "paid":
        return None
    for paid in _paid_rows(ctx, link_id=link["id"]):
        found = of_paid(ctx, paid, link)
        if found is not None:
            return found
    return None


def of_charge(ctx: Ctx, refund: dict) -> Undone | None:
    """The undone posting of the payment a refund refunds, by its charge, or None."""
    if not refund.get("charge_id"):
        return None
    for paid in _paid_rows(ctx, provider=refund["provider"], charge_id=refund["charge_id"]):
        found = of_paid(ctx, paid)
        if found is not None:
            return found
    return None


def by_object(ctx: Ctx, object_id: str) -> Undone | None:
    """The undone posting of the paid result with this provider id, or None."""
    for paid in _paid_rows(ctx, object_id=object_id):
        found = of_paid(ctx, paid)
        if found is not None:
            return found
    return None


def waiting(ctx: Ctx, invoice: str | None = None, provider: str | None = None) -> list[Undone]:
    """The paid links whose posting was undone and which wait for one of the owner's ways on, in the order made."""
    query = select(t.link).where(t.link.c.company_id == ctx.company_id, t.link.c.state == "paid")
    if invoice is not None:
        query = query.where(t.link.c.invoice_number == invoice)
    if provider is not None:
        query = query.where(t.link.c.provider == provider)
    out = []
    for row in ctx.conn.execute(query.order_by(t.link.c.created_at, t.link.c.id)).mappings():
        found = of_link(ctx, dict(row))
        if found is not None and found.state == OPEN:
            out.append(found)
    return out


def state_words(undone: Undone) -> str:
    """What is true of the link: paid at the provider, its posting undone, and refunded there or closed."""
    if undone.state == CLOSED:
        return f"paid at the provider; its posting was undone on {day(undone.on)}, and the link is closed"
    if undone.state == REFUNDED:
        return (f"paid at the provider and refunded there on {day(undone.refunded_on)}; its posting was undone on "
                f"{day(undone.on)}")
    return f"paid at the provider; its posting was undone on {day(undone.on)}"


def ways(undone: Undone) -> str:
    """The owner's ways on, each with the tool that takes it."""
    return (f"Post it again with {POST_TOOL} for invoice {undone.invoice}, refund it at "
            f"{providers.title(undone.provider)}, or close the link with {CLOSE_TOOL} for "
            f"{undone.finding['object_id']} and make a new one.")


def link_words(undone: Undone) -> str:
    """The link in one sentence, without its ways on."""
    return f"{undone.invoice}: its {providers.title(undone.provider)} pay link was {state_words(undone)}."


def words(undone: Undone) -> str:
    """The link in words for every card and list that shows it: what is true, and while it waits the ways on."""
    text = link_words(undone)
    return f"{text} {ways(undone)}" if undone.state == OPEN else text


def fee_posted(ctx: Ctx, paid: dict) -> Decimal | None:
    """The books amount of the provider fee posted with the paid result, while that posting stands; else None."""
    original, reversal = m.posting.alias("fee_posting"), m.posting.alias("fee_reversal")
    standing = ~select(reversal.c.id).where(
        reversal.c.company_id == original.c.company_id, reversal.c.reverses_posting_id == original.c.id).exists()
    debits = ctx.conn.execute(select(m.ledger_entry.c.functional_debit).select_from(
        original.join(m.ledger_entry, (m.ledger_entry.c.company_id == original.c.company_id)
                      & (m.ledger_entry.c.posting_id == original.c.id))).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == FEE_VOUCHER,
        original.c.voucher_id == paid["id"], standing)).scalars().all()
    amount = sum((to_decimal(value) for value in debits), Decimal(0))
    return amount if amount > 0 else None


class PayLinkNoteIn(ServiceModel):
    invoice: str = Field(min_length=1, max_length=40)


class PayLinkNoteOut(ServiceModel):
    words: str = ""


def pay_link_note(ctx: Ctx, inp: PayLinkNoteIn) -> dict:
    """The words for an invoice's paid links whose posting was undone and which wait for the owner, for the
    invoice's own cards and documents; empty when there is none."""
    return {"words": " ".join(words(undone) for undone in waiting(ctx, inp.invoice.strip().upper()))}


SERVICES = [Service("pay_link_note", "read", PayLinkNoteIn, PayLinkNoteOut, pay_link_note)]
