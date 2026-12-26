"""Post the card payments, refunds, disputes and payouts a provider reported.

The provider check stages one row per reported payment, refund, dispute and
payout. This card posts every staged row it can: a payment to the provider's
clearing account with the provider's fee as an expense, a refund against
clearing, a lost dispute as a chargeback with its dispute fee, and a payout as
a transfer from clearing to the bank. A row that cannot post stays staged and
the card says why; only when nothing can post is the card refused. Payments
and refunds go through the sales services and payouts through the transfer
service; this plugin posts only the fees and chargebacks itself.

A result in another currency than the books keeps its own currency on the
card. Its fee and its chargeback post in the books currency at the rate of
the payment they belong to, each expense line with its foreign amount, and
the card's approval amount is every result converted at those rates.

A fee the provider took in another currency than its result's is never
booked in the result's: in the books currency it posts exactly, in books
money with no rate; in a third currency it is held (`held`). The card shows
each held row with its words and never posts it; the owner records it by
hand and closes it with close_provider_result.

A refund of a payment that a refund of the same amount recorded by hand
already took credit from may be that one recorded twice: the card names the
hand refund, its number and date, on a "Possible repeat" line, and still
posts it when approved. A refund another staged row of the provider posted
is the provider's own and is never named.

A refund takes the payment's own credit first, then stands on the invoice it
names, which owes that part again; the payment itself stays as it is. Two
refunds of one payment post on two cards, one after the other: the second
one's figures depend on the first, so it waits on the card with words.

A pay link made before the currency fix that still asks Stripe for the
wrong amount (`old_links`) is named on the card with its words, and in
its refusal when nothing can post, until the owner closes it.

A payout posts only once it is final (`payouts`): one the provider can
still fail is shown with words and waits. A posted payout the provider then
shows failed is reversed with words: a transfer from the bank it went to
back to clearing, dated today.

A paid pay link whose payment's posting the owner undid (`posting_undone`) is
never posted again by itself: the card shows it with words. Only a card for
its invoice posts it again, on the provider's day, without its fee, which
stands. A refund of it posts nothing, since the books hold no payment: in full,
or once the owner closed the link, it closes on the card; a part refund waits
for the payment to be posted again.
"""
from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.db import metadata
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.money import books_amount, fmt, quantize, to_decimal
from erpclaw_core.payables import paying_account
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

from . import held as kept
from . import old_links, payouts
from . import posting_undone as undone
from . import settings as pay_settings
from . import tables as t
from .links import issued_number
from .staged import held_text, paid_charges, staged, to_record_by_hand

NAME = "post_provider_results"
CALLER = "payments"
FEE_VOUCHER = "provider_fee"
CHARGEBACK_VOUCHER = "provider_chargeback"
SALES_PREVIEW_PAYMENT = "sales.preview_customer_payment"
SALES_MAKE_PAYMENT = "sales.make_customer_payment"
SALES_PREVIEW_REFUND = "sales.preview_customer_refund"
SALES_MAKE_REFUND = "sales.make_customer_refund"
TRANSFER_PREVIEW = "transfer.preview_transfer"
TRANSFER_MAKE = "transfer.make_transfer"
OPEN_INVOICES = "sales.open_invoices"
INVOICE_STATE = "sales.invoice_state"
RATE_LOOKUP = "currency.lookup_rate"
FEE_ROLE = "provider_fees"
CHARGEBACK_ROLE = "provider_chargebacks"
METHOD = "card"
POSTS = ("paid", "on_account", "again", "refund", "lost", "payout", "payout_back")
KIND_LABEL = {"paid": "Payment", "refund": "Refund", "dispute_lost": "Chargeback", "payout": "Payout",
              "payout_failed": "Payout failed"}


class PostProviderResults(Input):
    invoice: str | None = Field(
        default=None, max_length=40,
        description=("One invoice number: post only that invoice's results. "
                     "Leave out to post everything staged."))
    bank_account: str | None = Field(
        default=None, max_length=200,
        description=("The bank account, by number or name, that this card's payouts go to. "
                     "Leave out for each provider's payout account."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Each posting uses the date the provider reported, so the card takes no date."""
        return True


def _display(provider: str) -> str:
    return pay_settings.PROVIDER_WORDS[provider]


def _account(ctx: Ctx, account_id: str | None) -> dict | None:
    if not account_id:
        return None
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    return dict(row) if row is not None else None


def _label(account: dict) -> str:
    return f"{account['number']} {account['name']}"


def _scaled(value, currency: str) -> Decimal:
    return quantize(to_decimal(value), currency)


def _text(value: Decimal, currency: str) -> str:
    return format(quantize(value, currency), "f")


def _money(value: Decimal, currency: str) -> dict:
    return {"value": _text(value, currency), "currency": currency}


def _rate_on(ctx: Ctx, currency: str, day) -> Decimal | None:
    """The rate a payment in `currency` received on `day` takes, the one the sales payment looks up; None in the
    books currency."""
    if currency == ctx.currency:
        return None
    found = call_service(ctx, CALLER, RATE_LOOKUP, {"currency": currency, "date": day.isoformat()})
    return to_decimal(found["rate"])


def _shown(sh: Shown, ctx: Ctx, amount: Decimal, currency: str, rate: Decimal | None) -> str:
    """A result's figure in its own currency; in another currency also in books money at its payment's rate."""
    if currency == ctx.currency:
        return f"{sh.amount(amount)} {currency}"
    if rate is None:
        return f"{fmt(amount, currency)} {currency}"
    return f"{fmt(amount, currency)} {currency} = {sh.amount(books_amount(amount, rate, ctx.currency))} {ctx.currency}"


def _invoice_of(finding: dict) -> str:
    return (finding.get("invoice_number") or "").strip()


@dataclass
class BookLine:
    """One posting line a service previews: the card's books show it, the commit posts it. `debit` and `credit`
    are the books amounts the ledger posts; a line in another currency also keeps its currency, its own amount
    and its rate."""

    number: str
    name: str
    debit: Decimal
    credit: Decimal
    party: str
    currency: str | None = None
    own: Decimal | None = None
    rate: Decimal | None = None


def _book_lines(out: dict) -> list[BookLine]:
    """The service's posting lines; a line in another currency at the books amounts the service says it posts."""
    lines: list[BookLine] = []
    for line in out.get("lines") or []:
        number, name, party = line["account_number"], line["account_name"], line.get("party") or ""
        debit, credit = to_decimal(line["debit"]), to_decimal(line["credit"])
        if line.get("currency"):
            lines.append(BookLine(number, name, to_decimal(line["functional_debit"]),
                                  to_decimal(line["functional_credit"]), party, line["currency"],
                                  debit if debit > 0 else credit, to_decimal(line["rate"])))
        else:
            lines.append(BookLine(number, name, debit, credit, party))
    return lines


def _read_rows(out: dict) -> list[tuple[str, str]]:
    return [(str(table), str(key)) for table, key in out.get("read_set") or []]


@dataclass
class _Paid:
    """A staged payment the card posts, with its fee when the provider took one."""

    customer: dict
    clearing: dict
    mode: str
    allocations: list[tuple[str, Decimal]]
    unallocated: Decimal
    lines: list[BookLine]
    read: list[tuple[str, str]]
    fee: Decimal
    fee_account: dict | None
    notice: str | None = None
    rate: Decimal | None = None
    fee_currency: str = ""  # the fee's currency: the payment's, or the books' for a fee kept apart
    fee_rate: Decimal | None = None  # the fee's rate: the payment's, or None in the books currency
    fee_row: str | None = None  # the kept row of a fee in the books currency


@dataclass
class _Refund:
    """A staged refund the card posts against its posted payment."""

    clearing: dict
    pay_number: str
    status_after: str | None
    lines: list[BookLine]
    read: list[tuple[str, str]]
    paid_row: str | None = None  # the charge's paid row, which names the payment
    repeats: list[dict] = field(default_factory=list)  # the hand refunds it may repeat (`_repeats`)
    fields: dict = field(default_factory=dict)  # the refund service's input, the same for the preview and the post
    invoice: str | None = None  # the invoice a part of the refund stands on, with what it owes after
    owes_after: str | None = None


@dataclass
class _Lost:
    """A lost dispute the card posts: the chargeback with its dispute fee."""

    clearing: dict
    charge_account: dict
    fee: Decimal
    fee_account: dict | None
    rate: Decimal | None = None
    fee_currency: str = ""  # as `_Paid`'s
    fee_rate: Decimal | None = None
    fee_row: str | None = None


@dataclass
class _Payout:
    """A staged payout the card posts as a transfer from clearing to the bank."""

    clearing: dict
    bank: dict
    lines: list[BookLine]
    read: list[tuple[str, str]]


@dataclass
class _Back:
    """A posted payout the provider shows failed, which the card reverses: a transfer from the bank it went to back
    to clearing, dated today."""

    clearing: dict
    bank: dict
    sent: str  # the transfer the payout went out as
    posting_id: str  # that transfer's posting
    lines: list[BookLine]
    read: list[tuple[str, str]]


@dataclass
class _Entry:
    """One staged row's place on the card, in the order it was staged."""

    finding: dict
    action: str
    label: str = ""
    words: str = ""
    paid: _Paid | None = None
    refund: _Refund | None = None
    lost: _Lost | None = None
    payout: _Payout | None = None
    back: _Back | None = None
    target: dict | None = None
    by_hand: bool = False
    undone: undone.Undone | None = None  # a payment posted again, whose earlier posting the owner undid


@dataclass
class _Plan:
    """Everything the card shows and the commit writes, worked out from the books."""

    entries: list[_Entry]
    read: list[tuple[str, str]]
    token: str
    total: Decimal
    posted: int
    pending: list[dict]
    owing: dict[str, Decimal] = field(default_factory=dict)
    banks: list[dict] = field(default_factory=list)
    held: list[dict] = field(default_factory=list)  # the held rows: shown with their words, never posted
    settling: list[dict] = field(default_factory=list)  # the payouts that arrived and are not final yet
    links: list[dict] = field(default_factory=list)  # the pay links that ask Stripe for the wrong amount
    undone: list = field(default_factory=list)  # the paid links whose posting was undone, shown with their words


def _left_out(finding: dict, words: str) -> _Entry:
    return _Entry(finding, "left_out", label=KIND_LABEL.get(finding["kind"], "Payment"), words=words)


def _expense_lines(ctx: Ctx, expense: dict, clearing: dict, amount: Decimal, currency: str,
                   rate: Decimal | None) -> list[ledger.Line]:
    """Dr the expense, Cr clearing. In another currency the expense line keeps its foreign amount at the
    payment's rate with that books amount alongside, and clearing takes the books amount, as the payment's
    own clearing line does."""
    if rate is None:
        return [ledger.Line(expense["id"], debit=amount), ledger.Line(clearing["id"], credit=amount)]
    books = books_amount(amount, rate, ctx.currency)
    return [ledger.Line(expense["id"], debit=amount, currency=currency, rate=rate, functional_debit=books),
            ledger.Line(clearing["id"], credit=books)]


def _fee_lines(ctx: Ctx, fee_account: dict, clearing: dict, fee: Decimal, currency: str,
               rate: Decimal | None) -> list[ledger.Line]:
    return _expense_lines(ctx, fee_account, clearing, fee, currency, rate)


def _chargeback_lines(ctx: Ctx, charge_account: dict, clearing: dict, amount: Decimal, currency: str,
                      rate: Decimal | None) -> list[ledger.Line]:
    return _expense_lines(ctx, charge_account, clearing, amount, currency, rate)


def _fee_of(ctx: Ctx, finding: dict, rate: Decimal | None) -> tuple[Decimal, str, Decimal | None, str | None]:
    """A result's fee: (amount, currency, rate, kept row). The staged row's fee is in the result's currency, at its
    payment's rate. A fee the provider took in the books currency is kept apart and posts in books money with no
    rate. A fee in a third currency is held apart and is no fee of this card: zero."""
    found = kept.fee_with_result(ctx, finding["provider"], finding["object_id"])
    if found is not None:
        return _scaled(found["fee"], ctx.currency), ctx.currency, None, found["row_id"]
    return _scaled(finding.get("fee") or 0, finding["currency"]), finding["currency"], rate, None


def _payment_fields(finding: dict, customer_id: str, clearing: dict, mode: str) -> dict:
    fields = {"customer_id": customer_id,
              "amount": _money(_scaled(finding["amount"], finding["currency"]), finding["currency"]),
              "date": finding["occurred_on"].isoformat(), "account_id": clearing["id"], "mode": mode,
              "method": METHOD}
    if mode == "invoice":
        fields["invoice"] = _invoice_of(finding)
    if finding.get("charge_id"):
        fields["reference"] = finding["charge_id"]
    return fields


def _refund_fields(finding: dict, pay_number: str, clearing: dict, invoice: str | None = None) -> dict:
    fields = {"payment": pay_number,
              "amount": _money(_scaled(finding["amount"], finding["currency"]), finding["currency"]),
              "date": finding["occurred_on"].isoformat(), "account_id": clearing["id"], "method": METHOD,
              "reference": finding["object_id"]}
    if invoice:
        fields["invoice"] = invoice
    return fields


def _payout_fields(ctx: Ctx, finding: dict, clearing: dict, bank: dict) -> dict:
    when = finding.get("arrival_on") or finding["occurred_on"]
    return {"source_id": clearing["id"], "destination_id": bank["id"],
            "amount": _money(_scaled(finding["amount"], ctx.currency), ctx.currency),
            "date": when.isoformat(), "memo": f"{_display(finding['provider'])} payout {finding['object_id']}"}


def _payment_preview(ctx: Ctx, finding: dict, customer: dict, clearing: dict) -> tuple[dict, str, str | None]:
    """The sales payment preview of a paid result: (its answer, its mode, the notice when it stays as credit).
    Against its invoice, or on account when the invoice is not open; any other refusal is raised."""
    try:
        out = call_service(ctx, CALLER, SALES_PREVIEW_PAYMENT,
                           _payment_fields(finding, customer["id"], clearing, "invoice"))
        return out, "invoice", None
    except Refusal as exc:
        if exc.code != "invoice_not_open":
            raise
        out = call_service(ctx, CALLER, SALES_PREVIEW_PAYMENT,
                           _payment_fields(finding, customer["id"], clearing, "on_account"))
        amount = _scaled(finding["amount"], finding["currency"])
        said = exc.message.rstrip().rstrip(".")
        return out, "on_account", (f"{said}, so the payment of {_text(amount, finding['currency'])} stays as credit "
                                   f"on {customer['name']}")


def _again_entry(ctx: Ctx, paid: undone.Undone, clearing: dict) -> _Entry:
    """A paid result whose posting the owner undid, posted again on a card for its invoice: its payment only, on
    the provider's day; its fee stands and is not posted again."""
    finding = paid.finding
    customer = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == paid.link["customer_id"])).mappings().first()
    if customer is None:
        return _left_out(finding, f"{paid.invoice}: its customer is no longer in the books.")
    customer = dict(customer)
    try:
        out, mode, notice = _payment_preview(ctx, finding, customer, clearing)
        rate = _rate_on(ctx, finding["currency"], finding["occurred_on"])
    except Refusal as exc:
        return _left_out(finding, exc.message)
    posted = _Paid(customer, clearing, mode,
                   [(alloc["number"], to_decimal(alloc["amount"])) for alloc in out.get("allocations") or []],
                   to_decimal(out.get("unallocated") or 0), _book_lines(out), _read_rows(out), Decimal(0), None,
                   notice, rate)
    return _Entry(finding, "again", label="Payment posted again", words=undone.link_words(paid), paid=posted,
                  undone=paid)


def _paid_entry(ctx: Ctx, finding: dict, clearing: dict) -> _Entry:
    """A staged payment: against its invoice, or on account when the invoice is not open."""
    link = None
    if finding.get("link_id"):
        link = ctx.conn.execute(select(t.link).where(
            t.link.c.company_id == ctx.company_id, t.link.c.id == finding["link_id"])).mappings().first()
    invoice = _invoice_of(finding)
    if link is None or not invoice:
        return _left_out(finding, f"{invoice or finding['object_id']}: no pay link of these books names "
                                  f"its customer.")
    customer = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == link["customer_id"])).mappings().first()
    if customer is None:
        return _left_out(finding, f"{invoice}: its customer is no longer in the books.")
    customer = dict(customer)
    try:
        out, mode, notice = _payment_preview(ctx, finding, customer, clearing)
    except Refusal as exc:
        return _left_out(finding, exc.message)
    fee_account = None
    try:
        rate = _rate_on(ctx, finding["currency"], finding["occurred_on"])
        fee, fee_currency, fee_rate, fee_row = _fee_of(ctx, finding, rate)
        if fee > 0:
            fee_account = pay_settings.role_account(ctx, FEE_ROLE)
            ledger.check_post(ctx, finding["occurred_on"], FEE_VOUCHER, finding["id"],
                              _fee_lines(ctx, fee_account, clearing, fee, fee_currency, fee_rate))
    except Refusal as exc:
        return _left_out(finding, exc.message)
    paid = _Paid(customer, clearing, mode,
                 [(alloc["number"], to_decimal(alloc["amount"])) for alloc in out.get("allocations") or []],
                 to_decimal(out.get("unallocated") or 0), _book_lines(out), _read_rows(out), fee, fee_account,
                 notice, rate, fee_currency, fee_rate, fee_row)
    return _Entry(finding, "on_account" if mode == "on_account" else "paid", paid=paid)


def _posted_paid(ctx: Ctx, finding: dict) -> dict | None:
    """The posted paid row of a refund's charge, or None while that payment is not posted. Its `posted_ref` is
    the number the payment stands under now, which a part refund that reversed it and recorded the rest again
    moved on (`_follow_payment`)."""
    if not finding.get("charge_id"):
        return None
    row = ctx.conn.execute(select(t.finding).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.provider == finding["provider"],
        t.finding.c.kind == "paid", t.finding.c.charge_id == finding["charge_id"],
        t.finding.c.state == "posted").order_by(t.finding.c.staged_at, t.finding.c.id)).mappings().first()
    return dict(row) if row is not None else None


def _follow_payment(ctx: Ctx, finding: dict, pay_number: str, out: dict) -> None:
    """After a refund that reversed its payment and recorded the rest as a new payment, the charge's paid row
    names that new payment, so a later refund of the same charge posts against it."""
    new = out.get("new_payment")
    paid = _posted_paid(ctx, finding)
    if not new or paid is None or paid["posted_ref"] != pay_number:
        return
    t.set_finding(ctx.conn, paid["id"], paid["kind"], paid["amount"], paid["fee"], paid["arrival_on"], "posted",
                  new, paid["posted_at"], paid["link_id"], paid["invoice_number"])


def _payment_day(ctx: Ctx, finding: dict):
    """The day of the payment a chargeback belongs to: its charge's paid result, else None. A paid result whose
    payment the owner undid is no payment: the chargeback then takes the payment standing on the invoice."""
    if not finding.get("charge_id"):
        return None
    return ctx.conn.execute(select(t.finding.c.occurred_on).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.provider == finding["provider"],
        t.finding.c.kind == "paid", t.finding.c.charge_id == finding["charge_id"],
        t.finding.c.state != "undone").order_by(t.finding.c.staged_at)).scalars().first()


def _posted_rate(ctx: Ctx, finding: dict) -> Decimal | None:
    """The rate the posted payment of a chargeback's charge was booked at, as the books hold it; None while that
    payment is not posted (a paid row staged on the same card posts at the day's rate, which it then looks up).
    A rate of the day corrected after the payment posted never moves the chargeback off the payment's own rate."""
    paid = _posted_paid(ctx, finding)
    if paid is None or not paid["posted_ref"]:
        return None
    pay = metadata.tables["sales_payment"]
    rate = ctx.conn.execute(select(pay.c.rate).where(
        pay.c.company_id == ctx.company_id, pay.c.number == paid["posted_ref"])).scalar()
    return to_decimal(rate) if rate is not None else None


def _paid_result(ctx: Ctx, finding: dict) -> bool:
    """Whether a paid result of a refund's or a chargeback's charge is staged or posted."""
    if not finding.get("charge_id"):
        return False
    return ctx.conn.execute(select(t.finding.c.id).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.provider == finding["provider"],
        t.finding.c.kind == "paid", t.finding.c.charge_id == finding["charge_id"],
        t.finding.c.state.in_(("staged", "posted")))).first() is not None


def _paid_by_hand(ctx: Ctx, finding: dict) -> bool:
    """Whether a refund's or a chargeback's invoice is not open any more and no paid result of its
    charge is staged or posted: its payment then never posts from the staged results, so the row
    would wait for ever. The words for why are `_hand_paid`'s."""
    invoice = _invoice_of(finding)
    if not invoice or _paid_result(ctx, finding):
        return False
    out = call_service(ctx, CALLER, OPEN_INVOICES, {"as_of": ctx.today.isoformat()})
    return all(row["invoice"] != invoice for row in out["invoices"])


def _close_day(value) -> str:
    """A document's date as the card's words show it."""
    if hasattr(value, "strftime"):
        return value.strftime("%d %b %Y")
    return _dt.date.fromisoformat(str(value)).strftime("%d %b %Y")


HAND_REFUND_TOOL = "record_hand_paid_refund"
CLOSE_TOOL = kept.CLOSE_TOOL


def _books_money(ctx: Ctx, finding: dict, payments: list[dict]) -> bool:
    """Whether the result and every payment standing on its invoice are in the books currency."""
    return finding["currency"] == ctx.currency and all(
        row["currency"] == ctx.currency and row.get("rate") is None for row in payments)


def _hand_paid_words(ctx: Ctx, finding: dict, what: str, payments: list[dict]) -> str:
    """The hand-paid words, for the case only payments stand against the invoice. A refund in the books
    currency names the tool that records it by hand; a refund in another currency says it is not in
    ERPClaw yet; a chargeback with two or more payments says it cannot tell whose rate it takes."""
    invoice = _invoice_of(finding)
    said = f"{invoice}: Its payment was recorded by hand, so ERPClaw cannot post this {what} from the staged results"
    if what == "chargeback" and len(payments) > 1:
        numbers = ", ".join(row["number"] for row in payments)
        return (f"{invoice}: {len(payments)} payments stand on it ({numbers}), so ERPClaw cannot tell "
                "which payment's rate this chargeback takes. It stays in the staged results.")
    if what == "refund" and _books_money(ctx, finding, payments):
        return (f"{said}. Record it with {HAND_REFUND_TOOL} for invoice {invoice} and refund "
                f"{finding['object_id']}. It stays in the staged results until then.")
    if what == "refund":
        return (f"{said}, and a refund in another currency is not in ERPClaw yet. "
                "It stays in the staged results.")
    return f"{said}. It stays in the staged results."


def _invoice_state(ctx: Ctx, invoice: str) -> dict | None:
    """The invoice's state from `sales.invoice_state` by number; None when no invoice has the number."""
    try:
        return call_service(ctx, CALLER, INVOICE_STATE, {"number": invoice})
    except Refusal as exc:
        if exc.code != "invoice_unknown":
            raise
        return None


def _closed_words(ctx: Ctx, finding: dict, what: str, state: dict | None) -> str:
    """Why a refund or a chargeback of an invoice that is not open cannot post from the staged results: the
    payments standing on it and each credit note, discount and write-off against it, or that it is
    cancelled, a draft, or a number no invoice has. Only payments standing gives the hand-paid words."""
    invoice = _invoice_of(finding)
    if state is None:
        return (f"{invoice}: no invoice of these books has that number, so this {what} "
                "has no invoice to come from. It stays in the staged results.")
    if state["status"] == "cancelled":
        return (f"{invoice}: it is cancelled, so this {what} has no payment to come from. "
                "It stays in the staged results.")
    if state["status"] == "draft":
        return (f"{invoice}: it is a draft, so this {what} has no payment to come from. "
                "It stays in the staged results.")
    payments = state.get("payments") or []
    parts = [f"payment {row['number']} of {row['amount']} {row['currency']} stands on it" for row in payments]
    parts += [f"credit note {row['number']} took {row['amount']} off it"
              for row in state.get("credit_notes") or []]
    parts += [f"a discount of {row['amount']} on {_close_day(row['date'])} took "
              f"{row['amount']} off it" for row in state.get("discounts") or []]
    parts += [f"a write-off of {row['amount']} on {_close_day(row['date'])} took "
              f"{row['amount']} off it" for row in state.get("write_offs") or []]
    if not parts or (payments and not state.get("credit_notes") and not state.get("discounts")
                     and not state.get("write_offs")):
        return _hand_paid_words(ctx, finding, what, payments)
    if payments:
        return (f"{invoice}: {', '.join(parts)}, so this {what} cannot post from the staged "
                "results. It stays in the staged results.")
    return (f"{invoice}: {', '.join(parts)} and no payment stands on it, so this {what} has "
            "no payment to come from. It stays in the staged results.")


def _hand_paid(ctx: Ctx, finding: dict, what: str, state: dict | None = None) -> _Entry:
    """A refund or a chargeback whose invoice is not open: left out, and it stays staged, since no
    payment of these results posted it. The words say what closed the invoice, from `sales.invoice_state`
    by number (`_closed_words`)."""
    if state is None:
        state = _invoice_state(ctx, _invoice_of(finding))
    entry = _left_out(finding, _closed_words(ctx, finding, what, state))
    entry.by_hand = True
    return entry


def _hand_payment(state: dict | None, currency: str) -> dict | None:
    """The one payment standing on a hand-paid invoice that a chargeback in `currency` takes its day and
    rate from: exactly one standing payment, in that currency, with its rate; else None."""
    if state is None or state["status"] in ("cancelled", "draft"):
        return None
    payments = state.get("payments") or []
    if len(payments) != 1:
        return None
    payment = payments[0]
    if payment["currency"] != currency or payment.get("rate") is None:
        return None
    return payment


def _no_result_words(ctx: Ctx, finding: dict) -> str:
    """The words for a staged refund that names no invoice and whose charge has no paid result: its refund id
    and amount, the tool that records it by hand and the one that closes it. A refund in another currency
    names only the close, since a refund in another currency is not in ERPClaw yet."""
    refund, currency = finding["object_id"], finding["currency"]
    said = (f"Refund {refund} of {_text(_scaled(finding['amount'], currency), currency)} {currency}: a refund of a "
            "card payment these books hold no result for, so ERPClaw cannot post it from the staged results")
    close = f"close it with {CLOSE_TOOL} if these books never held that payment"
    if currency == ctx.currency:
        return (f"{said}. If that payment was recorded by hand, record the refund with {HAND_REFUND_TOOL} for its "
                f"invoice and refund {refund}, or {close}. It stays in the staged results until then.")
    return (f"{said}, and a refund in another currency is not in ERPClaw yet. {close[0].upper()}{close[1:]}. "
            "It stays in the staged results until then.")


def _repeats(ctx: Ctx, out: dict) -> list[dict]:
    """The refunds of the same payment and amount the refund service names (`possible_repeats`), but those a staged
    row of a provider posted: two refunds the provider reported are two refunds. What is left was recorded by hand,
    and may be this refund recorded twice."""
    said = out.get("possible_repeats") or []
    if not said:
        return []
    posted = set(ctx.conn.execute(select(t.finding.c.posted_ref).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.kind == "refund", t.finding.c.state == "posted",
        t.finding.c.posted_ref.in_([repeat["number"] for repeat in said]))).scalars())
    return [repeat for repeat in said if repeat["number"] not in posted]


def _repeat_text(repeat: dict) -> str:
    """A hand refund this refund may repeat: its number and date, and the payment both come off."""
    return (f"refund {repeat['number']} of {_close_day(repeat['date'])} already refunds the same amount of "
            f"{repeat['payment']}")


def _undone_refund(finding: dict, gone: undone.Undone) -> _Entry:
    """A refund of a payment whose posting the owner undid: the books hold no payment, so nothing posts. In full,
    or once the link is refunded or closed, it closes on the card; a part refund waits for the payment to be posted
    again, and then posts against it as any refund does."""
    invoice = _invoice_of(finding) or gone.invoice
    currency = finding["currency"]
    amount = _scaled(finding["amount"], currency)
    if gone.state == undone.OPEN and amount < _scaled(gone.finding["amount"], gone.finding["currency"]):
        return _Entry(finding, "waiting", label="Refund",
                      words=f"{invoice}: its payment's posting was undone on {undone.day(gone.on)}; this refund "
                            f"posts once the payment is posted again with {NAME} for invoice {invoice}.")
    return _Entry(finding, "closes", label="Refund", undone=gone,
                  words=f"{invoice}: {_text(amount, currency)} {currency} refunded at {_display(finding['provider'])}; "
                        f"its payment's posting was undone on {undone.day(gone.on)}, so nothing posts, and this "
                        "refund closes.")


def before_payment_words(exc: Refusal, refunded_on) -> str:
    """The words for a provider's refund dated before the payment it comes off: the provider gave the day, so the
    payment's own day is the one that is wrong, and the way on is to record the payment again with its true day."""
    number, paid_on = exc.data["payment"], exc.data["payment_date"]
    if isinstance(paid_on, str):
        paid_on = _dt.date.fromisoformat(paid_on)
    return (f"{number} is dated {paid_on:%d %b}, the provider gave the money back on {refunded_on:%d %b}. Undo "
            f"{number} and record it with its true day.")


def _refund_entry(ctx: Ctx, finding: dict, clearing: dict, refunding: dict[str, str]) -> _Entry:
    """A staged refund: against its posted payment, waiting while the payment is not posted, or left out
    when the invoice was paid by hand, or when it names no invoice and no paid result of its charge stands.
    `refunding` holds each payment an earlier refund of this card refunds, with that refund's id: a second
    refund of the same payment waits for the next card, since its figures depend on the first one's."""
    gone = undone.of_charge(ctx, finding)
    if gone is not None:
        return _undone_refund(finding, gone)
    paid = _posted_paid(ctx, finding)
    pay_number = paid["posted_ref"] if paid is not None else None
    if pay_number and pay_number in refunding:
        what = _invoice_of(finding) or pay_number
        return _Entry(finding, "waiting", label="Refund",
                      words=f"{what}: waits for refund {refunding[pay_number]} of the same payment, and posts on "
                            f"the next card.")
    if not pay_number:
        if to_record_by_hand(finding, paid_charges(ctx)):
            entry = _left_out(finding, _no_result_words(ctx, finding))
            entry.by_hand = True
            return entry
        if _paid_by_hand(ctx, finding):
            return _hand_paid(ctx, finding, "refund")
        amount = _text(_scaled(finding["amount"], finding["currency"]), finding["currency"])
        what = _invoice_of(finding) or f"{amount} {finding['currency']}"
        return _Entry(finding, "waiting", label="Refund", words=f"{what}: waits for its payment.")
    fields = _refund_fields(finding, pay_number, clearing, _invoice_of(finding))
    try:
        try:
            out = call_service(ctx, CALLER, SALES_PREVIEW_REFUND, fields)
        except Refusal as exc:
            if exc.code != "refund_wrong_invoice":
                raise
            # the payment did not pay the invoice the provider names: the refund comes off the payment alone
            fields = _refund_fields(finding, pay_number, clearing)
            out = call_service(ctx, CALLER, SALES_PREVIEW_REFUND, fields)
    except Refusal as exc:
        if exc.code == "refund_before_payment":
            return _left_out(finding, before_payment_words(exc, finding["occurred_on"]))
        return _left_out(finding, exc.message)
    return _Entry(finding, "refund", refund=_Refund(clearing, pay_number, out.get("status_after"),
                                                    _book_lines(out), _read_rows(out), paid["id"],
                                                    _repeats(ctx, out), fields, out.get("invoice"),
                                                    out.get("owes_after")))


def _lost_entry(ctx: Ctx, finding: dict, clearing: dict) -> _Entry:
    """A lost dispute: the chargeback with its dispute fee, at its payment's rate; the invoice stays paid. In
    another currency the payment is its charge's paid result, else the one payment recorded by hand on the
    invoice, at that payment's own date and stored rate: a posted payment's rate is read from the books, never
    looked up again (`_posted_rate`)."""
    currency = finding["currency"]
    amount = _scaled(finding["amount"], currency)
    paid_on = None
    stored_rate: Decimal | None = None
    if currency != ctx.currency:
        paid_on = _payment_day(ctx, finding)
        if paid_on is None:
            if not _paid_by_hand(ctx, finding):
                what = _invoice_of(finding) or f"{_text(amount, currency)} {currency}"
                return _Entry(finding, "waiting", label="Chargeback", words=f"{what}: waits for its payment.")
            state = _invoice_state(ctx, _invoice_of(finding))
            payment = _hand_payment(state, currency)
            if payment is None:
                return _hand_paid(ctx, finding, "chargeback", state)
            paid_on = _dt.date.fromisoformat(str(payment["date"]))
            stored_rate = to_decimal(payment["rate"])
        else:
            stored_rate = _posted_rate(ctx, finding)
    when = finding["occurred_on"]
    fee_account = None
    try:
        if stored_rate is not None:
            rate = stored_rate
        else:
            rate = _rate_on(ctx, currency, paid_on) if paid_on is not None else None
        fee, fee_currency, fee_rate, fee_row = _fee_of(ctx, finding, rate)
        charge_account = pay_settings.role_account(ctx, CHARGEBACK_ROLE)
        ledger.check_post(ctx, when, CHARGEBACK_VOUCHER, finding["id"],
                          _chargeback_lines(ctx, charge_account, clearing, amount, currency, rate))
        if fee > 0:
            fee_account = pay_settings.role_account(ctx, FEE_ROLE)
            ledger.check_post(ctx, when, FEE_VOUCHER, finding["id"],
                              _fee_lines(ctx, fee_account, clearing, fee, fee_currency, fee_rate))
    except Refusal as exc:
        return _left_out(finding, exc.message)
    return _Entry(finding, "lost", lost=_Lost(clearing, charge_account, fee, fee_account, rate, fee_currency,
                                              fee_rate, fee_row))


def _payout_back_fields(ctx: Ctx, finding: dict, back: _Back) -> dict:
    return {"source_id": back.bank["id"], "destination_id": back.clearing["id"],
            "amount": _money(_scaled(finding["amount"], ctx.currency), ctx.currency),
            "date": ctx.today.isoformat(),
            "memo": f"{_display(finding['provider'])} payout {finding['object_id']} failed: reverses {back.sent}"}


def _settling_text(finding: dict, amount: str) -> str:
    """A payout that arrived and that the provider can still fail, on the card: its amount, arrival and why."""
    name = _display(finding["provider"])
    return (f"{amount} {finding['currency']} from {name}, arrived on {finding['arrival_on'].isoformat()}: {name} can "
            f"still fail it until then.")


def _settling_sentence(finding: dict) -> str:
    """The same payout in the words of a card that has nothing to post."""
    name = _display(finding["provider"])
    amount = _text(_scaled(finding["amount"], finding["currency"]), finding["currency"])
    return (f"The {name} payout of {amount} {finding['currency']} posts on "
            f"{payouts.final_on(finding['arrival_on']).isoformat()}: {name} can still fail it until then.")


def _back_text(finding: dict, amount: str, back: _Back) -> str:
    """A posted payout the provider shows failed, on the card: what failed, and the reversal."""
    name = _display(finding["provider"])
    return (f"{name} payout {finding['object_id']} of {amount} {finding['currency']} failed after it posted as "
            f"{back.sent}: the money is back at {name}, so this card reverses it, from {_label(back.bank)} back to "
            f"{_label(back.clearing)}.")


def _payout_entry(ctx: Ctx, finding: dict, clearing: dict, bank: dict | None) -> _Entry:
    """A staged payout: a transfer to the bank once it is final. Pending while it has not arrived; settling,
    with words, while the provider can still fail it (`payouts.final_on`)."""
    amount = _scaled(finding["amount"], finding["currency"])
    if finding["arrival_on"] is not None and finding["arrival_on"] > ctx.today:
        return _Entry(finding, "pending")
    if bank is None:
        return _left_out(finding, f"{_display(finding['provider'])} has no payout account: run "
                                  f"set_up_payments with payout_account.")
    if finding["currency"] != ctx.currency:
        return _Entry(finding, "skipped", target=bank)
    if not payouts.is_final(finding["arrival_on"], ctx.today):
        return _Entry(finding, "settling", words=_settling_text(finding, _text(amount, finding["currency"])))
    try:
        out = call_service(ctx, CALLER, TRANSFER_PREVIEW, _payout_fields(ctx, finding, clearing, bank))
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return _left_out(finding, f"{_text(amount, ctx.currency)} {ctx.currency}: switch on transfers "
                                      f"to post it.")
        return _left_out(finding, exc.message)
    return _Entry(finding, "payout", payout=_Payout(clearing, bank, _book_lines(out), _read_rows(out)))


def _payout_back_entry(ctx: Ctx, finding: dict, clearing: dict) -> _Entry:
    """A posted payout the provider shows failed: the card reverses it with a transfer from the bank it went to
    back to clearing, dated today, through the same transfer service, with words that name the transfer it
    reverses. A transfer the books no longer hold standing is left out with words."""
    amount = _scaled(finding["amount"], ctx.currency)
    sent = payouts.posted_transfer(ctx, finding["posted_ref"])
    if sent is None:
        return _left_out(finding, f"{_display(finding['provider'])} payout {finding['object_id']} failed after it "
                                  f"posted as {finding['posted_ref']}, and that transfer is reversed already: "
                                  f"nothing more posts.")
    back = _Back(clearing, _account(ctx, sent["bank_id"]), sent["number"], sent["posting_id"], [], [])
    try:
        out = call_service(ctx, CALLER, TRANSFER_PREVIEW, _payout_back_fields(ctx, finding, back))
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return _left_out(finding, f"{_text(amount, ctx.currency)} {ctx.currency}: switch on transfers "
                                      f"to reverse it.")
        return _left_out(finding, exc.message)
    back.lines, back.read = _book_lines(out), _read_rows(out)
    return _Entry(finding, "payout_back", words=_back_text(finding, _text(amount, ctx.currency), back), back=back)


def _card_bank(ctx: Ctx, said: str | None) -> dict | None:
    """The bank account the person named for this card's payouts, else None."""
    if not (said or "").strip():
        return None
    bank = paying_account(ctx, said, field="bank_account")
    if bank["account_type"] != "bank":
        raise Refusal(f"{_label(bank)} is not a bank account.", "account_not_bank", field="bank_account")
    return bank


def _owing(ctx: Ctx, entries: list[_Entry]) -> dict[str, Decimal]:
    """Each applied invoice's outstanding before this card, for the card's words."""
    if not any(entry.paid is not None and entry.paid.allocations for entry in entries):
        return {}
    out = call_service(ctx, CALLER, OPEN_INVOICES, {"as_of": ctx.today.isoformat()})
    return {row["invoice"]: to_decimal(row["outstanding"]) for row in out["invoices"]}


def _plan(ctx: Ctx, inp: PostProviderResults) -> _Plan:
    """Every staged row's place on the card; the commit plans the same way under its locks."""
    bank = _card_bank(ctx, inp.bank_account)
    rows = staged(ctx)
    held = kept.waiting(ctx)
    wrong = old_links.waiting(ctx)
    if inp.invoice is not None and inp.invoice.strip():
        want = issued_number(inp.invoice)
        rows = [row for row in rows if _invoice_of(row) == want]
        held = [row for row in held if (row.get("invoice") or "") == want]
        wrong = [link for link in wrong if link["invoice"] == want]
    links = [link["words"] for link in wrong]
    settings: dict[str, dict | None] = {}
    unset: dict[str, str] = {}
    entries: list[_Entry] = []
    refunding: dict[str, str] = {}  # each payment a refund of this card refunds, with that refund's id

    def setting_of(provider: str) -> dict | None:
        if provider not in settings:
            try:
                settings[provider] = pay_settings.setting(ctx, provider)
            except Refusal as exc:
                settings[provider] = None
                unset[provider] = exc.message
        return settings[provider]

    # A paid link whose posting the owner undid is posted again only by a card for its invoice, never by itself.
    gone = undone.waiting(ctx, issued_number(inp.invoice) if inp.invoice and inp.invoice.strip() else None)
    if inp.invoice is not None and inp.invoice.strip():
        for paid in gone:
            setting = setting_of(paid.provider)
            entries.append(_again_entry(ctx, paid, _account(ctx, setting["clearing_account_id"]))
                           if setting is not None else _left_out(paid.finding, unset[paid.provider]))
    for finding in rows:
        provider, kind = finding["provider"], finding["kind"]
        if kind == "dispute_opened":
            entries.append(_Entry(finding, "dispute_opened"))
            continue
        setting = setting_of(provider)
        if setting is None:
            entries.append(_left_out(finding, unset[provider]))
            continue
        clearing = _account(ctx, setting["clearing_account_id"])
        if kind == "paid":
            entries.append(_paid_entry(ctx, finding, clearing))
        elif kind == "refund":
            entry = _refund_entry(ctx, finding, clearing, refunding)
            if entry.refund is not None:
                refunding[entry.refund.pay_number] = finding["object_id"]
            entries.append(entry)
        elif kind == "dispute_lost":
            entries.append(_lost_entry(ctx, finding, clearing))
        elif kind == "payout_failed":
            entries.append(_payout_back_entry(ctx, finding, clearing))
        else:
            entries.append(_payout_entry(ctx, finding, clearing,
                                         bank or _account(ctx, setting["payout_account_id"])))
    # The links this card posts again or whose refund it closes are done with; the others show with their words.
    taken = {entry.undone.finding["id"] for entry in entries
             if entry.undone is not None and entry.action in ("again", "closes")}
    gone = [paid for paid in gone if paid.finding["id"] not in taken]
    posting = [entry for entry in entries if entry.action in POSTS]
    if not posting and not any(entry.action == "closes" for entry in entries):
        skipped = [entry for entry in entries if entry.action == "skipped"]
        if skipped:
            raise _currency_refusal(ctx, skipped[0])
        if unset:
            raise Refusal(next(iter(unset.values())), "payments_not_set_up")
        waiting = [held_text(row) for row in held] + [undone.words(paid) for paid in gone]
        if (entries or held) and all(entry.by_hand for entry in entries):
            raise Refusal(" ".join([*(entry.words for entry in entries), *waiting, *links]), "nothing_to_post")
        settles = [_settling_sentence(entry.finding) for entry in entries if entry.action == "settling"]
        raise Refusal(" ".join(["There is nothing to post: no staged payment result can post today.", *settles,
                                *waiting, *links]), "nothing_to_post")
    total = quantize(sum((_books_amount(ctx, entry) for entry in posting), Decimal("0")), ctx.currency)
    pending = [{"arrival": entry.finding["arrival_on"].isoformat(),
                "amount": _text(_scaled(entry.finding["amount"], entry.finding["currency"]),
                                entry.finding["currency"]),
                "currency": entry.finding["currency"]}
               for entry in entries if entry.action == "pending"]
    settling = [{"arrival": entry.finding["arrival_on"].isoformat(),
                 "final": payouts.final_on(entry.finding["arrival_on"]).isoformat(),
                 "amount": _text(_scaled(entry.finding["amount"], entry.finding["currency"]),
                                 entry.finding["currency"]),
                 "currency": entry.finding["currency"]}
                for entry in entries if entry.action == "settling"]
    banks: list[dict] = []
    for entry in posting:
        if entry.payout is not None and all(b["id"] != entry.payout.bank["id"] for b in banks):
            banks.append(entry.payout.bank)
    read = _read_set(ctx, entries, settings, held, gone) + [("pay_link", link["id"]) for link in wrong]
    token = _result_token(ctx, inp, entries, settings, total, held, gone)
    if links:
        token = state_token(token, *links)
    return _Plan(entries, read, token, total, len(posting), pending, _owing(ctx, entries), banks, held, settling,
                 wrong, gone)


def _rate_of(entry: _Entry) -> Decimal | None:
    """The rate a posting result takes to the books currency: its payment's, or None in the books currency."""
    if entry.paid is not None:
        return entry.paid.rate
    if entry.lost is not None:
        return entry.lost.rate
    return None


def _books_amount(ctx: Ctx, entry: _Entry) -> Decimal:
    """A posting result's amount in books money, at its payment's rate."""
    finding = entry.finding
    amount = _scaled(finding["amount"], finding["currency"])
    rate = _rate_of(entry)
    return amount if rate is None else books_amount(amount, rate, ctx.currency)


def _read_set(ctx: Ctx, entries: list[_Entry], settings: dict[str, dict | None],
              held: list[dict], gone: list) -> list[tuple[str, str]]:
    """The staged rows, the held rows and kept fees, the paid links whose posting was undone, the settings, the
    accounts and each service preview's rows."""
    read: list[tuple[str, str]] = [("company", ctx.company_id)]
    for entry in entries:
        read.append(("pay_finding", entry.finding["id"]))
        if entry.undone is not None:
            read += [("pay_link", entry.undone.link["id"]), ("pay_finding", entry.undone.finding["id"])]
    read += [("pay_provider_state", row["row_id"]) for row in held]
    read += [row for paid in gone for row in (("pay_link", paid.link["id"]), ("pay_finding", paid.finding["id"]))]
    for entry in entries:
        posts = entry.paid if entry.paid is not None else entry.lost
        if posts is not None and posts.fee_row is not None:
            read.append(("pay_provider_state", posts.fee_row))
    for provider in sorted(settings):
        if settings[provider] is not None:
            read.append(("pay_setting", settings[provider]["id"]))
    for entry in entries:
        accounts: list[dict | None] = []
        if entry.paid is not None:
            accounts += [entry.paid.clearing, entry.paid.fee_account]
            read.append(("party", entry.paid.customer["id"]))
            read += entry.paid.read
        if entry.refund is not None:
            accounts.append(entry.refund.clearing)
            read.append(("pay_finding", entry.refund.paid_row))
            read += entry.refund.read
        if entry.lost is not None:
            accounts += [entry.lost.clearing, entry.lost.charge_account, entry.lost.fee_account]
        if entry.payout is not None:
            accounts += [entry.payout.clearing, entry.payout.bank]
            read += entry.payout.read
        if entry.back is not None:
            accounts += [entry.back.clearing, entry.back.bank]
            read.append(("posting", entry.back.posting_id))
            read += entry.back.read
        read += [("account", account["id"]) for account in accounts if account is not None]
        if (entry.paid is not None and entry.paid.fee > 0) or entry.lost is not None:
            read.append(("fiscal_period", ledger.open_period(ctx, entry.finding["occurred_on"])["id"]))
    return list(dict.fromkeys(read))


def _result_token(ctx: Ctx, inp: PostProviderResults, entries: list[_Entry], settings: dict[str, dict | None],
                  total: Decimal, held: list[dict], gone: list) -> str:
    parts: list = [inp.invoice or "", inp.bank_account or ""]
    parts += [part for row in held for part in (row["row_id"], row["words"])]
    parts += [part for paid in gone for part in (paid.finding["id"], paid.payment, undone.words(paid))]
    for provider in sorted(settings):
        setting = settings[provider]
        parts += [provider, setting["clearing_account_id"] if setting else "",
                  (setting or {}).get("payout_account_id") or ""]
    for entry in entries:
        finding = entry.finding
        parts += [finding["id"], finding["kind"], finding["amount"], finding.get("fee"),
                  finding.get("invoice_number"), finding.get("occurred_on"), finding.get("arrival_on"),
                  entry.action, entry.words, finding["currency"], _rate_of(entry)]
        if entry.undone is not None:
            parts += [entry.undone.finding["id"], entry.undone.payment, entry.undone.on]
        if entry.paid is not None:
            parts += [entry.paid.mode, entry.paid.unallocated, entry.paid.allocations]
            parts += [entry.paid.fee, entry.paid.fee_currency, entry.paid.fee_rate]
            parts += [_line_part(line) for line in entry.paid.lines]
        if entry.lost is not None:
            parts += [entry.lost.fee, entry.lost.fee_currency, entry.lost.fee_rate]
        if entry.refund is not None:
            parts += [entry.refund.pay_number, entry.refund.status_after, entry.refund.invoice,
                      entry.refund.owes_after]
            parts += [_line_part(line) for line in entry.refund.lines]
            parts += [repeat["number"] for repeat in entry.refund.repeats]
        if entry.payout is not None:
            parts += [entry.payout.bank["id"]] + [_line_part(line) for line in entry.payout.lines]
        if entry.back is not None:
            parts += [entry.back.sent, entry.back.posting_id, entry.back.bank["id"], ctx.today]
            parts += [_line_part(line) for line in entry.back.lines]
    parts.append(total)
    return state_token(*parts)


def _line_part(line: BookLine) -> str:
    part = f"{line.number}={line.debit}={line.credit}={line.party}"
    return part if line.currency is None else f"{part}={line.own}={line.currency}={line.rate}"


def _currency_refusal(ctx: Ctx, entry: _Entry) -> Refusal:
    """The refusal when a payout in another currency is left out and nothing can post."""
    finding, label = entry.finding, _label(entry.target)
    amount = _text(_scaled(finding["amount"], finding["currency"]), finding["currency"])
    return Refusal(f"The {_display(finding['provider'])} payout of {amount} {finding['currency']} cannot go to "
                   f"{label}: these books post in {ctx.currency}, the payout is in {finding['currency']}.",
                   "payout_currency_mismatch", options=[label], field="bank_account",
                   choices=[{"label": label, "ref": entry.target["number"]}])


_STATUS_WORDS = {"submitted": "open", "partly_paid": "partly paid", "paid": "paid", "credited": "credited"}


def _book_text(line: BookLine, currency: str, sh: Shown) -> str:
    """A posting line in the books currency, at the amount the ledger posts; a line in another currency also
    with its own amount and rate."""
    if line.debit > 0:
        text = f"{line.number} {line.name}: debit {sh.amount(line.debit)} {currency}"
    else:
        text = f"{line.number} {line.name}: credit {sh.amount(line.credit)} {currency}"
    if line.currency is not None and line.currency != currency:
        text += f" ({fmt(line.own, line.currency)} {line.currency} at {format(line.rate.normalize(), 'f')})"
    return f"{text} ({line.party})" if line.party else text


def _own_books(sh: Shown, ctx: Ctx, debit: dict, credit: dict, amount: Decimal, currency: str,
               rate: Decimal | None) -> None:
    """The two lines this card posts itself (`_expense_lines`): the expense, in another currency with its own
    amount at its payment's rate, and clearing in books money; each at the books amount the ledger posts."""
    books = amount if rate is None else books_amount(amount, rate, ctx.currency)
    own = (currency, amount, rate) if rate is not None else ()
    sh.book(_book_text(BookLine(debit["number"], debit["name"], books, Decimal(0), "", *own), ctx.currency, sh))
    sh.book(_book_text(BookLine(credit["number"], credit["name"], Decimal(0), books, ""), ctx.currency, sh))


def _paid_rows(sh: Shown, ctx: Ctx, plan: _Plan, entry: _Entry) -> None:
    paid, finding = entry.paid, entry.finding
    currency = finding["currency"]
    amount = _scaled(finding["amount"], currency)
    invoice = _invoice_of(finding)
    again = entry.undone
    if again is not None:
        sh.line("Payment posted again",
                f"{invoice} ({paid.customer['name']}): {_shown(sh, ctx, amount, currency, paid.rate)}, paid at "
                f"{_display(finding['provider'])} on {undone.day(finding['occurred_on'])}; its posting "
                f"{again.payment} was undone on {undone.day(again.on)}")
    if paid.mode == "on_account":
        if again is None:
            sh.line("Payment on account",
                    f"{paid.customer['name']}: {_shown(sh, ctx, amount, currency, paid.rate)}")
        sh.warning(paid.notice)
    else:
        if again is None:
            sh.line("Payment",
                    f"{invoice} ({paid.customer['name']}): {_shown(sh, ctx, amount, currency, paid.rate)}")
        for number, applied in paid.allocations:
            owing = plan.owing.get(number, applied)
            after = "paid" if applied >= owing else "partly paid"
            if currency == ctx.currency:
                figures = f"{sh.amount(applied)} of {sh.amount(owing)}"
            else:
                figures = f"{fmt(applied, currency)} {currency} of {fmt(owing, currency)} {currency}"
            sh.line("Applied to", f"{number} ({figures} outstanding), now {after}")
        if paid.unallocated > 0:
            sh.line("Credit left", f"{_shown(sh, ctx, paid.unallocated, currency, paid.rate)} stays as credit on "
                                   f"{paid.customer['name']}")
    for line in paid.lines:
        sh.book(_book_text(line, ctx.currency, sh))
    fee = undone.fee_posted(ctx, finding) if again is not None else None
    if fee is not None:
        sh.line("Fee", f"{invoice}: the {_display(finding['provider'])} fee of {sh.amount(fee)} {ctx.currency} "
                       "stands as posted; it is not posted again")
    if paid.fee_account is not None:
        sh.line("Fee", f"{invoice}: {_shown(sh, ctx, paid.fee, paid.fee_currency, paid.fee_rate)}, "
                       f"to {_display(finding['provider'])}")
        _own_books(sh, ctx, paid.fee_account, paid.clearing, paid.fee, paid.fee_currency, paid.fee_rate)


def _in_books(ctx: Ctx, amount: Decimal, rate: Decimal | None) -> Decimal:
    return amount if rate is None else books_amount(amount, rate, ctx.currency)


def _own_postings(ctx, entry):
    finding = entry.finding
    paid, lost = entry.paid, entry.lost
    if paid is not None and paid.fee_account is not None:
        lines = _fee_lines(ctx, paid.fee_account, paid.clearing, paid.fee, paid.fee_currency, paid.fee_rate)
        yield FEE_VOUCHER, lines, "fee", _in_books(ctx, paid.fee, paid.fee_rate)
    if lost is not None:
        currency = finding["currency"]
        amount = _scaled(finding["amount"], currency)
        lines = _chargeback_lines(ctx, lost.charge_account, lost.clearing, amount, currency, lost.rate)
        yield CHARGEBACK_VOUCHER, lines, "chargeback", _in_books(ctx, amount, lost.rate)
        if lost.fee_account is not None:
            lines = _fee_lines(ctx, lost.fee_account, lost.clearing, lost.fee, lost.fee_currency, lost.fee_rate)
            yield FEE_VOUCHER, lines, "dispute fee", _in_books(ctx, lost.fee, lost.fee_rate)


def _budget_preview(ctx, plan):
    def books(ln, own, functional):
        # The budget reads books money: a foreign line without its books amount takes it from its rate.
        if functional is not None:
            return functional
        if ln.currency is not None and ln.currency != ctx.currency and ln.rate is not None:
            return quantize(own * ln.rate, ctx.currency)
        return own

    lines = [{"account_id": ln.account_id, "date": entry.finding["occurred_on"].isoformat(),
              "debit": str(books(ln, ln.debit, ln.functional_debit)),
              "credit": str(books(ln, ln.credit, ln.functional_credit))}
             for entry in plan.entries for _, posting, _, _ in _own_postings(ctx, entry) for ln in posting]
    try:
        return call_service(ctx, CALLER, "budgets.spend_left", {"lines": lines})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def _preview_card(ctx: Ctx, plan: _Plan) -> Preview:
    """The card: one row per staged result, the books of every posting line, nothing else."""
    currency = ctx.currency
    sh = Shown(currency)
    sh.title("Post the provider results")
    for entry in plan.entries:
        finding = entry.finding
        invoice = _invoice_of(finding)
        if entry.paid is not None:
            _paid_rows(sh, ctx, plan, entry)
        elif entry.refund is not None:
            refund = entry.refund
            words = _STATUS_WORDS.get(refund.status_after or "", refund.status_after or "")
            shown = _shown(sh, ctx, _scaled(finding["amount"], finding["currency"]), finding["currency"], None)
            text = f"{invoice or refund.pay_number}: {shown}"
            if refund.invoice and refund.owes_after is not None:
                owes = sh.amount(to_decimal(refund.owes_after))
                text += f", {refund.invoice} owes {owes} again"
            sh.line("Refund", f"{text}, {words}" if words else text)
            for repeat in refund.repeats:
                sh.line("Possible repeat", f"{invoice or refund.pay_number}: {_repeat_text(repeat)}. "
                                           "Post this refund only if it is a second one.")
            for line in refund.lines:
                sh.book(_book_text(line, currency, sh))
        elif entry.lost is not None:
            lost, own = entry.lost, finding["currency"]
            amount = _scaled(finding["amount"], own)
            sh.line("Chargeback", f"{invoice}: {_shown(sh, ctx, amount, own, lost.rate)}; the invoice stays paid")
            _own_books(sh, ctx, lost.charge_account, lost.clearing, amount, own, lost.rate)
            if lost.fee_account is not None:
                sh.line("Dispute fee", f"{invoice}: {_shown(sh, ctx, lost.fee, lost.fee_currency, lost.fee_rate)}")
                _own_books(sh, ctx, lost.fee_account, lost.clearing, lost.fee, lost.fee_currency, lost.fee_rate)
        elif entry.payout is not None:
            shown = _shown(sh, ctx, _scaled(finding["amount"], finding["currency"]), finding["currency"], None)
            sh.line("Payout", f"{shown} to {_label(entry.payout.bank)}")
            for line in entry.payout.lines:
                sh.book(_book_text(line, currency, sh))
        elif entry.action == "dispute_opened":
            shown = sh.amount(_scaled(finding["amount"], finding["currency"]))
            sh.line("Dispute opened", f"Dispute opened on {invoice}: {shown} {finding['currency']}; "
                                      f"nothing posts until it is decided.")
        elif entry.back is not None:
            sh.line("Payout failed", _back_text(finding, sh.amount(_scaled(finding["amount"], currency)),
                                                entry.back))
            for line in entry.back.lines:
                sh.book(_book_text(line, currency, sh))
        elif entry.action == "pending":
            sh.line(f"Payout arrives on {finding['arrival_on'].isoformat()}",
                    f"{sh.amount(_scaled(finding['amount'], finding['currency']))} {finding['currency']} "
                    f"from {_display(finding['provider'])}")
        elif entry.action == "settling":
            sh.line(f"Payout posts on {payouts.final_on(finding['arrival_on']).isoformat()}",
                    _settling_text(finding, sh.amount(_scaled(finding["amount"], finding["currency"]))))
        elif entry.action == "skipped":
            sh.line("Skipped payout",
                    f"The {_display(finding['provider'])} payout of "
                    f"{sh.amount(_scaled(finding['amount'], finding['currency']))} {finding['currency']} cannot "
                    f"go to {_label(entry.target)}: these books post in {currency}.")
            sh.warning(f"The {_display(finding['provider'])} payout is in {finding['currency']}, "
                       f"{_label(entry.target)} is in {currency}; add a {finding['currency']} bank account.")
        else:
            sh.line(entry.label, entry.words)
    for row in plan.held:
        # A payment through a closed pay link can be taken; it waits for the owner's check, not for a hand entry.
        cannot = row["kind"] == kept.HELD and not row.get("link")
        sh.line("Cannot be taken" if cannot else "Needs your check", held_text(row))
    for link in plan.links:
        sh.line("Pay link to close", link["words"])
    for paid in plan.undone:
        sh.line("Pay link", undone.words(paid))
    for bank in plan.banks:
        sh.filled("payout_account", _label(bank), "read_as" if "Read_as" in bank else "payout_account",
                  bank.get("Read_as") or f"{_label(bank)}: the account this card's payouts go to.")
    budget = _budget_preview(ctx, plan)
    show_budget_rows(sh, budget["rows"])
    sh.footer("Nothing else posts.")
    return Preview(sh.card(), plan.token, needs=ApprovalNeeds(amount=plan.total),
                   policy_class="ask" if budget["asks"] else None)


def preview_post(ctx: Ctx, inp: PostProviderResults) -> Preview:
    return _preview_card(ctx, _plan(ctx, inp))


def read_set_post(ctx: Ctx, inp: PostProviderResults) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [*plan.read, *map(tuple, _budget_preview(ctx, plan)["read_set"])]


def _mark_posted(ctx: Ctx, finding: dict, ref: str) -> None:
    """The finding posted, with its payment, refund or transfer number or its own id."""
    t.set_finding(ctx.conn, finding["id"], finding["kind"], finding["amount"], finding.get("fee"),
                  finding.get("arrival_on"), "posted", ref, now(), finding.get("link_id"),
                  finding.get("invoice_number"))


def _post_own(ctx: Ctx, key: str, finding: dict, voucher: str, lines: list[ledger.Line], word: str,
              amount: Decimal) -> str:
    invoice = _invoice_of(finding)
    memo = f"{_display(finding['provider'])} {word}" + (f" for {invoice}" if invoice else "")
    posted = ledger.post(ctx, finding["occurred_on"], voucher, finding["id"], lines, memo=memo,
                         operation_key=key)
    audit(ctx, NAME, voucher, posted.posting_id,
          detail={"finding": finding["id"], "amount": _text(amount, ctx.currency)})
    return posted.posting_id


def commit_post(ctx: Ctx, inp: PostProviderResults, key: str) -> Result:
    plan = _plan(ctx, inp)
    own_postings, documents = [], []
    for entry in plan.entries:
        finding = entry.finding
        own_ref = None
        if entry.paid is not None:
            paid = entry.paid
            out = call_service(ctx, CALLER, SALES_MAKE_PAYMENT,
                               _payment_fields(finding, paid.customer["id"], paid.clearing, paid.mode))
            own_ref = out["number"]
        elif entry.refund is not None:
            out = call_service(ctx, CALLER, SALES_MAKE_REFUND, entry.refund.fields)
            _mark_posted(ctx, finding, out.get("refund_number") or "")
            _follow_payment(ctx, finding, entry.refund.pay_number, out)
        elif entry.lost is not None:
            own_ref = finding["id"]
        elif entry.payout is not None:
            out = call_service(ctx, CALLER, TRANSFER_MAKE,
                               _payout_fields(ctx, finding, entry.payout.clearing, entry.payout.bank))
            _mark_posted(ctx, finding, out["number"])
        elif entry.back is not None:
            out = call_service(ctx, CALLER, TRANSFER_MAKE, _payout_back_fields(ctx, finding, entry.back))
            _mark_posted(ctx, finding, out["number"])
        elif entry.action == "closes":
            t.set_finding(ctx.conn, finding["id"], finding["kind"], finding["amount"], finding.get("fee"),
                          finding.get("arrival_on"), "closed", finding.get("posted_ref"), finding.get("posted_at"),
                          finding.get("link_id"), finding.get("invoice_number"))
            audit(ctx, NAME, "pay_finding", finding["id"],
                  detail={"refund": finding["object_id"], "closed": "its payment's posting was undone"})
        for voucher, lines, word, amount in _own_postings(ctx, entry):
            own_postings.append(_post_own(ctx, key, finding, voucher, lines, word, amount))
            documents.append(_invoice_of(finding) or finding["object_id"])
        if own_ref is not None:
            _mark_posted(ctx, finding, own_ref)
    if own_postings:
        # A provider card can carry several fees and posting dates. Check its
        # own postings together so the warning uses their full effect.
        try:
            call_service(ctx, CALLER, "budgets.check_spend", {
                "posting_ids": own_postings, "operation_key": key,
                "document": ", ".join(dict.fromkeys(documents))})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
                raise
    return _result(ctx, plan)


def _result(ctx: Ctx, plan: _Plan) -> Result:
    """The posted answer: how many results posted, which refunds closed with nothing posted, and which payouts
    still arrive."""
    sh = Shown(ctx.currency)
    closed = [f"Closed the {_display(entry.finding['provider'])} refund {entry.finding['object_id']} of "
              f"{_invoice_of(entry.finding) or entry.undone.invoice}: its payment's posting was undone, so nothing "
              "posts for it." for entry in plan.entries if entry.action == "closes"]
    if not plan.posted:
        return Result(" ".join(closed), {"posted": 0, "pending": plan.pending, "closed": len(closed)})
    shown = f"{sh.amount(plan.total, 'total')} {ctx.currency}"
    text = f"Posted {plan.posted} provider result{'s' if plan.posted != 1 else ''} totalling {shown}."
    if closed:
        text += " " + " ".join(closed)
    if plan.pending:
        count = len(plan.pending)
        text += f" {count} payout{'s arrive' if count != 1 else ' arrives'} later."
    data: dict = {"posted": plan.posted, "pending": plan.pending}
    if plan.settling:
        count = len(plan.settling)
        name = _display(next(e.finding["provider"] for e in plan.entries if e.action == "settling"))
        text += (f" {count} payout{'s post' if count != 1 else ' posts'} once {name} can no longer fail "
                 f"{'them' if count != 1 else 'it'}.")
        data["settling"] = plan.settling
    return Result(text, data, [shown], sh.amounts)


def results_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed card by its operation key, rebuilt from its stored outcome; None when it never committed."""
    row = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key)).mappings().first()
    if row is None or row["status"] != "committed":
        return None
    stored = json.loads(row["result_json"])
    amounts = [Amount(entry["what"], entry.get("of"), entry["value"], entry["currency"],
                      entry.get("kind", "amount"))
               for entry in stored.get("amounts", [])]
    return Result(stored.get("text") or "", stored.get("data") or {}, stored.get("figures") or [], amounts)


CONTRACT = WriteContract(
    NAME, CALLER, "write",
    "Post the staged provider results: card payments with their fees, refunds, chargebacks and payouts, as one card.",
    PostProviderResults, preview=preview_post, commit=commit_post, read_set=read_set_post,
    find_by_operation_key=results_by_key, moves_money=True, policy_class="ask", amounts=("total",),
    no_date_reason={"en": "Each posting uses the date the provider reported."})

CONTRACTS = [CONTRACT]
USES = [SALES_PREVIEW_PAYMENT, SALES_MAKE_PAYMENT, SALES_PREVIEW_REFUND, SALES_MAKE_REFUND,
        INVOICE_STATE, TRANSFER_PREVIEW + "?", TRANSFER_MAKE + "?", RATE_LOOKUP + "?"]
VOUCHER_TYPES = [FEE_VOUCHER, CHARGEBACK_VOUCHER]
PROTECTED_UNDO = "record a journal entry that reverses it"
DECLARES: dict = {
    "tool_areas": {NAME: ToolPlace(area="payments", place=40)},
    "uses": list(USES),
    "voucher_types": list(VOUCHER_TYPES),
    "posting_types": {
        FEE_VOUCHER: PostingType(moves="protected", label="a provider fee", undo=PROTECTED_UNDO,
                                 source="that payment result"),
        CHARGEBACK_VOUCHER: PostingType(moves="protected", label="a chargeback", undo=PROTECTED_UNDO,
                                        source="that payment result")},
    "approval_amounts": [NAME],
}
