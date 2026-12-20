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

from . import integration, ledger, models as m, payables
from .common import Ctx, Refusal, audit, new_id, now
from .contracts import Amount, ApprovalNeeds, Preview, Result, Shown
from .dates import display_day
from .money import MoneyError, fmt, quantize, to_amount, to_decimal
from .numbering import next_number
from .payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation
from .plugin_text import say
from .plugins import call_service

PAYMENT = "supplier_payment"
MAX_ITEMS = 200
MAX_HISTORY_PER_ITEM = 64
MAX_HISTORY = 1024
MAX_SOURCE_LINES = 64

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


def _payment_membership(ctx: Ctx, payment: dict, supplier_id: str,
                        dependencies: set[tuple[str, str]], verified: dict, allocation_ids: set) -> dict:
    """Certify a whole payment, including allocations to items now fully paid.

    The open-item list alone is not the payment's membership. Every row stays
    in the read-set even when its target is no longer open.
    """
    key = payment["id"]
    if key in verified:
        return verified[key]
    pay_currency = payment.get("currency", ctx.currency) or ctx.currency
    a, t = supplier_payment_allocation, supplier_payable
    rows = _rows(ctx, select(a).where(a.c.company_id == ctx.company_id, a.c.payment_id == key).order_by(a.c.id),
                 min(MAX_ITEMS, MAX_HISTORY - len(allocation_ids)), "allocations of related payments")
    members, targets, amounts = {}, set(), []
    for row in rows:
        if (row["company_id"] != ctx.company_id or row["payment_id"] != key or row["currency"] != pay_currency
                or row["id"] in members or row["id"] in allocation_ids or row["payable_id"] in targets):
            raise Refusal("A stored payment's allocation membership is inconsistent.", "payment_source")
        value = _amount(ctx, row["amount"], currency=pay_currency)
        _amount(ctx, row.get("functional_amount", row["amount"]), positive=True, currency=ctx.currency)
        target = ctx.conn.execute(select(t).where(t.c.company_id == ctx.company_id,
                                                     t.c.id == row["payable_id"])).mappings().first()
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
    if _sum(ctx, amounts, pay_currency) != _amount(ctx, payment["amount"], currency=pay_currency):
        raise Refusal("A stored supplier payment does not equal all of its allocations.", "payment_source")
    allocation_ids.update(members)
    verified[key] = members
    return members


def _opening_link(row: dict) -> bool:
    return bool(row.get("posting_id") and row.get("source_voucher_id")
                and isinstance(row.get("control_line_no"), int) and row["control_line_no"] > 0
                and isinstance(row.get("opening_sequence"), int) and row["opening_sequence"] > 0)


def _source(ctx: Ctx, row: dict, supplier_id: str, payable: dict,
            dependencies: set[tuple[str, str]], remaining_history: int,
            verified_payments: dict, verified_allocations: set) -> Item:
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
    opening = row["source_type"] == payables.OPENING
    if opening:
        if not _opening_link(row):
            raise Refusal("A supplier starting figure needs its stored posting and payable line.", "payment_source")
        posting = ctx.conn.execute(select(m.posting).where(m.posting.c.company_id == ctx.company_id,
            m.posting.c.id == row.get("posting_id"))).mappings().first()
        if (posting is None or row.get("source_voucher_id") != posting["voucher_id"]
                or posting["memo"] != number or not isinstance(row.get("opening_sequence"), int)
                or row["opening_sequence"] <= 0):
            raise Refusal("A supplier starting figure does not match its stored opening posting.", "payment_source")
    else:
        posting = ledger.posting_for_voucher(ctx, row["source_type"], source)
    if (posting["company_id"] != ctx.company_id or posting["voucher_type"] != row["source_type"]
            or posting["voucher_id"] != (row.get("source_voucher_id") if opening else source) or posting["posting_date"] != when
            or posting["reverses_posting_id"] is not None):
        raise Refusal("A delivery's payable does not match its original posting.", "payment_source")
    if ctx.conn.execute(select(m.posting.c.id).where(m.posting.c.company_id == ctx.company_id,
                     m.posting.c.reverses_posting_id == posting["id"]).limit(1)).first():
        raise Refusal("That delivery has been reversed and cannot be paid.", "payable_reversed")
    lines = _rows(ctx, select(m.ledger_entry).where(m.ledger_entry.c.company_id == ctx.company_id,
                  m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no),
                  MAX_SOURCE_LINES, "original delivery posting lines")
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
    a = supplier_payment_allocation
    history = _rows(ctx, select(a).where(a.c.company_id == ctx.company_id, a.c.payable_id == key)
                    .order_by(a.c.id), min(MAX_HISTORY_PER_ITEM, remaining_history), "stored allocations")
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
        payment = ctx.conn.execute(select(supplier_payment).where(
            supplier_payment.c.company_id == ctx.company_id,
            supplier_payment.c.id == allocation["payment_id"])).mappings().first()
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
                                      verified_payments, verified_allocations)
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
    credit, functional_credit = payables.credited(ctx, key, item_currency)
    if original - _sum(ctx, live, item_currency) - credit != outstanding:
        raise Refusal("A delivery's outstanding amount does not match its stored live allocations.", "payment_source")
    if functional_original - _sum(ctx, live_functional) - functional_credit != functional_outstanding:
        raise Refusal("A delivery's outstanding amount does not match its stored live allocations.", "payment_source")
    return Item(key, source, number, when, original, outstanding, posting["id"], line["account_id"], tuple(prior),
                row["source_type"], row.get("opening_sequence") or 0, item_currency, rate_value,
                functional_original, functional_outstanding)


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
        rate_spelling = normalized
        rate = Decimal(normalized)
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
    rows = _rows(ctx, select(t).where(t.c.company_id == ctx.company_id, t.c.supplier_id == supplier_id,
                 t.c.status == "open").order_by(t.c.posting_date, t.c.source_number, t.c.opening_sequence, t.c.id),
                 MAX_ITEMS, "open supplier items")
    if not rows:
        raise Refusal(f"You don't owe {supplier['name']} anything in these books.", "nothing_owed")
    payable = payables.payable_account(ctx)
    if payable.get("company_id") != ctx.company_id or payable.get("account_type") != "payable":
        raise Refusal("The payable account must belong to these books.", "payment_account")
    dependencies = {("company", ctx.company_id), ("party", supplier_id), ("account", payable["id"])}
    items, history_count, seen = [], 0, set()
    verified_payments, verified_allocations = {}, set()
    for row in rows:
        if row["id"] in seen:
            raise Refusal("An open item appeared more than once; no allocation can be certified.", "payment_source")
        seen.add(row["id"])
        item = _source(ctx, row, supplier_id, payable, dependencies, MAX_HISTORY - history_count,
                       verified_payments, verified_allocations)
        history_count += len(item.prior_allocations)
        items.append(item)
    items.sort(key=lambda item: (item.posting_date, item.source_number, item.opening_sequence, item.id))
    held_ids = {row["id"] for row in rows if payables.is_held(row, paid_on)}
    eligible = [item for item in items if item.posting_date <= paid_on]
    if not eligible:
        raise Refusal(f"{supplier['name']}'s deliveries are all dated after {paid_on.isoformat()}, the payment's "
                      "date, so this payment can't settle them.", "owed_after_payment")
    distinct = sorted({(item.currency or ctx.currency) for item in eligible})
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
    items_in = [item for item in items if (item.currency or ctx.currency) == payment_currency]
    eligible_in = [item for item in eligible if (item.currency or ctx.currency) == payment_currency]
    total = _sum(ctx, (item.outstanding for item in items_in), payment_currency)
    if amount > total:
        raise Refusal(f"{supplier['name']} is owed {fmt(total, payment_currency)}; the payment is "
                      f"{fmt(amount, payment_currency)}. Pay what is owed, or less.", "payment_above_owed")
    held_in = [item for item in items_in if item.id in held_ids]
    if held_in and len(held_in) == len(items_in):
        numbers = ", ".join(item.source_number for item in held_in)
        raise Refusal(f"Every open bill of {supplier['name']} is on hold: {numbers}. Release one first.",
                      "bills_on_hold", next_action="release_bill")
    unheld = _sum(ctx, (item.outstanding for item in items_in if item.id not in held_ids), payment_currency)
    if held_in and amount > unheld:
        names = ", ".join(item.source_number for item in held_in)
        waiting = f"{names} is on hold." if len(held_in) == 1 else f"{names} are on hold."
        raise Refusal(f"{supplier['name']} is owed {fmt(total, payment_currency)}, of which "
                      f"{fmt(unheld, payment_currency)} is not on hold; the payment is "
                      f"{fmt(amount, payment_currency)}. {waiting}", "payment_above_unheld",
                      next_action="release_bill")
    upto = _sum(ctx, (item.outstanding for item in eligible_in), payment_currency)
    if amount > upto:
        raise Refusal(f"{supplier['name']} is owed {fmt(upto, payment_currency)} for deliveries up to "
                      f"{paid_on.isoformat()}, the payment's date; the payment is {fmt(amount, payment_currency)}.",
                      "payment_above_eligible")
    left, allocations = amount, []
    for item in eligible_in:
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
                       skipped=tuple(held_in))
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
            sh.line(f"Applied to {allocation.item.source_number}",
                    f"{sh.amount(allocation.amount)} of {sh.amount(allocation.item.outstanding)} owed; "
                    f"{sh.amount(allocation.outstanding_after)} remains")
        for skipped in plan.skipped:
            sh.line(f"Skipped {skipped.source_number}", sh.amount(skipped.outstanding))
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
            sh.line(f"Applied to {item.source_number}",
                    f"{applied_foreign} {plan.currency} = {applied_functional} {ctx.currency} of "
                    f"{owed_foreign} {plan.currency} = {owed_functional} {ctx.currency} owed; "
                    f"{remains_foreign} {plan.currency} = {remains_functional} {ctx.currency} remains")
            if gain != 0:
                if gain > 0:
                    sh.line("Exchange loss", f"{sh.amount(gain)} {ctx.currency}")
                else:
                    sh.line("Exchange gain", f"{sh.amount(-gain)} {ctx.currency}")
        for skipped in plan.skipped:
            out_foreign = fmt(skipped.outstanding, plan.currency)
            out_functional = sh.amount(skipped.functional_outstanding or Decimal(0))
            sh.line(f"Skipped {skipped.source_number}",
                    f"{out_foreign} {plan.currency} = {out_functional} {ctx.currency}")
        foreign_owed = fmt(plan.owed_after, plan.currency)
        functional_owed = sh.amount(plan.functional_owed_after or Decimal(0))
        sh.line("Total still owed", f"{foreign_owed} {plan.currency} = {functional_owed} {ctx.currency}")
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
    try:
        stored_card = json.loads(card["card_json"])
        stored_rows = json.loads(card["read_set_json"])
        stored_args = json.loads(card["args_json"])
        # Reuse Core's real card envelope, including company/footer/date source.
        renderer = replace(contract, preview=lambda context, unused: _preview_plan(context, plan))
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
