"""Supplier bills for services or costs: planning and the public purchases-owned contract.

The public boundary resolves owner names to company records. The commit runs
inside its own approved card, and core owns the transaction and outcome.
A bill never posts stock: on submit it posts expense debits against one
payable credit and opens one supplier_payable row, which pay_supplier pays.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import datetime as dt
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from operator import attrgetter
import re
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import accounts, dimensions, ledger, masters, models as m, payables
from erpclaw_core.accounts import SPECIAL_LEAVES
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input as ContractInput, Preview, Result, Shown, WriteContract
from erpclaw_core.dates import display_day
from erpclaw_core.money import MAX_INTEGER_DIGITS, fmt_qty, MoneyError, canonical, fmt, quantize, to_amount, to_decimal, upper_code
from erpclaw_core.numbering import next_number
from erpclaw_core.plugin_text import say
from erpclaw_core.plugins import call_service, is_enabled, pack_for_country
from erpclaw_core.previews import show_budget_rows

from . import bill_goods, line_balance
from . import credits, submit
from . import tables as t
from .bill_tax import input_tax_lines
from .match import read_settings as _read_settings
from .order_taxes import LineTax, _choices, check_usable, of_order_line, tax_kinds, zero_tax_names
from .suppliers import refuse_if_blocked

NAME = "record_bill"
VOUCHER = "supplier_bill"

NO_TAX_NOTICE = "No tax calculated: no tax template is set. That is not a statement that no tax is owed."
NO_LINE_TAX = "No tax on any line."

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
    if number > 0 and number.adjusted() >= MAX_INTEGER_DIGITS:
        raise Refusal(f"A rate has at most {MAX_INTEGER_DIGITS} digits before the decimal point.",
                      "rate_too_large", field="rate")
    spelling = format(number.normalize(), "f")
    if not _RATE_SHAPE.match(spelling) or not re.search(r"[1-9]", spelling):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    return spelling



# The core's rule for an exchange rate that a person names (the card asks, counts at the stored rate of that day
# too, and warns when the two are far apart) reads the rates a preview took under the first key of the context; the
# core marks the preview it makes again at the stored rates with the second.
NAMED_RATES, AT_STORED_RATES = "named_rates", "named_rates_stored"


def stored_rate(ctx: Ctx, currency: str, day) -> str | None:
    """The rate stored for the currency on that day, or None."""
    try:
        found = call_service(ctx, "purchases", "currency.lookup_rate", {"currency": currency, "date": day.isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            return None
        raise
    return found["rate"]


def take_named_rate(ctx: Ctx, currency: str, day, named: str) -> str:
    """The rate an entry takes when a person named one: the named rate, noted for the core's rule; in the preview
    the core makes again at the stored rates, the stored rate of that day."""
    rate = named
    if ctx.extra.get(AT_STORED_RATES):
        rate = stored_rate(ctx, currency, day)
        if rate is None:
            raise Refusal(f"No rate for {currency} is stored for that day.", "no_rate")
    ctx.extra.setdefault(NAMED_RATES, []).append({"currency": currency, "rate": rate})
    return rate


def keep_draft_rate(ctx: Ctx, currency: str, day, rate: str) -> str:
    """The rate a draft's submit takes: the draft's own. A draft rate that is not the rate stored for its day was
    named, so it is taken as a named rate."""
    stored = stored_rate(ctx, currency, day)
    if stored is not None and Decimal(stored) == Decimal(rate):
        return rate
    return take_named_rate(ctx, currency, day, rate)


def _convert(ctx: Ctx, foreign: Decimal, bill_currency: str, rate_spelling: str) -> Decimal:
    out = call_service(ctx, "purchases", "currency.convert", {
        "amount": {"value": format(foreign, "f"), "currency": bill_currency},
        "rate": rate_spelling, "currency": ctx.currency})
    return to_decimal(out["value"]["value"])


def _named(names: list[str]) -> str:
    """The order line's taxes as a warning names them: short enough for a card, however long the tax names are."""
    full = ", ".join(names)
    return full if len(full) <= 70 or len(names) == 1 else f"{names[0]} and {len(names) - 1} more"


def _us_tax_words(ctx: Ctx, order: dict, line: dict, kept: LineTax, where: str) -> str:
    """What the card says about an order's tax on a US bill, where the tax is part of the cost. A second line is
    offered only for a tax added on top of the price, and only where the books take such a line."""
    named = f" ({_named(kept.names)})" if kept.names else ""
    kinds = tax_kinds(ctx, order, line, kept)
    added = None if kinds is None else kinds[1]
    in_price = kinds is not None and kinds[0]
    if kinds is not None and not added:
        return (f"The tax on {where}{named} is in the order's price already, so there is nothing to add: "
                "bill at the order's rate.")
    unused = f"The tax on {where}{named} is not used on a US bill."
    if _read_settings(ctx)["needs_order"]:
        unused += " These books bill only from orders, so no second line."
        if added is None:
            return (f"{unused} The books cannot tell if any was added. If so, put it in the order price before "
                    "goods arrive.")
        if in_price:
            return (f"{unused} Part is in the price. Put the rest, if charged, in the order price before goods "
                    "arrive.")
        return f"{unused} If charged, put it in the order line's price, with no tax, before goods arrive."
    if added is None:
        return (f"{unused} The books cannot tell if any of it was added on top of the order's price. Only a tax "
                "added on top goes on a second line, on an expense account.")
    if in_price:
        return (f"{unused} Part of it is in the order's price already. If the supplier charged the rest, add only "
                "that as a second line: an expense account with it as its amount.")
    return (f"The tax on {where}{named} is not used: on a US bill sales tax is part of the cost. If the supplier "
            "charged it, add a second line to this bill: an expense account with the tax as its amount.")


def _order_line_taxes(ctx: Ctx, pick, bill_date: date, n: int) -> tuple[tuple[str, ...], str | None]:
    """The taxes a line billed against an order takes from its order line when it names none, and what the card
    must say when the order's tax is not used."""
    order, line, kept = of_order_line(ctx, pick.order_line_id)
    where = f"{pick.order_number} line {pick.order_line_no}"
    us_books = _us_pack_on(ctx)
    if us_books:
        kept = zero_tax_names(ctx, order, line, kept)
    if kept.names == []:
        return (), _no_tax_named(ctx, pick, bill_date, n)
    if us_books:
        return (), _us_tax_words(ctx, order, line, kept, where)
    if kept.names is None:
        return (), (f"{pick.order_number} has tax on it, but the books do not say which tax line "
                    f"{pick.order_line_no} has, so no tax is added. Name the taxes for this line, or [] for none.")
    # A receipt that left nothing out (one from before the tax was left out, or with no tax in the price on its
    # day) holds the whole price in its value, so a tax in the price on the bill's day is not taken over by itself:
    # claiming it leaves the same amount as a price difference, which the owner has to ask for. Goods that came in
    # without a tax, or that are not in yet, take the tax in the price on the bill's day. The rate on the order's
    # day plays no part.
    not_filled = (f"The order's tax on {where} ({_named(kept.names)}) is not filled in: the price includes tax, and "
                  "the goods go into stock at that price. Should this bill claim it? Then name it for this line; it "
                  "shows as a price difference.")
    left_out = _left_out_of(ctx, pick)
    if not pick.service and left_out is not None:
        # With the Tax app off this is refused, as a tax on top is: the receipt left a tax out that no bill claims.
        check_usable(ctx, kept.names, bill_date, pick.order_number, pick.order_line_no,
                     bill_goods.line_path(n, "taxes"))
        from .orders import OrderTaxLine, compute_order_tax

        on_bill = compute_order_tax(ctx, [OrderTaxLine(pick.amount, pick.quantity, tuple(kept.names))], bill_date,
                                    ctx.currency)
        claimed = pick.amount - on_bill.untaxed
        share = _left_out_share(ctx, pick)
        if left_out > 0 and share != claimed and _rate_moved(ctx, pick, kept.names, claimed):
            return tuple(kept.names), (
                f"The price includes {_named(kept.names)}. The goods came in without {fmt(share, ctx.currency)} of "
                f"tax, and this bill claims {fmt(claimed, ctx.currency)} by the rate of its day, so the "
                f"{fmt(abs(claimed - share), ctx.currency)} between them shows as a price difference.")
        if claimed > 0 and left_out > 0:
            return tuple(kept.names), (f"The price includes {_named(kept.names)}. The goods came in without it, so "
                                       f"this bill claims {fmt(claimed, ctx.currency)}.")
        return tuple(kept.names), None
    if not pick.service and _choices(ctx, bill_date) is None and kept.holds_tax(to_decimal(line["amount"])):
        # The Tax app is off: the goods came in at the full price, and the bill asks as it always did.
        return (), not_filled
    check_usable(ctx, kept.names, bill_date, pick.order_number, pick.order_line_no, bill_goods.line_path(n, "taxes"))
    # The question stays only when the bill's day has a tax in the price.
    if not pick.service:
        from .orders import OrderTaxLine, compute_order_tax

        on_bill = compute_order_tax(ctx, [OrderTaxLine(pick.amount, pick.quantity, tuple(kept.names))], bill_date,
                                    ctx.currency)
        if on_bill.untaxed != pick.amount:
            return (), not_filled
    return tuple(kept.names), None


def _left_out_of(ctx: Ctx, pick) -> Decimal | None:
    """What the receipt a goods line bills left out of its value, as stored on the receipt line, also with the Tax
    app off: None for a receipt from before the tax was left out, or one that left out nothing (the present
    question stays); for a line with no goods in yet, 0.00 when the order line has a tax that its receipts leave
    out (with the Tax app on)."""
    from . import receipt_value
    from .order_tables import purchase_receipt_line

    if pick.service:
        return None
    if pick.receipt_line_id is None:
        if _choices(ctx, ctx.today) is None:
            return None
        return Decimal(0) if receipt_value.terms(ctx, {"id": pick.order_line_id}).names else None
    held = ctx.conn.execute(select(purchase_receipt_line.c.tax_left_out).where(
        purchase_receipt_line.c.company_id == ctx.company_id,
        purchase_receipt_line.c.id == pick.receipt_line_id)).scalar_one_or_none()
    if held is None or to_decimal(held) == 0:
        return None
    return to_decimal(held)


def _rate_moved(ctx: Ctx, pick, names, claimed: Decimal) -> bool:
    """Whether the tax in a goods line's price was another one on the day of a receipt whose units it takes than on
    the bill's day: what the line would claim on that receipt's day is not what it claims. A day that cannot be
    told counts as the same."""
    from . import receipt_value
    from .order_tables import purchase_receipt, purchase_receipt_line

    if pick.taken_lines:
        days = ctx.conn.execute(select(purchase_receipt.c.receipt_date).distinct().join(
            purchase_receipt_line, (purchase_receipt_line.c.company_id == purchase_receipt.c.company_id)
            & (purchase_receipt_line.c.receipt_id == purchase_receipt.c.id)).where(
            purchase_receipt.c.company_id == ctx.company_id,
            purchase_receipt_line.c.id.in_(list(pick.taken_lines)))).scalars().all()
    elif pick.receipt_id is not None:
        days = ctx.conn.execute(select(purchase_receipt.c.receipt_date).where(
            purchase_receipt.c.company_id == ctx.company_id,
            purchase_receipt.c.id == pick.receipt_id)).scalars().all()
    else:
        days = []
    for day in days:
        untaxed = receipt_value.untaxed(ctx, pick.amount, pick.quantity, tuple(names), day, ctx.currency)
        if untaxed is not None and pick.amount - untaxed != claimed:
            return True
    return False


def _left_out_share(ctx: Ctx, pick) -> Decimal:
    """The share of the tax its receipt lines left out that the units of one goods line take, over each receipt
    line it takes by the count of the line balance: the stored amounts, not a new split, so that it is what the
    bill leaves in price variance when it does not claim it."""
    share = getattr(pick, "left_out_share", None) or Decimal(0)
    return quantize(share if share > 0 else Decimal(0), ctx.currency)


def _not_claimed(ctx: Ctx, pick, taxes: tuple, day: date) -> str | None:
    """The note on a goods line that names no tax while its receipts left one out: the stored share of its units
    goes to price variance."""
    if taxes or pick.service:
        return None
    gap = _left_out_share(ctx, pick)
    if gap <= 0:
        return None
    return (f"The goods came in without the tax in their price ({fmt(gap, ctx.currency)}). This bill does not claim "
            f"it, so {fmt(gap, ctx.currency)} goes to Purchase Price Variance as a cost.")


def _no_tax_named(ctx: Ctx, pick, bill_date: date, n: int) -> str | None:
    """A goods line whose order line names no tax, while its receipts left a tax out (an earlier bill claimed one):
    with the Tax app off it is refused, as a tax the order names is; else the card says the tax goes to price
    variance."""
    if pick.service or _left_out_share(ctx, pick) <= 0:
        return None
    if _choices(ctx, bill_date) is None:
        names = _claimed_names(ctx, pick.order_line_id)
        field = bill_goods.line_path(n, "taxes")
        if names:
            check_usable(ctx, names, bill_date, pick.order_number, pick.order_line_no, field)
        raise Refusal(f"{pick.order_number} line {pick.order_line_no} has a tax in the price, and the Tax app is "
                      "switched off. Switch the Tax app on, or say the line has no tax.", "order_tax_app_off",
                      field=field)
    return _not_claimed(ctx, pick, (), bill_date)


def _claimed_names(ctx: Ctx, order_line_id: str) -> list[str]:
    """The taxes in the price that bills of an order line claimed, by name, as their stored tax rows hold them."""
    from .receipt_value import BILL_VOUCHER

    bills = sorted({r[0] for r in ctx.conn.execute(select(t.purchase_bill_line.c.bill_id).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.order_line_id == order_line_id)).all()})
    if not bills:
        return []
    try:
        rows = call_service(ctx, "purchases", "tax.stored_lines_batch", {"vouchers": [
            {"voucher_type": BILL_VOUCHER, "voucher_id": bill_id} for bill_id in bills]})["rows"]
    except Refusal:
        return []
    lines = {(r[0], r[1]) for r in ctx.conn.execute(select(t.purchase_bill_line.c.bill_id, t.purchase_bill_line.c.line_no)
                                                    .where(t.purchase_bill_line.c.company_id == ctx.company_id,
                                                           t.purchase_bill_line.c.order_line_id == order_line_id))}
    return list(dict.fromkeys(row["name"] for row in rows
                              if row["kind"] == "tax" and row["price_included"]
                              and (row["voucher_id"], row["line_no"]) in lines))


def _not_on_order(ctx: Ctx, pick, taxes: tuple, day: date) -> str | None:
    """The note on a goods line that claims a tax in the price that its order line does not name: its goods came in
    at the full price, so the tax shows as a price difference."""
    from . import receipt_value

    if not taxes or pick.service or pick.receipt_line_id is None:
        return None
    if receipt_value.terms(ctx, {"id": pick.order_line_id}).names != ():
        return None
    untaxed = receipt_value.untaxed(ctx, pick.amount, pick.quantity, taxes, day, ctx.currency)
    if untaxed is None or untaxed == pick.amount:
        return None
    from .order_tables import purchase_receipt_line

    held = ctx.conn.execute(select(purchase_receipt_line.c.tax_left_out).where(
        purchase_receipt_line.c.company_id == ctx.company_id,
        purchase_receipt_line.c.id == pick.receipt_line_id)).scalar_one_or_none()
    if held is not None and to_decimal(held) > 0:
        return None
    gap = fmt(pick.amount - untaxed, ctx.currency)
    return (f"The order did not name this tax, so the goods came in at the full price. {gap} shows as a price "
            "difference. If nothing is billed yet, cancel the receipt, put the tax on the order, and receive again.")


def refuse_blank_line_taxes(lines: list | None, key: str = "lines") -> None:
    """A blank tax name on a line is refused, never dropped, so that it is not read as no tax. A waiting card that
    holds one ends with this refusal when it is approved."""
    for index, line in enumerate(lines or []):
        if any(not name.strip() for name in line.taxes or []):
            raise Refusal("A tax name is blank. Name the tax, or leave it out.", "invalid_field",
                          field=f"{key}.{index}.taxes")


def _plain_amount(value):
    from erpclaw_core.money import PLAIN

    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("The amount must be an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("The amount must be an exact plain number.")
    return value


class BillLineInput(ContractInput):
    asset: bool = Field(default=False, description=(
        "Mark a line that buys a fixed asset; its account must be a fixed-asset account."))
    account: str | None = Field(default=None, max_length=200, description=(
        "If the owner named an account, send it as said; if not, choose the expense account "
        "that fits what was bought; the card shows it."))
    amount: Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})] | None = Field(
        default=None, description="Line amount as exact decimal text, e.g. 250.00.")
    item: str | None = Field(default=None, max_length=200, description=(
        "The item, as the owner said it; with quantity, for goods or services that were ordered."))
    quantity: Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})] | None = (
        Field(default=None, description="Quantity as exact decimal text, e.g. 6."))
    rate: Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})] | None = (
        Field(default=None,
              description="Unit rate as exact decimal text, e.g. 30.00. Leave out for the order net rate."))
    order: str | None = Field(default=None, max_length=30, description=(
        "The purchase order number, only if the owner named one."))
    receipt: str | None = Field(default=None, max_length=30, description=(
        "The goods receipt number, only if the owner named one."))
    note: str | None = Field(default=None, max_length=500, description="What the line is for, in the owner's words.")
    taxes: list[str] | None = Field(
        default=None, max_length=5,
        description=("The taxes on this line, each exactly as the owner said it. Leave out when the owner named "
                     "no tax: a line billed against an order then takes that order line's taxes; goods take a tax "
                     "that is in the price only when they came in without it or are not in yet. [] for none."))
    dimensions: dict[str, str] | None = Field(
        default=None, description=("The tags for this line, kind name to value name, at most 5. "
                                   "Leave out on a goods line for the order line tags."))


class RecordBillInput(ContractInput):
    supplier: str = Field(max_length=200, description="Supplier name exactly as the owner said it.")
    lines: list[BillLineInput] = Field(min_length=1, max_length=20)
    date: dt.date | None = Field(default=None, description="Bill date, only if the owner said one.")
    due_date: dt.date | None = Field(default=None, description="Due date, only if the owner said one.")
    reference: str | None = Field(default=None, max_length=200,
                                  description="The supplier's own bill number, only if said.")
    submit: bool = Field(default=True, description="False only if the owner asked for a draft.")
    currency: Annotated[str | None, BeforeValidator(upper_code)] = Field(
        default=None, max_length=16,
        description="The bill currency, e.g. EUR. Leave empty for the supplier's currency, else the books currency.")
    rate: str | None = Field(default=None, max_length=40,
                             description="Custom rate for this bill only. Leave empty for the stored rate.")
    goods_received: str | None = Field(
        default=None, max_length=40,
        description=("The goods receipt this bill pays for, by its number (a trailing number finds it), "
                     "only if the owner named one. The bill takes over the receipt's payable instead of "
                     "opening a second one."))
    corrects: str | None = Field(
        default=None, max_length=30,
        description="The number of the cancelled bill this bill corrects, only if the owner said it.")


@dataclass(frozen=True)
class ResolvedLine:
    account_id: str | None
    amount: object
    note: str | None = None
    taxes: tuple[str, ...] = ()
    dimensions: dict | None = None
    pick: object = None
    asset: bool = False
    # A line of a bill that takes over a delivery and names its goods: what it names (bill_goods.TakenGoods). It
    # is stored on the stock account of the delivery and posts nothing.
    taken: object = None


@dataclass(frozen=True)
class BillRequest:
    supplier_id: str
    lines: tuple[ResolvedLine, ...]
    bill_date: date
    due_date: date
    reference: str | None = None
    submit: bool = True
    filled: tuple = field(default=())
    currency: str = ""
    rate: Decimal | None = None
    rate_spelling: str | None = None
    rate_date: date | None = None
    custom_rate: bool = False
    receipt: dict | None = None
    # A bill another plugin makes names its maker; an opening bill (brought in from earlier books) posts against
    # the temporary opening account and keeps its own date and old number.
    maker: str | None = None
    opening: bool = False
    original_date: date | None = None
    old_number: str | None = None
    # The cancelled bill this bill corrects: its id and number, or None.
    corrects: dict | None = None
    rate_id: str | None = None
    # What the card must say about an order's tax that is not used, and whether the bill asks for a card: a tax
    # was taken from an order, or one was left out.
    notes: tuple = ()
    asks: bool = False


@dataclass
class PlannedLine:
    account: dict | None
    amount: Decimal
    note: str | None
    functional_amount: Decimal | None = None
    pick: object = None
    clearing: Decimal | None = None
    taken: object = None


@dataclass
class BillPlan:
    request: BillRequest
    supplier: dict
    period: dict
    lines: list[PlannedLine]
    total: Decimal
    owed_after: Decimal
    payable: dict
    posting: list[ledger.Line]
    duplicate: dict | None
    read_set: list[tuple[str, str]]
    currency: str = ""
    rate: Decimal | None = None
    rate_spelling: str | None = None
    rate_date: date | None = None
    custom_rate: bool = False
    functional_total: Decimal | None = None
    exchange: dict | None = None
    line_taxes: tuple = ()
    by_tax: tuple = ()
    untaxed: Decimal | None = None
    tax_on: bool = False
    tax_functionals: tuple = ()
    tags: tuple = ()  # each line's tags, kind name to value row, in line order
    goods_books: tuple = ()
    credit_takes: tuple = ()  # what the supplier's open credits give this bill, oldest first
    closings: tuple = ()  # the closing amounts of the order lines this bill brings to all billed
    zero_by_tax: tuple = ()  # the taxes that come to 0.00: kept with their lines, shown, never posted


def _check_expense(account: dict) -> None:
    if account["is_group"] or account["frozen"] or account["root_type"] != "expense" \
            or account["number"] in SPECIAL_LEAVES:
        raise Refusal(f"{account['number']} {account['name']} is not a usable expense account.",
                      "account_not_expense")


def _cost_account(ctx: Ctx, said: str) -> dict:
    """The account of a bill line that needs an expense account. A number, or the exact name of an account, finds
    it as `find_account` does. Else the expense accounts that take a bill line are searched first, so "freight"
    finds a freight cost and never a freight income; a similar name among them is a question with their numbers.
    When none of them matches, the search over all accounts speaks, as before."""
    words = " ".join(said.split()).casefold()
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]
    if any(ch.isdigit() for ch in said) or any(" ".join(r["name"].split()).casefold() == words for r in rows):
        return accounts.find_account(ctx, said)
    costs = [r for r in rows if r["root_type"] == "expense" and not r["is_group"] and not r["frozen"]
             and r["number"] not in SPECIAL_LEAVES]
    try:
        return masters.match_noted(ctx, costs, said, "account", plural=True)
    except Refusal as exc:
        if exc.code == "account_ambiguous":
            named = sorted((r for r in costs if r["name"] in exc.options), key=lambda r: r["number"])
            labels = [f"{r['number']} {r['name']}" for r in named]
            data = {**exc.data, "choices": [{"label": label, "ref": label} for label in labels]}
            raise Refusal(exc.message, exc.code, options=labels, capability=exc.capability, **data) from None
    return accounts.find_account(ctx, said)


def check_bill_line_account(ctx: Ctx, account: dict, asset: bool) -> None:
    if not asset:
        _check_expense(account)
    elif account["is_group"] or account["frozen"] or account["account_type"] != "fixed_asset":
        raise Refusal(f"{account['number']} {account['name']} is not a fixed-asset account; "
                      "a line marked as an asset needs one.", "account_not_fixed_asset")


def _resolve_currency(ctx: Ctx, inp: RecordBillInput, supplier: dict | None = None) -> str:
    sent = inp.currency
    if not sent:
        if supplier is not None and supplier.get("currency"):
            return supplier["currency"]
        return ctx.currency
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == sent)).first()
    if known is None:
        raise Refusal(f"ERPClaw knows no currency {sent}.", "unknown_currency", field="currency")
    return sent


def _find_receipt(items: list[dict], said: str) -> dict | None:
    """The open goods receipt item the owner named: exact (case-insensitive) or the trailing-digits short form."""
    s = said.strip().upper()
    exact = [r for r in items if r["source_number"].upper() == s]
    if exact:
        return exact[0]
    tail = [r for r in items if s.isdigit() and r["source_number"].endswith(f"-{int(s):05d}")]
    if len(tail) == 1:
        return tail[0]
    return None


def _open_receipts(ctx: Ctx, supplier_id: str) -> list[dict]:
    """The supplier's goods received still owed, oldest first (the core payable items of receipt source)."""
    return [r for r in payables.open_items(ctx, supplier_id) if r["source_type"] == payables.DELIVERY]


def _resolve_receipt(ctx: Ctx, supplier: dict, said: str, submit: bool) -> dict:
    """The receipt snapshot the bill takes over, or the refusal when it cannot be taken over."""
    hit = _find_receipt(_open_receipts(ctx, supplier["id"]), said)
    if hit is None:
        past = _find_receipt(
            [r for r in payables.items(ctx, supplier["id"], status=("open", "paid", "reversed"))
             if r["source_type"] == payables.DELIVERY and r["status"] != "open"], said)
        if past is not None:
            state = "paid" if past["status"] == "paid" else "reversed"
            raise Refusal(f"{past['source_number']} is already {state}, so there is no payable to take over.",
                          "goods_receipt_unknown")
        raise Refusal(f"I can't find goods receipt '{said}' still owed to {supplier['name']}.",
                      "goods_receipt_unknown")
    if not submit:
        raise Refusal(f"A draft bill cannot take over {hit['source_number']}. "
                      "Record the bill submitted to take over its payable.", "goods_received_draft")
    return {"id": hit["id"], "number": hit["source_number"], "amount": hit["amount"],
            "outstanding": hit["outstanding"], "currency": hit["currency"]}


def _takeover_differs_text(receipt: dict, bill_untaxed: Decimal, taxed: bool) -> str:
    """The refusal when the bill's untaxed amount differs from what the receipt still owes: a partly paid
    receipt says what is left, and a taxed bill names its untaxed amount."""
    owed = to_decimal(receipt["outstanding"])
    amount = to_decimal(receipt["amount"])
    if owed == amount:
        head = f"{receipt['number']} is owed at {owed}"
    else:
        head = f"{receipt['number']} still owes {owed} of {amount}; {amount - owed} is paid"
    tail = f"this bill is {bill_untaxed} untaxed" if taxed else f"this bill is {bill_untaxed}"
    return f"{head}; {tail}."


def check_corrects(ctx: Ctx, old: dict, supplier_id: str, own_id: str | None = None, **data) -> None:
    """The refusals of a bill that corrects `old`: it is a bill of the same supplier, it is cancelled (while a
    landed cost that is not reversed uses it, the refusal names that landed cost, the first step), and no other
    bill corrects it, a draft included. `own_id` is the correcting bill itself, at its submit."""
    if old["supplier_id"] != supplier_id:
        names = dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
            m.party.c.company_id == ctx.company_id,
            m.party.c.id.in_((old["supplier_id"], supplier_id)))).all())
        raise Refusal(f"{old['number']} is a bill of {names.get(old['supplier_id'], old['supplier_id'])}, so a bill "
                      f"of {names.get(supplier_id, supplier_id)} cannot correct it.", "bill_other_supplier", **data)
    if old["status"] != "cancelled":
        if old["status"] == "submitted":
            refuse_if_landed(ctx, old["number"], "it cannot be cancelled", "cancel the bill", **data)
        raise Refusal(f"{old['number']} is not cancelled; cancel it first, then record the bill that corrects it.",
                      "bill_not_cancelled", **data)
    query = select(t.purchase_bill.c.number, t.purchase_bill.c.status).where(
        t.purchase_bill.c.company_id == ctx.company_id, t.purchase_bill.c.corrects_bill_id == old["id"])
    if own_id is not None:
        query = query.where(t.purchase_bill.c.id != own_id)
    other = ctx.conn.execute(query).first()
    if other is not None:
        by = f"the draft {other.number}" if other.status == "draft" else other.number
        raise Refusal(f"{old['number']} was corrected by {by} already.", "bill_already_corrected", **data)


def _corrects(ctx: Ctx, said: str, supplier_id: str) -> dict:
    """The cancelled bill the owner named in `corrects`, found over every state by its issued form; each refusal
    points at `corrects`."""
    try:
        old = submit.find_bill(ctx, said, ("draft", "submitted", "cancelled"))
    except Refusal as exc:
        exc.data["field"] = "corrects"  # each choice's number then fills `corrects`
        raise
    check_corrects(ctx, old, supplier_id, field="corrects")
    return {"id": old["id"], "number": old["number"]}


def _request(ctx: Ctx, inp: RecordBillInput) -> BillRequest:
    supplier = masters.find_supplier(ctx, inp.supplier)
    refuse_if_blocked(supplier, ctx.today, "no bill can be recorded")
    said_corrects = inp.corrects.strip() if isinstance(inp.corrects, str) else ""
    corrects = _corrects(ctx, said_corrects, supplier["id"]) if said_corrects else None
    kinds = [bill_goods.line_kind(line) for line in inp.lines]
    said = inp.goods_received.strip() if isinstance(inp.goods_received, str) else None
    receipt = _resolve_receipt(ctx, supplier, said, inp.submit) if said else None
    checked = []
    for num, (line, kind) in enumerate(zip(inp.lines, kinds)):
        if kind == "goods" and line.asset:
            raise Refusal("A line marked as an asset needs an account and an amount.", "bill_line_mixed")
        if receipt is not None and kind == "goods" and (line.order or line.receipt):
            raise Refusal(f"{receipt['number']} came without an order, so a line of this bill names no order and "
                          "no receipt.", "bill_line_mixed", field=f"lines.{num}.{'order' if line.order else 'receipt'}")
        if kind == "goods" or line.account is None:
            checked.append(None)
            continue
        account = accounts.find_account(ctx, line.account) if line.asset else _cost_account(ctx, line.account)
        check_bill_line_account(ctx, account, line.asset)
        checked.append(account)
    bill_currency = _resolve_currency(ctx, inp, supplier if receipt is None else None)
    if bill_currency != ctx.currency and "goods" in kinds:
        raise Refusal(f"Goods lines are in {ctx.currency} only, but this bill is in {bill_currency}.",
                      "goods_line_currency", field="currency")
    bill_date = inp.date or ctx.today
    if bill_date > ctx.today:
        raise Refusal("A bill can't be dated in the future.", "future_date")
    supplier_days = supplier.get("payment_days")
    due_date = inp.due_date or (bill_date + timedelta(days=supplier_days if supplier_days is not None else 30))
    if due_date < bill_date:
        raise Refusal("The due date can't be before the bill date.", "due_before_bill")
    ledger.open_period(ctx, bill_date)
    sent_rate = inp.rate.strip() if isinstance(inp.rate, str) and inp.rate.strip() else (
        inp.rate if inp.rate is not None else None)
    if sent_rate is not None and isinstance(sent_rate, str) and not sent_rate:
        sent_rate = None
    normalized = _normalize_sent_rate(sent_rate) if sent_rate is not None else None
    rate: Decimal | None = None
    rate_spelling: str | None = None
    rate_date: date | None = None
    rate_id = None
    custom = False
    if bill_currency == ctx.currency:
        if normalized is not None and Decimal(normalized) != 1:
            raise Refusal(f"The bill is in {ctx.currency}, so its rate is 1.",
                          "same_currency_rate", field="rate")
    elif normalized is not None:
        rate_spelling = take_named_rate(ctx, bill_currency, bill_date, normalized)
        rate = Decimal(rate_spelling)
        custom = True
    else:
        try:
            found = call_service(ctx, "purchases", "currency.lookup_rate",
                                 {"currency": bill_currency, "date": bill_date.isoformat()})
        except Refusal as exc:
            if exc.code == "no_rate":
                raise Refusal(exc.message, "no_rate", next_action="set_exchange_rate") from None
            raise
        rate_id = found.get("id")
        if not rate_id:
            raise Refusal(say("plugin_boundary_failed"), "service_output")
        rate_spelling = found["rate"]
        rate = Decimal(rate_spelling)
        rate_date = date.fromisoformat(found["rate_date"])
    goods_picks: dict = {}
    goods_pairs: list = []
    notes: list[str] = []
    order_taxed = False
    delivery: list = []
    if receipt is not None and any(kind == "goods" or line.account is None for line, kind in zip(inp.lines, kinds)):
        delivery = bill_goods.delivery_lines(ctx, receipt["number"])
    if "goods" in kinds and receipt is None:
        requests = [dict(line_no=n, item=line.item, quantity=line.quantity, rate=line.rate,
                         order=line.order, receipt=line.receipt, dimensions=line.dimensions)
                    for n, (line, kind) in enumerate(zip(inp.lines, kinds), 1) if kind == "goods"]
        picks, goods_pairs = bill_goods.resolve_all(ctx, supplier, requests, bill_currency)
        goods_picks = {pick.line_no: pick for pick in picks}
    needs_order = _read_settings(ctx)["needs_order"] if "service" in kinds or receipt is not None else False
    resolved = []
    for num, (line, account, kind) in enumerate(zip(inp.lines, checked, kinds)):
        n = num + 1
        note = line.note.strip() if line.note else None
        taxes = tuple(name.strip() for name in line.taxes or [] if name.strip())
        try:
            dimensions.validate(ctx, line.dimensions)
        except Refusal as refusal:
            refusal.data["field"] = f"lines.{num}.dimensions"
            raise
        sent_tags = dict(line.dimensions) if line.dimensions else None
        if receipt is not None and (kind == "goods" or line.account is None):
            if needs_order:
                raise Refusal(f"These books bill only from purchase orders, and {receipt['number']} came without "
                              "one.", "order_required", field="goods_received")
            if kind == "goods":
                account_id, amount, taken, pairs = bill_goods.taken_goods_line(
                    ctx, receipt["number"], delivery, line_no=n, item_said=line.item, quantity=line.quantity,
                    rate=line.rate, currency=bill_currency)
                goods_pairs += pairs
            else:
                account_id = bill_goods.delivery_account(receipt["number"], delivery, n)
                try:
                    amount = to_amount(line.amount, bill_currency)
                except MoneyError:
                    raise Refusal("The amount must be a plain amount above zero.", "bad_amount") from None
                if amount <= 0:
                    raise Refusal("The amount must be a plain amount above zero.", "bad_amount")
                taken = bill_goods.TakenGoods(receipt["number"], f"Goods of {receipt['number']}")
            taken = replace(taken, said=note or None)
            resolved.append(ResolvedLine(account_id, amount, taken.stored(), taxes, sent_tags, taken=taken))
            continue
        if kind == "goods":
            pick = goods_picks[n]
            if line.taxes is not None:
                warning = _not_claimed(ctx, pick, taxes, bill_date) or _not_on_order(ctx, pick, taxes, bill_date)
                if warning:
                    notes.append(warning)
            if pick.mixed_old > 0:
                notes.append(f"{fmt_qty(pick.mixed_old)} of these {fmt_qty(pick.quantity)} came in with the tax in "
                             "their value. Use two lines, one for each receipt.")
            if line.taxes is None:
                taxes, warning = _order_line_taxes(ctx, pick, bill_date, n)
                if warning:
                    notes.append(warning)
                if taxes:
                    order_taxed = True
                    said_as = ", ".join(taxes)
                    goods_pairs.append({
                        "field": bill_goods.line_path(n, "taxes"), "value": said_as, "why": "order_taxes",
                        "text": f"{said_as}: you did not send taxes, so the taxes of {pick.order_number} line "
                                f"{pick.order_line_no} are used."})
            resolved.append(ResolvedLine(pick.service_account_id, pick.amount, note or None, taxes,
                                         sent_tags, pick))
            continue
        if needs_order:
            raise Refusal(f"Line {n} names an account, but these books bill only from purchase "
                          "orders. Send the line with its item and quantity.",
                          "order_required", field=f"lines.{num}.account")
        if line.account is None or line.amount is None:
            raise Refusal("A plain line needs both the account and the amount.", "bill_line_mixed")
        try:
            amount = to_amount(line.amount, bill_currency)
        except MoneyError:
            raise Refusal("The amount must be a plain amount above zero.", "bad_amount") from None
        if amount <= 0:
            raise Refusal("The amount must be a plain amount above zero.", "bad_amount")
        resolved.append(ResolvedLine(account["id"], amount, note or None, taxes, sent_tags, asset=line.asset))
    reference = inp.reference.strip() if inp.reference else None
    filled = list(goods_pairs)
    if inp.due_date is None:
        iso = due_date.isoformat()
        if supplier_days is not None:
            filled.append({"field": "due_date", "value": iso, "why": "supplier_payment_days",
                           "text": f"{iso}: you did not send due_date, so bill date plus {supplier['name']}'s "
                                   f"{supplier_days} payment days is used."})
        else:
            filled.append({"field": "due_date", "value": iso, "why": "bill_plus_30",
                           "text": f"{iso}: you did not send due_date, so bill date plus 30 days is used."})
    sent_currency = inp.currency.strip().upper() if isinstance(inp.currency, str) and inp.currency.strip() else ""
    if not sent_currency and receipt is None and supplier.get("currency") \
            and supplier["currency"] != ctx.currency:
        filled.append({"field": "currency", "value": supplier["currency"], "why": "supplier_currency",
                       "text": f"{supplier['currency']}: you did not send currency, "
                               f"so {supplier['name']}'s currency is used."})
    return BillRequest(supplier["id"], tuple(resolved), bill_date, due_date, reference or None, inp.submit,
                       tuple(filled), bill_currency, rate, rate_spelling, rate_date, custom, receipt,
                       corrects=corrects, rate_id=rate_id, notes=tuple(notes), asks=order_taxed or bool(notes))


def _us_pack_on(ctx: Ctx) -> bool:
    pack = pack_for_country("US")
    return pack is not None and is_enabled(ctx.conn, pack)


def _tax_quantity(line: ResolvedLine) -> str:
    if line.pick is not None:
        return format(line.pick.quantity, "f")
    if line.taken is not None and line.taken.quantity is not None:
        return format(line.taken.quantity, "f")
    return "1"


def _compute_bill_tax(ctx: Ctx, request: BillRequest) -> dict | None:
    """The `tax.compute` answer for these lines, or None when the tax plugin is
    off and no line names a tax. The US refusal fires before any compute call.
    A goods line counts its quantity, as its order line did, and so does a line
    that names the goods of a delivery it takes over; an account line has none,
    so it counts as one."""
    any_taxes = any(line.taxes for line in request.lines)
    if any_taxes and _us_pack_on(ctx):
        raise Refusal("US sales tax on a bill is part of the cost. Enter the line total with no tax.",
                      "tax_not_for_us_bill")
    try:
        return call_service(ctx, "purchases", "tax.compute", {
            "customer_id": None, "document": "bill", "date": request.bill_date.isoformat(),
            "currency": request.currency or ctx.currency, "keep_zero": True,
            "lines": [{"line": n, "net": format(line.amount, "f"),
                       "quantity": _tax_quantity(line),
                       "taxes": list(line.taxes)} for n, line in enumerate(request.lines, 1)]})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        if any_taxes:
            raise Refusal("Tax on bills is not switched on in these books.", "planned",
                          capability="planned.tax") from None
        return None


def plan_bill(ctx: Ctx, request: BillRequest) -> BillPlan:
    supplier = payables.supplier(ctx, request.supplier_id)
    period = dict(ledger.open_period(ctx, request.bill_date))
    payable = payables.payable_account(ctx)
    rows = {("company", ctx.company_id), ("party", supplier["id"]), ("fiscal_period", period["id"]),
            ("fiscal_year", period["fiscal_year_id"]), ("account", payable["id"])}
    bill_currency = request.currency or ctx.currency
    home = bill_currency == ctx.currency
    planned = []
    for line in request.lines:
        if line.pick is not None:
            pick = line.pick
            foreign = to_amount(line.amount, bill_currency)
            planned.append(PlannedLine(None, foreign, line.note, None, pick, None))
            rows.add(("item", pick.item_id))
            rows.add(("purchase_order", pick.order_id))
            rows.add(("purchase_order_line", pick.order_line_id))
            if pick.receipt_id is not None:
                rows.add(("purchase_receipt", pick.receipt_id))
            if pick.receipt_line_id is not None:
                rows.add(("purchase_receipt_line", pick.receipt_line_id))
            settings_row = bill_goods.settings_read_row(ctx)
            if settings_row is not None:
                rows.add(settings_row)
            continue
        row = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                                       m.account.c.id == line.account_id)).mappings().first()
        if row is None:
            raise Refusal(f"I can't find an account called '{line.account_id}'.", "account_unknown")
        account = dict(row)
        if line.taken is not None:
            # Only a bill that takes over a delivery keeps a line on the stock account the delivery went into: the
            # delivery posted that value already, so the line posts nothing.
            if request.receipt is None or account["account_type"] != "stock" or account["is_group"]:
                raise Refusal(f"{account['number']} {account['name']} is not a usable expense account.",
                              "account_not_expense")
        elif not (request.opening and account["account_type"] == "opening_clearing"):
            check_bill_line_account(ctx, account, line.asset)
        foreign = to_amount(line.amount, bill_currency)
        functional = None
        if not home:
            functional = _convert(ctx, foreign, bill_currency, request.rate_spelling or "")
        planned.append(PlannedLine(account, foreign, line.note, functional, taken=line.taken))
        rows.add(("account", account["id"]))
    tags = tuple(dimensions.validate(ctx, line.dimensions) for line in request.lines)
    for tag in tags:
        for value in tag.values():
            rows.add(("dimension_value", value["id"]))
    maps = [{name: row["name"] for name, row in tag.items()} or None for tag in tags]
    tax_out = _compute_bill_tax(ctx, request)
    line_taxes: list = []
    by_tax: list = []
    untaxed: Decimal | None = None
    tax_functionals: list = []
    zero_by_tax: list = []
    if tax_out is not None and any(out["taxes"] for out in tax_out["lines"]):
        for out in tax_out["lines"]:
            line_taxes.append({
                "base": quantize(to_decimal(out["base"]), bill_currency),
                "taxes": tuple({"tax_id": item["tax_id"], "name": item["tax"],
                                "base": quantize(to_decimal(item["base"]), bill_currency),
                                "amount": quantize(to_decimal(item["amount"]), bill_currency)}
                               for item in out["taxes"])})
        # A tax that comes to 0.00 (a 0% rate) is kept with its line, so the report knows the line is taxed, and it
        # shows on the card. It posts no ledger line (the ledger takes no line without a side), so it is not in
        # `by_tax`, which is what posts.
        agg: dict[str, dict] = {}
        for slot in line_taxes:
            for item in slot["taxes"]:
                row = agg.setdefault(item["tax_id"], {"tax_id": item["tax_id"], "name": item["name"],
                                                     "base": Decimal(0), "amount": Decimal(0)})
                row["base"] += item["base"]
                row["amount"] += item["amount"]
        every = [agg[key] for key in sorted(agg, key=lambda key: agg[key]["name"])]
        by_tax = [row for row in every if row["amount"] != 0]
        zero_by_tax = [row for row in every if row["amount"] == 0]
        untaxed = sum((slot["base"] for slot in line_taxes), Decimal(0))
        for item in every:
            rows.add(("tax_rate", item["tax_id"]))
    if by_tax:
        assert untaxed is not None
        total = quantize(untaxed + sum((item["amount"] for item in by_tax), Decimal(0)), bill_currency)
    else:
        total = quantize(sum((ln.amount for ln in planned), Decimal(0)), bill_currency)
    receipt = request.receipt
    if receipt is not None:
        if bill_currency != receipt["currency"]:
            raise Refusal(f"{receipt['number']} is owed in {receipt['currency']}, "
                          f"but this bill is in {bill_currency}.", "bill_currency_differs")
        bill_untaxed = untaxed if by_tax else total
        if bill_untaxed != to_decimal(receipt["outstanding"]):
            raise Refusal(_takeover_differs_text(receipt, bill_untaxed, bool(by_tax)),
                          "bill_differs_from_receipt")
    functional_total: Decimal | None = None
    exchange = None
    goods_books: tuple = ()
    closings: tuple = ()
    if home:
        goods_idx = [n for n, ln in enumerate(planned) if ln.pick is not None]
        goods_legs: list = []
        if goods_idx:
            picks = [planned[n].pick for n in goods_idx]
            clearings, after = bill_goods.clear_lines(ctx, picks, bill_currency,
                                                      [request.lines[n].taxes for n in goods_idx], request.bill_date)
            if request.submit:
                closings = tuple(line_balance.planned(ctx, request.bill_date, after, rows))
            for n, clearing in zip(goods_idx, clearings):
                planned[n].clearing = clearing
            if by_tax:
                goods_bases = [line_taxes[n]["base"] for n in goods_idx]
            else:
                goods_bases = [planned[n].amount for n in goods_idx]
            goods_post = bill_goods.goods_posting(ctx, picks, clearings, goods_bases)
            goods_legs = goods_post.legs
            goods_books = tuple(goods_post.books)
            rows.update(("account", account_id) for account_id in goods_post.account_ids)
        if by_tax:
            posting = [ledger.Line(ln.account["id"], debit=slot["base"], dimensions=mapping)
                       for ln, slot, mapping in zip(planned, line_taxes, maps) if ln.pick is None]
            posting += goods_legs
            posting += input_tax_lines(
                ctx, [(item["tax_id"], item["name"], item["amount"]) for item in by_tax])
            posting.append(ledger.Line(payable["id"], credit=total, party_id=supplier["id"]))
        else:
            posting = [ledger.Line(ln.account["id"], debit=ln.amount, dimensions=mapping)
                       for ln, mapping in zip(planned, maps) if ln.pick is None]
            posting += goods_legs
            posting.append(ledger.Line(payable["id"], credit=total, party_id=supplier["id"]))
        functional_total = total
    else:
        assert request.rate is not None and request.rate_spelling is not None
        functional_total = _convert(ctx, total, bill_currency, request.rate_spelling)
        if by_tax:
            for ln, slot in zip(planned, line_taxes):
                ln.functional_amount = _convert(ctx, slot["base"], bill_currency, request.rate_spelling or "")
            posting = [ledger.Line(ln.account["id"], debit=slot["base"], currency=bill_currency,
                                   rate=request.rate, functional_debit=ln.functional_amount,
                                   functional_credit=quantize(Decimal(0), ctx.currency), dimensions=mapping)
                       for ln, slot, mapping in zip(planned, line_taxes, maps)]
            tax_functionals = [_convert(ctx, item["amount"], bill_currency, request.rate_spelling)
                               for item in by_tax]
            for tax_line, func in zip(input_tax_lines(
                    ctx, [(item["tax_id"], item["name"], item["amount"]) for item in by_tax]),
                    tax_functionals):
                posting.append(ledger.Line(tax_line.account_id, debit=tax_line.debit,
                                           currency=bill_currency, rate=request.rate,
                                           functional_debit=func,
                                           functional_credit=quantize(Decimal(0), ctx.currency)))
            posting.append(ledger.Line(payable["id"], credit=total, party_id=supplier["id"],
                                       currency=bill_currency, rate=request.rate,
                                       functional_debit=quantize(Decimal(0), ctx.currency),
                                       functional_credit=functional_total))
        else:
            posting = [ledger.Line(ln.account["id"], debit=ln.amount, currency=bill_currency,
                                   rate=request.rate, functional_debit=ln.functional_amount,
                                   functional_credit=quantize(Decimal(0), ctx.currency), dimensions=mapping)
                       for ln, mapping in zip(planned, maps)]
            posting.append(ledger.Line(payable["id"], credit=total, party_id=supplier["id"],
                                       currency=bill_currency, rate=request.rate,
                                       functional_debit=quantize(Decimal(0), ctx.currency),
                                       functional_credit=functional_total))
        remainder = sum((ln.functional_amount for ln in planned), Decimal(0)) + sum(
            tax_functionals, Decimal(0)) - functional_total
        if remainder != 0:
            exchange = ledger.account_by_type(ctx, "exchange_gain_loss_realised")
            rows.add(("account", exchange["id"]))
            if remainder > 0:
                posting.append(ledger.Line(exchange["id"], credit=remainder))
            else:
                posting.append(ledger.Line(exchange["id"], debit=-remainder))
    items = payables.open_items(ctx, supplier["id"])
    rows.update(("supplier_payable", row["id"]) for row in items)
    # "Owed after" is books money: each open item counts at its books figure, never a
    # foreign item's own money.
    owed_before = sum((to_amount(row["functional_outstanding"], ctx.currency) for row in items), Decimal(0))
    if home:
        owed_after = owed_before + total
    else:
        owed_after = owed_before + (functional_total or Decimal(0))
    if receipt is not None:
        # The bill takes over the receipt's payable: the ledger keeps what the receipt posted, so the bill
        # posts nothing for the amount it takes over. Its tax posts on its own, input tax against the
        # payable, with a second open item the payment settles with the first. A foreign bill was refused above.
        tax_total = sum((item["amount"] for item in by_tax), Decimal(0))
        if by_tax:
            posting = input_tax_lines(
                ctx, [(item["tax_id"], item["name"], item["amount"]) for item in by_tax])
            posting.append(ledger.Line(payable["id"], credit=tax_total, party_id=supplier["id"]))
        else:
            posting = []
        functional_total = total
        exchange = None
        owed_after = owed_before + tax_total
    if request.rate_id is not None:
        rows.add(("currency_rate", request.rate_id))
    if request.corrects is not None:
        rows.add(("purchase_bill", request.corrects["id"]))
    duplicate = None
    if request.reference:
        # The bill this one corrects shares its reference on purpose: only another bill with it warns.
        same = select(t.purchase_bill).where(
            t.purchase_bill.c.company_id == ctx.company_id,
            t.purchase_bill.c.supplier_id == supplier["id"],
            t.purchase_bill.c.reference == request.reference)
        if request.corrects is not None:
            same = same.where(t.purchase_bill.c.id != request.corrects["id"])
        duplicate = ctx.conn.execute(same.order_by(
            t.purchase_bill.c.bill_date, t.purchase_bill.c.number).limit(1)).mappings().first()
        duplicate = dict(duplicate) if duplicate is not None else None
    if request.submit and posting:
        ledger.check_post(ctx, request.bill_date, VOUCHER, None, posting)
    # A supplier's open credit goes to its next bill first: a submitted home bill with its own item takes it.
    takes: tuple = ()
    if request.submit and home and receipt is None:
        takes = credits.takes_for(ctx, supplier["id"], total)
        rows.update(("supplier_credit", take.credit_id) for take in takes)
        owed_after -= sum((take.amount for take in takes), Decimal(0))
    return BillPlan(request, supplier, period, planned, total, owed_after, payable, posting, duplicate,
                    sorted(rows), bill_currency, request.rate, request.rate_spelling,
                    request.rate_date, request.custom_rate, functional_total, exchange,
                    tuple(line_taxes), tuple(by_tax), untaxed, tax_out is not None,
                    tuple(tax_functionals), tags, goods_books, takes, closings, tuple(zero_by_tax))


def _budget_preview(ctx, when, posting):
    lines = [{"account_id": ln.account_id, "date": when.isoformat(),
              "debit": str(ln.debit if ln.functional_debit is None else ln.functional_debit),
              "credit": str(ln.credit if ln.functional_credit is None else ln.functional_credit),
              "dimensions": ln.dimensions} for ln in posting]
    try:
        return call_service(ctx, "purchases", "budgets.spend_left", {"lines": lines})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def preview_bill(ctx: Ctx, request: BillRequest) -> Preview:
    plan = plan_bill(ctx, request)
    sh = Shown(ctx.currency)
    home = plan.currency == ctx.currency
    sh.title("Save a draft supplier bill" if not request.submit else "Record a supplier bill")
    sh.line("Supplier", plan.supplier["name"])
    if not home:
        sh.line("Currency", plan.currency)
        if plan.custom_rate:
            sh.line("Rate", f"1 {plan.currency} = {plan.rate_spelling} {ctx.currency} (custom)")
        else:
            when = display_day(plan.rate_date.isoformat()) if plan.rate_date is not None else ""
            sh.line("Rate", f"1 {plan.currency} = {plan.rate_spelling} {ctx.currency} (stored {when})")
    sh.line("Date", f"{request.bill_date:%d %b %Y}")
    sh.line("Due", f"{request.due_date:%d %b %Y}")
    if request.reference:
        sh.line("Reference", request.reference)
    if request.corrects is not None:
        sh.line("Corrects", f"{request.corrects['number']} (cancelled)")
    if home:
        for num, line in enumerate(plan.lines):
            if line.pick is not None:
                bill_goods.goods_row(sh, line.pick, line.note)
                continue
            if line.taken is not None:
                _taken_row(sh, line, plan.tags[num])
                continue
            shown = sh.amount(line.amount)
            if plan.line_taxes:
                for item in plan.line_taxes[num]["taxes"]:
                    if item["amount"] != 0:
                        shown += f" plus {item['name']} {sh.amount(item['amount'])}"
            value = f"{shown}, {line.note}" if line.note else shown
            tag = plan.tags[num]
            if tag:
                value += f"; tags {dimensions.card_tags({name: row['name'] for name, row in tag.items()})}"
            sh.line(line.account["name"], value)
        if plan.by_tax:
            assert plan.untaxed is not None
            sh.line("Untaxed", f"{sh.amount(plan.untaxed)} {ctx.currency}")
            for item in plan.by_tax:
                base_shown = sh.amount(item["base"])
                amount_shown = sh.amount(item["amount"])
                sh.line("Tax", f"{item['name']} on {base_shown} = {amount_shown}")
        for item in plan.zero_by_tax:
            sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
        sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    else:
        for num, line in enumerate(plan.lines):
            foreign_text = fmt(line.amount, plan.currency)
            functional_text = sh.amount(line.functional_amount or Decimal(0))
            value = f"{foreign_text} {plan.currency} = {functional_text} {ctx.currency}"
            if plan.line_taxes:
                for item in plan.line_taxes[num]["taxes"]:
                    if item["amount"] != 0:
                        value += f" plus {item['name']} {fmt(item['amount'], plan.currency)}"
            value = f"{value}, {line.note}" if line.note else value
            tag = plan.tags[num]
            if tag:
                value += f"; tags {dimensions.card_tags({name: row['name'] for name, row in tag.items()})}"
            sh.line(line.account["name"], value)
        if plan.by_tax:
            assert plan.untaxed is not None
            func_untaxed = _convert(ctx, plan.untaxed, plan.currency, plan.rate_spelling or "")
            sh.line("Untaxed", f"{fmt(plan.untaxed, plan.currency)} {plan.currency} = "
                               f"{sh.amount(func_untaxed)} {ctx.currency}")
            for item, func in zip(plan.by_tax, plan.tax_functionals):
                sh.line("Tax", f"{item['name']} on {fmt(item['base'], plan.currency)} "
                               f"{plan.currency} = {sh.amount(func)} {ctx.currency}")
        for item in plan.zero_by_tax:
            sh.line("Tax", f"{item['name']} on {fmt(item['base'], plan.currency)} {plan.currency} = "
                           f"{sh.amount(quantize(Decimal(0), ctx.currency))} {ctx.currency}")
        foreign_total = fmt(plan.total, plan.currency)
        functional_total = sh.amount(plan.functional_total or Decimal(0))
        sh.line("Total", f"{foreign_total} {plan.currency} = {functional_total} {ctx.currency}")
    if request.receipt is not None:
        sh.line("Goods received",
                f"{request.receipt['number']}: this bill takes over the "
                f"{sh.amount(to_decimal(request.receipt['outstanding']))} {ctx.currency} still owed on it.")
        sh.warning("This bill cannot be cancelled later. Compare it with the supplier's paper first.")
    for take in plan.credit_takes:
        sh.line(f"Credit {take.number} applied", f"{sh.amount(take.amount)} {ctx.currency}")
    sh.line(f"Owed to {plan.supplier['name']} after this bill", f"{sh.amount(plan.owed_after)} {ctx.currency}")
    if not plan.by_tax and not plan.zero_by_tax:
        sh.line("Tax", NO_LINE_TAX if plan.tax_on else NO_TAX_NOTICE)
    if plan.duplicate is not None:
        sh.warning(f"{plan.supplier['name']} already has a bill with reference {request.reference} "
                   f"({plan.duplicate['number']}). Saving this will create another bill with the same reference.")
    for note in request.notes:
        sh.warning(note)
    if request.receipt is None:
        open_receipts = _open_receipts(ctx, plan.supplier["id"])
        if open_receipts:
            # three warnings, so that each stays inside the bound of a warning whatever the supplier's name, the
            # amounts and the count are: the supplier, the five named (then the count), and the advice
            sh.warning(f"{plan.supplier['name']} has goods received still owed.")
            sh.warning("Still owed on " + sh.listed(
                open_receipts, lambda r: f"{r['source_number']} "
                                         f"({sh.amount(to_decimal(r['outstanding']))} {r['currency']})") + ".")
            sh.warning("Name one in goods_received to take over its payable instead of opening a second one.")
    if request.submit:
        if request.receipt is not None:
            if plan.by_tax:
                sh.book(f"{request.receipt['number']} already opened the payable, and this bill takes it "
                        "over; only its tax is posted.")
                for item in plan.by_tax:
                    sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
                tax_total = sum((item["amount"] for item in plan.by_tax), Decimal(0))
                sh.book(f"{plan.payable['name']} ({plan.supplier['name']}) +{sh.amount(tax_total)}")
            else:
                sh.book(f"Nothing is posted: {request.receipt['number']} already opened the payable, "
                        "and this bill takes it over.")
        elif home:
            for num, line in enumerate(plan.lines):
                if line.pick is not None:
                    continue
                base = plan.line_taxes[num]["base"] if plan.line_taxes else line.amount
                row = f"{line.account['name']} ({line.account['number']}) +{sh.amount(base)}"
                tag = plan.tags[num]
                if tag:
                    row += f"; tags {dimensions.card_tags({name: r['name'] for name, r in tag.items()})}"
                sh.book(row)
            for name, number, amount in plan.goods_books:
                sh.book(f"{name} ({number}) +{sh.amount(amount)}")
            for item in plan.by_tax:
                sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
            sh.book(f"{plan.payable['name']} ({plan.supplier['name']}) +{sh.amount(plan.total)}")
        else:
            for num, line in enumerate(plan.lines):
                base = plan.line_taxes[num]["base"] if plan.line_taxes else line.amount
                foreign_text = fmt(base, plan.currency)
                functional_text = sh.amount(line.functional_amount or Decimal(0))
                row = (f"{line.account['name']} ({line.account['number']}) "
                       f"+{foreign_text} {plan.currency} = {functional_text} {ctx.currency}")
                tag = plan.tags[num]
                if tag:
                    row += f"; tags {dimensions.card_tags({name: r['name'] for name, r in tag.items()})}"
                sh.book(row)
            for item, func in zip(plan.by_tax, plan.tax_functionals):
                foreign_text = fmt(item["amount"], plan.currency)
                functional_text = sh.amount(func)
                sh.book(f"{item['name']} +{foreign_text} {plan.currency} = {functional_text} {ctx.currency}")
            foreign_total = fmt(plan.total, plan.currency)
            functional_total = sh.amount(plan.functional_total or Decimal(0))
            sh.book(f"{plan.payable['name']} ({plan.supplier['name']}) "
                    f"+{foreign_total} {plan.currency} = {functional_total} {ctx.currency}")
            if plan.exchange is not None:
                remainder = sum((ln.functional_amount or Decimal(0) for ln in plan.lines), Decimal(0)) + sum(
                    plan.tax_functionals, Decimal(0)) - (plan.functional_total or Decimal(0))
                if remainder != 0:
                    if remainder > 0:
                        sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) +{sh.amount(remainder)}")
                    else:
                        sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) +{sh.amount(-remainder)}")
    else:
        sh.book("Nothing posts to the books until the draft is submitted.")
    line_balance.show(sh, list(plan.closings), ctx.currency)
    for entry in request.filled:
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    budget = _budget_preview(ctx, request.bill_date, plan.posting) if request.submit and not request.opening else None
    if budget:
        show_budget_rows(sh, budget["rows"])
    card = sh.card() if request.maker is not None or request.opening else dimensions.untagged(
        ctx, sh.card(), [(ln.account_id, ln.dimensions) for ln in plan.posting], party=plan.supplier,
        last="supplier_bill")
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()
                           ).hexdigest()
    # the approval amount: the bill's total in the books currency; a draft states the total it would post
    total = plan.total if home else (plan.functional_total or Decimal(0))
    return Preview(card, token, needs=ApprovalNeeds(amount=total),
                   policy_class="ask" if request.asks or budget and budget["asks"] else None)


def _taken_row(sh: Shown, line: PlannedLine, tag: dict) -> None:
    """The card row of a line that names the goods of the delivery the bill takes over: "12 x Mug @ 4.00 = 48.00,
    from GR-2026-00001", or the amount alone for a line without goods. Its tax stands in the rows of the tax."""
    taken = line.taken
    if taken.item is not None:
        value = (f"{fmt_qty(taken.quantity)} x {taken.item} @ {sh.unit_price(taken.rate)} = "
                 f"{sh.amount(line.amount)}, from {taken.receipt}")
    else:
        value = f"{sh.amount(line.amount)}, from {taken.receipt}"
    if taken.said:
        value += f", {taken.said}"
    if tag:
        value += f"; tags {dimensions.card_tags({name: row['name'] for name, row in tag.items()})}"
    sh.line("Goods", value)


def bill_read_set(ctx: Ctx, request: BillRequest) -> list[tuple[str, str]]:
    plan = plan_bill(ctx, request)
    if not request.submit or request.opening:
        return plan.read_set
    return [*plan.read_set, *map(tuple, _budget_preview(ctx, request.bill_date, plan.posting)["read_set"])]


def check_bill_budget(ctx, posting_id, number, operation_key):
    try:
        call_service(ctx, "purchases", "budgets.check_spend", {
            "posting_ids": [posting_id], "operation_key": operation_key, "document": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise


def _bill_result(ctx: Ctx, number: str, supplier_name: str, total: Decimal, outstanding: Decimal,
                 due_date: date, submitted: bool, currency: str | None = None,
                 rate_spelling: str | None = None, functional_total: Decimal | None = None,
                 functional_outstanding: Decimal | None = None, corrects: str | None = None) -> Result:
    sh = Shown(ctx.currency)
    bill_currency = currency or ctx.currency
    home = bill_currency == ctx.currency
    tail = f" It corrects {corrects}." if corrects else ""
    if home:
        total_text = f"{sh.amount(total, 'total', number)} {ctx.currency}"
        if submitted:
            text = f"Recorded bill {number} for {supplier_name}: {total_text}, due {due_date:%d %b %Y}.{tail}"
        else:
            text = f"Saved draft bill {number} for {supplier_name}: {total_text}, due {due_date:%d %b %Y}.{tail}"
        if submitted and outstanding != total:
            text += f" Still owed: {sh.amount(outstanding, 'outstanding', number)} {ctx.currency}."
        return Result(text, {"number": number, "total": str(total)}, [total_text], sh.amounts)
    functional = functional_total if functional_total is not None else to_decimal(total)
    functional_due = functional_outstanding if functional_outstanding is not None else (
        functional if submitted else quantize(Decimal(0), ctx.currency))
    foreign_text = fmt(total, bill_currency)
    functional_text = sh.amount(functional, "total", number)
    total_text = f"{foreign_text} {bill_currency} = {functional_text} {ctx.currency}"
    if submitted:
        text = f"Recorded bill {number} for {supplier_name}: {total_text}, due {due_date:%d %b %Y}.{tail}"
    else:
        text = f"Saved draft bill {number} for {supplier_name}: {total_text}, due {due_date:%d %b %Y}.{tail}"
    if submitted and functional_due != functional:
        text += f" Still owed: {sh.amount(functional_due, 'outstanding', number)} {ctx.currency}."
    data: dict = {"number": number, "total": str(total), "currency": bill_currency}
    if rate_spelling is not None:
        data["rate"] = rate_spelling
    return Result(text, data, [total_text], sh.amounts)


def _store_bill_tax(ctx: Ctx, plan: BillPlan, bill_id: str, line_ids: list[str]) -> None:
    """The link and report rows for this bill's taxes, through `tax.store`: once
    per bill, in the commit, after the posting. Nothing to store means no call."""
    if not plan.line_taxes:
        return
    assert len(plan.line_taxes) == len(line_ids)
    call_service(ctx, "purchases", "tax.store", {
        "voucher_type": VOUCHER, "voucher_id": bill_id,
        "posting_date": plan.request.bill_date.isoformat(), "direction": "in",
        "currency": plan.currency,
        "lines": [{"line_no": num, "line_id": lid, "owner_type": "bill_line",
                   "taxes": [{"tax_id": item["tax_id"],
                              "base": canonical(item["base"], plan.currency),
                              "amount": canonical(item["amount"], plan.currency)}
                             for item in slot["taxes"]]}
                  for num, (lid, slot) in enumerate(zip(line_ids, plan.line_taxes), 1)
                  if slot["taxes"]]})


def _post_bill(ctx: Ctx, posting: list[ledger.Line], *, bill_id: str, number: str, supplier_id: str,
               bill_date: date, due_date: date, amount: Decimal, currency: str, rate: Decimal | None,
               functional_total: Decimal | None, old_reference: str | None = None,
               operation_key: str | None = None):
    """Open the payable in the caller's transaction and post only the lines it approved."""
    fields = ("account_id", "debit", "credit", "party_id")
    amounts = {}
    if currency == ctx.currency:
        expected = posting[-1]
    else:
        expected = next(line for line in posting if line.party_id is not None and line.credit
                        and line.currency == currency)
        fields += ("currency", "rate", "functional_debit", "functional_credit")
        amounts = dict(currency=currency, rate=rate, functional_currency=ctx.currency,
                       functional_amount=functional_total, functional_outstanding=functional_total)
    actual = payables.open_item(ctx, supplier_id=supplier_id, source_type=VOUCHER, source_id=bill_id,
                                source_number=number, posting_date=bill_date, due_date=due_date,
                                amount=amount, old_reference=old_reference, **amounts)
    values = attrgetter(*fields)
    if values(actual) != values(expected):
        raise Refusal("The bill's payable changed; nothing was saved. Ask for a fresh card.", "stale")
    key = {"operation_key": operation_key} if operation_key is not None else {}
    return _post(ctx, bill_date, VOUCHER, bill_id, posting, **key)


def _post(ctx: Ctx, when: date, voucher_type: str, voucher_id: str, posting: list[ledger.Line], **key):
    """The one posting site of the bill paths: a bill, and a closing row of an order line."""
    return ledger.post(ctx, when, voucher_type, voucher_id, posting, **key)


def post_closing(ctx: Ctx, when: date, voucher_type: str, row_id: str, legs: list[ledger.Line]):
    """The posting of one closing row of an order line, under the row's own id, in the event's transaction.

    It takes no operation key: the event's own posting has it."""
    return _post(ctx, when, voucher_type, row_id, legs)


def reverse_closing(ctx: Ctx, voucher_type: str, row_id: str, when: date):
    """The reversal of one closing row's posting, when the document that made the row is cancelled."""
    return ledger.reverse(ctx, ledger.posting_for_voucher(ctx, voucher_type, row_id)["id"], when)


def commit_bill(ctx: Ctx, request: BillRequest, operation_key: str) -> Result:
    plan = plan_bill(ctx, request)
    bill_id = new_id()
    number = next_number(ctx, "BILL", request.bill_date)
    rate_value = Decimal(plan.rate_spelling) if plan.rate_spelling is not None else None
    origin: dict = {}
    if request.maker is not None:
        origin["made_by"] = request.maker
    if request.opening:
        origin.update(opening=True, original_date=request.original_date, old_number=request.old_number)
    corrects = request.corrects["number"] if request.corrects is not None else None
    if request.corrects is not None:
        origin["corrects_bill_id"] = request.corrects["id"]
    said = {"corrects": corrects} if corrects else {}
    ctx.conn.execute(t.purchase_bill.insert().values(
        id=bill_id, company_id=ctx.company_id, number=number, supplier_id=request.supplier_id,
        bill_date=request.bill_date, due_date=request.due_date, reference=request.reference,
        currency=plan.currency, total=plan.total, status="draft", operation_key=operation_key,
        created_at=now(), rate=rate_value, functional_currency=ctx.currency,
        functional_total=plan.functional_total, **origin))
    line_ids = [new_id() for _ in plan.lines]
    for n, (line, lid) in enumerate(zip(plan.lines, line_ids), 1):
        extra: dict = {}
        if line.pick is None:
            account_id = line.account["id"]
        elif line.pick.service:
            account_id = line.pick.service_account_id
        else:
            account_id = ledger.account_by_type(ctx, bill_goods.STOCK_RECEIVED_ROLE)["id"]
        if line.pick is not None:
            pick = line.pick
            extra = dict(item_id=pick.item_id, order_line_id=pick.order_line_id,
                         receipt_line_id=pick.receipt_line_id, quantity=pick.quantity,
                         rate=pick.rate, cleared=line.clearing if request.submit and line.clearing else None)
            extra["dimension_set_id"] = bill_goods.tag_set_for(ctx, pick)
        else:
            extra["dimension_set_id"] = dimensions.set_for(ctx, plan.request.lines[n - 1].dimensions)
        ctx.conn.execute(t.purchase_bill_line.insert().values(
            id=lid, company_id=ctx.company_id, bill_id=bill_id, currency=plan.currency,
            account_id=account_id, amount=line.amount, note=line.note, line_no=n, **extra))
    if request.submit:
        ledger.lock_chain(ctx)
        if request.receipt is not None:
            # The takeover, in the same transaction as the bill: the receipt's open item now points to this
            # bill, with the same amounts and supplier. The bill posts nothing for the amount it takes over;
            # its tax posts on its own with a second open item. The takeover is home-only: a foreign bill
            # was refused in the plan.
            bill_untaxed = plan.untaxed if plan.by_tax else plan.total
            payables.take_over_receipt_item(ctx, item_id=request.receipt["id"],
                                            supplier_id=request.supplier_id, bill_number=number,
                                            total=bill_untaxed)
            amount = sum((item["amount"] for item in plan.by_tax), Decimal(0))
        else:
            amount = plan.total
        if request.receipt is None or plan.by_tax:
            posted = _post_bill(ctx, plan.posting, bill_id=bill_id, number=number, supplier_id=request.supplier_id,
                       bill_date=request.bill_date, due_date=request.due_date, amount=amount,
                       currency=plan.currency, rate=plan.rate, functional_total=plan.functional_total,
                       old_reference=request.old_number if request.opening else None, operation_key=operation_key)
            if not request.opening:
                check_bill_budget(ctx, posted.posting_id, number, operation_key)
        taken = credits.apply_takes(ctx, bill_id, plan.credit_takes)
        res = ctx.conn.execute(t.purchase_bill.update().where(
            t.purchase_bill.c.id == bill_id, t.purchase_bill.c.status == "draft",
            t.purchase_bill.c.total == plan.total).values(status="submitted"))
        if res.rowcount != 1:
            raise Refusal("That bill changed while it was being recorded; nothing was saved.", "conflict")
        if plan.currency == ctx.currency:
            line_balance.settle(ctx, [line.pick.order_line_id for line in plan.lines if line.pick is not None],
                                VOUCHER, bill_id, request.bill_date)
        bill_goods.recompute_orders(
            ctx, [line.pick.order_id for line in plan.lines if line.pick is not None])
        # A takeover keeps its tax lines too; without tax there is nothing to store.
        _store_bill_tax(ctx, plan, bill_id, line_ids)
        outstanding = plan.total - taken
        functional_outstanding = (plan.functional_total or plan.total) - taken
        if request.maker is not None:
            audit(ctx, "make_bill", "purchase_bill", bill_id,
                  detail={"number": number, "total": str(plan.total), "maker": request.maker})
        else:
            audit(ctx, "record_bill", "purchase_bill", bill_id,
                  detail={"number": number, "total": str(plan.total), **said})
    else:
        _store_bill_tax(ctx, plan, bill_id, line_ids)
        outstanding = quantize(Decimal(0), plan.currency)
        functional_outstanding = quantize(Decimal(0), ctx.currency)
        audit(ctx, "save_draft_bill", "purchase_bill", bill_id,
              detail={"number": number, "total": str(plan.total), **said})
    return _bill_result(ctx, number, plan.supplier["name"], plan.total, outstanding, request.due_date,
                        request.submit, plan.currency, plan.rate_spelling, plan.functional_total,
                        functional_outstanding, corrects)


def _stored_owed(ctx: Ctx, bill: dict) -> tuple[Decimal, Decimal]:
    """What a bill still owes as its open payable items hold it, in the bill's currency and in books money: its
    own item, and the goods receipt item it took over, as list_bills reads them."""
    from erpclaw_core.payable_tables import supplier_payable as _payable_table

    rows = ctx.conn.execute(select(_payable_table).where(
        _payable_table.c.company_id == ctx.company_id,
        _payable_table.c.supplier_id == bill["supplier_id"],
        _payable_table.c.status == "open",
        ((_payable_table.c.source_type == VOUCHER) & (_payable_table.c.source_id == bill["id"]))
        | ((_payable_table.c.source_type == payables.DELIVERY)
           & (_payable_table.c.source_number == bill["number"])))).mappings().all()
    owed = sum((to_decimal(r["outstanding"]) for r in rows), Decimal(0))
    functional = sum((to_decimal(r["functional_outstanding"]) for r in rows), Decimal(0))
    return quantize(owed, bill["currency"]), quantize(functional, ctx.currency)


def find_bill_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    supplier = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == row["supplier_id"])).scalar_one_or_none()
    name = supplier or row["supplier_id"]
    submitted = row["status"] != "draft"
    bill_currency = row.get("currency", ctx.currency) or ctx.currency
    home = bill_currency == ctx.currency
    # A submitted bill reads back what is still owed on it now, never its total.
    owed, functional_owed = (_stored_owed(ctx, {**row, "currency": bill_currency}) if submitted else
                             (quantize(Decimal(0), bill_currency), quantize(Decimal(0), ctx.currency)))
    corrects = None
    if row.get("corrects_bill_id") is not None:
        corrects = ctx.conn.execute(select(t.purchase_bill.c.number).where(
            t.purchase_bill.c.company_id == row["company_id"],
            t.purchase_bill.c.id == row["corrects_bill_id"])).scalar_one()
    if home:
        return _bill_result(ctx, row["number"], name, row["total"], owed, row["due_date"], submitted,
                            corrects=corrects)
    rate_spelling = format(to_decimal(row["rate"]), "f") if row.get("rate") is not None else None
    functional_total = row.get("functional_total")
    return _bill_result(ctx, row["number"], name, row["total"], owed, row["due_date"], submitted,
                        bill_currency, rate_spelling, functional_total, functional_owed, corrects)


def preview(ctx: Ctx, inp: RecordBillInput) -> Preview:
    refuse_blank_line_taxes(inp.lines)
    return preview_bill(ctx, _request(ctx, inp))


def read_set(ctx: Ctx, inp: RecordBillInput) -> list[tuple[str, str]]:
    return bill_read_set(ctx, _request(ctx, inp))


def commit(ctx: Ctx, inp: RecordBillInput, key: str) -> Result:
    return commit_bill(ctx, _request(ctx, inp), key)


CONTRACT = WriteContract(NAME, "purchases", "write",
    "Record a supplier bill for services or costs with its due date. Do not ask for confirmation yourself.",
    RecordBillInput, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=find_bill_by_key,
    moves_money=True, policy_class="routine", amounts=("total", "outstanding"), planned=None)


@dataclass
class BillCancelPlan:
    """A submitted bill's cancellation, checked before its card: the original
    posting's mirror and the untouched payable it will close."""
    bill: dict
    supplier: dict
    when: date
    original: dict
    mirror: list
    payable: dict
    accounts: dict
    read_set: list[tuple[str, str]]
    turned: tuple = ()  # the closing rows of this bill that the cancel turns back
    closings: tuple = ()  # the closing amounts the cancel itself makes
    warnings: tuple = ()  # goods that came in lower because this bill claimed a tax the order does not have


def _bill_lines_for_cancel(ctx: Ctx, bill_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.purchase_bill_line).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.bill_id == bill_id)).mappings()]


def live_bill_payments(ctx: Ctx, payable_id: str) -> list[dict]:
    """The allocations to a bill's payable of payments still standing."""
    from erpclaw_core.payable_tables import supplier_payment, supplier_payment_allocation

    return [dict(r) for r in ctx.conn.execute(
        select(supplier_payment_allocation.c.amount,
               supplier_payment.c.number, supplier_payment.c.id.label("payment_id")).join(
            supplier_payment, (supplier_payment.c.company_id == supplier_payment_allocation.c.company_id)
            & (supplier_payment.c.id == supplier_payment_allocation.c.payment_id))
        .where(supplier_payment_allocation.c.company_id == ctx.company_id,
               supplier_payment_allocation.c.payable_id == payable_id,
               supplier_payment.c.status == "posted").order_by(supplier_payment.c.number)).mappings()]


def landed_costs_of_bill(ctx: Ctx, number: str) -> list[str]:
    """The landed costs that spread this bill's freight over stock, through
    stock's read service; none when the stock plugin is off in these books."""
    try:
        return call_service(ctx, "purchases", "stock.landed_costs_of_bill", {"bill": number})["numbers"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return []


def refuse_if_landed(ctx: Ctx, number: str, cannot: str, then: str, **data) -> None:
    """The refusal while a landed cost that is not reversed uses the bill: it names each such landed cost and
    the way out, reversing them first. `cannot` says what the bill cannot do, `then` the step after."""
    landed = landed_costs_of_bill(ctx, number)
    if not landed:
        return
    if len(landed) == 1:
        named, back = f"landed cost {landed[0]}", f"Reverse {landed[0]} first"
    else:
        named, back = f"landed costs {', '.join(landed)}", "Reverse them first"
    raise Refusal(f"{number} is used by {named}, so {cannot}. {back}, then {then}.", "bill_in_landed_cost",
                  next_action="reverse_landed_cost", **data)


def refuse_if_asset(ctx: Ctx, number: str) -> None:
    try:
        held = call_service(ctx, "purchases", "fixed_assets.assets_of_bill", {"bill": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    if held["numbers"]:
        asset = held["numbers"][0]
        way = (f"Reverse the disposal of {asset} and remove it" if asset in held["disposed"]
               else f"Remove {asset}")
        raise Refusal(f"{number} is the cost of asset {asset}, so it cannot be cancelled. "
                      f"{way} first, then cancel the bill.", "bill_is_asset_cost")


def refuse_if_moved(ctx: Ctx, number: str, posting_id: str) -> None:
    """The refusal while a move journal that still stands took a line of the bill to another account: the mirror
    would put the line back on its old account while the moved amount stays on the new one. It names the journal
    and the way out, reversing it first; none when the transactions plugin is off in these books."""
    try:
        moved = call_service(ctx, "purchases", "transactions.move_journals", {"posting_id": posting_id})["journals"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    if moved:
        raise Refusal(f"A line of {number} was moved to another account by journal {', '.join(moved)}. Reverse "
                      f"{moved[0]} first, then cancel {number}.", "moved_by_journal", options=list(moved))


def _more_to_credit(ctx: Ctx, bill: dict) -> bool:
    """Whether another supplier credit can take back more of the bill: a bill in the books' currency,
    whose tax (if any) the Tax app can store, and an item line that its credits have not taken back in
    full. A credit refuses every other bill, so only then may a refusal send the owner to record one."""
    if (bill.get("currency") or ctx.currency) != ctx.currency:
        return False
    if not credits.tax_can_store(ctx, bill):
        return False
    lines = [line for line in submit.bill_lines(ctx, bill["id"]) if line["item_id"] is not None]
    taken = credits._credited_before(ctx, [line["id"] for line in lines])
    return any(to_decimal(line["quantity"]) > taken[line["id"]]["quantity"] for line in lines)


def plan_bill_cancel(ctx: Ctx, bill: dict, when: date, *, lock: bool = False) -> BillCancelPlan:
    """Every refusal a bill cancellation raises, without writing: already
    cancelled, a draft (delete it instead), a future or pre-bill date,
    a bill that took over a goods receipt, a supplier credit, a landed cost
    not reversed that uses it, a line moved by a journal that still stands,
    payments standing, a touched
    payable, or a posting the books refuse to mirror. The takeover check
    runs before the posting lookup, so a taxed takeover bill with its own
    tax posting still refuses here instead of reversing only its tax."""
    if bill["company_id"] != ctx.company_id:
        raise Refusal("That bill belongs to another company.", "bill_unknown")
    if bill["status"] == "cancelled":
        raise Refusal(f"{bill['number']} is already cancelled.", "already_cancelled")
    if bill["status"] == "draft":
        raise Refusal(f"{bill['number']} is a draft, so there is nothing to cancel. "
                      "Delete it with delete_draft_bill.", "is_draft")
    if when > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date")
    supplier = payables.supplier(ctx, bill["supplier_id"])
    from erpclaw_core.payable_tables import supplier_payable as _taken_table

    taken = ctx.conn.execute(select(_taken_table.c.source_id).where(
        _taken_table.c.company_id == ctx.company_id,
        _taken_table.c.source_type == payables.DELIVERY,
        _taken_table.c.source_number == bill["number"])).scalar_one_or_none()
    receipt = None
    if taken is not None:
        try:
            receipt = call_service(ctx, "purchases", "stock.receipt_of_voucher", {"voucher_id": taken})["number"]
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
    if not receipt:
        rows = ctx.conn.execute(select(m.audit_log.c.detail).where(
            m.audit_log.c.company_id == ctx.company_id,
            m.audit_log.c.action == "take_over_payable")).scalars().all()
        for detail in rows:
            try:
                data = json.loads(detail) if detail else {}
            except ValueError:
                continue
            if not isinstance(data, dict) or data.get("number") != bill["number"]:
                continue
            saved_number = data.get("receipt")
            if isinstance(saved_number, str) and saved_number.strip():
                receipt = saved_number
                break
    if receipt:
        raise Refusal(f"{bill['number']} took over goods receipt {receipt}, "
                      "so it has no posting of its own to cancel.", "took_over_receipt")
    if taken is not None:
        raise Refusal(f"{bill['number']} took over a goods receipt, so it cannot be cancelled.", "took_over_receipt")
    credited = credits.credits_on_bill(ctx, bill)
    if credited:
        word = "credit" if len(credited) == 1 else "credits"
        text = f"{bill['number']} has supplier {word} {', '.join(credited)}; it cannot be cancelled in ERPClaw yet."
        if _more_to_credit(ctx, bill):
            text += " To take back more of it, record another supplier credit for its item lines."
        raise Refusal(text, "bill_has_credit")
    refuse_if_landed(ctx, bill["number"], "it cannot be cancelled", "cancel the bill")
    refuse_if_asset(ctx, bill["number"])
    original = ledger.posting_for_voucher(ctx, VOUCHER, bill["id"])
    refuse_if_moved(ctx, bill["number"], original["id"])
    mirror = ledger.check_reverse(ctx, original["id"], when)
    period = dict(ledger.open_period(ctx, when))
    from erpclaw_core.payable_tables import supplier_payable as _payable_table

    payable_row = ctx.conn.execute(select(_payable_table).where(
        _payable_table.c.company_id == ctx.company_id,
        _payable_table.c.source_type == VOUCHER,
        _payable_table.c.source_id == bill["id"])).mappings().first()
    if payable_row is not None:
        live = live_bill_payments(ctx, dict(payable_row)["id"])
        if live:
            ccy = dict(payable_row).get("currency") or ctx.currency
            names = ", ".join(f"{a['number']} ({fmt(a['amount'], ccy)})" for a in live)
            first = live[0]["number"]
            raise Refusal(f"{bill['number']} has payments applied: {names}. Reverse those first "
                          f"(\"reverse {first}\"), then cancel the bill.", "has_payments")
    payable = payables.check_close_item(ctx, VOUCHER, bill["id"], lock=lock)
    rows: set[tuple[str, str]] = {
        ("company", ctx.company_id), ("party", supplier["id"]),
        ("purchase_bill", bill["id"]),
        ("posting", original["id"]),
        ("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"]),
        ("supplier_payable", payable["id"])}
    own_lines = _bill_lines_for_cancel(ctx, bill["id"])
    rows.update(("purchase_bill_line", ln["id"]) for ln in own_lines)
    turned = tuple(line_balance.standing_rows(ctx, VOUCHER, bill["id"]))
    line_balance.check_back(ctx, turned, when, rows)
    closings: tuple = ()
    if (bill.get("currency") or ctx.currency) == ctx.currency:
        after = line_balance.after_cancel(ctx, VOUCHER, bill["id"], [ln["order_line_id"] for ln in own_lines],
                                          bill_lines=own_lines)
        closings = tuple(line_balance.planned(ctx, when, after, rows))
    rows.update(("purchase_order", order_id)
                for order_id in bill_goods.order_ids_of_bill(ctx, bill["id"]))
    rows.update(("ledger_entry", key) for key in ctx.conn.execute(select(m.ledger_entry.c.id).where(
        m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == original["id"])).scalars())
    accounts: dict[str, dict] = {}
    for line in mirror:
        row = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.id == line.account_id)).mappings().first()
        if row is None:
            raise Refusal(f"I can't find an account called '{line.account_id}'.", "account_unknown")
        accounts[line.account_id] = dict(row)
        rows.add(("account", line.account_id))
    from . import receipt_value

    return BillCancelPlan(bill, supplier, when, original, mirror, payable, accounts, sorted(rows), turned,
                          closings, tuple(receipt_value.cancel_words(ctx, bill["id"], own_lines)))


def _cancel_result(ctx: Ctx, bill: dict) -> Result:
    """A cancellation's result from the stored rows: the commit and the read-back say the same."""
    sh = Shown(ctx.currency)
    bill_currency = bill.get("currency") or ctx.currency
    home = bill_currency == ctx.currency
    if home:
        total = f"{sh.amount(bill['total'], 'total', bill['number'])} {ctx.currency}"
    else:
        functional = bill.get("functional_total") or bill["total"]
        total = (f"{fmt(bill['total'], bill_currency)} {bill_currency} = "
                 f"{sh.amount(functional, 'total', bill['number'])} {ctx.currency}")
    rev = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id,
        m.posting.c.voucher_type == VOUCHER + ":reversal",
        m.posting.c.voucher_id == bill["id"])).mappings().first()
    when = f", reversed on {dict(rev)['posting_date']:%d %b %Y}" if rev is not None else ""
    return Result(f"Cancelled {bill['number']} ({total}){when}; the original entries are kept.",
                  {"number": bill["number"]}, [total], sh.amounts)


def commit_bill_cancel(ctx: Ctx, bill_id: str, when: date, operation_key: str) -> Result:
    """The reversal first, so the database can check it, then the payable
    closed, then the bill cancelled. The caller holds no lock; this takes the
    chain head first, then the bill row, then the payable row through the
    close."""
    ledger.lock_chain(ctx)
    row = ctx.conn.execute(ledger.for_update(ctx, select(t.purchase_bill).where(
        t.purchase_bill.c.company_id == ctx.company_id,
        t.purchase_bill.c.id == bill_id))).mappings().first()
    if row is None:
        raise Refusal("That bill does not exist in this company.", "bill_unknown")
    plan = plan_bill_cancel(ctx, dict(row), when, lock=True)
    ledger.reverse(ctx, plan.original["id"], plan.when)
    payables.close_item(ctx, VOUCHER, plan.bill["id"])
    res = ctx.conn.execute(t.purchase_bill.update().where(
        t.purchase_bill.c.id == plan.bill["id"],
        t.purchase_bill.c.status == "submitted").values(
        status="cancelled", cancel_operation_key=operation_key))
    if res.rowcount != 1:
        raise Refusal("That bill changed while it was being cancelled; nothing was saved.", "conflict")
    # After the mirror: the opposite rows of the bill's closing amounts, then the closing amount of the cancel.
    line_balance.turn_back(ctx, VOUCHER, plan.bill["id"], plan.when)
    if (plan.bill.get("currency") or ctx.currency) == ctx.currency:
        line_balance.settle(ctx, [ln["order_line_id"] for ln in _bill_lines_for_cancel(ctx, plan.bill["id"])],
                            VOUCHER + ":reversal", plan.bill["id"], plan.when)
    bill_goods.recompute_orders(ctx, bill_goods.order_ids_of_bill(ctx, plan.bill["id"]))
    audit(ctx, "cancel_bill", "purchase_bill", plan.bill["id"],
          detail={"number": plan.bill["number"]})
    stored = dict(ctx.conn.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.id == plan.bill["id"])).mappings().one())
    return _cancel_result(ctx, stored)


def find_bill_cancel_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.cancel_operation_key == key)).mappings().first()
    if row is None:
        return None
    return _cancel_result(ctx, dict(row))
