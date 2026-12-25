"""Change, cancel and close purchase orders.

A change keeps the order number and grows its revision: quantities, rates,
discounts, expected dates and descriptions by line number, added and removed
lines, and the header dates and notes. A cancel ends an untouched order; a
close ends orders with progress in one card, showing each order's open value.
All three post nothing.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dimensions, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (Amount, ApprovalNeeds, Input as ContractInput, Preview, Result, Shown,
                                    WriteContract)
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.items import item_allows
from erpclaw_core.money import fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.plugins import is_enabled

from . import order_tables as ot
from . import progress as pg
from . import tables as t
from .bills import refuse_blank_line_taxes
from .order_taxes import check_usable, encoded, held_taxes, held_words, line_taxes, tax_names
from .orders import (PLANNED_STOCK, Discount, Number, OrderTaxLine, PurchaseOrderLineInput,
                     check_line_account, compute_order_tax, line_amount, resolve_line_warehouse)

CHANGE_NAME = "change_purchase_order"
CANCEL_NAME = "cancel_purchase_order"
CLOSE_NAME = "close_purchase_orders"
BOOK_LINE = "Nothing posts."
ZERO = Decimal(0)


class ChangeOrderLine(ContractInput):
    line: int = Field(description="The line number on the order.")
    quantity: Number | None = Field(default=None, description="New quantity. Leave out to keep it.")
    rate: Number | None = Field(
        default=None,
        description="New unit rate as decimal text. Leave out to keep it; only on a line with no receipt and no bill.")
    discount_percent: Discount | None = Field(
        default=None,
        description="New percent off this line. Leave out to keep it; only on a line with no receipt and no bill.")
    expected_date: dt.date | None = Field(default=None, description="New expected date (ISO). Leave out to keep it.")
    description: str | None = Field(
        default=None, max_length=500, description="New line description. Leave out to keep it.")
    taxes: list[str] | None = Field(
        default=None, max_length=5,
        description=("The taxes on this line after the change, each exactly as the owner said it. "
                     "Leave out to keep them; [] for none."))


class ChangePurchaseOrder(ContractInput):
    order: str = Field(max_length=30, description="The order number, e.g. PO-2026-00001.")
    lines: list[ChangeOrderLine] | None = Field(
        default=None, description="Changes to lines, by line number. Leave out when no line changes.")
    add_lines: list[PurchaseOrderLineInput] | None = Field(
        default=None, description="Lines to add, as on a new order. Leave out when none.")
    remove_lines: list[int] | None = Field(
        default=None,
        description="Line numbers to remove; only lines with no receipt and no bill. Leave out when none.")
    delivery_date: dt.date | None = Field(
        default=None,
        description="New delivery date (ISO): the header only, never a line's date. Leave out to keep it.")
    terms_note: str | None = Field(
        default=None, max_length=500, description="New payment terms. Leave out to keep them.")
    delivery_note: str | None = Field(
        default=None, max_length=500, description="New delivery instructions. Leave out to keep them.")
    requester: str | None = Field(
        default=None, max_length=120, description="Who asked for this order. Leave out to keep it.")
    supplier_ref: str | None = Field(
        default=None, max_length=60, description="The supplier's own reference. Leave out to keep it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Changing an order posts nothing, so it takes no date."""
        return True


class CancelPurchaseOrder(ContractInput):
    order: str = Field(max_length=30, description="The order number, e.g. PO-2026-00001.")
    date: dt.date | None = Field(default=None, description="The cancel date, only if the owner said one (ISO).")


class ClosePurchaseOrders(ContractInput):
    orders: list[str] = Field(min_length=1, max_length=50, description="The order numbers to close, 1 to 50.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Closing orders posts nothing, so it takes no date."""
        return True


def _named_lines(ctx: Ctx, order_id: str, line_ids: list[str]) -> set[str]:
    """The order lines any receipt or bill line names, whatever its state: a cancelled receipt and a draft bill
    name their lines too, so neither a rate change nor a removal may touch them."""
    want = set(line_ids)
    if not want:
        return set()
    receipt_ids = [r[0] for r in ctx.conn.execute(select(ot.purchase_receipt.c.id).where(
        ot.purchase_receipt.c.company_id == ctx.company_id,
        ot.purchase_receipt.c.order_id == order_id)).all()]
    found: set[str] = set()
    if receipt_ids:
        found |= {r[0] for r in ctx.conn.execute(select(ot.purchase_receipt_line.c.order_line_id).where(
            ot.purchase_receipt_line.c.company_id == ctx.company_id,
            ot.purchase_receipt_line.c.receipt_id.in_(sorted(receipt_ids)))).all()} & want
    found |= {r[0] for r in ctx.conn.execute(select(t.purchase_bill_line.c.order_line_id).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.order_line_id.in_(sorted(want)))).all()} & want
    return found


def _touched(ctx: Ctx, order_id: str, line_ids: list[str]) -> bool:
    """Whether any receipt, bill line or cover names this order: a receipt row, or a bill line with an order link."""
    hit = ctx.conn.execute(select(ot.purchase_receipt.c.id).where(
        ot.purchase_receipt.c.company_id == ctx.company_id,
        ot.purchase_receipt.c.order_id == order_id).limit(1)).first()
    if hit is not None:
        return True
    if not line_ids:
        return False
    return ctx.conn.execute(select(t.purchase_bill_line.c.id).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.order_line_id.in_(sorted(set(line_ids)))).limit(1)).first() is not None


def _supplier_name(ctx: Ctx, supplier_id: str) -> str:
    name = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id)).scalar_one_or_none()
    return name or supplier_id


def _item_names(ctx: Ctx, item_ids: list[str]) -> dict[str, str]:
    if not item_ids:
        return {}
    return dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(sorted(set(item_ids))))).all())


def _discount_spelling(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _check_discount(raw: Decimal, field_path: str) -> tuple[Decimal, str]:
    """A discount from 0 to below 100 with at most 2 places, with its stored spelling."""
    value = to_decimal(raw)
    places = -value.as_tuple().exponent if isinstance(value.as_tuple().exponent, int) \
        and value.as_tuple().exponent < 0 else 0
    if not value.is_finite() or value < 0 or value >= 100 or places > 2:
        raise Refusal("A discount is 0 to below 100 percent, with at most 2 decimal places.", "bad_discount",
                      field=field_path)
    return value, _discount_spelling(value)


def _kept_text(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


@dataclass
class AddedLine:
    item: dict
    quantity: Decimal
    rate: Decimal
    discount: Decimal | None
    discount_spelling: str | None
    amount: Decimal
    account_id: str | None
    expected_date: date
    description: str | None
    dimensions: dict[str, str] | None
    tags: dict
    filled_rate: bool
    filled_expected: bool
    index: int
    warehouse_id: str | None = None
    warehouse_name: str | None = None
    warn_no_warehouse: bool = False
    held_names: list[str] | None = None  # the taxes the item holds for purchases, when the line named none
    tax_row_id: str | None = None


@dataclass
class ChangePlan:
    order: dict
    supplier_name: str
    stored: list[dict]
    by_no: dict[int, dict]
    names: dict[str, str]
    merged: dict[int, dict]
    added: list[AddedLine]
    removed: list[int]
    delivery_date: date
    terms_note: str | None
    delivery_note: str | None
    requester: str | None
    supplier_ref: str | None
    new_lines: list[dict]
    untaxed: Decimal
    tax: Decimal
    total: Decimal
    read_set: list[tuple[str, str]]
    had: dict[int, list[str] | None]
    by_tax: tuple
    taxed: bool
    moved: bool


def _tax_words(names: list[str] | None) -> str:
    if names is None:
        return "not recorded"
    return ", ".join(names) or "none"


def _new_taxes(had: list[str] | None, slot: dict) -> bool:
    """Whether a line entry names taxes that differ from the line's own."""
    return "taxes" in slot and (had is None or set(slot["taxes"]) != set(had))


def _unknown_taxes(number: str, unknown: list[int]) -> Refusal:
    named = [str(n) for n in unknown]
    which = f"line {named[0]} has" if len(named) == 1 else f"lines {', '.join(named[:-1])} and {named[-1]} have"
    return Refusal(f"{number} has tax on it, but the books do not say which tax {which}. "
                   "Name the taxes on each line that stays, or [] for none.", "order_taxes_unknown", field="lines")


def _resolve_change(ctx: Ctx, inp: ChangePurchaseOrder) -> ChangePlan:
    order = pg.find_order(ctx, inp.order)
    number = order["number"]
    if order["status"] == "cancelled" or order["cancelled_at"] is not None:
        raise Refusal(f"{number} is cancelled, so it cannot be changed.", "order_cancelled")
    if order["status"] == "closed" or order["closed_at"] is not None:
        raise Refusal(f"{number} is closed, so it cannot be changed.", "order_closed")
    stored = pg.order_lines(ctx, order["id"])
    by_no = {int(ln["line_no"]): ln for ln in stored}
    for i, entry in enumerate(inp.lines or []):
        if entry.line not in by_no:
            options = [str(n) for n in sorted(by_no)]
            raise Refusal(f"{number} has no line {entry.line}.", "line_unknown", options,
                          field=f"lines.{i}.line",
                          choices=[{"label": label, "ref": int(label)} for label in options])
    for i, n in enumerate(inp.remove_lines or []):
        if n not in by_no:
            options = [str(k) for k in sorted(by_no)]
            raise Refusal(f"{number} has no line {n}.", "line_unknown", options,
                          field=f"remove_lines.{i}",
                          choices=[{"label": label, "ref": int(label)} for label in options])
    entries = {e["line_no"]: e for e in pg.line_progress(ctx, order["id"])}
    named = _named_lines(ctx, order["id"], [ln["id"] for ln in stored])
    merged: dict[int, dict] = {}
    for i, entry in enumerate(inp.lines or []):
        slot = merged.setdefault(entry.line, {"index": i})
        slot["index"] = i
        if entry.quantity is not None:
            slot["quantity"] = to_decimal(entry.quantity)
        if entry.rate is not None:
            slot["rate"] = to_decimal(entry.rate)
        if entry.discount_percent is not None:
            slot["discount"], slot["discount_spelling"] = _check_discount(
                entry.discount_percent, f"lines.{i}.discount_percent")
        if entry.expected_date is not None:
            slot["expected_date"] = entry.expected_date
        if entry.description is not None:
            slot["description"] = _kept_text(entry.description)
        if entry.taxes is not None:
            slot["taxes"] = tax_names(ctx, entry.taxes, order["order_date"])
    for n, slot in merged.items():
        row, prog, idx = by_no[n], entries[n], slot["index"]
        if "quantity" in slot:
            floor = max(prog["received"], prog["billed"])
            if slot["quantity"] < floor:
                raise Refusal(f"Line {n} of {number} received {fmt_qty(prog['received'])} and billed "
                              f"{fmt_qty(prog['billed'])}; the quantity cannot go below {fmt_qty(floor)}.",
                              "quantity_below_progress", field=f"lines.{idx}.quantity")
        if ("rate" in slot and slot["rate"] != to_decimal(row["rate"])) or (
                "discount" in slot and (slot["discount"] or ZERO) != to_decimal(row["discount_percent"] or 0)):
            if row["id"] in named:
                key = f"lines.{idx}.rate" if "rate" in slot and slot["rate"] != to_decimal(row["rate"]) \
                    else f"lines.{idx}.discount_percent"
                raise Refusal(f"Line {n} of {number} has receipts or bills, so its rate and discount cannot change.",
                              "line_has_progress", field=key)
    had = {n: kept.names for n, kept in line_taxes(ctx, order, stored).items()}
    removed = sorted(set(inp.remove_lines or []))
    for n in removed:
        i = list(inp.remove_lines or []).index(n)
        if by_no[n]["id"] in named:
            raise Refusal(f"Line {n} of {number} has receipts or bills, so it cannot be removed.",
                          "line_has_progress", field=f"remove_lines.{i}")
    added: list[AddedLine] = []
    if inp.add_lines:
        found = []
        for n, line in enumerate(inp.add_lines):
            try:
                item = masters.find_item(ctx, line.item)
            except Refusal as exc:
                exc.data["field"] = f"add_lines.{n}.item"
                raise
            item_allows(ctx, item, "buy", field=f"add_lines.{n}.item")
            found.append(item)
        if any(item.get("kind") == "stock" for item in found) and not is_enabled(ctx.conn, "stock"):
            raise Refusal(PLANNED_STOCK, "planned", capability="planned.stock")
        held = held_taxes(ctx, [item["id"] for line, item in zip(inp.add_lines, found) if line.taxes is None],
                          order["order_date"])
        for n, (line, item) in enumerate(zip(inp.add_lines, found)):
            account = check_line_account(ctx, item, line.account, f"add_lines.{n}.account")
            warehouse_id, warehouse_name, warn = resolve_line_warehouse(
                ctx, item, line.warehouse, f"add_lines.{n}.warehouse")
            discount = spelling = None
            if line.discount_percent is not None:
                discount, spelling = _check_discount(line.discount_percent, f"add_lines.{n}.discount_percent")
            if line.rate is not None:
                rate, filled_rate = to_decimal(line.rate), False
            else:
                rate, filled_rate = to_decimal(item["standard_rate"]), True
            quantity = to_decimal(line.quantity)
            _gross, amount = line_amount(quantity, rate, discount, ctx.currency)
            try:
                tags = dimensions.validate(ctx, line.dimensions)
            except Refusal as exc:
                exc.data["field"] = f"add_lines.{n}.dimensions"
                raise
            added.append(AddedLine(item, quantity, rate, discount, spelling, amount,
                                   account["id"] if account is not None else None,
                                   line.expected_date or order["delivery_date"],
                                   _kept_text(line.description),
                                   dict(line.dimensions) if line.dimensions else None, tags, filled_rate,
                                   line.expected_date is None, n, warehouse_id, warehouse_name, warn,
                                   held[item["id"]].names if line.taxes is None and item["id"] in held else None,
                                   held[item["id"]].row_id if line.taxes is None and item["id"] in held else None))
    kept_nos = [n for n in sorted(by_no) if n not in removed]
    if not kept_nos and not added:
        raise Refusal(f"{number} keeps at least one line.", "order_needs_line")
    next_no = max(by_no) + 1 if by_no else 1
    new_lines: list[dict] = []
    for n in kept_nos:
        row, slot = by_no[n], merged.get(n, {})
        quantity = slot.get("quantity", to_decimal(row["quantity"]))
        rate = slot.get("rate", to_decimal(row["rate"]))
        if "discount" in slot:
            discount, spelling = slot["discount"], slot["discount_spelling"]
        elif row["discount_percent"] is None:
            discount, spelling = None, None
        else:
            discount, spelling = to_decimal(row["discount_percent"]), row["discount_percent"]
        _gross, amount = line_amount(quantity, rate, discount, ctx.currency)
        new_lines.append({"line_no": n, "row_id": row["id"], "item_id": row["item_id"], "quantity": quantity,
                          "rate": rate, "discount": discount, "discount_spelling": spelling, "amount": amount,
                          "expected_date": slot.get("expected_date", row["expected_date"]),
                          "description": slot.get("description", row["description"]),
                          "taxes": slot.get("taxes", had[n])})
    for pos, line in enumerate(added):
        new_lines.append({"line_no": next_no + pos, "row_id": None, "item_id": line.item["id"],
                          "quantity": line.quantity, "rate": line.rate, "discount": line.discount,
                          "discount_spelling": line.discount_spelling, "amount": line.amount,
                          "expected_date": line.expected_date, "description": line.description,
                          "added": line, "taxes": line.held_names if line.held_names is not None else tax_names(
                              ctx, inp.add_lines[line.index].taxes, order["order_date"])})
    # A date or a note changes no amount. Else each line is taxed again, as when the order was made.
    moved = bool(removed or added) or any(
        slot.get("quantity", to_decimal(by_no[n]["quantity"])) != to_decimal(by_no[n]["quantity"])
        or slot.get("rate", to_decimal(by_no[n]["rate"])) != to_decimal(by_no[n]["rate"])
        or ("discount" in slot and (slot["discount"] or ZERO) != to_decimal(by_no[n]["discount_percent"] or 0))
        or _new_taxes(had[n], slot)
        for n, slot in merged.items() if n not in removed)
    by_tax: tuple = ()
    if moved:
        unknown = [ln["line_no"] for ln in new_lines if ln["taxes"] is None]
        if unknown:
            raise _unknown_taxes(number, unknown)
        for ln in new_lines:
            if ln["row_id"] is not None and not _new_taxes(had[ln["line_no"]], merged.get(ln["line_no"], {})):
                check_usable(ctx, had[ln["line_no"]], order["order_date"], number, ln["line_no"], "lines")
        taxed = compute_order_tax(
            ctx, [OrderTaxLine(ln["amount"], ln["quantity"], tuple(ln["taxes"])) for ln in new_lines],
            order["order_date"], ctx.currency)
        untaxed, tax, by_tax = taxed.untaxed, taxed.tax_total, taxed.by_tax
        total = quantize(untaxed + tax, ctx.currency)
        for ln, ids, base in zip(new_lines, taxed.line_ids, taxed.line_bases):
            ln["tax_ids"], ln["untaxed"] = ids, base
    else:
        untaxed, tax, total = (to_decimal(order[key]) for key in ("untaxed", "tax", "total"))
    has_tax = bool(to_decimal(order["tax"]) or tax or any(ln["taxes"] for ln in new_lines))
    names = _item_names(ctx, [ln["item_id"] for ln in new_lines] + [ln["item_id"] for ln in stored])
    rows = {("company", ctx.company_id), ("party", order["supplier_id"]), ("purchase_order", order["id"])}
    rows |= {("purchase_order_line", ln["id"]) for ln in stored}
    rows |= {("item", ln["item_id"]) for ln in new_lines} | {("item", ln["item_id"]) for ln in stored}
    rows |= {("tax_item", line.tax_row_id) for line in added if line.tax_row_id is not None}
    rows |= {("tax_rate", tax_id) for ln in new_lines for tax_id in ln.get("tax_ids", ())}
    for line in added:
        if line.account_id is not None:
            rows.add(("account", line.account_id))
        if line.warehouse_id is not None:
            rows.add(("stock_warehouse", line.warehouse_id))
        for value in line.tags.values():
            rows.add(("dimension_value", value["id"]))
    return ChangePlan(order, _supplier_name(ctx, order["supplier_id"]), stored, by_no, names, merged,
                      added, removed, inp.delivery_date or order["delivery_date"], _kept_text(inp.terms_note)
                      if inp.terms_note is not None else order["terms_note"], _kept_text(inp.delivery_note)
                      if inp.delivery_note is not None else order["delivery_note"], _kept_text(inp.requester)
                      if inp.requester is not None else order["requester"], _kept_text(inp.supplier_ref)
                      if inp.supplier_ref is not None else order["supplier_ref"], new_lines, untaxed, tax, total,
                      sorted(rows), had, by_tax, has_tax, moved)


@dataclass
class CancelPlan:
    order: dict
    supplier_name: str
    when: date
    filled_date: bool
    read_set: list[tuple[str, str]]


def _resolve_cancel(ctx: Ctx, inp: CancelPurchaseOrder) -> CancelPlan:
    order = pg.find_order(ctx, inp.order)
    number = order["number"]
    if order["status"] == "cancelled" or order["cancelled_at"] is not None:
        raise Refusal(f"{number} is already cancelled.", "already_cancelled")
    if order["status"] == "closed" or order["closed_at"] is not None:
        raise Refusal(f"{number} is closed, so it cannot be cancelled.", "order_closed")
    lines = pg.order_lines(ctx, order["id"])
    if _touched(ctx, order["id"], [ln["id"] for ln in lines]):
        raise Refusal(f"{number} has receipts or bills; close it instead.", "order_touched",
                      next_action=CLOSE_NAME)
    when = inp.date or ctx.today
    return CancelPlan(order, _supplier_name(ctx, order["supplier_id"]), when, inp.date is None,
                      sorted({("company", ctx.company_id), ("party", order["supplier_id"]),
                              ("purchase_order", order["id"])}))


@dataclass
class CloseRow:
    order: dict
    supplier_name: str
    open_value: Decimal = ZERO
    skipped: str | None = None


@dataclass
class ClosePlan:
    rows: list[CloseRow]
    total: Decimal
    read_set: list[tuple[str, str]]


def _resolve_close(ctx: Ctx, inp: ClosePurchaseOrders) -> ClosePlan:
    numbers = list(dict.fromkeys(o.strip() for o in inp.orders if o.strip())) or list(inp.orders)
    rows: list[CloseRow] = []
    read: set[tuple[str, str]] = {("company", ctx.company_id)}
    for said in numbers:
        order = pg.find_order(ctx, said)
        lines = pg.order_lines(ctx, order["id"])
        read.add(("party", order["supplier_id"]))
        read.add(("purchase_order", order["id"]))
        read |= {("purchase_order_line", ln["id"]) for ln in lines}
        if order["status"] == "cancelled" or order["cancelled_at"] is not None:
            rows.append(CloseRow(order, _supplier_name(ctx, order["supplier_id"]), skipped="cancelled"))
        elif order["closed_at"] is not None:
            rows.append(CloseRow(order, _supplier_name(ctx, order["supplier_id"]), skipped="closed"))
        else:
            rows.append(CloseRow(order, _supplier_name(ctx, order["supplier_id"]),
                                 open_value=pg.order_figures(ctx, order)["open_value"]))
    if not any(r.skipped is None for r in rows):
        names = [r.order["number"] for r in rows]
        if len(names) == 1:
            text = f"{names[0]} is already closed or cancelled; nothing can close."
        elif len(names) == 2:
            text = f"{names[0]} and {names[1]} are already closed or cancelled; nothing can close."
        else:
            text = f"{', '.join(names[:-1])} and {names[-1]} are already closed or cancelled; nothing can close."
        raise Refusal(text, "nothing_to_close")
    total = sum((r.open_value for r in rows if r.skipped is None), ZERO)
    return ClosePlan(rows, total, sorted(read))


def _change_rows(sh: Shown, plan: ChangePlan) -> bool:
    """One row for each changed field and line; True when anything changed."""
    order = plan.order
    changed = False
    for n in sorted(plan.by_no):
        if n in plan.removed or n not in plan.merged:
            continue
        row, slot = plan.by_no[n], plan.merged[n]
        if "quantity" in slot and slot["quantity"] != to_decimal(row["quantity"]):
            sh.line(f"Line {n} quantity", f"{fmt_qty(to_decimal(row['quantity']))} → {fmt_qty(slot['quantity'])}")
            changed = True
        if "rate" in slot and slot["rate"] != to_decimal(row["rate"]):
            sh.line(f"Line {n} rate", f"{sh.unit_price(to_decimal(row['rate']))} → {sh.unit_price(slot['rate'])}")
            changed = True
        if "discount" in slot:
            old = to_decimal(row["discount_percent"] or 0)
            if (slot["discount"] or ZERO) != old:
                before = "none" if row["discount_percent"] is None else f"{row['discount_percent']}%"
                after = "none" if slot["discount"] is None else f"{slot['discount_spelling']}%"
                sh.line(f"Line {n} discount", f"{before} → {after}")
                changed = True
        if "expected_date" in slot and slot["expected_date"] != row["expected_date"]:
            sh.line(f"Line {n} expected date", f"{row['expected_date']:%d %b %Y} → {slot['expected_date']:%d %b %Y}")
            changed = True
        if "description" in slot and slot["description"] != row["description"]:
            sh.line(f"Line {n} description", f"{row['description'] or 'none'} → {slot['description'] or 'none'}")
            changed = True
        if _new_taxes(plan.had[n], slot):
            sh.line(f"Line {n} tax", f"{_tax_words(plan.had[n])} → {_tax_words(slot['taxes'])}")
            changed = True
    for n in plan.removed:
        row = plan.by_no[n]
        sh.line("Remove", f"Line {n}: {fmt_qty(to_decimal(row['quantity']))} x {plan.names[row['item_id']]} @ "
                           f"{sh.unit_price(to_decimal(row['rate']))} = {sh.amount(to_decimal(row['amount']))}")
        changed = True
    for line in plan.added:
        value = (f"{fmt_qty(line.quantity)} x {line.item['name']} @ {sh.unit_price(line.rate)} = "
                 f"{sh.amount(line.amount)}")
        if line.description:
            value += f", {line.description}"
        if line.tags:
            value += f"; tags {dimensions.card_tags({k: v['name'] for k, v in line.tags.items()})}"
        if line.warehouse_name:
            value += f"; warehouse {line.warehouse_name}"
        sh.line("Add", value)
        changed = True
    if plan.delivery_date != order["delivery_date"]:
        sh.line("Delivery date", f"{order['delivery_date']:%d %b %Y} → {plan.delivery_date:%d %b %Y}")
        changed = True
    for label, new, old in (("Terms note", plan.terms_note, order["terms_note"]),
                            ("Delivery note", plan.delivery_note, order["delivery_note"]),
                            ("Requester", plan.requester, order["requester"]),
                            ("Supplier ref", plan.supplier_ref, order["supplier_ref"])):
        if new != old:
            sh.line(label, f"{old or 'none'} → {new or 'none'}")
            changed = True
    return changed


def _total_rows(ctx: Ctx, sh: Shown, plan: ChangePlan) -> None:
    """The old and new totals, with the untaxed and tax figures when the order has tax on either side."""
    order = plan.order

    def money(label: str, value) -> None:
        sh.line(label, f"{sh.amount(to_decimal(value))} {ctx.currency}")

    if plan.taxed:
        money("Old untaxed", order["untaxed"])
        money("Old tax", order["tax"])
    money("Old total", order["total"])
    if plan.taxed:
        money("New untaxed", plan.untaxed)
        money("New tax", plan.tax)
        for entry in plan.by_tax:
            sh.line("Tax", f"{entry['name']} on {sh.amount(entry['base'])} = {sh.amount(entry['amount'])}")
    money("New total", plan.total)


def preview_change(ctx: Ctx, inp: ChangePurchaseOrder) -> Preview:
    refuse_blank_line_taxes(inp.lines)
    refuse_blank_line_taxes(inp.add_lines, "add_lines")
    plan = _resolve_change(ctx, inp)
    order, sh = plan.order, Shown(ctx.currency)
    sh.title("Change a purchase order")
    sh.line("Order", order["number"])
    sh.line("Supplier", plan.supplier_name)
    if not _change_rows(sh, plan):
        raise Refusal(f"That leaves {order['number']} unchanged; nothing was saved.", "nothing_to_change")
    _total_rows(ctx, sh, plan)
    sh.line("Revision", str(int(order["revision"]) + 1))
    sh.book(BOOK_LINE)
    if order["sent_at"] is not None:
        sh.warning(f"The supplier was sent revision {order['revision']}; mail the order again.")
    for line in plan.added:
        if line.warn_no_warehouse:
            sh.warning(f"No warehouse is named for {line.item['name']}, and these books have no default "
                       "warehouse, so reorder proposals do not count this line.")
    for line in plan.added:
        if line.filled_rate:
            shown = fmt_rate(line.rate, ctx.currency).replace(",", "")
            sh.filled(f"add_lines.{line.index}.rate", shown, "standard_rate",
                      f"{shown}: you did not send add_lines.{line.index}.rate, so the item's standard rate is used.")
        if line.filled_expected:
            iso = line.expected_date.isoformat()
            sh.filled(f"add_lines.{line.index}.expected_date", iso, "delivery_date",
                      f"{iso}: you did not send add_lines.{line.index}.expected_date, so the delivery date is used.")
        if line.tax_row_id is not None:
            shown = held_words(line.held_names or [])
            sh.filled(f"add_lines.{line.index}.taxes", shown, "item_tax",
                      f"{shown}: you did not send add_lines.{line.index}.taxes, so the tax that "
                      f"{line.item['name']} holds for purchases is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def read_set_change(ctx: Ctx, inp: ChangePurchaseOrder) -> list[tuple[str, str]]:
    return _resolve_change(ctx, inp).read_set


def _snapshot(order: dict, lines: list[dict]) -> str:
    def clean(value):
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, (date, dt.datetime)):
            return value.isoformat()
        return value

    body = {"order": {k: clean(v) for k, v in order.items()},
            "lines": [{k: clean(v) for k, v in ln.items()} for ln in sorted(lines, key=lambda ln: ln["line_no"])]}
    return json.dumps(body, sort_keys=True)


def _changed_result(ctx: Ctx, number: str, supplier_name: str, total: Decimal, revision: int) -> Result:
    sh = Shown(ctx.currency)
    shown = sh.amount(total, "total", number)
    return Result(f"Changed purchase order {number} for {supplier_name}: {shown}, revision {revision}.",
                  {"number": number, "total": str(total), "revision": str(revision)}, [shown], sh.amounts)


def commit_change(ctx: Ctx, inp: ChangePurchaseOrder, key: str) -> Result:
    found = pg.find_order(ctx, inp.order)
    pg.lock_order(ctx, found["id"])
    plan = _resolve_change(ctx, inp)
    order = plan.order
    if not _change_rows(Shown(ctx.currency), plan):
        raise Refusal(f"That leaves {order['number']} unchanged; nothing was saved.", "nothing_to_change")
    stored_now = pg.order_lines(ctx, order["id"])
    ctx.conn.execute(ot.purchase_order_revision.insert().values(
        id=new_id(), company_id=ctx.company_id, order_id=order["id"], revision=int(order["revision"]),
        action=CHANGE_NAME, snapshot=_snapshot(order, stored_now), created_at=now()))
    touched = {n for n in plan.merged if n not in plan.removed}
    # A line made before lines kept their taxes keeps them once the amounts are worked out again.
    newly_kept = {int(ln["line_no"]) for ln in stored_now if ln["taxes"] is None} if plan.moved else set()
    for n in plan.removed:
        ctx.conn.execute(ot.purchase_order_line.delete().where(
            ot.purchase_order_line.c.company_id == ctx.company_id,
            ot.purchase_order_line.c.id == plan.by_no[n]["id"]))
    for line in plan.new_lines:
        if line["row_id"] is None:
            added = line["added"]
            ctx.conn.execute(ot.purchase_order_line.insert().values(
                id=new_id(), company_id=ctx.company_id, order_id=order["id"], currency=order["currency"],
                line_no=line["line_no"], item_id=line["item_id"], description=line["description"],
                quantity=line["quantity"], rate=line["rate"], discount_percent=line["discount_spelling"],
                amount=line["amount"], account_id=added.account_id, warehouse_id=added.warehouse_id,
                expected_date=line["expected_date"],
                dimension_set_id=dimensions.set_for(ctx, added.dimensions), taxes=encoded(line["tax_ids"]),
                untaxed=line["untaxed"]))
        elif line["line_no"] in touched or line["line_no"] in newly_kept:
            held = plan.by_no[line["line_no"]]  # its stored taxes stay when no amount moves
            ctx.conn.execute(ot.purchase_order_line.update().where(
                ot.purchase_order_line.c.company_id == ctx.company_id,
                ot.purchase_order_line.c.id == line["row_id"]).values(
                quantity=line["quantity"], rate=line["rate"], discount_percent=line["discount_spelling"],
                amount=line["amount"], expected_date=line["expected_date"], description=line["description"],
                taxes=encoded(line["tax_ids"]) if plan.moved else held["taxes"],
                untaxed=line["untaxed"] if plan.moved else held["untaxed"]))
    revision = int(order["revision"]) + 1
    ctx.conn.execute(ot.purchase_order.update().where(
        ot.purchase_order.c.company_id == ctx.company_id, ot.purchase_order.c.id == order["id"]).values(
        untaxed=plan.untaxed, tax=plan.tax, total=plan.total, delivery_date=plan.delivery_date,
        terms_note=plan.terms_note, delivery_note=plan.delivery_note, requester=plan.requester,
        supplier_ref=plan.supplier_ref, revision=revision))
    pg.recompute_status(ctx, order)
    audit(ctx, CHANGE_NAME, "purchase_order", order["id"],
          detail={"number": order["number"], "revision": revision, "total": str(plan.total)})
    return _changed_result(ctx, order["number"], plan.supplier_name, plan.total, revision)


def preview_cancel(ctx: Ctx, inp: CancelPurchaseOrder) -> Preview:
    plan = _resolve_cancel(ctx, inp)
    order, sh = plan.order, Shown(ctx.currency)
    sh.title("Cancel a purchase order")
    sh.line("Order", order["number"])
    sh.line("Supplier", plan.supplier_name)
    sh.line("Total", f"{sh.amount(to_decimal(order['total']))} {ctx.currency}")
    sh.line("Date", f"{plan.when:%d %b %Y}")
    sh.book(BOOK_LINE)
    if order["sent_at"] is not None:
        sh.warning(f"The supplier was sent this order on {order['sent_at']:%d %b %Y}.")
    if plan.filled_date:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def read_set_cancel(ctx: Ctx, inp: CancelPurchaseOrder) -> list[tuple[str, str]]:
    return _resolve_cancel(ctx, inp).read_set


def _cancelled_result(ctx: Ctx, number: str, supplier_name: str, total: Decimal) -> Result:
    sh = Shown(ctx.currency)
    shown = sh.amount(total, "total", number)
    return Result(f"Cancelled purchase order {number} for {supplier_name}: {shown}.",
                  {"number": number}, [shown], sh.amounts)


def commit_cancel(ctx: Ctx, inp: CancelPurchaseOrder, key: str) -> Result:
    found = pg.find_order(ctx, inp.order)
    pg.lock_order(ctx, found["id"])
    plan = _resolve_cancel(ctx, inp)
    order = plan.order
    ctx.conn.execute(ot.purchase_order.update().where(
        ot.purchase_order.c.company_id == ctx.company_id, ot.purchase_order.c.id == order["id"]).values(
        status="cancelled", cancelled_at=plan.when))
    audit(ctx, CANCEL_NAME, "purchase_order", order["id"], detail={"number": order["number"]})
    return _cancelled_result(ctx, order["number"], plan.supplier_name, to_decimal(order["total"]))


def preview_close(ctx: Ctx, inp: ClosePurchaseOrders) -> Preview:
    plan = _resolve_close(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Close purchase orders")
    for row in plan.rows:
        if row.skipped is not None:
            sh.line(f"Skipped {row.order['number']}", row.skipped)
        else:
            sh.line(row.order["number"], f"{sh.amount(row.open_value)} {ctx.currency}")
    sh.line("Total closed", f"{sh.amount(plan.total)} {ctx.currency}")
    sh.book(BOOK_LINE)
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def read_set_close(ctx: Ctx, inp: ClosePurchaseOrders) -> list[tuple[str, str]]:
    return _resolve_close(ctx, inp).read_set


def _closed_result(ctx: Ctx, closed: list[CloseRow], skipped: list[CloseRow], total: Decimal) -> Result:
    sh = Shown(ctx.currency)
    shown = sh.amount(total, "total", None)
    if len(closed) == 1:
        text = f"Closed purchase order {closed[0].order['number']}: total closed {shown}."
    else:
        text = f"Closed {len(closed)} purchase orders: total closed {shown}."
    if skipped:
        text += " Skipped " + ", ".join(f"{r.order['number']} ({r.skipped})" for r in skipped) + "."
    return Result(text, {"total": str(total)}, [shown], sh.amounts)


def commit_close(ctx: Ctx, inp: ClosePurchaseOrders, key: str) -> Result:
    numbers = list(dict.fromkeys(o.strip() for o in inp.orders if o.strip())) or list(inp.orders)
    ids = sorted({pg.find_order(ctx, said)["id"] for said in numbers})
    for order_id in ids:
        pg.lock_order(ctx, order_id)
    plan = _resolve_close(ctx, inp)
    closed = [r for r in plan.rows if r.skipped is None]
    for row in closed:
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.company_id == ctx.company_id,
            ot.purchase_order.c.id == row.order["id"]).values(status="closed", closed_at=ctx.today))
        audit(ctx, CLOSE_NAME, "purchase_order", row.order["id"],
              detail={"number": row.order["number"], "open_value": str(row.open_value)})
    skipped = [r for r in plan.rows if r.skipped is not None]
    return _closed_result(ctx, closed, skipped, plan.total)


def _by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed result by its operation key, from its outcome row (these writes stamp no key)."""
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    result = json.loads(dict(row)["result_json"])
    return Result(result.get("text") or "", result.get("data") or {}, result.get("figures") or [],
                  [Amount(**a) for a in result.get("amounts") or []])


CHANGE_PURCHASE_ORDER = WriteContract(
    CHANGE_NAME, "purchases", "write",
    "Change a purchase order by its number: its lines by line number, and its dates and notes. "
    "The number stays, the revision grows.",
    ChangePurchaseOrder, preview=preview_change, commit=commit_change,
    find_by_operation_key=_by_key, read_set=read_set_change,
    amounts=("total",), moves_money=False, policy_class="routine",
    no_date_reason={"en": "Changing an order posts nothing to the books."})
CANCEL_PURCHASE_ORDER = WriteContract(
    CANCEL_NAME, "purchases", "write",
    "Cancel an untouched purchase order by its number.",
    CancelPurchaseOrder, preview=preview_cancel, commit=commit_cancel,
    find_by_operation_key=_by_key, read_set=read_set_cancel,
    amounts=("total",), moves_money=False, policy_class="ask")
CLOSE_PURCHASE_ORDERS = WriteContract(
    CLOSE_NAME, "purchases", "write",
    "Close purchase orders by their numbers; orders already closed or cancelled are skipped.",
    ClosePurchaseOrders, preview=preview_close, commit=commit_close,
    find_by_operation_key=_by_key, read_set=read_set_close,
    amounts=("total",), moves_money=False, policy_class="ask",
    no_date_reason={"en": "Closing orders posts nothing to the books."})

CONTRACTS = [CHANGE_PURCHASE_ORDER, CANCEL_PURCHASE_ORDER, CLOSE_PURCHASE_ORDERS]

DECLARES = {
    "tool_areas": {CHANGE_NAME: ToolPlace(area="purchase_orders", place=70),
                    CANCEL_NAME: ToolPlace(area="purchase_orders", place=80),
                    CLOSE_NAME: ToolPlace(area="purchase_orders", place=90)},
    "rights": {CANCEL_NAME: "reverse"},
    "approval_amounts": [CHANGE_NAME],
}
