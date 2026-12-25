"""Spread a freight charge over goods receipts: into the stock value where the goods are now, the rest to cost of goods.

One card names one to ten receipts, the freight charge and the bill that
carries it. Each receipt line takes its share of the charge by value,
quantity or equally. The stock entries are read again (`replay.find_goods`)
to find each unit of the line: in any warehouse, in a product made of it, or
gone. The share of the held units raises the stock value through the
value-only entry, against the entry that brought them to each place, split
over the places by running totals so no cent is lost; the share of the units
that left goes to cost of goods. The freight account is credited with the
whole charge, so nothing of it stays there. A receipt line takes any number
of freights; a bill gives at most what it posted on its freight account in
the books currency, less its live freights. A `GR` number resolves through
stock's own goods-receipt read; a purchase receipt number through the
document numbers over the receipt entries' own pairs. The bill comes only
through the purchases plugin's declared bill-lines service. A read service
gives the purchases plugin the landed costs that name a bill, so it can
refuse to cancel one.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import integration, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import (ApprovalNeeds, Contract, Input, Preview, Result, Service, ServiceModel,
                                     Shown, WriteContract)
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.document_numbers import numbers_for
from erpclaw_core.money import MoneyError, fmt, fmt_qty, share_of, to_amount, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from . import service as s
from . import tables as t
from .goods_receipts import GoodsReceiptsIn, goods_receipts
from .replay import Place, find_goods, fraction_to_money, fraction_to_qty
from .service import add_value, money_text, preview_add_value
from .traces import document_numbers

NAME = "add_landed_cost"
LIST_NAME = "list_landed_costs"
VOUCHER = "stock_landed_cost"
BILL_SERVICE = "purchases.bill_expense_lines"
PURCHASE_RECEIPT = "purchase_receipt"
NOTHING_POSTS = "Nothing posts: the goods are all sold, and the bill is booked on cost of goods already."
ZERO = Decimal(0)


class AddLandedCost(Input):
    receipts: list[str] = Field(min_length=1, max_length=10, description=(
        "The goods receipt numbers to spread the charge over, e.g. GR-2026-00001."))
    charge: str = Field(min_length=1, max_length=40, description=(
        "The freight charge to spread, as exact decimal text, e.g. 60.00."))
    bill: str = Field(min_length=1, max_length=30, description=(
        "The freight bill's number as the owner named it, e.g. BILL-2026-00001."))
    split: Literal["by_value", "by_qty", "equal"] = Field(default="by_value", description=(
        "How each receipt line takes its share: by line value, by received quantity, or equally."))
    date: dt.date | None = Field(default=None, description="The voucher date; left out, today.")


class ListLandedCosts(Input):
    receipt: str | None = Field(default=None, max_length=30, description=(
        "Only the lines that spread over this receipt number."))
    voucher: str | None = Field(default=None, max_length=30, description=(
        "Only the lines of this landed-cost voucher number."))


@dataclass
class ReceiptLine:
    """One receipt line in the card's order: its entry, item, warehouse and figures."""

    ordinal: int
    receipt: str
    entry: dict
    item: dict
    warehouse: dict
    received: Decimal
    base: Decimal
    on_hand: Decimal = ZERO
    share: Decimal = ZERO
    on_hand_share: Decimal = ZERO
    sold_share: Decimal = ZERO
    places: list[tuple[Place, Decimal]] = field(default_factory=list)  # where the held units are, and their part


@dataclass
class Receipt:
    number: str
    posting_date: dt.date
    lines: list[ReceiptLine] = field(default_factory=list)


@dataclass
class LandedPlan:
    when: dt.date
    charge: Decimal
    bill_number: str
    expense: dict
    split: str
    lines: list[ReceiptLine]
    to_stock: Decimal
    to_cost: Decimal
    posting: list
    accounts: dict[str, dict]
    period: dict
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]
    stock_accounts: set[str] = field(default_factory=set)  # the inventory accounts the value entries debit


def _purchase_receipt_groups(ctx: Ctx) -> dict[str, list[dict]]:
    """Each purchase receipt's stock entries, by receipt id, in line order."""
    rows = ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.voucher_type == PURCHASE_RECEIPT,
        t.entry.c.direction == "in", t.entry.c.against_entry_id.is_(None),
        t.entry.c.reverses_entry_id.is_(None)).order_by(
        t.entry.c.voucher_id, t.entry.c.line_no, t.entry.c.seq)).mappings()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["voucher_id"], []).append(dict(row))
    return grouped


def _purchase_receipt_numbers(ctx: Ctx, grouped: dict[str, list[dict]]) -> dict[str, str]:
    """Each purchase receipt id's document number, through the declared lookups."""
    if not grouped:
        return {}
    pairs = {(PURCHASE_RECEIPT, voucher_id) for voucher_id in grouped}
    found = numbers_for(ctx, "stock", pairs)
    return {number: voucher_id for (kind, voucher_id), number in found.items()
            if kind == PURCHASE_RECEIPT}


def _receipt_choices(ctx: Ctx) -> list[str]:
    """The newest receipt numbers, for the question when a number fits nothing."""
    seen = ctx.conn.execute(select(t.goods_received.c.number).join(
        t.voucher, t.voucher.c.id == t.goods_received.c.voucher_id).where(
        t.goods_received.c.company_id == ctx.company_id).order_by(
        t.voucher.c.created_at.desc(), t.goods_received.c.number.desc()).limit(10)).scalars().all()
    labels = list(seen)
    for number in sorted(_purchase_receipt_numbers(ctx, _purchase_receipt_groups(ctx)), reverse=True):
        if number not in labels:
            labels.append(number)
    return labels[:10]


def _entry_of(ctx: Ctx, entry_id: str) -> dict:
    return dict(ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.id == entry_id)).mappings().one())


def _goods_receipt(ctx: Ctx, said: str) -> Receipt | None:
    """The `GR` receipt the number names, or None when it names none."""
    try:
        out = goods_receipts(ctx, GoodsReceiptsIn(number=said))
    except Refusal as exc:
        if exc.code == "receipt_unknown":
            return None
        raise
    header = out["receipts"][0]
    if header["reversed"]:
        raise Refusal(f"{header['number']} has been reversed, so no landed cost spreads over it.",
                      "receipt_reversed", receipt=header["number"])
    receipt = Receipt(number=header["number"],
                      posting_date=dt.date.fromisoformat(header["posting_date"]))
    for position, row in enumerate(header["lines"], 1):
        entry = _entry_of(ctx, row["entry"])
        receipt.lines.append(ReceiptLine(
            ordinal=row["line"], receipt=receipt.number, entry=entry,
            item=s.company_item(ctx, entry["item_id"]), warehouse=s.warehouse(ctx, entry["warehouse_id"]),
            received=entry["qty"], base=entry["value"]))
    if not receipt.lines:
        raise Refusal(f"{receipt.number} holds no receipt lines.", "receipt_unknown", receipt=receipt.number)
    return receipt


def _purchase_receipt(ctx: Ctx, said: str, grouped: dict[str, list[dict]],
                      numbers: dict[str, str]) -> Receipt | None:
    """The purchase receipt the number names, or None when it names none."""
    voucher_id = numbers.get(said)
    if voucher_id is None:
        return None
    entries = grouped[voucher_id]
    mirrored = ctx.conn.execute(select(t.entry.c.id).where(
        t.entry.c.reverses_entry_id.in_([e["id"] for e in entries]))).first()
    if mirrored is not None:
        raise Refusal(f"{said} has been reversed, so no landed cost spreads over it.",
                      "receipt_reversed", receipt=said)
    receipt = Receipt(number=said, posting_date=max(e["posting_date"] for e in entries))
    for entry in entries:
        receipt.lines.append(ReceiptLine(
            ordinal=entry["line_no"], receipt=receipt.number, entry=entry,
            item=s.company_item(ctx, entry["item_id"]), warehouse=s.warehouse(ctx, entry["warehouse_id"]),
            received=entry["qty"], base=entry["value"]))
    return receipt


def _resolve_receipts(ctx: Ctx, said: list[str]) -> list[Receipt]:
    """Each named receipt in the order named, a repeated number once."""
    grouped = _purchase_receipt_groups(ctx)
    numbers = _purchase_receipt_numbers(ctx, grouped)
    receipts = []
    for raw in dict.fromkeys(s.strip() for s in said):
        found = _goods_receipt(ctx, raw) if raw else None
        if found is None and raw:
            found = _purchase_receipt(ctx, raw, grouped, numbers)
        if found is None:
            labels = _receipt_choices(ctx)
            if not labels:
                raise Refusal(f"I can't find receipt '{raw}': the books hold no receipts.",
                              "receipt_unknown", receipt=raw)
            raise Refusal(f"I can't find receipt '{raw}'. The newest receipts are: "
                          f"{'; '.join(labels)}. Which one?", "receipt_unknown", options=labels,
                          field="receipts", choices=[{"label": name, "ref": name} for name in labels])
        receipts.append(found)
    return receipts


def _check_method(ctx: Ctx, entry: dict) -> dict:
    """The entry's stock row, when its item takes a value entry."""
    row = ctx.conn.execute(select(t.stock_item).where(
        t.stock_item.c.company_id == ctx.company_id,
        t.stock_item.c.item_id == entry["item_id"])).mappings().first()
    method = row["method"] if row is not None else ""
    if method not in ("fifo", "moving_average"):
        item = s.company_item(ctx, entry["item_id"])
        raise Refusal(f"{item['name']} is not valued by FIFO or moving average, "
                      "so no landed cost spreads over it.", "cost_method_unsupported",
                      item=item["name"], method=method)
    return dict(row)


def _parse_charge(ctx: Ctx, raw: object) -> Decimal:
    """The charge as an amount above zero, or the refusal naming it."""
    try:
        charge = to_amount(raw, ctx.currency)
    except MoneyError:
        raise Refusal(f"The charge {raw!r} is not an amount.", "bad_amount", value=raw) from None
    if charge <= 0:
        raise Refusal(f"The charge {raw!r} must be more than zero.", "bad_amount", value=raw)
    return charge


def _read_bill(ctx: Ctx, said: str) -> dict:
    """The bill through the purchases plugin's declared bill-lines service."""
    try:
        return call_service(ctx, "stock", BILL_SERVICE, {"bill": said})
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            raise Refusal("The purchases records are switched off, so the bill cannot be read.",
                          "bill_unknown", bill=said) from None
        raise


def _live_freights(ctx: Ctx, bill_number: str) -> list[dict]:
    """The landed costs that name the bill and are not undone, in number order: number, account and charge."""
    lc = t.landed_cost
    return [dict(row) for row in ctx.conn.execute(select(lc.c.id, lc.c.number, lc.c.expense_account_id,
                                                         lc.c.charge).where(
        lc.c.company_id == ctx.company_id, lc.c.bill_number == bill_number,
        ~_reversed(lc.c.id)).order_by(lc.c.number)).mappings()]


def _expense_account(ctx: Ctx, bill: dict, charge: Decimal, live: list[dict]) -> dict:
    """The bill's one expense account whose rest covers the charge: what the bill posted on it in the books
    currency, less the live freights of the bill on it."""
    if bill["state"] != "submitted":
        raise Refusal(f"{bill['number']} is {bill['state']}, so no landed cost spreads over it.",
                      "bill_not_submitted", bill=bill["number"], state=bill["state"])
    totals: dict[str, Decimal] = {}
    names: dict[str, tuple[str, str]] = {}
    for row in bill["lines"]:
        posted = row.get("books_amount")
        totals[row["account"]] = totals.get(row["account"], ZERO) + to_decimal(
            posted if posted is not None else row["amount"])
        names[row["account"]] = (row["number"], row["name"])
    used: dict[str, Decimal] = {}
    users: dict[str, list[str]] = {}
    for row in live:
        used[row["expense_account_id"]] = used.get(row["expense_account_id"], ZERO) + row["charge"]
        users.setdefault(row["expense_account_id"], []).append(row["number"])
    rest = {account: total - used.get(account, ZERO) for account, total in totals.items()}
    covering = [account for account in totals if rest[account] >= charge]
    shown = fmt(charge, ctx.currency)
    if len(covering) == 1:
        number, name = names[covering[0]]
        return {"id": covering[0], "number": number, "name": name, "posted": totals[covering[0]],
                "rest": rest[covering[0]]}
    if covering:
        options = [f"{names[account][0]} {names[account][1]}" for account in
                   sorted(covering, key=lambda account: names[account])]
        raise Refusal(f"More than one expense account of {bill['number']} covers the charge "
                      f"{shown}: {'; '.join(options)}. Which one?", "account_ambiguous",
                      options=options, field="bill",
                      choices=[{"label": label, "ref": label.split(" ", 1)[0]} for label in options])
    if not totals:
        raise Refusal(f"{bill['number']} holds no expense line, so the charge of {shown} "
                      f"{ctx.currency} is not on it.", "charge_not_on_bill", bill=bill["number"])
    taken = [account for account in totals if totals[account] >= charge and used.get(account)]
    if taken:
        account = max(taken, key=lambda key: (rest[key], names[key]))
        posted, left, numbers = totals[account], rest[account], users[account]
        verb = "uses" if len(numbers) == 1 else "use"
        if left > 0:
            text = (f"{bill['number']} has {fmt(posted, ctx.currency)} of freight, and {', '.join(numbers)} "
                    f"already {verb} {fmt(posted - left, ctx.currency)} of it. {fmt(left, ctx.currency)} is left.")
        else:
            text = (f"{bill['number']} has {fmt(posted, ctx.currency)} of freight, and {', '.join(numbers)} "
                    f"already {verb} all of it.")
        raise Refusal(text, "bill_freight_used", bill=bill["number"], freight=money_text(posted, ctx.currency),
                      used=money_text(posted - left, ctx.currency), left=money_text(max(left, ZERO), ctx.currency),
                      landed_costs=numbers)
    most = max(totals.values())
    raise Refusal(f"No expense account of {bill['number']} covers the charge of {shown} "
                  f"{ctx.currency} (the most one holds is {fmt(most, ctx.currency)} {ctx.currency}).",
                  "charge_not_on_bill", bill=bill["number"])


def _reversed(landed_cost_id):
    """The landed cost has a reversal row: its lines no longer hold their receipt lines."""
    return select(t.landed_cost_reversal.c.id).where(
        t.landed_cost_reversal.c.landed_cost_id == landed_cost_id).exists()


def _round_of(ctx: Ctx, receipt_entry_id: str) -> int:
    """How many landed costs already covered the receipt entry, live or undone: the round its next line takes."""
    line = t.landed_cost_line
    return len(ctx.conn.execute(select(line.c.id).where(
        line.c.company_id == ctx.company_id, line.c.receipt_entry_id == receipt_entry_id)).all())


def _split_bases(lines: list[ReceiptLine], split: str) -> list[Decimal]:
    if split == "by_qty":
        return [row.received for row in lines]
    if split == "equal":
        return [Decimal(1) for _ in lines]
    return [row.base for row in lines]


def _spread_line(ctx: Ctx, row: ReceiptLine, places: list[Place], held: Fraction) -> None:
    """The line's held share, and its parts over the places by running totals, so no cent is lost."""
    row.on_hand = fraction_to_qty(held)
    row.on_hand_share = fraction_to_money(Fraction(row.share) * held / Fraction(row.received), ctx.currency)
    row.sold_share = row.share - row.on_hand_share
    row.places = []
    done, taken = Fraction(0), ZERO
    for place in places:
        done += place.qty
        part = fraction_to_money(Fraction(row.on_hand_share) * min(done, held) / held, ctx.currency) - taken
        taken += part
        row.places.append((place, part))


def _net_lines(lines: list[ledger.Line]) -> list[ledger.Line]:
    """One line for each account, in the order the accounts first came: a debit and a credit on one account
    become their difference, and a difference of zero gives no line."""
    net: dict[str, Decimal] = {}
    for line in lines:
        net[line.account_id] = net.get(line.account_id, ZERO) + line.debit - line.credit
    return [ledger.Line(account, debit=value) if value > 0 else ledger.Line(account, credit=-value)
            for account, value in net.items() if value != 0]


def _plan_key(inp: AddLandedCost) -> str:
    return json.dumps(inp.model_dump(mode="json"), sort_keys=True)


def plan_landed_cost(ctx: Ctx, inp: AddLandedCost) -> LandedPlan:
    """Check, resolve and split the whole voucher without writing or taking a number. The plan of one request
    is kept, so the commit uses the plan its preview made (after the approval locked the card's rows) and reads
    the stock entries once."""
    kept = ctx.extra.setdefault("landed_cost_plans", {})
    key = _plan_key(inp)
    if key in kept:
        return kept[key]
    receipts = _resolve_receipts(ctx, inp.receipts)
    lines = [row for receipt in receipts for row in receipt.lines]
    stock_rows = {row.entry["item_id"]: _check_method(ctx, row.entry) for row in lines}
    charge = _parse_charge(ctx, inp.charge)
    bill = _read_bill(ctx, inp.bill)
    live = _live_freights(ctx, bill["number"])
    expense = _expense_account(ctx, bill, charge, live)
    when = inp.date or ctx.today
    latest = max(receipt.posting_date for receipt in receipts)
    if when < latest:
        raise Refusal(f"The voucher date {when.isoformat()} is before the latest receipt "
                      f"{latest.isoformat()}.", "landed_cost_before_receipt",
                      date=when.isoformat(), latest=latest.isoformat())
    period = dict(ledger.open_period(ctx, when))
    known: dict[str, tuple[str, int]] = {}
    for row in lines:
        known[row.entry["id"]] = (row.receipt, row.ordinal)
    bases = _split_bases(lines, inp.split)
    whole, done, taken = sum(bases, ZERO), ZERO, ZERO
    for row, base in zip(lines, bases):
        done += base
        row.share = share_of(charge, done, whole, taken, ctx.currency)
        taken += row.share
    found = find_goods(ctx, [row.entry for row in lines])
    for row in lines:
        goods = found[row.entry["id"]]
        _spread_line(ctx, row, goods.places, goods.held)
    to_stock = sum((row.on_hand_share for row in lines), ZERO)
    to_cost = charge - to_stock
    cost_account = s.role_account(ctx, "cost_of_goods_sold")
    warehouses = {row.warehouse["id"]: row.warehouse for row in lines}
    for row in lines:
        for place, _ in row.places:
            if place.warehouse_id not in warehouses:
                warehouses[place.warehouse_id] = s.warehouse(ctx, place.warehouse_id)
    accounts = {row["id"]: row for row in (
        s._inventory_account_row(ctx, wh["account_id"], wh["name"]) for wh in warehouses.values())}
    for account_id in (expense["id"], cost_account):
        named = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().one()
        accounts[account_id] = dict(named)
    valued = [{"entry": place.arrival, "value": money_text(part, ctx.currency)}
              for row in lines for place, part in row.places if part > 0]
    posting: list[ledger.Line] = []
    stock_accounts: set[str] = set()
    if valued:
        out = preview_add_value(ctx, when, valued, arrival=True)
        stock_accounts = {found_line["account"] for found_line in out["ledger_lines"]}
        for found_line in out["ledger_lines"]:
            posting.append(ledger.Line(found_line["account"], debit=to_decimal(found_line["debit"]),
                                       credit=to_decimal(found_line["credit"])))
    if to_cost > 0:
        posting.append(ledger.Line(cost_account, debit=to_cost))
    posting.append(ledger.Line(expense["id"], credit=charge))
    posting = _net_lines(posting)
    if posting:
        ledger.check_post(ctx, when, VOUCHER, None, posting)
    rows = {("company", ctx.company_id), ("fiscal_year", period["fiscal_year_id"]),
            ("fiscal_period", period["id"])}
    items = {row.item["id"] for row in lines} | {place.item_id for row in lines for place, _ in row.places}
    rows |= {("item", item_id) for item_id in items}
    rows |= {("stock_item", stock_rows[row.entry["item_id"]]["id"]) for row in lines}
    for item_id in items - set(stock_rows):
        rows.add(("stock_item", s.stock_item(ctx, item_id)["id"]))
    rows |= {("stock_warehouse", key) for key in warehouses}
    rows |= {("account", key) for key in accounts}
    pairs = {(row.entry["item_id"], row.warehouse["id"]) for row in lines}
    pairs |= {(place.item_id, place.warehouse_id) for row in lines for place, _ in row.places}
    for item_id, warehouse_id in pairs:
        heads = s.stock_heads(ctx, item_id, warehouse_id)
        if heads:
            rows.add(("stock_head", heads[0]["id"]))
    rows |= {("stock_ledger_entry", key) for key in known}
    rows |= {("stock_ledger_entry", place.arrival) for row in lines for place, _ in row.places}
    rows |= {("stock_landed_cost", freight["id"]) for freight in live}
    for key in ctx.conn.execute(select(t.landed_cost_line.c.id).where(
            t.landed_cost_line.c.company_id == ctx.company_id,
            t.landed_cost_line.c.receipt_entry_id.in_(list(known)))).scalars():
        rows.add(("stock_landed_cost_line", key))
    mode, external = integration.system_of_record(ctx, "accounting")
    codes: dict[str, str] = {}
    if mode == "external" and posting:
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids))).scalars())
    plan = LandedPlan(when, charge, bill["number"], expense, inp.split, lines, to_stock, to_cost,
                      posting, accounts, period, sorted(rows), mode, external, codes, stock_accounts)
    kept[key] = plan
    return plan


def _place_label(ctx: Ctx, row: ReceiptLine, place: Place, names: dict) -> str:
    """A place by its warehouse, and by its item when the goods are in a product."""
    if place.warehouse_id not in names:
        names[place.warehouse_id] = s.warehouse(ctx, place.warehouse_id)["name"]
    where = names[place.warehouse_id]
    if place.item_id != row.entry["item_id"]:
        return f"{s.company_item(ctx, place.item_id)['name']} in {where}"
    return where


def preview_landed_cost(ctx: Ctx, inp: AddLandedCost) -> Preview:
    plan = plan_landed_cost(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Add landed cost")
    sh.line("Date", f"{plan.when.day} {plan.when:%b %Y}")
    sh.line("Bill", f"{plan.bill_number} ({plan.expense['number']} {plan.expense['name']})")
    names: dict[str, str] = {}
    for row in plan.lines:
        received, on_hand = sh.quantity(fmt_qty(row.received)), sh.quantity(fmt_qty(row.on_hand))
        share, to_stock, to_cost = sh.amount(row.share), sh.amount(row.on_hand_share), sh.amount(row.sold_share)
        sh.line(f"{row.item['name']} ({row.receipt} line {row.ordinal})",
                f"{received} received, {on_hand} on hand; share {share}; "
                f"{to_stock} to stock, {to_cost} to cost of goods")
        shown: dict[str, list] = {}  # each place by its warehouse (and product): the units held, their part
        for place, part in row.places:
            got = shown.setdefault(_place_label(ctx, row, place, names), [Fraction(0), ZERO])
            got[0] += place.qty
            got[1] += part
        own = list(shown) == [row.warehouse["name"]]
        if shown and not own:
            for label, (held, part) in shown.items():
                sh.line(label, f"{sh.quantity(fmt_qty(fraction_to_qty(held)))}: {sh.amount(part)}")
    sh.line("To stock", f"{sh.amount(plan.to_stock)} {ctx.currency}")
    sh.line("To cost of goods", f"{sh.amount(plan.to_cost)} {ctx.currency}")
    if not plan.posting:
        sh.book(NOTHING_POSTS)
    else:
        sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
                f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
        for posting_line in plan.posting:
            account = plan.accounts[posting_line.account_id]
            side, value = (("debit", posting_line.debit) if posting_line.debit
                           else ("credit", posting_line.credit))
            mapped = f" (external account {plan.codes[posting_line.account_id]})" \
                if plan.mode == "external" else ""
            sh.book(f"{account['number']} {account['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.charge))


def landed_cost_read_set(ctx: Ctx, inp: AddLandedCost) -> list[tuple[str, str]]:
    return plan_landed_cost(ctx, inp).read_set


def commit_landed_cost(ctx: Ctx, inp: AddLandedCost, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_landed_cost(ctx, inp)
    voucher_id = new_id()
    if plan.posting:
        ledger.check_post(ctx, plan.when, VOUCHER, voucher_id, plan.posting)
    number = next_number(ctx, "LC", plan.when)
    ctx.conn.execute(t.landed_cost.insert().values(
        id=voucher_id, company_id=ctx.company_id, number=number, posting_date=plan.when,
        currency=ctx.currency, charge=plan.charge, bill_number=plan.bill_number,
        expense_account_id=plan.expense["id"], split=plan.split, operation_key=key,
        created_by=ctx.actor, created_at=now()))
    for position, row in enumerate(plan.lines, 1):
        ctx.conn.execute(t.landed_cost_line.insert().values(
            id=new_id(), company_id=ctx.company_id, landed_cost_id=voucher_id, line_no=position,
            receipt_entry_id=row.entry["id"], item_id=row.entry["item_id"],
            warehouse_id=row.entry["warehouse_id"], currency=ctx.currency,
            received_qty=s.qty_text(row.received), on_hand_qty=s.qty_text(row.on_hand),
            share=row.share, on_hand_share=row.on_hand_share, sold_share=row.sold_share,
            round=_round_of(ctx, row.entry["id"])))
    valued = [{"entry": place.arrival, "value": money_text(part, ctx.currency)}
              for row in plan.lines for place, part in row.places if part > 0]
    other: dict[str, Decimal] = {}
    for line in plan.posting:
        if line.account_id not in plan.stock_accounts:
            other[line.account_id] = other.get(line.account_id, ZERO) + line.debit - line.credit
    if valued:
        add_value(ctx, VOUCHER, voucher_id, plan.when, valued, arrival=True, other_net=other)
    elif plan.posting:
        s.contribute(ctx, ("voucher", VOUCHER, voucher_id), other)
    if plan.posting:
        ledger.post(ctx, plan.when, VOUCHER, voucher_id, plan.posting, operation_key=key)
    s.forget_freighted_items(ctx)
    ctx.extra.pop("landed_cost_plans", None)
    sh = Shown(ctx.currency)
    charge = sh.amount(plan.charge, "charge", number)
    to_stock = sh.amount(plan.to_stock, "to_stock", number)
    to_cost = sh.amount(plan.to_cost, "to_cost_of_goods", number)
    text = (f"Spread {charge} {ctx.currency} of freight as {number}: {to_stock} {ctx.currency} "
            f"to stock, {to_cost} {ctx.currency} to cost of goods.")
    if not plan.posting:
        text += f" {NOTHING_POSTS}"
    return Result(text, {"voucher_type": VOUCHER, "voucher_id": voucher_id, "number": number,
                         "posting_date": plan.when.isoformat()},
                  [charge, to_stock, to_cost], sh.amounts)


def _landed_rows(ctx: Ctx) -> list[dict]:
    """Every landed-cost line with its voucher number, in voucher and line order."""
    rows = ctx.conn.execute(select(
        t.landed_cost.c.number.label("voucher"), t.landed_cost_line.c.line_no,
        t.landed_cost_line.c.receipt_entry_id, t.landed_cost_line.c.share,
        t.landed_cost_line.c.on_hand_share, t.landed_cost_line.c.sold_share,
        t.landed_cost_reversal.c.posting_date.label("reversed_on")).join(
        t.landed_cost, t.landed_cost.c.id == t.landed_cost_line.c.landed_cost_id).outerjoin(
        t.landed_cost_reversal, t.landed_cost_reversal.c.landed_cost_id == t.landed_cost.c.id).where(
        t.landed_cost_line.c.company_id == ctx.company_id).order_by(
        t.landed_cost.c.number, t.landed_cost_line.c.line_no)).mappings()
    return [dict(row) for row in rows]


def _sold_share_in_freight(ctx: Ctx) -> set[str]:
    """The numbers of the landed costs added before the sold share went to cost of goods: their posting credits
    the freight account with the part that went to stock only, so their sold share stayed in freight."""
    lc, line = t.landed_cost, t.landed_cost_line
    old = set()
    rows = ctx.conn.execute(select(lc.c.id, lc.c.number, lc.c.charge, lc.c.expense_account_id).where(
        lc.c.company_id == ctx.company_id)).mappings().all()
    for row in rows:
        sold = sum((value for value in ctx.conn.execute(select(line.c.sold_share).where(
            line.c.landed_cost_id == row["id"])).scalars()), ZERO)
        if sold == 0:
            continue
        kind = ctx.conn.execute(select(m.account.c.account_type).where(
            m.account.c.id == row["expense_account_id"])).scalar_one()
        if kind == "cost_of_goods_sold":
            continue
        posting = ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
            m.posting.c.voucher_id == row["id"], m.posting.c.reverses_posting_id.is_(None))).scalar()
        credit = ZERO if posting is None else sum((value for value in ctx.conn.execute(
            select(m.ledger_entry.c.credit).where(m.ledger_entry.c.posting_id == posting,
                                                  m.ledger_entry.c.account_id == row["expense_account_id"])
        ).scalars()), ZERO)
        if credit < row["charge"]:
            old.add(row["number"])
    return old


def run_list_landed_costs(ctx: Ctx, inp: ListLandedCosts) -> Result:
    rows = _landed_rows(ctx)
    if not rows:
        return Result("No landed costs.", {"count": 0})
    entries = {row["id"]: dict(row) for row in ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id,
        t.entry.c.id.in_([row["receipt_entry_id"] for row in rows]))).mappings()}
    pairs = [(entry["voucher_type"], entry["voucher_id"]) for entry in entries.values()]
    numbers = document_numbers(ctx, pairs)
    kept = []
    for row in rows:
        entry = entries[row["receipt_entry_id"]]
        receipt = numbers[(entry["voucher_type"], entry["voucher_id"])]
        if inp.voucher is not None and row["voucher"].strip().casefold() != inp.voucher.strip().casefold():
            continue
        if inp.receipt is not None and receipt.strip().casefold() != inp.receipt.strip().casefold():
            continue
        kept.append((row, f"{row['voucher']} | {receipt} line {entry['line_no']}"))
    if not kept:
        return Result("No landed costs.", {"count": 0})
    sh = Shown(ctx.currency)
    lines = []
    old = _sold_share_in_freight(ctx)
    for row, of in kept:
        share = sh.amount(row["share"], "share", of)
        to_stock = sh.amount(row["on_hand_share"], "on_hand_share", of)
        sold = sh.amount(row["sold_share"], "sold_share", of)
        went = "stays in freight" if row["voucher"] in old else "to cost of goods"
        said = f"{of}: share {share}, {to_stock} to stock, {sold} {went}"
        if row["reversed_on"] is not None:
            said += f", reversed on {row['reversed_on'].day} {row['reversed_on']:%b %Y}"
        lines.append(said)
    figures = [figure for row, _ in kept for figure in
               (money_text(row["share"], ctx.currency),
                money_text(row["on_hand_share"], ctx.currency),
                money_text(row["sold_share"], ctx.currency))]
    return Result("\n".join(lines), {"count": len(kept)}, figures, sh.amounts)


ADD_LANDED_COST = WriteContract(
    NAME, "stock", "write",
    "Spread a freight charge over goods receipts, any number of times: the share of the goods still held raises "
    "the stock value wherever they are now, and the sold share goes to cost of goods. A bill gives at most what it "
    "posted on its freight account, less its live freights.",
    AddLandedCost, preview=preview_landed_cost, commit=commit_landed_cost,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    read_set=landed_cost_read_set, planned=None, amounts=("charge", "to_stock", "to_cost_of_goods"),
    moves_money=True, policy_class="routine")

LIST_LANDED_COSTS = Contract(
    LIST_NAME, "stock", "read",
    "List landed-cost vouchers: each receipt line's share, what went to stock, and where the sold share went: "
    "to cost of goods, or for a landed cost added before that rule, it stayed in freight.",
    ListLandedCosts, run=run_list_landed_costs, amounts=("share", "on_hand_share", "sold_share"))


class LandedCostsOfBillIn(ServiceModel):
    bill: str  # the bill's number as issued, e.g. BILL-2026-00001


class LandedCostsOfBillOut(ServiceModel):
    numbers: list[str]
    ids: list[str]  # the voucher id each landed cost's posting carries, every one of the bill's


def landed_costs_of_bill(ctx: Ctx, inp: LandedCostsOfBillIn) -> dict:
    """The numbers of this company's landed costs that name the bill and are not reversed, in number order,
    and the voucher ids of all its landed costs, reversed or not, in number order. The bill matches by plain
    equality with the number each landed cost stored from the purchases plugin's own reading."""
    found = ctx.conn.execute(select(t.landed_cost.c.number, t.landed_cost.c.id,
                                    _reversed(t.landed_cost.c.id).label("reversed")).where(
        t.landed_cost.c.company_id == ctx.company_id,
        t.landed_cost.c.bill_number == inp.bill).order_by(t.landed_cost.c.number)).all()
    return {"numbers": [row.number for row in found if not row.reversed], "ids": [row.id for row in found]}


LANDED_COSTS_OF_BILL = Service("landed_costs_of_bill", "read", LandedCostsOfBillIn, LandedCostsOfBillOut,
                               landed_costs_of_bill)

CONTRACTS = [ADD_LANDED_COST, LIST_LANDED_COSTS]
SERVICES = [LANDED_COSTS_OF_BILL]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="stock", place=1200),
                   LIST_NAME: ToolPlace(area="stock", place=1210)},
    "approval_amounts": [NAME],
    "uses": ["purchases.bill_expense_lines?"],
}
