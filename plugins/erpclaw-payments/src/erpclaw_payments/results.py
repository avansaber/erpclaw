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
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.payables import paying_account
from erpclaw_core.plugins import call_service

from . import settings as pay_settings
from . import tables as t
from .links import issued_number
from .staged import can_post_today, staged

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
RATE_LOOKUP = "currency.lookup_rate"
FEE_ROLE = "provider_fees"
CHARGEBACK_ROLE = "provider_chargebacks"
METHOD = "card"
POSTS = ("paid", "on_account", "refund", "lost", "payout")
KIND_LABEL = {"paid": "Payment", "refund": "Refund", "dispute_lost": "Chargeback", "payout": "Payout"}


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


def _to_books(ctx: Ctx, amount: Decimal, rate: Decimal | None) -> Decimal:
    """An amount in books money: as it is with no rate, else round_half_up(amount x rate) at the books scale, the
    way the ledger turns a foreign line into books money."""
    return amount if rate is None else quantize(amount * rate, ctx.currency)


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
    return f"{fmt(amount, currency)} {currency} = {sh.amount(_to_books(ctx, amount, rate))} {ctx.currency}"


def _invoice_of(finding: dict) -> str:
    return (finding.get("invoice_number") or "").strip()


@dataclass
class BookLine:
    """One posting line a service previews: the card's books show it, the commit posts it."""

    number: str
    name: str
    debit: Decimal
    credit: Decimal
    party: str


def _book_lines(out: dict) -> list[BookLine]:
    return [BookLine(line["account_number"], line["account_name"], to_decimal(line["debit"]),
                     to_decimal(line["credit"]), line.get("party") or "")
            for line in out.get("lines") or []]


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


@dataclass
class _Refund:
    """A staged refund the card posts against its posted payment."""

    clearing: dict
    pay_number: str
    status_after: str | None
    lines: list[BookLine]
    read: list[tuple[str, str]]


@dataclass
class _Lost:
    """A lost dispute the card posts: the chargeback with its dispute fee."""

    clearing: dict
    charge_account: dict
    fee: Decimal
    fee_account: dict | None
    rate: Decimal | None = None


@dataclass
class _Payout:
    """A staged payout the card posts as a transfer from clearing to the bank."""

    clearing: dict
    bank: dict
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
    target: dict | None = None
    by_hand: bool = False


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


def _left_out(finding: dict, words: str) -> _Entry:
    return _Entry(finding, "left_out", label=KIND_LABEL.get(finding["kind"], "Payment"), words=words)


def _expense_lines(ctx: Ctx, expense: dict, clearing: dict, amount: Decimal, currency: str,
                   rate: Decimal | None) -> list[ledger.Line]:
    """Dr the expense, Cr clearing. In another currency the expense line keeps its foreign amount at the
    payment's rate, and clearing takes the books amount, as the payment's own clearing line does."""
    if rate is None:
        return [ledger.Line(expense["id"], debit=amount), ledger.Line(clearing["id"], credit=amount)]
    return [ledger.Line(expense["id"], debit=amount, currency=currency, rate=rate),
            ledger.Line(clearing["id"], credit=_to_books(ctx, amount, rate))]


def _fee_lines(ctx: Ctx, fee_account: dict, clearing: dict, fee: Decimal, currency: str,
               rate: Decimal | None) -> list[ledger.Line]:
    return _expense_lines(ctx, fee_account, clearing, fee, currency, rate)


def _chargeback_lines(ctx: Ctx, charge_account: dict, clearing: dict, amount: Decimal, currency: str,
                      rate: Decimal | None) -> list[ledger.Line]:
    return _expense_lines(ctx, charge_account, clearing, amount, currency, rate)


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


def _refund_fields(finding: dict, pay_number: str, clearing: dict) -> dict:
    return {"payment": pay_number,
            "amount": _money(_scaled(finding["amount"], finding["currency"]), finding["currency"]),
            "date": finding["occurred_on"].isoformat(), "account_id": clearing["id"], "method": METHOD,
            "reference": finding["object_id"]}


def _payout_fields(ctx: Ctx, finding: dict, clearing: dict, bank: dict) -> dict:
    when = finding.get("arrival_on") or finding["occurred_on"]
    return {"source_id": clearing["id"], "destination_id": bank["id"],
            "amount": _money(_scaled(finding["amount"], ctx.currency), ctx.currency),
            "date": when.isoformat(), "memo": f"{_display(finding['provider'])} payout {finding['object_id']}"}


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
    amount = _scaled(finding["amount"], finding["currency"])
    notice = None
    try:
        out = call_service(ctx, CALLER, SALES_PREVIEW_PAYMENT,
                           _payment_fields(finding, customer["id"], clearing, "invoice"))
        mode = "invoice"
    except Refusal as exc:
        if exc.code != "invoice_not_open":
            return _left_out(finding, exc.message)
        try:
            out = call_service(ctx, CALLER, SALES_PREVIEW_PAYMENT,
                               _payment_fields(finding, customer["id"], clearing, "on_account"))
        except Refusal as again:
            return _left_out(finding, again.message)
        mode = "on_account"
        said = exc.message.rstrip().rstrip(".")
        notice = (f"{said}, so the payment of {_text(amount, finding['currency'])} stays as credit "
                  f"on {customer['name']}")
    fee = _scaled(finding.get("fee") or 0, finding["currency"])
    fee_account = None
    try:
        rate = _rate_on(ctx, finding["currency"], finding["occurred_on"])
        if fee > 0:
            fee_account = pay_settings.role_account(ctx, FEE_ROLE)
            ledger.check_post(ctx, finding["occurred_on"], FEE_VOUCHER, finding["id"],
                              _fee_lines(ctx, fee_account, clearing, fee, finding["currency"], rate))
    except Refusal as exc:
        return _left_out(finding, exc.message)
    paid = _Paid(customer, clearing, mode,
                 [(alloc["number"], to_decimal(alloc["amount"])) for alloc in out.get("allocations") or []],
                 to_decimal(out.get("unallocated") or 0), _book_lines(out), _read_rows(out), fee, fee_account,
                 notice, rate)
    return _Entry(finding, "on_account" if mode == "on_account" else "paid", paid=paid)


def _posted_payment(ctx: Ctx, finding: dict) -> str | None:
    """The payment number of a refund's charge, once that payment is posted."""
    if not finding.get("charge_id"):
        return None
    return ctx.conn.execute(select(t.finding.c.posted_ref).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.provider == finding["provider"],
        t.finding.c.kind == "paid", t.finding.c.charge_id == finding["charge_id"],
        t.finding.c.state == "posted")).scalars().first()


def _payment_day(ctx: Ctx, finding: dict):
    """The day of the payment a chargeback belongs to: its charge's paid result, else None."""
    if not finding.get("charge_id"):
        return None
    return ctx.conn.execute(select(t.finding.c.occurred_on).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.provider == finding["provider"],
        t.finding.c.kind == "paid", t.finding.c.charge_id == finding["charge_id"]).order_by(
        t.finding.c.staged_at)).scalars().first()


def _paid_result(ctx: Ctx, finding: dict) -> bool:
    """Whether a paid result of a refund's or a chargeback's charge is staged or posted."""
    if not finding.get("charge_id"):
        return False
    return ctx.conn.execute(select(t.finding.c.id).where(
        t.finding.c.company_id == ctx.company_id, t.finding.c.provider == finding["provider"],
        t.finding.c.kind == "paid", t.finding.c.charge_id == finding["charge_id"],
        t.finding.c.state.in_(("staged", "posted")))).first() is not None


def _paid_by_hand(ctx: Ctx, finding: dict) -> bool:
    """Whether a refund's or a chargeback's invoice was paid by another payment, recorded by hand: no
    paid result of its charge is staged or posted, and nothing is open on the invoice any more. Its
    payment then never posts from the staged results, so the row would wait for ever."""
    invoice = _invoice_of(finding)
    if not invoice or _paid_result(ctx, finding):
        return False
    out = call_service(ctx, CALLER, OPEN_INVOICES, {"as_of": ctx.today.isoformat()})
    return all(row["invoice"] != invoice for row in out["invoices"])


def _hand_paid(finding: dict, what: str) -> _Entry:
    """A refund or a chargeback of an invoice paid by hand: left out, and it stays staged, since no
    payment of these results posted it and no tool records the refund or the chargeback by hand."""
    entry = _left_out(finding, f"{_invoice_of(finding)}: Its payment was recorded by hand, so ERPClaw cannot "
                               f"post this {what} from the staged results, and cannot record it by hand yet. "
                               "It stays in the staged results.")
    entry.by_hand = True
    return entry


def _refund_entry(ctx: Ctx, finding: dict, clearing: dict) -> _Entry:
    """A staged refund: against its posted payment, waiting while the payment is not posted, or left out
    when the invoice was paid by hand."""
    pay_number = _posted_payment(ctx, finding)
    if not pay_number:
        if _paid_by_hand(ctx, finding):
            return _hand_paid(finding, "refund")
        amount = _text(_scaled(finding["amount"], finding["currency"]), finding["currency"])
        what = _invoice_of(finding) or f"{amount} {finding['currency']}"
        return _Entry(finding, "waiting", label="Refund", words=f"{what}: waits for its payment.")
    try:
        out = call_service(ctx, CALLER, SALES_PREVIEW_REFUND, _refund_fields(finding, pay_number, clearing))
    except Refusal as exc:
        return _left_out(finding, exc.message)
    return _Entry(finding, "refund", refund=_Refund(clearing, pay_number, out.get("status_after"),
                                                    _book_lines(out), _read_rows(out)))


def _lost_entry(ctx: Ctx, finding: dict, clearing: dict) -> _Entry:
    """A lost dispute: the chargeback with its dispute fee, at its payment's rate; the invoice stays paid."""
    currency = finding["currency"]
    amount = _scaled(finding["amount"], currency)
    paid_on = None
    if currency != ctx.currency:
        paid_on = _payment_day(ctx, finding)
        if paid_on is None:
            if _paid_by_hand(ctx, finding):
                return _hand_paid(finding, "chargeback")
            what = _invoice_of(finding) or f"{_text(amount, currency)} {currency}"
            return _Entry(finding, "waiting", label="Chargeback", words=f"{what}: waits for its payment.")
    when = finding["occurred_on"]
    fee = _scaled(finding.get("fee") or 0, currency)
    fee_account = None
    try:
        rate = _rate_on(ctx, currency, paid_on) if paid_on is not None else None
        charge_account = pay_settings.role_account(ctx, CHARGEBACK_ROLE)
        ledger.check_post(ctx, when, CHARGEBACK_VOUCHER, finding["id"],
                          _chargeback_lines(ctx, charge_account, clearing, amount, currency, rate))
        if fee > 0:
            fee_account = pay_settings.role_account(ctx, FEE_ROLE)
            ledger.check_post(ctx, when, FEE_VOUCHER, finding["id"],
                              _fee_lines(ctx, fee_account, clearing, fee, currency, rate))
    except Refusal as exc:
        return _left_out(finding, exc.message)
    return _Entry(finding, "lost", lost=_Lost(clearing, charge_account, fee, fee_account, rate))


def _payout_entry(ctx: Ctx, finding: dict, clearing: dict, bank: dict | None) -> _Entry:
    """A staged payout: a transfer to the bank, pending while it has not arrived."""
    amount = _scaled(finding["amount"], finding["currency"])
    if not can_post_today(finding, ctx.today):
        return _Entry(finding, "pending")
    if bank is None:
        return _left_out(finding, f"{_display(finding['provider'])} has no payout account: run "
                                  f"set_up_payments with payout_account.")
    if finding["currency"] != ctx.currency:
        return _Entry(finding, "skipped", target=bank)
    try:
        out = call_service(ctx, CALLER, TRANSFER_PREVIEW, _payout_fields(ctx, finding, clearing, bank))
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return _left_out(finding, f"{_text(amount, ctx.currency)} {ctx.currency}: switch on transfers "
                                      f"to post it.")
        return _left_out(finding, exc.message)
    return _Entry(finding, "payout", payout=_Payout(clearing, bank, _book_lines(out), _read_rows(out)))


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
    if inp.invoice is not None and inp.invoice.strip():
        want = issued_number(inp.invoice)
        rows = [row for row in rows if _invoice_of(row) == want]
    settings: dict[str, dict | None] = {}
    unset: dict[str, str] = {}
    entries: list[_Entry] = []
    for finding in rows:
        provider, kind = finding["provider"], finding["kind"]
        if kind == "dispute_opened":
            entries.append(_Entry(finding, "dispute_opened"))
            continue
        if provider not in settings:
            try:
                settings[provider] = pay_settings.setting(ctx, provider)
            except Refusal as exc:
                settings[provider] = None
                unset[provider] = exc.message
        setting = settings[provider]
        if setting is None:
            entries.append(_left_out(finding, unset[provider]))
            continue
        clearing = _account(ctx, setting["clearing_account_id"])
        if kind == "paid":
            entries.append(_paid_entry(ctx, finding, clearing))
        elif kind == "refund":
            entries.append(_refund_entry(ctx, finding, clearing))
        elif kind == "dispute_lost":
            entries.append(_lost_entry(ctx, finding, clearing))
        else:
            entries.append(_payout_entry(ctx, finding, clearing,
                                         bank or _account(ctx, setting["payout_account_id"])))
    posting = [entry for entry in entries if entry.action in POSTS]
    if not posting:
        skipped = [entry for entry in entries if entry.action == "skipped"]
        if skipped:
            raise _currency_refusal(ctx, skipped[0])
        if unset:
            raise Refusal(next(iter(unset.values())), "payments_not_set_up")
        if entries and all(entry.by_hand for entry in entries):
            raise Refusal(" ".join(entry.words for entry in entries), "nothing_to_post")
        raise Refusal("There is nothing to post: no staged payment result can post today.", "nothing_to_post")
    total = quantize(sum((_books_amount(ctx, entry) for entry in posting), Decimal("0")), ctx.currency)
    pending = [{"arrival": entry.finding["arrival_on"].isoformat(),
                "amount": _text(_scaled(entry.finding["amount"], entry.finding["currency"]),
                                entry.finding["currency"]),
                "currency": entry.finding["currency"]}
               for entry in entries if entry.action == "pending"]
    banks: list[dict] = []
    for entry in posting:
        if entry.payout is not None and all(b["id"] != entry.payout.bank["id"] for b in banks):
            banks.append(entry.payout.bank)
    return _Plan(entries, _read_set(ctx, entries, settings), _token(inp, entries, settings, total), total,
                 len(posting), pending, _owing(ctx, entries), banks)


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
    return _to_books(ctx, _scaled(finding["amount"], finding["currency"]), _rate_of(entry))


def _read_set(ctx: Ctx, entries: list[_Entry], settings: dict[str, dict | None]) -> list[tuple[str, str]]:
    """The staged rows, the settings, the accounts and each service preview's rows."""
    read: list[tuple[str, str]] = [("company", ctx.company_id)]
    for entry in entries:
        read.append(("pay_finding", entry.finding["id"]))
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
            read += entry.refund.read
        if entry.lost is not None:
            accounts += [entry.lost.clearing, entry.lost.charge_account, entry.lost.fee_account]
        if entry.payout is not None:
            accounts += [entry.payout.clearing, entry.payout.bank]
            read += entry.payout.read
        read += [("account", account["id"]) for account in accounts if account is not None]
        if (entry.paid is not None and entry.paid.fee > 0) or entry.lost is not None:
            read.append(("fiscal_period", ledger.open_period(ctx, entry.finding["occurred_on"])["id"]))
    return list(dict.fromkeys(read))


def _token(inp: PostProviderResults, entries: list[_Entry], settings: dict[str, dict | None],
           total: Decimal) -> str:
    parts: list = [inp.invoice or "", inp.bank_account or ""]
    for provider in sorted(settings):
        setting = settings[provider]
        parts += [provider, setting["clearing_account_id"] if setting else "",
                  (setting or {}).get("payout_account_id") or ""]
    for entry in entries:
        finding = entry.finding
        parts += [finding["id"], finding["kind"], finding["amount"], finding.get("fee"),
                  finding.get("invoice_number"), finding.get("occurred_on"), finding.get("arrival_on"),
                  entry.action, entry.words, finding["currency"], _rate_of(entry)]
        if entry.paid is not None:
            parts += [entry.paid.mode, entry.paid.unallocated, entry.paid.allocations]
            parts += [_line_part(line) for line in entry.paid.lines]
        if entry.refund is not None:
            parts += [entry.refund.pay_number, entry.refund.status_after]
            parts += [_line_part(line) for line in entry.refund.lines]
        if entry.payout is not None:
            parts += [entry.payout.bank["id"]] + [_line_part(line) for line in entry.payout.lines]
    parts.append(total)
    return hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()


def _line_part(line: BookLine) -> str:
    return f"{line.number}={line.debit}={line.credit}={line.party}"


def _currency_refusal(ctx: Ctx, entry: _Entry) -> Refusal:
    """The refusal when a payout in another currency is left out and nothing can post."""
    finding, label = entry.finding, _label(entry.target)
    amount = _text(_scaled(finding["amount"], finding["currency"]), finding["currency"])
    return Refusal(f"The {_display(finding['provider'])} payout of {amount} {finding['currency']} cannot go to "
                   f"{label}: these books post in {ctx.currency}, the payout is in {finding['currency']}.",
                   "payout_currency_mismatch", options=[label], field="bank_account",
                   choices=[{"label": label, "ref": entry.target["number"]}])


_STATUS_WORDS = {"submitted": "open", "partly_paid": "partly paid", "paid": "paid"}


def _book_text(line: BookLine, currency: str, sh: Shown) -> str:
    if line.debit > 0:
        text = f"{line.number} {line.name}: debit {sh.amount(line.debit)} {currency}"
    else:
        text = f"{line.number} {line.name}: credit {sh.amount(line.credit)} {currency}"
    return f"{text} ({line.party})" if line.party else text


def _own_books(sh: Shown, ctx: Ctx, debit: dict, credit: dict, amount: Decimal, currency: str,
               rate: Decimal | None) -> None:
    """The two lines this card posts itself: the expense in its own currency, clearing in books money."""
    sh.book(f"{_label(debit)}: debit {_shown(sh, ctx, amount, currency, rate)}")
    sh.book(f"{_label(credit)}: credit {sh.amount(_to_books(ctx, amount, rate))} {ctx.currency}")


def _paid_rows(sh: Shown, ctx: Ctx, plan: _Plan, entry: _Entry) -> None:
    paid, finding = entry.paid, entry.finding
    currency = finding["currency"]
    amount = _scaled(finding["amount"], currency)
    invoice = _invoice_of(finding)
    if entry.action == "on_account":
        sh.line("Payment on account", f"{paid.customer['name']}: {_shown(sh, ctx, amount, currency, paid.rate)}")
        sh.warning(paid.notice)
    else:
        sh.line("Payment", f"{invoice} ({paid.customer['name']}): {_shown(sh, ctx, amount, currency, paid.rate)}")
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
    if paid.fee_account is not None:
        sh.line("Fee", f"{invoice}: {_shown(sh, ctx, paid.fee, currency, paid.rate)}, "
                       f"to {_display(finding['provider'])}")
        _own_books(sh, ctx, paid.fee_account, paid.clearing, paid.fee, currency, paid.rate)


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
            sh.line("Refund", f"{text}, now {words}" if words else text)
            for line in refund.lines:
                sh.book(_book_text(line, currency, sh))
        elif entry.lost is not None:
            lost, own = entry.lost, finding["currency"]
            amount = _scaled(finding["amount"], own)
            sh.line("Chargeback", f"{invoice}: {_shown(sh, ctx, amount, own, lost.rate)}; the invoice stays paid")
            _own_books(sh, ctx, lost.charge_account, lost.clearing, amount, own, lost.rate)
            if lost.fee_account is not None:
                sh.line("Dispute fee", f"{invoice}: {_shown(sh, ctx, lost.fee, own, lost.rate)}")
                _own_books(sh, ctx, lost.fee_account, lost.clearing, lost.fee, own, lost.rate)
        elif entry.payout is not None:
            shown = _shown(sh, ctx, _scaled(finding["amount"], finding["currency"]), finding["currency"], None)
            sh.line("Payout", f"{shown} to {_label(entry.payout.bank)}")
            for line in entry.payout.lines:
                sh.book(_book_text(line, currency, sh))
        elif entry.action == "dispute_opened":
            shown = sh.amount(_scaled(finding["amount"], finding["currency"]))
            sh.line("Dispute opened", f"Dispute opened on {invoice}: {shown} {finding['currency']}; "
                                      f"nothing posts until it is decided.")
        elif entry.action == "pending":
            sh.line(f"Payout arrives on {finding['arrival_on'].isoformat()}",
                    f"{sh.amount(_scaled(finding['amount'], finding['currency']))} {finding['currency']} "
                    f"from {_display(finding['provider'])}")
        elif entry.action == "skipped":
            sh.line("Skipped payout",
                    f"The {_display(finding['provider'])} payout of "
                    f"{sh.amount(_scaled(finding['amount'], finding['currency']))} {finding['currency']} cannot "
                    f"go to {_label(entry.target)}: these books post in {currency}.")
            sh.warning(f"The {_display(finding['provider'])} payout is in {finding['currency']}, "
                       f"{_label(entry.target)} is in {currency}; add a {finding['currency']} bank account.")
        else:
            sh.line(entry.label, entry.words)
    for bank in plan.banks:
        sh.filled("payout_account", _label(bank), "payout_account",
                  f"{_label(bank)}: the account this card's payouts go to.")
    sh.footer("Nothing else posts.")
    return Preview(sh.card(), plan.token, needs=ApprovalNeeds(amount=plan.total))


def preview_post(ctx: Ctx, inp: PostProviderResults) -> Preview:
    return _preview_card(ctx, _plan(ctx, inp))


def read_set_post(ctx: Ctx, inp: PostProviderResults) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read


def _mark_posted(ctx: Ctx, finding: dict, ref: str) -> None:
    """The finding posted, with its payment, refund or transfer number or its own id."""
    t.set_finding(ctx.conn, finding["id"], finding["kind"], finding["amount"], finding.get("fee"),
                  finding.get("arrival_on"), "posted", ref, now(), finding.get("link_id"),
                  finding.get("invoice_number"))


def _post_own(ctx: Ctx, key: str, finding: dict, voucher: str, lines: list[ledger.Line], word: str,
              amount: Decimal) -> None:
    invoice = _invoice_of(finding)
    memo = f"{_display(finding['provider'])} {word}" + (f" for {invoice}" if invoice else "")
    posted = ledger.post(ctx, finding["occurred_on"], voucher, finding["id"], lines, memo=memo,
                         operation_key=key)
    audit(ctx, NAME, voucher, posted.posting_id,
          detail={"finding": finding["id"], "amount": _text(amount, ctx.currency)})


def commit_post(ctx: Ctx, inp: PostProviderResults, key: str) -> Result:
    plan = _plan(ctx, inp)
    for entry in plan.entries:
        finding = entry.finding
        if entry.paid is not None:
            paid = entry.paid
            out = call_service(ctx, CALLER, SALES_MAKE_PAYMENT,
                               _payment_fields(finding, paid.customer["id"], paid.clearing, paid.mode))
            if paid.fee_account is not None:
                _post_own(ctx, key, finding, FEE_VOUCHER,
                          _fee_lines(ctx, paid.fee_account, paid.clearing, paid.fee, finding["currency"], paid.rate),
                          "fee", _to_books(ctx, paid.fee, paid.rate))
            _mark_posted(ctx, finding, out["number"])
        elif entry.refund is not None:
            out = call_service(ctx, CALLER, SALES_MAKE_REFUND,
                               _refund_fields(finding, entry.refund.pay_number, entry.refund.clearing))
            _mark_posted(ctx, finding, out.get("refund_number") or out.get("reversed") or "")
        elif entry.lost is not None:
            lost, own = entry.lost, finding["currency"]
            amount = _scaled(finding["amount"], own)
            _post_own(ctx, key, finding, CHARGEBACK_VOUCHER,
                      _chargeback_lines(ctx, lost.charge_account, lost.clearing, amount, own, lost.rate),
                      "chargeback", _to_books(ctx, amount, lost.rate))
            if lost.fee_account is not None:
                _post_own(ctx, key, finding, FEE_VOUCHER,
                          _fee_lines(ctx, lost.fee_account, lost.clearing, lost.fee, own, lost.rate),
                          "dispute fee", _to_books(ctx, lost.fee, lost.rate))
            _mark_posted(ctx, finding, finding["id"])
        elif entry.payout is not None:
            out = call_service(ctx, CALLER, TRANSFER_MAKE,
                               _payout_fields(ctx, finding, entry.payout.clearing, entry.payout.bank))
            _mark_posted(ctx, finding, out["number"])
    return _result(ctx, plan)


def _result(ctx: Ctx, plan: _Plan) -> Result:
    """The posted answer: how many results posted, and which payouts still arrive."""
    sh = Shown(ctx.currency)
    shown = f"{sh.amount(plan.total, 'total')} {ctx.currency}"
    text = f"Posted {plan.posted} provider result{'s' if plan.posted != 1 else ''} totalling {shown}."
    if plan.pending:
        count = len(plan.pending)
        text += f" {count} payout{'s arrive' if count != 1 else ' arrives'} later."
    return Result(text, {"posted": plan.posted, "pending": plan.pending}, [shown], sh.amounts)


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
    find_by_operation_key=results_by_key, moves_money=True, amounts=("total",),
    no_date_reason={"en": "Each posting uses the date the provider reported."})

CONTRACTS = [CONTRACT]
USES = [SALES_PREVIEW_PAYMENT, SALES_MAKE_PAYMENT, SALES_PREVIEW_REFUND, SALES_MAKE_REFUND,
        TRANSFER_PREVIEW + "?", TRANSFER_MAKE + "?", RATE_LOOKUP + "?"]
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
