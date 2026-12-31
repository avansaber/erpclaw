"""Supplier-payment planning and its guarded writer.

Only engine-resolved IDs enter here. The writer needs the original live Core
commit context and its exact registered pay_supplier card. Core owns the
transaction, savepoint and outcome.
Delivery and opening payables are verified against their actual original postings.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import hmac
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from sqlalchemy import select

from . import integration, ledger, models as m, named_rate, number_lookup, payables
from .common import Ctx, Refusal, audit, new_id, now
from .contracts import Amount, ApprovalNeeds, Preview, Result, Shown, card_has_room
from .dates import display_day
from .money import MoneyError, fmt, quantize, to_amount, to_decimal
from .numbering import next_number
from .payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation
from .plugin_text import say
from .plugins import call_service

PAYMENT = "supplier_payment"
# Every open item is checked in full, whatever their number: its posting, its payments and its credits. The MAX
# figures bound what one payment certifies row by row in its read set. They hold for every open item of a payment
# with no named bill and at most MAX_ITEMS of them, and otherwise for the items the payment settles.
MAX_ITEMS = 200
MAX_HISTORY_PER_ITEM = 64
MAX_HISTORY = 1024
MAX_SOURCE_LINES = 64
# A person approves what the card shows, so the card stays bounded and every bill a payment settles is on it. The
# lines left free are for the company and date lines and for the reason on the card that reverses the payment.
CARD_SPARE_LINES = 3
# A card with this few bills and skipped bills together always fits.
ALWAYS_FITS = 20
# Held bills are listed one by one up to this many, then given as one count and sum.
SKIPPED_LISTED = 20
# A number from earlier books is shown up to this length; a longer one is cut, and a starting figure with one is told
# by its position.
OLD_NUMBER_SHOWN = 50
# Put before a number to mean the bill these books gave it, where the same words were another bill's old number.
BY_BOOKS = "books number "

_RATE_SHAPE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]{1,8})?$")


def _normalize_sent_rate(raw: object) -> str:
    if isinstance(raw, (float, bool)):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    try:
        text = raw.strip() if isinstance(raw, str) else raw
        number = text if isinstance(text, Decimal) else Decimal(text)
    except (InvalidOperation, ValueError, AttributeError, TypeError):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate") from None
    if not number.is_finite():
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    spelling = format(number.normalize(), "f")
    if not _RATE_SHAPE.match(spelling) or not re.search(r"[1-9]", spelling):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    return spelling


def _convert(ctx: Ctx, foreign: Decimal, from_currency: str, rate_spelling: str) -> Decimal:
    out = call_service(ctx, "core", "currency.convert", {
        "amount": {"value": format(foreign, "f"), "currency": from_currency},
        "rate": rate_spelling, "currency": ctx.currency})
    return to_decimal(out["value"]["value"])


@dataclass(frozen=True)
class PaySupplier:
    supplier_id: str
    bank_account_id: str
    amount: object
    posting_date: date
    filled: tuple = field(default=())
    currency: str | None = None
    rate: object = None
    bills: tuple[str, ...] = ()


@dataclass(frozen=True)
class PriorAllocation:
    allocation_id: str
    payment_id: str
    amount: Decimal
    payment_status: str


@dataclass(frozen=True)
class Item:
    id: str
    source_id: str
    source_number: str
    posting_date: date
    original_amount: Decimal
    outstanding: Decimal
    posting_id: str
    control_account_id: str
    prior_allocations: tuple[PriorAllocation, ...]
    source_type: str = payables.DELIVERY
    opening_sequence: int = 0
    currency: str = ""
    rate: Decimal | None = None
    functional_original: Decimal | None = None
    functional_outstanding: Decimal | None = None
    old_number: str = ""   # the number the bill had in earlier books
    label: str = ""        # how the card and the refusals name it


@dataclass(frozen=True)
class Allocation:
    item: Item
    amount: Decimal
    outstanding_after: Decimal
    functional_amount: Decimal | None = None
    functional_outstanding_after: Decimal | None = None
    gain: Decimal | None = None


@dataclass(frozen=True)
class PaymentPlan:
    request: PaySupplier
    supplier: dict
    bank: dict
    payable: dict
    amount: Decimal
    total_owed: Decimal
    eligible_owed: Decimal
    owed_after: Decimal
    items: tuple[Item, ...]
    allocations: tuple[Allocation, ...]
    read_set: tuple[tuple[str, str], ...]
    mode: str
    external: str | None
    codes: dict[str, str]
    currency: str = ""
    rate: Decimal | None = None
    rate_spelling: str | None = None
    rate_date: date | None = None
    custom_rate: bool = False
    functional_amount: Decimal | None = None
    functional_owed_after: Decimal | None = None
    exchange: dict | None = None
    books: str = ""
    skipped: tuple[Item, ...] = ()
    held_apart: tuple[Item, ...] = ()

    def posting_lines(self) -> list[ledger.Line]:
        if self.rate is None:
            return [ledger.Line(self.payable["id"], debit=self.amount, party_id=self.supplier["id"]),
                    ledger.Line(self.bank["id"], credit=self.amount)]
        assert self.functional_amount is not None
        books = self.books or "USD"
        lines = [ledger.Line(self.payable["id"], debit=self.amount, party_id=self.supplier["id"],
                             currency=self.currency, rate=self.rate,
                             functional_debit=self.functional_amount,
                             functional_credit=quantize(Decimal(0), books)),
                ledger.Line(self.bank["id"], credit=self.functional_amount)]
        for allocation in self.allocations:
            gain = allocation.gain or Decimal(0)
            if gain == 0:
                continue
            assert self.exchange is not None
            if gain > 0:
                lines.append(ledger.Line(self.exchange["id"], debit=gain))
                lines.append(ledger.Line(self.payable["id"], credit=gain, party_id=self.supplier["id"]))
            else:
                lines.append(ledger.Line(self.exchange["id"], credit=-gain))
                lines.append(ledger.Line(self.payable["id"], debit=-gain, party_id=self.supplier["id"]))
        return lines


def _id(value: object) -> str:
    if not isinstance(value, str) or not value or value.strip() != value or len(value) > 36:
        raise Refusal("Payment identities must be engine-resolved records of these books.", "payment_input")
    return value


def _amount(ctx: Ctx, value, *, positive: bool = True, currency: str | None = None) -> Decimal:
    code = currency or ctx.currency
    try:
        amount = to_amount(value, code)
    except MoneyError as exc:
        raise Refusal(f"The payment amounts must be exact amounts in {code}: {exc}.", "bad_amount") from None
    if amount < 0 or (positive and amount == 0):
        raise Refusal("The amount paid and each debt must be more than zero.", "bad_amount")
    return amount


def _sum(ctx: Ctx, values, currency: str | None = None) -> Decimal:
    with localcontext() as arithmetic:
        arithmetic.prec = 40
        return _amount(ctx, sum(values, Decimal(0)), positive=False, currency=currency)


def _date(value: object) -> date:
    if type(value) is not date:
        raise Refusal("A payment needs an exact calendar date.", "payment_date")
    return value


def _rows(ctx: Ctx, statement, maximum: int, what: str) -> list[dict]:
    # LIMIT is on SQL, before a driver/Python list can materialize a full relation.
    rows = [dict(row) for row in ctx.conn.execute(statement.limit(maximum + 1)).mappings()]
    if len(rows) > maximum:
        raise Refusal(f"There are more than {maximum} {what}; this bounded payment planner cannot certify "
                      "the complete allocation. Nothing was saved.", "payment_items_limit")
    return rows


def _supplier(ctx: Ctx, key: str) -> dict:
    row = ctx.conn.execute(select(m.party).where(m.party.c.id == key,
                              m.party.c.company_id == ctx.company_id)).mappings().first()
    if row is None or row["id"] != key or row["company_id"] != ctx.company_id or row["kind"] != "supplier":
        raise Refusal("That supplier is not a supplier of these books.", "bad_party")
    return dict(row)


def _bank(ctx: Ctx, key: str) -> dict:
    row = ctx.conn.execute(select(m.account).where(m.account.c.id == key,
                              m.account.c.company_id == ctx.company_id)).mappings().first()
    if (row is None or row["id"] != key or row["company_id"] != ctx.company_id
            or row["account_type"] not in ("bank", "cash") or row["is_group"]):
        raise Refusal("Choose a bank or cash leaf account in these books to pay from.", "payment_account")
    return dict(row)


@dataclass
class _Stored:
    """The stored rows the check of a supplier's open items reads, fetched by supplier with joined reads."""
    postings: dict = field(default_factory=dict)    # payable id -> its original posting
    reversed: set = field(default_factory=set)      # ids of postings that have a reversal
    lines: dict = field(default_factory=dict)       # posting id -> its ledger lines, in order
    history: dict = field(default_factory=dict)     # payable id -> its allocations
    payments: dict = field(default_factory=dict)    # payment id -> the payment
    members: dict = field(default_factory=dict)     # payment id -> all of its allocations
    targets: dict = field(default_factory=dict)     # payable id -> the item an allocation names
    credits: dict = field(default_factory=dict)     # payable id -> (credited, credited in the books currency)


def _grouped(ctx: Ctx, statement, key: str) -> dict:
    out: dict = {}
    for row in ctx.conn.execute(statement).mappings():
        out.setdefault(row[key], []).append(dict(row))
    return out


def _stored_rows(ctx: Ctx, supplier_id: str, rows: list[dict]) -> _Stored:
    """Everything the check of these open items reads, in a fixed number of statements. Each read joins to the
    supplier's open items, so no statement carries one parameter for each item."""
    t, a, pay = supplier_payable, supplier_payment_allocation, supplier_payment
    posting, entry = m.posting, m.ledger_entry
    open_here = (t.c.company_id == ctx.company_id, t.c.supplier_id == supplier_id, t.c.status == "open")
    # An opening item names its posting; every other item's posting is that of its own document.
    by_key = ((posting.c.company_id == t.c.company_id) & (posting.c.id == t.c.posting_id),
              t.c.source_type == payables.OPENING)
    by_document = ((posting.c.company_id == t.c.company_id) & (posting.c.voucher_type == t.c.source_type)
                   & (posting.c.voucher_id == t.c.source_id), t.c.source_type != payables.OPENING)
    stored = _Stored()
    posting_ids = []
    for joined, kind in (by_key, by_document):
        found = select(t.c.id.label("payable_id"), posting).join(posting, joined).where(*open_here, kind)
        for row in ctx.conn.execute(found).mappings():
            stored.postings.setdefault(row["payable_id"], dict(row))
        posting_ids.append(select(posting.c.id).join(t, joined).where(*open_here, kind))
    own_postings = posting_ids[0].union(posting_ids[1])
    stored.reversed = set(ctx.conn.execute(select(posting.c.reverses_posting_id).where(
        posting.c.company_id == ctx.company_id, posting.c.reverses_posting_id.in_(own_postings))).scalars())
    stored.lines = _grouped(ctx, select(entry).where(
        entry.c.company_id == ctx.company_id, entry.c.posting_id.in_(own_postings)).order_by(
        entry.c.posting_id, entry.c.line_no), "posting_id")
    stored.history = _grouped(ctx, select(a).join(
        t, (t.c.company_id == a.c.company_id) & (t.c.id == a.c.payable_id)).where(
        a.c.company_id == ctx.company_id, *open_here).order_by(a.c.id), "payable_id")
    paying = select(a.c.payment_id).join(t, (t.c.company_id == a.c.company_id) & (t.c.id == a.c.payable_id)).where(
        a.c.company_id == ctx.company_id, *open_here)
    stored.payments = {row["id"]: dict(row) for row in ctx.conn.execute(select(pay).where(
        pay.c.company_id == ctx.company_id, pay.c.id.in_(paying))).mappings()}
    stored.members = _grouped(ctx, select(a).where(
        a.c.company_id == ctx.company_id, a.c.payment_id.in_(paying)).order_by(a.c.id), "payment_id")
    named_by_them = select(a.c.payable_id).where(a.c.company_id == ctx.company_id, a.c.payment_id.in_(paying))
    stored.targets = {row["id"]: dict(row) for row in ctx.conn.execute(select(t).where(
        t.c.company_id == ctx.company_id, t.c.id.in_(named_by_them))).mappings()}
    stored.credits = payables.credited_items(
        ctx, supplier_id, {row["id"]: row.get("currency") or ctx.currency for row in rows})
    return stored


def _stored_opening(ctx: Ctx, row: dict) -> _Stored:
    """What the check reads for a starting figure that is not stored yet: its posting and lines. Nothing can have
    been paid or credited on it."""
    stored = _Stored()
    posting = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.id == row.get("posting_id"))).mappings().first()
    if posting is None:
        return stored
    stored.postings[row["id"]] = dict(posting)
    stored.reversed = set(ctx.conn.execute(select(m.posting.c.reverses_posting_id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.reverses_posting_id == posting["id"])).scalars())
    stored.lines = _grouped(ctx, select(m.ledger_entry).where(
        m.ledger_entry.c.company_id == ctx.company_id, m.ledger_entry.c.posting_id == posting["id"]).order_by(
        m.ledger_entry.c.line_no), "posting_id")
    return stored


def _bounded(rows: list, maximum: int, what: str) -> list:
    if len(rows) > maximum:
        raise Refusal(f"There are more than {maximum} {what}; this bounded payment planner cannot certify "
                      "the complete allocation. Nothing was saved.", "payment_items_limit")
    return rows


def _payment_membership(ctx: Ctx, payment: dict, supplier_id: str,
                        dependencies: set[tuple[str, str]], verified: dict, allocation_ids: set,
                        stored: _Stored | None = None, bounded: bool = True, short: bool = False) -> dict:
    """Certify a whole payment, including allocations to items now fully paid.

    The open-item list alone is not the payment's membership. Every row stays
    in the read-set even when its target is no longer open. Older books may hold a
    payment whose allocations add up to less than its amount: the reversal of that
    payment (`short`) and any reader once it is reversed take it, never one whose
    allocations add up to more.
    """
    key = payment["id"]
    if key in verified:
        return verified[key]
    pay_currency = payment.get("currency", ctx.currency) or ctx.currency
    a, t = supplier_payment_allocation, supplier_payable
    maximum = min(MAX_ITEMS, MAX_HISTORY - len(allocation_ids)) if bounded else MAX_ITEMS
    if stored is None:
        rows = _rows(ctx, select(a).where(a.c.company_id == ctx.company_id, a.c.payment_id == key).order_by(a.c.id),
                     maximum, "allocations of related payments")
    else:
        rows = _bounded(stored.members.get(key, []), maximum, "allocations of related payments")
    members, targets, amounts = {}, set(), []
    for row in rows:
        if (row["company_id"] != ctx.company_id or row["payment_id"] != key or row["currency"] != pay_currency
                or row["id"] in members or row["id"] in allocation_ids or row["payable_id"] in targets):
            raise Refusal("A stored payment's allocation membership is inconsistent.", "payment_source")
        value = _amount(ctx, row["amount"], currency=pay_currency)
        _amount(ctx, row.get("functional_amount", row["amount"]), positive=True, currency=ctx.currency)
        target = (stored.targets.get(row["payable_id"]) if stored is not None else
                  ctx.conn.execute(select(t).where(t.c.company_id == ctx.company_id,
                                                   t.c.id == row["payable_id"])).mappings().first())
        if (target is None or target["id"] != row["payable_id"] or target["company_id"] != ctx.company_id
                or target["supplier_id"] != supplier_id or target["currency"] != pay_currency
                or target["source_type"] not in payables.item_sources()
                or (target["source_type"] == payables.OPENING and not _opening_link(target))
                or target["status"] not in ("open", "paid", "reversed")
                or (payment["status"] == "posted" and target["status"] == "reversed")
                or _date(target["posting_date"]) > payment["posting_date"]
                or value > _amount(ctx, target["amount"], currency=pay_currency)):
            raise Refusal("A stored payment allocation names an incompatible delivery item.", "payment_source")
        targets.add(row["payable_id"])
        members[row["id"]] = row
        amounts.append(value)
        dependencies.update({("supplier_payment_allocation", row["id"]), ("supplier_payable", target["id"])})
    reached, paid = _sum(ctx, amounts, pay_currency), _amount(ctx, payment["amount"], currency=pay_currency)
    if reached != paid and not (reached < paid and (short or payment["status"] == "reversed")):
        raise Refusal("A stored supplier payment does not equal all of its allocations.", "payment_source")
    allocation_ids.update(members)
    verified[key] = members
    return members


def _opening_link(row: dict) -> bool:
    return bool(row.get("posting_id") and row.get("source_voucher_id")
                and isinstance(row.get("control_line_no"), int) and row["control_line_no"] > 0
                and isinstance(row.get("opening_sequence"), int) and row["opening_sequence"] > 0)


def _row_item(ctx: Ctx, row: dict, supplier_id: str) -> Item:
    """One open item as its own row states it, checked for itself; its posting and allocations are not read."""
    item_currency = row.get("currency", ctx.currency) or ctx.currency
    is_bill = row.get("source_type") == payables.BILL
    if (row["company_id"] != ctx.company_id or row["supplier_id"] != supplier_id
            or row["status"] != "open" or row["source_type"] not in payables.item_sources()
            or (not is_bill and item_currency != ctx.currency)):
        raise Refusal("A payment can settle only this supplier's supported delivery debts in these books.",
                      "payment_source")
    key, source = _id(row["id"]), _id(row["source_id"])
    when = _date(row["posting_date"])
    original = _amount(ctx, row["amount"], currency=item_currency)
    outstanding = _amount(ctx, row["outstanding"], currency=item_currency)
    if outstanding > original:
        raise Refusal("A delivery's outstanding amount exceeds its original debt.", "payment_source")
    home_item = item_currency == ctx.currency
    if home_item:
        rate_value = None
        functional_original = _amount(ctx, row.get("functional_amount", row["amount"]),
                                      positive=True, currency=ctx.currency)
        functional_outstanding = _amount(ctx, row.get("functional_outstanding", row["outstanding"]),
                                         positive=False, currency=ctx.currency)
        if functional_outstanding > functional_original:
            raise Refusal("A delivery's outstanding amount exceeds its original debt.", "payment_source")
    else:
        if not is_bill:
            raise Refusal("A payment can settle only this supplier's supported delivery debts in these books.",
                          "payment_source")
        raw_rate = row.get("rate")
        if raw_rate is None:
            raise Refusal("A delivery's original supplier amount does not match its payable item.", "payment_source")
        try:
            rate_value = to_decimal(raw_rate)
        except MoneyError as exc:
            raise Refusal("A delivery's original supplier amount does not match its payable item.",
                          "payment_source") from exc
        functional_original = _amount(ctx, row.get("functional_amount"), positive=True, currency=ctx.currency)
        functional_outstanding = _amount(ctx, row.get("functional_outstanding"), positive=False,
                                         currency=ctx.currency)
        if functional_outstanding > functional_original:
            raise Refusal("A delivery's outstanding amount exceeds its original debt.", "payment_source")
        if row.get("functional_currency", ctx.currency) != ctx.currency:
            raise Refusal("A delivery's original supplier amount does not match its payable item.", "payment_source")
    number = row["source_number"]
    if not isinstance(number, str) or not number or len(number) > 30:
        raise Refusal("A delivery's stored identity is invalid.", "payment_source")
    if row["source_type"] == payables.OPENING and not _opening_link(row):
        raise Refusal("A supplier starting figure needs its stored posting and payable line.", "payment_source")
    return Item(key, source, number, when, original, outstanding, "", "", (),
                row["source_type"], row.get("opening_sequence") or 0, item_currency, rate_value,
                functional_original, functional_outstanding, (row.get("old_reference") or "").strip(), number)


def _source(ctx: Ctx, row: dict, supplier_id: str, payable: dict,
            dependencies: set[tuple[str, str]], remaining_history: int,
            verified_payments: dict, verified_allocations: set, stored: _Stored | None = None,
            bounded: bool = True) -> Item:
    """One open item checked against its original posting and every stored allocation and credit. `stored` is the
    supplier's rows already read; without it the item is a starting figure about to be stored. Not `bounded`, the
    check is the same and the number of rows it reads is not limited."""
    stored = _stored_opening(ctx, row) if stored is None else stored
    item = _row_item(ctx, row, supplier_id)
    key, source, number, when = item.id, item.source_id, item.source_number, item.posting_date
    original, outstanding, rate_value = item.original_amount, item.outstanding, item.rate
    functional_original, functional_outstanding = item.functional_original, item.functional_outstanding
    item_currency = item.currency
    home_item = item_currency == ctx.currency
    opening = item.source_type == payables.OPENING
    posting = stored.postings.get(key)
    if opening:
        if (posting is None or row.get("source_voucher_id") != posting["voucher_id"]
                or posting["memo"] != number or not isinstance(row.get("opening_sequence"), int)
                or row["opening_sequence"] <= 0):
            raise Refusal("A supplier starting figure does not match its stored opening posting.", "payment_source")
    elif posting is None:
        posting = ledger.posting_for_voucher(ctx, row["source_type"], source)  # refuses: there is no posting
    if (posting["company_id"] != ctx.company_id or posting["voucher_type"] != row["source_type"]
            or posting["voucher_id"] != (row.get("source_voucher_id") if opening else source) or posting["posting_date"] != when
            or posting["reverses_posting_id"] is not None):
        raise Refusal("A delivery's payable does not match its original posting.", "payment_source")
    if posting["id"] in stored.reversed:
        raise Refusal("That delivery has been reversed and cannot be paid.", "payable_reversed")
    lines = stored.lines.get(posting["id"], [])
    if bounded:
        _bounded(lines, MAX_SOURCE_LINES, "original delivery posting lines")
    if home_item:
        if (len(lines) < 2 or len({line["id"] for line in lines}) != len(lines)
                or any(line["company_id"] != ctx.company_id or line["posting_id"] != posting["id"]
                       or line["currency"] != ctx.currency for line in lines)
                or _sum(ctx, (_amount(ctx, line["debit"], positive=False) for line in lines))
                   != _sum(ctx, (_amount(ctx, line["credit"], positive=False) for line in lines))):
            raise Refusal("A delivery's original posting is incomplete or inconsistent.", "payment_source")
    else:
        if (len(lines) < 2 or len({line["id"] for line in lines}) != len(lines)
                or any(line["company_id"] != ctx.company_id or line["posting_id"] != posting["id"] for line in lines)
                or _sum(ctx, (_amount(ctx, line.get("functional_debit", 0), positive=False) for line in lines))
                   != _sum(ctx, (_amount(ctx, line.get("functional_credit", 0), positive=False) for line in lines))):
            raise Refusal("A delivery's original posting is incomplete or inconsistent.", "payment_source")
    party_lines = [line for line in lines if line["party_id"] is not None]
    if opening:
        party_lines = [line for line in party_lines if line["party_id"] == supplier_id]
    if len(party_lines) != 1:
        raise Refusal("A delivery needs one original supplier payable line.", "payment_source")
    line = party_lines[0]
    if opening and line["line_no"] != row.get("control_line_no"):
        raise Refusal("A supplier starting figure names a different payable control line.", "payment_source")
    if home_item:
        if (line["company_id"] != ctx.company_id or line["posting_id"] != posting["id"]
                or line["party_id"] != supplier_id or line["currency"] != ctx.currency
                or _amount(ctx, line["credit"], positive=False) != original
                or _amount(ctx, line["debit"], positive=False) != 0):
            raise Refusal("A delivery's original supplier amount does not match its payable item.", "payment_source")
    else:
        if (line["company_id"] != ctx.company_id or line["posting_id"] != posting["id"]
                or line["party_id"] != supplier_id or line["currency"] != item_currency
                or _amount(ctx, line["credit"], currency=item_currency, positive=False) != original
                or _amount(ctx, line["debit"], currency=item_currency, positive=False) != 0
                or to_decimal(line.get("rate")) != rate_value
                or _amount(ctx, line.get("functional_credit"), positive=False) != functional_original
                or _amount(ctx, line.get("functional_debit"), positive=False) != 0):
            raise Refusal("A delivery's original supplier amount does not match its payable item.", "payment_source")
    if line["account_id"] != payable["id"]:
        raise Refusal("That delivery was credited to a different payable account; this payment cannot "
                      "silently move its debt to today's account.", "payment_source_account")
    dependencies.update({("supplier_payable", key), ("posting", posting["id"])})
    dependencies.update(("ledger_entry", line["id"]) for line in lines)
    history = stored.history.get(key, [])
    if bounded:
        _bounded(history, min(MAX_HISTORY_PER_ITEM, remaining_history), "stored allocations")
    prior, live, live_functional = [], [], []
    seen = set()
    for allocation in history:
        if (allocation["company_id"] != ctx.company_id or allocation["payable_id"] != key
                or allocation["currency"] != item_currency or allocation["payment_id"] in seen):
            raise Refusal("A delivery's stored allocation membership is inconsistent.", "payment_source")
        seen.add(allocation["payment_id"])
        amount = _amount(ctx, allocation["amount"], currency=item_currency)
        functional_alloc = _amount(ctx, allocation.get("functional_amount", allocation["amount"]),
                                   positive=True, currency=ctx.currency)
        payment = stored.payments.get(allocation["payment_id"])
        if (payment is None or payment["company_id"] != ctx.company_id
                or payment["id"] != allocation["payment_id"] or payment["supplier_id"] != supplier_id
                or payment.get("currency", ctx.currency) != item_currency
                or payment["status"] not in ("posted", "reversed")
                or _date(payment["posting_date"]) < when):
            raise Refusal("A delivery's allocation has no compatible stored supplier payment.", "payment_source")
        if (amount > original or amount > _amount(ctx, payment["amount"], currency=item_currency)
                or _amount(ctx, payment["unallocated"], positive=False, currency=item_currency) != 0):
            raise Refusal("A delivery allocation exceeds its stored payment or original amount.", "payment_source")
        members = _payment_membership(ctx, payment, supplier_id, dependencies,
                                      verified_payments, verified_allocations, stored, bounded)
        member = members.get(allocation["id"])
        if member is None or any(member[field] != allocation[field] for field in
                                 ("company_id", "payment_id", "payable_id", "currency", "amount")):
            raise Refusal("An item's allocation differs from its payment's complete membership.", "payment_source")
        if payment["status"] == "posted":
            live.append(amount)
            live_functional.append(functional_alloc)
        prior.append(PriorAllocation(allocation["id"], payment["id"], amount, payment["status"]))
        dependencies.update({("supplier_payment_allocation", allocation["id"]),
                             ("supplier_payment", payment["id"])})
    # What the item still owes is its original less its live payments and less what supplier credits took off it.
    credit, functional_credit = stored.credits.get(key, (Decimal(0), Decimal(0)))
    if original - _sum(ctx, live, item_currency) - credit != outstanding:
        raise Refusal("A delivery's outstanding amount does not match its stored live allocations.", "payment_source")
    if functional_original - _sum(ctx, live_functional) - functional_credit != functional_outstanding:
        raise Refusal("A delivery's outstanding amount does not match its stored live allocations.", "payment_source")
    return replace(item, posting_id=posting["id"], control_account_id=line["account_id"],
                   prior_allocations=tuple(prior))


def _bill(item: Item) -> tuple[str, str]:
    """Which bill an open item belongs to. A bill that took over a delivery and its tax are two items under one
    number; the starting figures share the opening number and are each a bill of their own."""
    return ("opening", item.id) if item.source_type == payables.OPENING else ("number", item.source_number)


def _bills_of(items) -> dict:
    """Each bill among `items`, in their order, with its first item."""
    found: dict = {}
    for item in items:
        found.setdefault(_bill(item), item)
    return found


class _Names:
    """What a payment may call the open bills: a bill's number, a starting figure's opening number and position, or
    the number the bill had in earlier books. A number that is one bill's in these books and another's from earlier
    books names neither: the first is then asked for after `BY_BOOKS`."""

    def __init__(self, items: list[Item]):
        self.items = items
        self.number: dict[str, list[Item]] = {}
        self.position: dict[str, list[Item]] = {}
        self.old: dict[str, list[Item]] = {}
        for item in items:
            self.number.setdefault(item.source_number.casefold(), []).append(item)
            if item.source_type == payables.OPENING:
                self.position.setdefault(self._position(item).casefold(), []).append(item)
            if item.old_number:
                self.old.setdefault(item.old_number.casefold(), []).append(item)

    @staticmethod
    def _position(item: Item) -> str:
        return f"{item.source_number} position {item.opening_sequence}"

    def _own(self, key: str) -> list[Item]:
        """The items `key` names by what these books call them."""
        if key.startswith(BY_BOOKS):
            return self._own(key.removeprefix(BY_BOOKS))
        return self.number.get(key) or self.position.get(key, [])

    def _found(self, key: str) -> list[Item]:
        own = self._own(key)
        if own and key.startswith(BY_BOOKS):
            return own
        bills = _bills_of(own)
        others = [item for item in self.old.get(key, []) if _bill(item) not in bills]
        return own + others

    def _picks(self, said: str, item: Item) -> bool:
        return [found.id for found in self._found(said.casefold())] == [item.id]

    def name(self, item: Item) -> str:
        """The name that picks this item's bill and no other."""
        if item.source_type != payables.OPENING:
            number = item.source_number
            return number if len(_bills_of(self._found(number.casefold()))) == 1 else BY_BOOKS + number
        if item.old_number and self._picks(item.old_number, item):
            return item.old_number
        position = self._position(item)
        return position if self._picks(position, item) else BY_BOOKS + position

    def label(self, item: Item) -> str:
        """How the card and the refusals show the item: with its number from earlier books when it has one. A
        starting figure that number does not tell apart is shown by its position."""
        opening = item.source_type == payables.OPENING
        old = item.old_number
        cut = len(old) > OLD_NUMBER_SHOWN
        if cut:
            old = old[:OLD_NUMBER_SHOWN - 3] + "..."
        head = item.source_number
        if opening and (cut or self.name(item) != item.old_number):
            head = self._position(item)
        return f"{head} (old number {old})" if old else head

    def pick(self, supplier: dict, items: list[Item], said: tuple[str, ...]) -> list[Item]:
        """The open items of the bills the payment names, in the order payments take them."""
        chosen = set()
        for name in said:
            key = name.strip().casefold()
            hits = self._found(key)
            by_digits = not hits and not key.startswith(BY_BOOKS)
            if by_digits:  # the last step: the last digits of a number or of an old number
                hits = [item for item in self.items if number_lookup.ends_with(item.source_number, key)
                        or number_lookup.ends_with(item.old_number, key)]
            if not hits:
                raise Refusal(f"{name.strip()} is not an open bill of {supplier['name']}. Nothing was saved.",
                              "bill_unknown")
            bills = list(_bills_of(hits).values())
            # The opening number alone names every starting figure: these books gave them all that one number.
            every_start = key.removeprefix(BY_BOOKS) in self.number and len(hits) == len(self._own(key))
            if len(bills) > 1 and not every_start:
                ways = ", ".join(self.name(item) for item in bills[:5])
                shown = ", ".join(self.label(item) for item in bills[:5])
                what = ("ends the number of more than one open bill of {0}" if by_digits
                        else "is the number of an open bill of {0} and also the old number of another"
                        if self._own(key) else "was the number of more than one open bill of {0}")
                at = said.index(name)  # only the name that was ambiguous is replaced, not a repeat of it
                choices = [{"label": self.label(item), "ref": {"bills": [self.name(item) if i == at else n
                                                                          for i, n in enumerate(said)]}}
                           for item in bills[:5]]
                raise Refusal(f"{name.strip()} {what.format(supplier['name'])}: {shown}. Name the bill you mean: "
                              f"{ways}.", "bill_ambiguous", options=[self.name(item) for item in bills[:5]],
                              choices=choices)
            chosen.update(item.id for item in hits)
        return [item for item in items if item.id in chosen]


def _held_apart(ctx: Ctx, named: list[Item], eligible: list[Item], held_ids,
                sent_explicit: bool) -> list[Item]:
    """With no currency sent and no bill named, the bills on hold that the currency check leaves out: those in a
    currency that no bill that can be paid is in. Nothing is left out when every bill is on hold, so that the
    refusals of a hold stay."""
    if sent_explicit or named:
        return []
    free = {(item.currency or ctx.currency) for item in eligible if item.id not in held_ids}
    if not free:
        return []
    return [item for item in eligible if item.id in held_ids and (item.currency or ctx.currency) not in free]


def _check_currency(ctx: Ctx, named: list[Item], eligible: list[Item], payment_currency: str,
                    sent_explicit: bool, held_ids=frozenset()) -> None:
    """Refuses a payment whose currency cannot pay the bills it would pay. With no currency sent and no bill
    named, a bill on hold in a currency of its own is no reason to refuse: only the bills that can be paid count."""
    apart = {item.id for item in _held_apart(ctx, named, eligible, held_ids, sent_explicit)}
    distinct = sorted({(item.currency or ctx.currency) for item in named or eligible if item.id not in apart})
    if not sent_explicit:
        if len(distinct) > 1:
            raise Refusal("Pay bills in one currency at a time.", "currency_mixed")
        sole = distinct[0]
        if sole != payment_currency:
            raise Refusal(f"The bills are in {sole}; this payment is in {payment_currency}.",
                          "currency_mismatch")
    else:
        eligible_in = [item for item in eligible if (item.currency or ctx.currency) == payment_currency]
        if not eligible_in:
            if len(distinct) == 1:
                raise Refusal(f"The bills are in {distinct[0]}; this payment is in {payment_currency}.",
                              "currency_mismatch")
            raise Refusal(f"None of the bills are in {payment_currency}.", "currency_mismatch")
        other = next((item for item in named if item.currency != payment_currency), None)
        if other is not None:
            raise Refusal(f"{other.label} is in {other.currency}; this payment is in {payment_currency}.",
                          "currency_mismatch")


def _check_named_holds(ctx: Ctx, named: list[Item], held_ids: set, currency: str) -> None:
    """Refuses a payment that names a bill on hold."""
    waiting = [item for item in named if item.id in held_ids]
    if waiting:
        listed = _bills_of(waiting)
        if len(listed) > SKIPPED_LISTED:
            held_sum = fmt(_sum(ctx, (i.outstanding for i in waiting), currency), currency)
            text = f"{len(listed)} of the named bills are on hold, {held_sum} in all. Release them first."
        else:
            text = f"{', '.join(i.label for i in listed.values())}: on hold. Release it first."
        raise Refusal(text, "bills_on_hold", next_action="release_bill")


def _settleable(ctx: Ctx, items, held_ids: set, paid_on: date, currency: str) -> list[Item]:
    """The bills a payment can settle: in its currency, dated on or before its day, and not on hold on that day. The
    payment and the question that asks its amount both take this one set."""
    return [item for item in items if (item.currency or ctx.currency) == currency
            and item.posting_date <= paid_on and item.id not in held_ids]


def _check_reaches_bills(ctx: Ctx, supplier: dict, items: list[Item], held_ids: set, paid_on: date,
                         currency: str, amount: Decimal) -> None:
    """Refuses a payment with no named bill whose amount is more than the bills it can settle owe together, so no
    money reaches no bill. It comes after every other amount check, which looks at one side alone."""
    settleable = _settleable(ctx, items, held_ids, paid_on, currency)
    can_settle = _sum(ctx, (item.outstanding for item in settleable), currency)
    if amount <= can_settle:
        return
    waiting = [item for item in items if (item.currency or ctx.currency) == currency
               and item.posting_date <= paid_on and item.id in held_ids]
    bills = _bills_of(waiting)
    if len(bills) > SKIPPED_LISTED:
        held_sum = fmt(_sum(ctx, (item.outstanding for item in waiting), currency), currency)
        on_hold = f"{len(bills)} bills, {held_sum} in all, are on hold"
    else:
        listed = ", ".join(item.label for item in bills.values())
        on_hold = f"{listed} is on hold" if len(bills) == 1 else f"{listed} are on hold"
    if not settleable:
        # an open bill in another currency dated on or before the day is one of the others too
        foreign = any((item.currency or ctx.currency) != currency and item.posting_date <= paid_on for item in items)
        others = "dated later or in another currency" if foreign else "dated later"
        text = (f"{supplier['name']} has no open bill that a payment on {paid_on.isoformat()} can settle: "
                f"{on_hold}, and the others are {others}.")
    else:
        text = (f"{supplier['name']} is owed {fmt(can_settle, currency)} on bills up to {paid_on.isoformat()} that "
                f"are not on hold; the payment is {fmt(amount, currency)}. {on_hold}.")
    raise Refusal(text, "payment_above_unheld", next_action="release_bill")


def _check_nothing_left(supplier: dict, amount: Decimal, left: Decimal, currency: str) -> None:
    """The last guard of the plan: no part of a payment's amount may be left after the bills are settled."""
    if left != 0:
        raise Refusal(f"{fmt(left, currency)} of the payment of {fmt(amount, currency)} would reach no bill of "
                      f"{supplier['name']}. Nothing was saved.", "payment_left_over")


def bills_to_pay(ctx: Ctx, supplier_id: str, paid_on: date, currency: object = None,
                 said: tuple[str, ...] = ()) -> tuple[str, list[tuple[str, str, Decimal]], list[str], bool]:
    """What a payment of this supplier on this day would pay, for a question that asks the amount: the payment's
    currency; oldest first, each bill's label, the name that picks it, and what it owes; the other currencies
    of bills that a payment on this day could pay; and whether a choice must name the payment's currency, as
    the payment's own currency check refuses it without one. Bills dated after the day, in another currency or on
    hold are left out, as a payment leaves them out. When no amount in any currency could be paid on this day (nothing
    owed, every bill dated later or on hold, a named bill on hold, named bills in two currencies, a future day) it
    refuses as a payment does, and asks nothing."""
    if paid_on > ctx.today:
        raise Refusal("A payment can't be dated in the future.", "future_date")
    supplier = _supplier(ctx, _id(supplier_id))
    sent = currency.strip().upper() if isinstance(currency, str) and currency.strip() else ""
    payment_currency = sent or ctx.currency
    t = supplier_payable
    rows = [dict(row) for row in ctx.conn.execute(select(t).where(
        t.c.company_id == ctx.company_id, t.c.supplier_id == supplier["id"], t.c.status == "open").order_by(
        t.c.posting_date, t.c.source_number, t.c.opening_sequence, t.c.id)).mappings()]
    if not rows:
        raise Refusal(f"You don't owe {supplier['name']} anything in these books.", "nothing_owed")
    items = [_row_item(ctx, row, supplier["id"]) for row in rows]
    names = _Names(items)
    items = [replace(item, label=names.label(item)) for item in items]
    items.sort(key=lambda item: (item.posting_date, item.source_number, item.opening_sequence, item.id))
    named = names.pick(supplier, items, said) if said else []
    for item in named:
        if item.posting_date > paid_on:
            raise Refusal(f"{item.label} is dated {item.posting_date.isoformat()}, after "
                          f"{paid_on.isoformat()}, the payment's date, so this payment can't settle it.",
                          "payment_before_bill")
    if all(item.posting_date > paid_on for item in items):
        raise Refusal(f"{supplier['name']}'s deliveries are all dated after {paid_on.isoformat()}, the payment's "
                      "date, so this payment can't settle them.", "owed_after_payment")
    held = {row["id"] for row in rows if payables.is_held(row, _date(paid_on))}
    if named:  # named bills in two currencies or on hold refuse every amount in any currency
        kinds = sorted({item.currency or ctx.currency for item in named})
        if len(kinds) > 1:
            _check_currency(ctx, named, [item for item in items if item.posting_date <= paid_on],
                            payment_currency, bool(sent))
        _check_named_holds(ctx, named, held, kinds[0])
    dated = [item for item in named or items if item.posting_date <= paid_on]
    free = [item for item in dated if item.id not in held]
    if not free:
        if all(item.id in held for item in items):
            # the list and the sum of a payment with an amount: every open bill in the payment's currency
            pool = [item for item in items if (item.currency or ctx.currency) == payment_currency] or items
            waiting = _bills_of(pool)
            kinds = {item.currency or ctx.currency for item in pool}
            if len(waiting) <= SKIPPED_LISTED:
                numbers = ", ".join(item.label for item in waiting.values())
            elif len(kinds) == 1:
                ccy = next(iter(kinds))
                numbers = f"{len(waiting)} bills, {fmt(_sum(ctx, (i.outstanding for i in pool), ccy), ccy)} in all"
            else:
                numbers = f"{len(waiting)} bills"
            text = f"Every open bill of {supplier['name']} is on hold: {numbers}. Release one first."
        else:
            waiting = _bills_of(dated)
            numbers = (f"{len(waiting)} bills" if len(waiting) > SKIPPED_LISTED
                       else ", ".join(item.label for item in waiting.values()))
            text = (f"Every bill of {supplier['name']} dated up to {paid_on.isoformat()} is on hold: {numbers}. "
                    "Release one first.")
        raise Refusal(text, "bills_on_hold", next_action="release_bill")
    payable = _settleable(ctx, named or items, held, paid_on, payment_currency)
    others = sorted({item.currency or ctx.currency for item in free} - {payment_currency})
    try:  # the check a payment runs, on the same bills: a bill on hold in another currency counts too
        _check_currency(ctx, named, [item for item in items if item.posting_date <= paid_on], payment_currency,
                        bool(sent), held)
        name_currency = bool(others)
    except Refusal:
        name_currency = True
    return payment_currency, [
        (first.label, names.name(first),
         _sum(ctx, (item.outstanding for item in payable if _bill(item) == key), payment_currency))
        for key, first in _bills_of(payable).items()], others, name_currency


# A payment that pays less than this part of what is open on the bills it pays gets a warning. A fixed value.
SMALL_PART = Decimal("0.1")


def _small_part(ctx: Ctx, sh: Shown, plan: PaymentPlan) -> None:
    """One warning when the money applied is less than one tenth of what is open on the bills it pays: the whole
    payment is compared, never each bill, in the payment's currency. It comes from the plan, so the card after the
    Yes is the same."""
    reached = _bills_of(allocation.item for allocation in plan.allocations)
    applied = sum((allocation.amount for allocation in plan.allocations), Decimal(0))
    owed = sum((item.outstanding for item in plan.items if _bill(item) in reached), Decimal(0))
    if not reached or applied >= owed * SMALL_PART or not card_has_room(sh.card().as_dict(), 0):
        return
    where = next(iter(reached.values())).label if len(reached) == 1 else f"{len(reached)} bills"
    if plan.rate is not None:
        ccy = plan.currency
        sh.warning(f"This pays {fmt(applied, ccy)} {ccy} of the {fmt(owed, ccy)} {ccy} that is open on {where}. "
                   f"{fmt(owed - applied, ccy)} {ccy} stays open.")
    else:
        sh.warning(f"This pays {sh.amount(applied)} of the {sh.amount(owed)} that is open on {where}. "
                   f"{sh.amount(owed - applied)} stays open.")


def _bills_on_one_card(ctx: Ctx, plan: PaymentPlan, part, most: int) -> int:
    """The largest count up to `most` for which `part(count)`, a leading part of the plan's lines, fits one card."""
    low, high = 1, most
    while low < high:
        middle = (low + high + 1) // 2
        shorter = replace(plan, allocations=part(middle))
        if card_has_room(_preview_plan(ctx, shorter).card.as_dict(), CARD_SPARE_LINES):
            low = middle
        else:
            high = middle - 1
    return low


def _why_too_long(stored: _Stored, item: Item) -> str:
    """Why one item alone is more than a payment can check."""
    if len(stored.history.get(item.id, [])) > MAX_HISTORY_PER_ITEM:
        return f"it has more than {MAX_HISTORY_PER_ITEM} payments stored against it"
    posting = stored.postings.get(item.id)
    if posting is not None and len(stored.lines.get(posting["id"], [])) > MAX_SOURCE_LINES:
        return f"the posting it came from has more than {MAX_SOURCE_LINES} lines"
    return "the payments stored against it are more than one payment can check"


def _check_one_card(ctx: Ctx, plan: PaymentPlan, names: _Names, stop: int | None, blocked: str) -> None:
    """Refuse a payment whose bills cannot all go on one card, or whose stored history is more than one payment
    checks, saying how many bills fit and the next step to take. `stop` is the first line the history does not
    reach; `blocked` says why that line's bill can never be paid this way, when it alone is too long."""
    lines, named = plan.allocations, bool(getattr(plan.request, "bills", ()))
    bills = _bills_of(a.item for a in lines)
    if stop is None and len(lines) + len(plan.skipped) <= ALWAYS_FITS:
        return
    if named:
        # A named bill goes whole: its lines stay together.
        order = list(bills)

        def part(count: int) -> tuple:
            taken = set(order[:count])
            return tuple(a for a in lines if _bill(a.item) in taken)

        most = len(order)
        if stop is not None:
            late = {_bill(a.item) for a in lines[stop:]}
            most = next((n for n, bill in enumerate(order) if bill in late), most)
        whole = len(order)
    else:
        def part(count: int) -> tuple:
            return lines[:count]

        most, whole = len(lines) if stop is None else stop, len(lines)
    stopped = None if stop is None else lines[stop].item.label
    if most == 0:
        hint = "Leave it out and pay the other bills." if named else "Name the other bills to pay them."
        why = blocked or "the payments stored against it are more than one payment can check"
        raise Refusal(f"{stopped} cannot be paid this way: {why}. {hint} Nothing was saved.", "payment_items_limit")
    fits = _bills_on_one_card(ctx, plan, part, most)
    if fits == whole:
        return
    code = plan.currency or ctx.currency
    unit = "" if code == ctx.currency else f" {code}"
    first = part(fits)
    step = _sum(ctx, (a.amount for a in first), code)
    rest = plan.amount - step
    held = _bills_of(a.item for a in first)
    split = not named and any(_bill(a.item) in held for a in lines[fits:])
    # The words name a range of bills, or for a split bill a range of amounts.
    last = first[-1].item if split else list(held.values())[-1]
    ends = f"{first[0].item.label} to {last.label}"
    history = stop is not None and fits == most
    ref: dict = {"amount": format(quantize(step, code), "f")}
    after = f"Then pay the remaining {fmt(rest, code)}{unit} as the next payment."
    if named:
        ref["bills"] = [names.name(item) for item in held.values()]
        way = f"Name the oldest {len(held)} first ({ends}) and pay {fmt(step, code)}{unit}."
        label = f"Pay the oldest {len(held)} named bills: {fmt(step, code)}{unit}"
        after = f"Then pay the other named bills, {fmt(rest, code)}{unit}, as the next payment."
    elif split:
        way = (f"Pay {fmt(step, code)}{unit} first: that is the oldest {fits} amounts owed, {ends} (a bill whose tax "
               "was added after its delivery is two amounts).")
        label = f"Pay the oldest amounts: {fmt(step, code)}{unit}"
    else:
        way = f"Pay the oldest {len(held)} first: {fmt(step, code)}{unit} in all, {ends}."
        label = f"Pay the oldest {len(held)} bills: {fmt(step, code)}{unit}"
    if history and blocked:
        after = (f"{stopped} cannot be paid this way: {blocked}. "
                 + ("Leave it out of the next payment." if named else "Name the bills after it to pay them."))
    if history:
        reason = f"one payment can check the stored history of at most {len(held)} of them"
    elif split:
        reason = f"one payment card can show at most {fits} amounts owed on them"
    else:
        reason = f"one payment card can show at most {len(held)} of them"
    raise Refusal(f"This payment of {fmt(plan.amount, code)}{unit} to {plan.supplier['name']} would settle "
                  f"{len(bills)} bills, and {reason}. Nothing was saved. {way} {after}", "payment_bills_limit",
                  options=[label], choices=[{"label": label, "ref": ref}])


def plan_payment(ctx: Ctx, request: PaySupplier) -> PaymentPlan:
    """Read and validate the complete current delivery source without writing."""
    supplier_id, bank_id = _id(request.supplier_id), _id(request.bank_account_id)
    paid_on = _date(request.posting_date)
    if paid_on > ctx.today:
        raise Refusal("A payment can't be dated in the future.", "future_date")
    sent_raw = request.currency.strip().upper() if isinstance(request.currency, str) and request.currency.strip() else ""
    sent_explicit = bool(sent_raw)
    if sent_explicit:
        known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == sent_raw)).first()
        if known is None:
            raise Refusal(f"ERPClaw knows no currency {sent_raw}.", "unknown_currency", field="currency")
        payment_currency = sent_raw
    else:
        payment_currency = ctx.currency
    amount = _amount(ctx, request.amount, currency=payment_currency)
    sent_rate_raw = request.rate
    if isinstance(sent_rate_raw, str) and not sent_rate_raw.strip():
        sent_rate_raw = None
    normalized = _normalize_sent_rate(sent_rate_raw) if sent_rate_raw is not None else None
    rate: Decimal | None = None
    rate_spelling: str | None = None
    rate_date: date | None = None
    custom = False
    if payment_currency == ctx.currency:
        if normalized is not None and Decimal(normalized) != 1:
            raise Refusal(f"The payment is in {ctx.currency}, so its rate is 1.",
                          "same_currency_rate", field="rate")
    elif normalized is not None:
        rate_spelling = named_rate.taken(ctx, "core", payment_currency, paid_on, normalized)
        rate = Decimal(rate_spelling)
        custom = True
    else:
        try:
            found = call_service(ctx, "core", "currency.lookup_rate",
                                 {"currency": payment_currency, "date": paid_on.isoformat()})
        except Refusal as exc:
            if exc.code == "no_rate":
                raise Refusal(exc.message, "no_rate", next_action="set_exchange_rate") from None
            raise
        rate_spelling = found["rate"]
        rate = Decimal(rate_spelling)
        rate_date = date.fromisoformat(found["rate_date"])
    home_payment = payment_currency == ctx.currency
    supplier = _supplier(ctx, supplier_id)
    t = supplier_payable
    # Every open item's row, however many there are: the order and the totals come from all of them.
    rows = [dict(row) for row in ctx.conn.execute(select(t).where(
        t.c.company_id == ctx.company_id, t.c.supplier_id == supplier_id, t.c.status == "open").order_by(
        t.c.posting_date, t.c.source_number, t.c.opening_sequence, t.c.id)).mappings()]
    if not rows:
        raise Refusal(f"You don't owe {supplier['name']} anything in these books.", "nothing_owed")
    payable = payables.payable_account(ctx)
    if payable.get("company_id") != ctx.company_id or payable.get("account_type") != "payable":
        raise Refusal("The payable account must belong to these books.", "payment_account")
    dependencies = {("company", ctx.company_id), ("party", supplier_id), ("account", payable["id"])}
    said = getattr(request, "bills", ())  # a request made elsewhere may name no bills at all
    check_all = not said and len(rows) <= MAX_ITEMS
    items, by_id = [], {}
    for row in rows:
        if row["id"] in by_id:
            raise Refusal("An open item appeared more than once; no allocation can be certified.", "payment_source")
        by_id[row["id"]] = row
        items.append(_row_item(ctx, row, supplier_id))
    names = _Names(items)
    items = [replace(item, label=names.label(item)) for item in items]
    items.sort(key=lambda item: (item.posting_date, item.source_number, item.opening_sequence, item.id))
    # Every open item enters the totals the card states, so every one is checked against what is stored for it.
    stored = _stored_rows(ctx, supplier_id, rows)
    history_count, verified_payments, verified_allocations = 0, {}, set()

    def alone(item: Item) -> str:
        """Why the item alone is more than one payment can check, or nothing."""
        try:
            _source(ctx, by_id[item.id], supplier_id, payable, set(), MAX_HISTORY, {}, set(), stored)
        except Refusal as refusal:
            if refusal.code != "payment_items_limit":
                raise
            return _why_too_long(stored, item)
        return ""

    for position, item in enumerate(items):
        if not check_all:
            _source(ctx, by_id[item.id], supplier_id, payable, set(), MAX_HISTORY, verified_payments,
                    verified_allocations, stored, bounded=False)
            continue
        try:
            checked = _source(ctx, by_id[item.id], supplier_id, payable, dependencies, MAX_HISTORY - history_count,
                              verified_payments, verified_allocations, stored)
        except Refusal as refusal:
            if refusal.code != "payment_items_limit":
                raise
            why = alone(item)
            if why:
                raise Refusal(f"{item.label} cannot be paid this way: {why}. Name the other bills to pay them. "
                              "Nothing was saved.", "payment_items_limit") from None
            raise Refusal("The stored history of the open bills is more than one payment with no named bill can "
                          "check. Name the bills to pay. Nothing was saved.", "payment_items_limit") from None
        history_count += len(checked.prior_allocations)
        items[position] = replace(checked, label=item.label)
    if not check_all:
        verified_payments, verified_allocations = {}, set()  # the read set takes what the settled items read
    held_ids = {row["id"] for row in rows if payables.is_held(row, paid_on)}
    eligible = [item for item in items if item.posting_date <= paid_on]
    named = names.pick(supplier, items, said) if said else []
    for item in named:
        if item.posting_date > paid_on:
            raise Refusal(f"{item.label} is dated {item.posting_date.isoformat()}, after "
                          f"{paid_on.isoformat()}, the payment's date, so this payment can't settle it.",
                          "payment_before_bill")
    if not eligible:
        raise Refusal(f"{supplier['name']}'s deliveries are all dated after {paid_on.isoformat()}, the payment's "
                      "date, so this payment can't settle them.", "owed_after_payment")
    _check_currency(ctx, named, eligible, payment_currency, sent_explicit, held_ids)
    apart = _held_apart(ctx, named, eligible, held_ids, sent_explicit)
    items_in = [item for item in items if (item.currency or ctx.currency) == payment_currency]
    eligible_in = [item for item in eligible if (item.currency or ctx.currency) == payment_currency]
    total = _sum(ctx, (item.outstanding for item in items_in), payment_currency)
    if named:
        _check_named_holds(ctx, named, held_ids, payment_currency)
        owed_named = _sum(ctx, (item.outstanding for item in named), payment_currency)
        if amount > owed_named:
            raise Refusal(f"The named bills owe {fmt(owed_named, payment_currency)}; the payment is "
                          f"{fmt(amount, payment_currency)}. Pay what they owe, or less.", "payment_above_named")
    if amount > total:
        raise Refusal(f"{supplier['name']} is owed {fmt(total, payment_currency)}; the payment is "
                      f"{fmt(amount, payment_currency)}. Pay what is owed, or less.", "payment_above_owed")
    held_in = [] if named else [item for item in items_in if item.id in held_ids]
    held_bills = _bills_of(held_in)
    held_sum = fmt(_sum(ctx, (item.outstanding for item in held_in), payment_currency), payment_currency)
    if held_in and len(held_in) == len(items_in):
        numbers = (f"{len(held_bills)} bills, {held_sum} in all" if len(held_bills) > SKIPPED_LISTED
                   else ", ".join(item.label for item in held_bills.values()))
        raise Refusal(f"Every open bill of {supplier['name']} is on hold: {numbers}. Release one first.",
                      "bills_on_hold", next_action="release_bill")
    unheld = _sum(ctx, (item.outstanding for item in items_in if item.id not in held_ids), payment_currency)
    if held_in and amount > unheld:
        if len(held_bills) > SKIPPED_LISTED:
            waiting = f"{len(held_bills)} bills, {held_sum} in all, are on hold."
        else:
            listed = ", ".join(item.label for item in held_bills.values())
            waiting = f"{listed} is on hold." if len(held_bills) == 1 else f"{listed} are on hold."
        raise Refusal(f"{supplier['name']} is owed {fmt(total, payment_currency)}, of which "
                      f"{fmt(unheld, payment_currency)} is not on hold; the payment is "
                      f"{fmt(amount, payment_currency)}. {waiting}", "payment_above_unheld",
                      next_action="release_bill")
    upto = _sum(ctx, (item.outstanding for item in eligible_in), payment_currency)
    if amount > upto:
        raise Refusal(f"{supplier['name']} is owed {fmt(upto, payment_currency)} for deliveries up to "
                      f"{paid_on.isoformat()}, the payment's date; the payment is {fmt(amount, payment_currency)}.",
                      "payment_above_eligible")
    if not named:
        _check_reaches_bills(ctx, supplier, items, held_ids, paid_on, payment_currency, amount)
    left, allocations = amount, []
    for item in named or eligible_in:
        if item.id in held_ids:
            continue
        if left == 0:
            break
        take = min(left, item.outstanding)
        outstanding_after = item.outstanding - take
        if home_payment:
            functional_before = item.functional_outstanding if item.functional_outstanding is not None else item.outstanding
            allocations.append(Allocation(item, take, outstanding_after, take,
                                          functional_before - take, Decimal(0)))
        else:
            assert rate_spelling is not None
            functional_before = item.functional_outstanding or Decimal(0)
            closing = outstanding_after == 0
            if closing:
                blocal = functional_before
            else:
                assert item.rate is not None
                r1_spelling = format(item.rate, "f")
                blocal = _convert(ctx, take, payment_currency, r1_spelling)
            flocal = _convert(ctx, take, payment_currency, rate_spelling)
            gain = flocal - blocal
            allocations.append(Allocation(item, take, outstanding_after, blocal,
                                          functional_before - blocal, gain))
        left -= take
    _check_nothing_left(supplier, amount, left, payment_currency)
    # A named bill may be paid in part; one the money does not reach at all is refused.
    reached = {_bill(a.item) for a in allocations}
    unpaid = [item.label for key, item in _bills_of(named).items() if key not in reached]
    if unpaid:
        listed = (", ".join(unpaid) if len(unpaid) <= SKIPPED_LISTED
                  else f"{len(unpaid)} bills from {unpaid[0]} to {unpaid[-1]}")
        raise Refusal(f"{fmt(amount, payment_currency)} is used up before {listed}: the oldest named bill is paid "
                      f"first. Pay more, or leave out {listed}.", "named_bill_unpaid")
    stop, blocked = None, ""
    if not check_all:
        for position, allocation in enumerate(allocations):
            item = allocation.item
            try:
                checked = _source(ctx, by_id[item.id], supplier_id, payable, dependencies,
                                  MAX_HISTORY - history_count, verified_payments, verified_allocations, stored)
            except Refusal as refusal:
                if refusal.code != "payment_items_limit":
                    raise
                stop, blocked = position, alone(item)
                break
            history_count += len(checked.prior_allocations)
            allocations[position] = replace(allocation, item=replace(checked, label=item.label))
    if home_payment:
        functional_amount: Decimal | None = amount
    else:
        assert rate_spelling is not None
        functional_amount = _convert(ctx, amount, payment_currency, rate_spelling)
    if not home_payment and allocations:
        assert functional_amount is not None
        # The last allocation takes the remainder, so the allocations' functional amounts add up
        # exactly to the payment's: any rounding difference goes to the last exchange gain or
        # loss, and settled items net to zero.
        flocs = [(a.functional_amount or Decimal(0)) + (a.gain or Decimal(0)) for a in allocations]
        remainder = functional_amount - sum(flocs[:-1], Decimal(0))
        last = allocations[-1]
        allocations[-1] = Allocation(last.item, last.amount, last.outstanding_after, last.functional_amount,
                                     last.functional_outstanding_after,
                                     remainder - (last.functional_amount or Decimal(0)))
    total_functional_before = _sum(ctx, (
        item.functional_outstanding if item.functional_outstanding is not None else item.outstanding
        for item in items))
    sum_b = _sum(ctx, (a.functional_amount if a.functional_amount is not None else a.amount
                        for a in allocations))
    functional_owed_after = total_functional_before - sum_b
    exchange = None
    if any((a.gain or Decimal(0)) != 0 for a in allocations):
        exchange = ledger.account_by_type(ctx, "exchange_gain_loss_realised")
        dependencies.add(("account", exchange["id"]))
    bank = _bank(ctx, bank_id)
    dependencies.add(("account", bank_id))
    period = ledger.open_period(ctx, paid_on)
    dependencies.update({("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"])})
    mode, external = integration.system_of_record(ctx, "accounting")
    codes = {}
    if mode == "external":
        account_ids = [bank_id, payable["id"]] + ([exchange["id"]] if exchange else [])
        codes = integration.account_codes(ctx, external, account_ids)
        mappings = ctx.conn.execute(select(m.account_map.c.id).where(m.account_map.c.company_id == ctx.company_id,
            m.account_map.c.external_system == external, m.account_map.c.account_id.in_(account_ids)).limit(
            len(account_ids) + 1)).scalars()
        mappings = list(mappings)
        if len(mappings) > len(account_ids):
            raise Refusal("The payment account mappings are inconsistent.", "payment_source")
        dependencies.update(("account_map", key) for key in mappings)
    plan = PaymentPlan(request, supplier, bank, payable, amount, total, upto, total - amount, tuple(items),
                       tuple(allocations), tuple(sorted(dependencies)), mode, external, codes,
                       payment_currency, rate, rate_spelling, rate_date, custom,
                       functional_amount, functional_owed_after, exchange, ctx.currency,
                       skipped=tuple(held_in), held_apart=tuple(apart))
    _check_one_card(ctx, plan, names, stop, blocked)
    ledger.check_post(ctx, paid_on, PAYMENT, None, plan.posting_lines())
    return plan


def _preview_plan(ctx: Ctx, plan: PaymentPlan) -> Preview:
    request = plan.request
    sh = Shown(ctx.currency)
    home = plan.rate is None
    sh.title("Pay supplier")
    sh.line("Supplier", plan.supplier["name"])
    if not home:
        sh.line("Currency", plan.currency)
        if plan.custom_rate:
            sh.line("Rate", f"1 {plan.currency} = {plan.rate_spelling} {ctx.currency} (custom)")
        else:
            when = display_day(plan.rate_date) if plan.rate_date is not None else ""
            sh.line("Rate", f"1 {plan.currency} = {plan.rate_spelling} {ctx.currency} (stored {when})")
    sh.line("Date", request.posting_date.isoformat())
    sh.line("Pay from", f"{plan.bank['number']} {plan.bank['name']}")
    if home:
        sh.line("Amount", sh.amount(plan.amount))
    else:
        foreign_text = fmt(plan.amount, plan.currency)
        functional_text = sh.amount(plan.functional_amount or Decimal(0))
        sh.line("Amount", f"{foreign_text} {plan.currency} = {functional_text} {ctx.currency}")
    if home:
        for allocation in plan.allocations:
            sh.line(f"Applied to {allocation.item.label}",
                    f"{sh.amount(allocation.amount)} of {sh.amount(allocation.item.outstanding)} owed; "
                    f"{sh.amount(allocation.outstanding_after)} remains")
        if len(plan.skipped) > SKIPPED_LISTED:
            held = _sum(ctx, (item.outstanding for item in plan.skipped))
            sh.line("Skipped on hold", f"{len(plan.skipped)} bills, {sh.amount(held)} in all. Ask to list the bills "
                                       "still owed to see each.")
        else:
            for skipped in plan.skipped:
                sh.line(f"Skipped {skipped.label}", sh.amount(skipped.outstanding))
        sh.line("Total still owed", sh.amount(plan.owed_after))
    else:
        for allocation in plan.allocations:
            item = allocation.item
            applied_foreign = fmt(allocation.amount, plan.currency)
            owed_foreign = fmt(item.outstanding, plan.currency)
            remains_foreign = fmt(allocation.outstanding_after, plan.currency)
            gain = allocation.gain or Decimal(0)
            blocal = allocation.functional_amount or Decimal(0)
            flocal = blocal + gain
            applied_functional = sh.amount(flocal)
            owed_functional = sh.amount(item.functional_outstanding or Decimal(0))
            remains_functional = sh.amount(allocation.functional_outstanding_after or Decimal(0))
            sh.line(f"Applied to {item.label}",
                    f"{applied_foreign} {plan.currency} = {applied_functional} {ctx.currency} of "
                    f"{owed_foreign} {plan.currency} = {owed_functional} {ctx.currency} owed; "
                    f"{remains_foreign} {plan.currency} = {remains_functional} {ctx.currency} remains")
            if gain != 0:
                if gain > 0:
                    sh.line("Exchange loss", f"{sh.amount(gain)} {ctx.currency}")
                else:
                    sh.line("Exchange gain", f"{sh.amount(-gain)} {ctx.currency}")
        if len(plan.skipped) > SKIPPED_LISTED:
            held_foreign = fmt(_sum(ctx, (item.outstanding for item in plan.skipped), plan.currency), plan.currency)
            held_functional = sh.amount(_sum(ctx, (item.functional_outstanding or Decimal(0)
                                                   for item in plan.skipped)))
            sh.line("Skipped on hold", f"{len(plan.skipped)} bills, {held_foreign} {plan.currency} = "
                                       f"{held_functional} {ctx.currency} in all. Ask to list the bills still owed "
                                       "to see each.")
        else:
            for skipped in plan.skipped:
                out_foreign = fmt(skipped.outstanding, plan.currency)
                out_functional = sh.amount(skipped.functional_outstanding or Decimal(0))
                sh.line(f"Skipped {skipped.label}",
                        f"{out_foreign} {plan.currency} = {out_functional} {ctx.currency}")
        foreign_owed = fmt(plan.owed_after, plan.currency)
        functional_owed = sh.amount(plan.functional_owed_after or Decimal(0))
        sh.line("Total still owed", f"{foreign_owed} {plan.currency} = {functional_owed} {ctx.currency}")
    for code in sorted({item.currency or ctx.currency for item in plan.held_apart}):
        apart = _bills_of(item for item in plan.held_apart if (item.currency or ctx.currency) == code)
        sh.line(f"On hold, in {code}", f"{len(apart)} bills" if len(apart) > SKIPPED_LISTED
                else ", ".join(item.label for item in apart.values()))
    sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
            f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
    for line in plan.posting_lines():
        if line.account_id == plan.payable["id"]:
            account = plan.payable
        elif line.account_id == plan.bank["id"]:
            account = plan.bank
        elif plan.exchange is not None and line.account_id == plan.exchange["id"]:
            account = plan.exchange
        else:
            account = plan.payable if line.party_id else plan.bank
        mapped = f" (external account {plan.codes[line.account_id]})" if plan.mode == "external" else ""
        line_currency = line.currency or ctx.currency
        if line_currency == ctx.currency:
            sh.book(f"{account['number']} {account['name']}{mapped}: "
                    f"{'debit' if line.debit else 'credit'} {sh.amount(line.debit or line.credit)} {ctx.currency}")
        else:
            foreign_value = line.debit or line.credit
            functional_value = line.functional_debit or line.functional_credit or Decimal(0)
            foreign_text = fmt(foreign_value, line_currency)
            functional_text = sh.amount(functional_value)
            sh.book(f"{account['number']} {account['name']}{mapped}: "
                    f"{'debit' if line.debit else 'credit'} "
                    f"{foreign_text} {line_currency} = {functional_text} {ctx.currency}")
    sh.line("Tax", "A payment carries no tax of its own.")
    _small_part(ctx, sh, plan)
    sh.warning(say("payment_reversal_pointer"))
    for entry in getattr(request, "filled", ()):
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    # Core hashes the actual Card and read-set; this token is not authority. The approval amount is the payment in
    # the books currency, converted at the rate the commit posts.
    paid = plan.amount if home else (plan.functional_amount or Decimal(0))
    return Preview(sh.card(), "supplier-payment-plan-v1", needs=ApprovalNeeds(amount=paid))


def preview_payment(ctx: Ctx, request: PaySupplier) -> Preview:
    return _preview_plan(ctx, plan_payment(ctx, request))


def payment_read_set(ctx: Ctx, request: PaySupplier) -> list[tuple[str, str]]:
    return list(plan_payment(ctx, request).read_set)


def _payment_approval(ctx: Ctx, operation_key: str) -> tuple[dict, object]:
    """Live Core scope is the authority; stored rows only bind its exact effect."""
    from . import approvals
    from .plugins import REGISTRY

    approval_id = approvals.committing(ctx)
    contract = REGISTRY.contracts.get("pay_supplier")
    owner = REGISTRY.plugins.get("core")
    if (approval_id is None or contract is None or owner is None
            or REGISTRY.contract_plugin.get("pay_supplier") != "core"
            or contract.name != "pay_supplier" or contract.plugin != "core"
            or contract.effect != "write" or contract.planned is not None
            or owner.manifest.contracts.get("pay_supplier") != "write"
            or PAYMENT not in owner.manifest.voucher_types):
        raise Refusal("A supplier payment runs only in its registered Core card's active approved commit.",
                      "not_approved")
    card = ctx.conn.execute(select(m.approval).where(m.approval.c.id == approval_id,
                            m.approval.c.company_id == ctx.company_id)).mappings().first()
    if (card is None or card["id"] != approval_id or card["company_id"] != ctx.company_id
            or card["contract"] != "pay_supplier" or card["status"] != "consumed"
            or not isinstance(operation_key, str) or not operation_key
            or card["operation_key"] != operation_key):
        raise Refusal("The active supplier-payment approval does not name this company and operation.", "not_approved")
    if ctx.conn.execute(select(m.operation_outcome.c.key).where(
            m.operation_outcome.c.approval_id == approval_id)).first():
        raise Refusal("This supplier-payment approval already has an outcome.", "not_approved")
    if ctx.conn.execute(select(supplier_payment.c.id).where(
            supplier_payment.c.operation_key == operation_key)).first():
        raise Refusal("This payment operation already has a stored payment; read its outcome instead.",
                      "duplicate_payment")
    return dict(card), contract


def _approved_plan(ctx: Ctx, request: PaySupplier, operation_key: str) -> PaymentPlan:
    from . import approvals
    from .plugins import REGISTRY

    card, contract = _payment_approval(ctx, operation_key)
    plan = plan_payment(ctx, request)
    rates = named_rate.noted(ctx)  # a rate named on the payment, for the card's rule

    def render(context, unused):
        """The card from this plan, with its named rate noted; at the stored rates, from a plan at them."""
        if named_rate.at_stored_now(context):
            return _preview_plan(context, plan_payment(context, request))
        named_rate.note_again(context, rates)
        return _preview_plan(context, plan)

    try:
        stored_card = json.loads(card["card_json"])
        stored_rows = json.loads(card["read_set_json"])
        stored_args = json.loads(card["args_json"])
        # Reuse Core's real card envelope, including company/footer/date source.
        renderer = replace(contract, preview=render)
        actual_card = approvals._preview(ctx, renderer, request, stored_card.get("date_source"))
        # The shown repeat note is carried over, as approval does, so the
        # byte-for-byte recheck compares the preview with its note.
        try:
            from . import repeat_note as _repeat_note

            _kept = [w for w in stored_card.get("warnings", []) if _repeat_note.is_repeat_note(w)]
            if _kept:
                actual_card = {**actual_card, "warnings": [*actual_card.get("warnings", []), *_kept]}
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning(
                "pay_supplier_recheck_note_failed: %s: %s", type(exc).__name__, exc)
        # The request here holds ids only, so the card cannot read the names again: the notes of the names the
        # shown card read ("You said ... In the books: ...") are carried over, like the repeat note.
        _filled = list(actual_card.get("filled_in") or [])
        _read = [row for row in stored_card.get("filled_in") or []
                 if isinstance(row, dict) and row.get("why") == "read_as" and row not in _filled]
        if _read:
            actual_card = {**actual_card, "filled_in": [*_filled, *_read]}
        actual_rows = [[table, key, approvals._row_digest(ctx.conn, table, key)]
                       for table, key in plan.read_set]
        current = {**card, "contract_version": REGISTRY.plugins["core"].version,
                   "impl_version": approvals.impl_version(contract)}
        actual_digest = approvals.digest(approvals._fields(current, stored_args, actual_rows, actual_card))
        same = (actual_card == stored_card and actual_rows == stored_rows
                and hmac.compare_digest(actual_digest, card["digest"]))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise Refusal("The supplier-payment approval data is incomplete; request a fresh card.", "stale") from None
    if not same:
        raise Refusal("The supplier payment, its accounting destination or its source rows changed; "
                      "request a fresh card. Nothing was saved.", "stale")
    # A callback/transaction loss while reading cannot leave authority cached.
    final, _ = _payment_approval(ctx, operation_key)
    if final != card:
        raise Refusal("The supplier-payment approval changed before its effect.", "stale")
    return plan


def write_planned_payment(ctx: Ctx, plan: PaymentPlan, *, operation_key: str | None,
                          reference: str | None = None, audit_action: str = "pay_supplier",
                          audit_extra: dict | None = None) -> tuple[str, str, ledger.PostingResult]:
    """Write a planned supplier payment: its number, its rows, its posting and
    its audit row, inside the caller's transaction. Both the pay_supplier card
    (with its operation key) and the supplier-payment service (with none: one
    card may make many documents, and the caller's card outcome is the replay
    guard) call this one function. The service's reference, when given, is the
    posting's memo; the card passes none, as today."""
    payment_id = new_id()
    # Every read/check above precedes the first number-series or business write.
    number = next_number(ctx, "SPAY", plan.request.posting_date)
    home = plan.rate is None
    pay_currency = plan.currency or ctx.currency
    if not pay_currency:
        pay_currency = ctx.currency
    zero = quantize(Decimal(0), ctx.currency)
    zero_foreign = quantize(Decimal(0), pay_currency)
    rate_value = Decimal(plan.rate_spelling) if plan.rate_spelling is not None else None
    functional_amount = plan.functional_amount if plan.functional_amount is not None else plan.amount
    ctx.conn.execute(supplier_payment.insert().values(
        id=payment_id, company_id=ctx.company_id, number=number, supplier_id=plan.supplier["id"],
        posting_date=plan.request.posting_date, currency=pay_currency, amount=plan.amount,
        unallocated=zero_foreign, account_id=plan.bank["id"], status="posted", operation_key=operation_key,
        created_at=now(), rate=rate_value, functional_currency=ctx.currency, functional_amount=functional_amount,
        functional_outstanding=zero))
    for allocation in plan.allocations:
        item = allocation.item
        blocal = allocation.functional_amount if allocation.functional_amount is not None else allocation.amount
        functional_after = (allocation.functional_outstanding_after
                            if allocation.functional_outstanding_after is not None
                            else allocation.outstanding_after)
        ctx.conn.execute(supplier_payment_allocation.insert().values(
            id=new_id(), company_id=ctx.company_id, payment_id=payment_id, payable_id=item.id,
            currency=pay_currency, amount=allocation.amount, functional_amount=blocal))
        item_currency = getattr(item, "currency", "") or pay_currency or ctx.currency
        original_functional = getattr(item, "functional_outstanding", None)
        where = [supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.id == item.id,
            supplier_payable.c.supplier_id == plan.supplier["id"], supplier_payable.c.currency == item_currency,
            supplier_payable.c.source_type == item.source_type, supplier_payable.c.source_id == item.source_id,
            supplier_payable.c.status == "open", supplier_payable.c.amount == item.original_amount,
            supplier_payable.c.outstanding == item.outstanding]
        if original_functional is not None:
            where.append(supplier_payable.c.functional_outstanding == original_functional)
        changed = ctx.conn.execute(supplier_payable.update().where(*where).values(
                outstanding=allocation.outstanding_after,
                functional_outstanding=functional_after,
                status="paid" if allocation.outstanding_after == 0 else "open"))
        if changed.rowcount != 1:
            raise Refusal("A delivery changed while the supplier payment was being saved; nothing was saved.",
                          "conflict")
    # The card's posting stays as it was, with no memo; only a given reference adds one.
    memo = {} if reference is None else {"memo": reference}
    posted = ledger.post(ctx, plan.request.posting_date, PAYMENT, payment_id, plan.posting_lines(),
                         operation_key=operation_key, **memo)
    detail = {"number": number, "amount": str(plan.amount), "posting_id": posted.posting_id}
    if audit_extra:
        detail.update(audit_extra)
    audit(ctx, audit_action, PAYMENT, payment_id, detail=detail)
    return payment_id, number, posted


def commit_supplier_payment_card_effect(ctx: Ctx, request: PaySupplier, operation_key: str) -> Result:
    """Write one approved plan inside Core's existing transaction/savepoint.

    No begin/commit/rollback, scope issuance, operation-outcome write, registration
    or Trusted escape lives here. Core handles replay using its durable outcome.
    A conditional update failure must propagate so Core rolls back all effects.
    """
    plan = _approved_plan(ctx, request, operation_key)
    payment_id, number, posted = write_planned_payment(ctx, plan, operation_key=operation_key)
    home = plan.rate is None
    pay_currency = plan.currency or ctx.currency
    if not pay_currency:
        pay_currency = ctx.currency
    functional_amount = plan.functional_amount if plan.functional_amount is not None else plan.amount
    shown = Shown(ctx.currency)
    if home:
        amount = shown.amount(plan.amount, "amount", number)
        remaining = shown.amount(plan.owed_after, "outstanding", plan.supplier["name"])
        return Result(f"Paid {plan.supplier['name']} {amount} {ctx.currency}, payment {number}. "
                      f"Still owed: {remaining} {ctx.currency}.",
                      {"id": payment_id, "number": number, "posting_id": posted.posting_id,
                       "supplier_id": plan.supplier["id"]},
                      [amount, remaining], shown.amounts)
    foreign_text = fmt(plan.amount, pay_currency)
    functional_text = shown.amount(functional_amount, "amount", number)
    paid_text = f"{foreign_text} {pay_currency} = {functional_text} {ctx.currency}"
    functional_owed = plan.functional_owed_after if plan.functional_owed_after is not None else plan.owed_after
    remaining = shown.amount(functional_owed, "outstanding", plan.supplier["name"])
    exchange_bits = []
    for allocation in plan.allocations:
        gain = allocation.gain or Decimal(0)
        if gain == 0:
            continue
        if gain > 0:
            exchange_bits.append(f"with an exchange loss of {fmt(gain, ctx.currency)} {ctx.currency}")
        else:
            exchange_bits.append(f"with an exchange gain of {fmt(-gain, ctx.currency)} {ctx.currency}")
    exchange_text = (", " + ", ".join(exchange_bits)) if exchange_bits else ""
    text = (f"Paid {plan.supplier['name']} {paid_text}, payment {number}{exchange_text}. "
            f"Still owed: {remaining} {ctx.currency}.")
    data: dict = {"id": payment_id, "number": number, "posting_id": posted.posting_id,
           "supplier_id": plan.supplier["id"], "currency": pay_currency, "rate": plan.rate_spelling or ""}
    return Result(text, data, [paid_text, remaining], shown.amounts)


commit_payment = commit_supplier_payment_card_effect


def find_payment_by_key(ctx: Ctx, key: str) -> Result | None:
    """Read Core's exact committed payment result; never reconstruct current debt."""
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, approval.c.company_id == ctx.company_id,
        outcome.c.key == key, outcome.c.status == "committed", approval.c.contract == "pay_supplier"
    )).scalar_one_or_none()
    if raw is None:
        return None
    stored = json.loads(raw)
    # The operation key is a card value: an outcome stored before it left the result keeps it out on a replay.
    data = {k: v for k, v in stored.get("data", {}).items() if k != "operation_key"}
    return Result(stored["text"], data, stored.get("figures", []),
                  [Amount(**amount) for amount in stored.get("amounts", [])])
