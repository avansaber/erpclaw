"""Close one Stripe pay link: switch it off at Stripe, then mark it closed in the books.

A link is named by its invoice (the invoice's open link) or by Stripe's id of it. The preview writes nothing and
calls out to no one; it names the link, what it asks for, and, for a link made before the currency fix, its words
(`old_links`). The commit asks Stripe to switch the link off (``active=false``, as the switch-off of a cancelled
invoice does) and marks it closed only when Stripe confirms it; any other answer, or none, refuses with words and
nothing changes in the books. A closed link is never live again: it fills no invoice's pay link, a new link may
follow it at the right amount, and a payment Stripe still takes through it is held for the owner's check, never
posted as the invoice's payment by itself (`poll`). A paid link, a link closed or switched off already, a PayPal
link and a link not confirmed yet are refused with words. Posts nothing.
"""
from __future__ import annotations

import hashlib

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, audit, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt, to_decimal

from . import old_links, stripe_links
from . import tables as t
from .links import LIVE, issued_number
from .results import results_by_key

NAME = "close_pay_link"
CLOSED = "closed"
MAKE_TOOL = "make_pay_link"


class ClosePayLink(Input):
    invoice: str | None = Field(
        default=None, max_length=40,
        description="The invoice number whose open Stripe pay link to close, as the owner said it.")
    link: str | None = Field(
        default=None, max_length=200,
        description="Stripe's id of the pay link to close, such as plink_123. Give this or invoice, not both.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Closing a link posts nothing, so the card takes no date."""
        return True


def _by_invoice(ctx: Ctx, said: str) -> dict:
    """The invoice's open link, else its last link, which the state checks then refuse."""
    number = issued_number(said)
    rows = [dict(r) for r in ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.invoice_number == number).order_by(
            t.link.c.created_at, t.link.c.id)).mappings()]
    if not rows:
        raise Refusal(f"{number} has no pay link; nothing was changed.", "no_pay_link", field="invoice")
    live = [row for row in rows if row["state"] in LIVE]
    return live[0] if live else rows[-1]


def _by_id(ctx: Ctx, said: str) -> dict:
    row = ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.provider == "stripe",
        t.link.c.provider_link_id == said)).mappings().first()
    if row is None:
        raise Refusal(f"These books hold no Stripe pay link {said}; nothing was changed.", "no_pay_link",
                      field="link")
    return dict(row)


def _the_link(ctx: Ctx, inp: ClosePayLink) -> dict:
    """The link the card closes: an open Stripe link with Stripe's id. Every other link is refused with words."""
    invoice, link = (inp.invoice or "").strip(), (inp.link or "").strip()
    if invoice and link:
        raise Refusal("Name one: the invoice or Stripe's id of the pay link.", "close_one", field="link")
    if not invoice and not link:
        raise Refusal("Name the invoice of the pay link to close, or Stripe's id of it, such as plink_123.",
                      "no_pay_link", field="invoice")
    row = _by_id(ctx, link) if link else _by_invoice(ctx, invoice)
    number, state = row["invoice_number"], row["state"]
    if row["provider"] != "stripe":
        raise Refusal(f"The pay link for {number} is a PayPal link; only a Stripe pay link is closed here. Nothing "
                      "was changed.", "pay_link_not_stripe")
    if state == "paid":
        raise Refusal(f"The Stripe pay link for {number} is paid, so it is not closed; nothing was changed.",
                      "pay_link_paid")
    if state in (CLOSED, "off"):
        done = "closed" if state == CLOSED else "switched off"
        raise Refusal(f"The Stripe pay link for {number} is {done} already; nothing was changed.", "pay_link_closed")
    if state not in LIVE:
        raise Refusal(f"{number} has no open pay link: Stripe never made its last one. Nothing was changed.",
                      "no_pay_link")
    if not row["provider_link_id"]:
        raise Refusal(f"The Stripe pay link for {number} is not confirmed yet: check_payments confirms it, then "
                      "close it. Nothing was changed.", "pay_link_unconfirmed")
    return row


def _named(row: dict) -> str:
    return f"Stripe {row['provider_link_id']} for {row['invoice_number']}"


def _token(row: dict) -> str:
    parts = (row["id"], row["state"], row["provider_link_id"], row["amount"], row["currency"], row["created_at"])
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def preview_close_pay_link(ctx: Ctx, inp: ClosePayLink) -> Preview:
    row = _the_link(ctx, inp)
    old = old_links.waiting(ctx, row["invoice_number"])
    sh = Shown(ctx.currency)
    sh.title("Close a pay link")
    sh.line("Pay link", _named(row))
    sh.line("Made", f"{row['created_at']:%d %b %Y}")
    amount, currency = to_decimal(row["amount"]), row["currency"]
    sh.line("Amount", f"{sh.amount(amount) if currency == ctx.currency else fmt(amount, currency)} {currency}")
    for link in old:
        if link["id"] == row["id"]:
            sh.line("Wrong amount", link["words"])
    sh.line("Closed", "Stripe switches the link off, and these books make no more use of it. A payment Stripe still "
                      "takes through it waits for your check and is never posted by itself.")
    sh.book("Nothing is posted.")
    sh.footer(f"Send a new link with {MAKE_TOOL} once it is closed. Nothing posts.")
    return Preview(sh.card(), _token(row))


def read_set_close_pay_link(ctx: Ctx, inp: ClosePayLink) -> list[tuple[str, str]]:
    """The company and the link: a link changed since the card makes it stale."""
    return [("company", ctx.company_id), ("pay_link", _the_link(ctx, inp)["id"])]


def commit_close_pay_link(ctx: Ctx, inp: ClosePayLink, key: str) -> Result:
    row = _the_link(ctx, inp)
    stripe_links.close(ctx, row)
    t.set_link(ctx.conn, row["id"], row["provider_link_id"], row["url"], CLOSED, None, now())
    audit(ctx, NAME, "pay_link", row["id"],
          detail={"invoice": row["invoice_number"], "link": row["provider_link_id"]})
    text = (f"Closed the Stripe pay link {row['provider_link_id']} for {row['invoice_number']}: Stripe switched it "
            f"off, and these books make no more use of it. Send a new link with {MAKE_TOOL}.")
    return Result(text, {"provider": "stripe", "invoice": row["invoice_number"], "link": row["provider_link_id"],
                         "state": CLOSED})


CONTRACT = WriteContract(
    NAME, "payments", "write",
    ("Close one Stripe pay link, named by its invoice or by Stripe's id of it: Stripe switches it off, and the books "
     "make no more use of it. For a link that asks for the wrong amount; send a new one with make_pay_link. Posts "
     "nothing."),
    ClosePayLink, preview=preview_close_pay_link, commit=commit_close_pay_link, read_set=read_set_close_pay_link,
    find_by_operation_key=results_by_key, moves_money=False, amounts=(),
    no_date_reason={"en": "Closing a pay link posts nothing."})

CONTRACTS = [CONTRACT]
DECLARES: dict = {"tool_areas": {NAME: ToolPlace(area="payments", place=25)}}
