"""Receive goods against a purchase order, through the stock goods-in pair.

The card resolves the order and its lines, refuses service lines and
over-receipts, asks stock for the inventory lines and posts them with one
line to stock received not billed. Rejected units post nothing and stay
out of stock. A line may name a bin of its warehouse: stock puts the
line's accepted goods away into it. A line that names none goes into the
item's default bin for that warehouse, if it has one, and stock's row on
the card names that bin, or says the default bin is not active and
nothing is put away.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import ledger, masters
from erpclaw_core import models as m
from erpclaw_core import units as core_units
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (Amount, Input as ContractInput, Preview, Result, Shown, WriteContract)
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.money import fmt, fmt_qty, quantize, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service

from . import line_balance, receipt_value
from .order_tables import purchase_order, purchase_receipt, purchase_receipt_line
from .progress import (find_order, line_of, line_progress, lock_order, net_rate, order_lines,
                          recompute_status)

NAME = "receive_purchase_order"
VOUCHER = "purchase_receipt"

# The unit is not passed on: purchases turns a said unit into the order line's unit first, so stock
# values each line at the order's rate for each of those units. The bin is: stock puts the line's accepted
# goods away into it, or with none into the item's default bin for the warehouse.
PASS_FIELDS = ("lot", "serial", "expiry", "first_serial", "serial_count", "bin")


def _decimal_text(value):
    if isinstance(value, (bool, float)):
        raise ValueError("an exact decimal, never floating point")
    return value


ExactDecimal = Annotated[Decimal, BeforeValidator(_decimal_text)]


class ReceiptLineInput(ContractInput):
    item: str | None = Field(
        default=None, max_length=200,
        description="The item name exactly as said. Send this or line.")
    line: int | None = Field(
        default=None, ge=1,
        description="The order line's number, when one item is on two lines.")
    received: ExactDecimal = Field(description="The quantity that arrived, as exact decimal text.")
    rejected: ExactDecimal | None = Field(
        default=None, description="The rejected quantity, as exact decimal text; left out means none.")
    reason: str | None = Field(
        default=None, max_length=500, description="Why units were rejected, in the words said.")
    lot: str | None = Field(default=None, max_length=200, description="The lot, only if said.")
    serial: str | None = Field(default=None, max_length=200, description="The serial, only if said.")
    expiry: dt.date | None = Field(default=None, description="The expiry date, only if said.")
    unit: str | None = Field(default=None, max_length=60, description="The unit, only if said.")
    first_serial: str | None = Field(default=None, max_length=200, description="The first serial, only if said.")
    serial_count: str | int | None = Field(
        default=None, max_length=40, description="The serial count, only if said.")
    bin: str | None = Field(
        default=None, max_length=40, description="The bin the accepted goods are put away into, only if said.")


class ReceivePurchaseOrderInput(ContractInput):
    order: str = Field(max_length=40, description="The purchase order number as said.")
    lines: list[ReceiptLineInput] = Field(min_length=1, max_length=20)
    warehouse: str | None = Field(
        default=None, max_length=140, description="The warehouse, only if one was named.")
    date: dt.date | None = Field(default=None, description="The receipt date, only if one was said.")


@dataclass(frozen=True)
class ResolvedLine:
    order_line: dict
    item: dict
    received: Decimal
    rejected: Decimal
    accepted: Decimal
    rate: Decimal
    reason: str | None
    passed: dict
    said: SaidUnit | None = None


@dataclass(frozen=True)
class SaidUnit:
    """A line said in another unit than the order line's: the unit and the quantities as said, kept only
    for the card's words; the line's own quantities are in the order line's unit."""
    unit: str
    order_unit: str
    received: Decimal
    rejected: Decimal

    def words(self, said: Decimal, qty: Decimal) -> str:
        return f"{fmt_qty(said)} {self.unit} ({fmt_qty(qty)} {self.order_unit})"


@dataclass(frozen=True)
class ReceiptRequest:
    order: dict
    supplier: dict
    lines: tuple[ResolvedLine, ...]
    receipt_date: date
    warehouse_id: str | None
    warehouse_name: str | None
    filled: tuple = field(default=())


@dataclass
class PlannedLine:
    value: Decimal
    rejected_value: Decimal
    warehouse_id: str | None
    warehouse_name: str | None
    card_rows: list
    worth: object = None  # receipt_value.LineValue of an accepted line
    terms: object = None  # receipt_value.Terms of its order line


@dataclass
class ReceiptPlan:
    request: ReceiptRequest
    period: dict
    srnb: dict
    accounts: dict[str, dict]
    lines: list[PlannedLine]
    stock_lines: list
    total: Decimal
    posting: list
    read_set: list[tuple[str, str]]
    ordered: Decimal
    received_now: Decimal
    rejected_now: Decimal
    missing: Decimal
    warnings: list[str]
    warehouse_filled: dict | None
    header_warehouse: str | None
    closings: tuple = ()  # the closing amounts of the order lines this receipt brings to all billed


def _item_row(ctx: Ctx, item_id: str) -> dict:
    row = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).mappings().first()
    if row is None:
        raise Refusal("That order names an item that is no longer in these books.", "item_unknown")
    return dict(row)


def _supplier_row(ctx: Ctx, supplier_id: str) -> dict:
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id)).mappings().first()
    if row is None:
        raise Refusal("That order's supplier is not in these books.", "supplier_unknown")
    return dict(row)


def _stock_warehouses(ctx: Ctx) -> list[dict]:
    return call_service(ctx, "purchases", "stock.list_warehouses", {}).get("warehouses", [])


def _resolve_warehouse(ctx: Ctx, said: str) -> dict:
    rows = _stock_warehouses(ctx)
    want = masters.normalise_name(said)
    hits = [w for w in rows if masters.normalise_name(w.get("name", "")) == want]
    if len(hits) == 1:
        return hits[0]
    exact = [w for w in rows if w.get("name") == said]
    if len(exact) == 1:
        return exact[0]
    labels = [w.get("name", "") for w in rows]
    asked = "; ".join(labels) if labels else "no warehouses"
    raise Refusal(f"There is no warehouse called '{said}'. Which one: {asked}?", "warehouse_unknown",
                  options=labels, field="warehouse",
                  choices=[{"label": name, "ref": name} for name in labels])


# What the card says after "{warehouse}: you did not name a warehouse, " for each reason of the choice: the order's
# line, or the reason stock gives (the words of a receipt without an order). "mixed" is a card whose lines have
# more than one reason.
WAREHOUSE_WORDS = {
    "order": "so the order's is used.",
    "only_one": "and it is the only one.",
    "item_default": "so the item's own warehouse is used.",
    "company_default": "so the default warehouse of the books is used.",
    "mixed": "so the one of the order, of the item or of the books is used for each line.",
}


def _default_warehouse(ctx: Ctx, request: ReceiptRequest) -> dict:
    """The warehouse a receipt with nothing accepted names when none was said, as a filled-in pair: the
    order's, when its received lines name one; else the only warehouse; else the company's default one.
    Stock places nothing on such a receipt, so the card still says where the delivery came in."""
    rows = _stock_warehouses(ctx)
    by_id = {w.get("warehouse") or w.get("id"): w for w in rows}
    named = {resolved.order_line.get("warehouse_id") for resolved in request.lines} - {None}
    if len(named) == 1 and next(iter(named)) in by_id:
        found = by_id[next(iter(named))]
        why = "order"
    elif len(rows) == 1:
        found = rows[0]
        why = "only_one"
    elif len([w for w in rows if w.get("company_default")]) == 1:
        found = next(w for w in rows if w.get("company_default"))
        why = "company_default"
    elif not rows:
        raise Refusal("These books have no warehouses; add one before recording a delivery.",
                      "no_warehouse")
    else:
        labels = [w.get("name", "") for w in rows]
        raise Refusal(f"Which warehouse received the goods: {'; '.join(labels)}?",
                      "warehouse_ambiguous", options=labels, field="warehouse",
                      choices=[{"label": name, "ref": name} for name in labels])
    name = found.get("name", "")
    return {"id": found.get("warehouse") or found.get("id"), "value": name, "why": why,
            "text": f"{name}: you did not name a warehouse, {WAREHOUSE_WORDS[why]}"}


def _own_line(error: Refusal, request: ReceiptRequest) -> None:
    """A stock refusal on a line names stock's own 1-based line, counting only the lines with goods accepted (the
    lines stock gets); make it name the receipt's own line, and a bin field the receipt line's bin field."""
    sent = [index for index, resolved in enumerate(request.lines) if resolved.accepted > 0]
    n = error.data.get("line")
    if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(sent):
        error.data["line"] = sent[n - 1] + 1
        if error.data.get("field") == "bin":
            error.data["field"] = f"lines.{sent[n - 1]}.bin"


def _stock_preview(ctx: Ctx, posting_date: date, lines: list[dict]) -> dict:
    return call_service(ctx, "purchases", "stock.preview_receive", {
        "voucher_type": VOUCHER, "voucher": "preview",
        "posting_date": posting_date.isoformat(), "lines": lines})


def _stock_receive(ctx: Ctx, receipt_id: str, posting_date: date, lines: list[dict]) -> dict:
    return call_service(ctx, "purchases", "stock.receive_in", {
        "voucher_type": VOUCHER, "voucher": receipt_id,
        "posting_date": posting_date.isoformat(), "lines": lines})


def _line_entries(answered: list[dict], written: list) -> list[str]:
    """The stock entry each line sent to stock keeps: stock names each answered line's own entries (a line of serials
    has one for each unit), and the line keeps its first. An answer in which a line has none, or whose lines' entries
    are not exactly the entries written, is partial: nothing is saved."""
    own = [list(line.get("entry_ids") or []) for line in answered]
    if any(not ids for ids in own) or [one for ids in own for one in ids] != list(written):
        raise Refusal("The stock service answered without an entry for each line, "
                      "so nothing was saved.", "stale")
    return [ids[0] for ids in own]


def _line_warehouse(out: dict) -> tuple[str | None, str | None]:
    return (out.get("warehouse") or out.get("warehouse_id"),
            out.get("name") or out.get("warehouse_name"))


def _line_value(out: dict, currency: str) -> Decimal:
    return quantize(to_decimal(out.get("value", out.get("amount", "0"))), currency)


def _line_cards(out: dict) -> list:
    rows = out.get("card_rows", out.get("cardRows", []))
    return list(rows) if isinstance(rows, list) else []


def _progress_map(progress) -> dict:
    if isinstance(progress, dict):
        return dict(progress)
    out = {}
    for row in progress or []:
        if isinstance(row, dict) and row.get("line_no") is not None:
            out[row["line_no"]] = row
    return out


def _pass_fields(line: ReceiptLineInput) -> dict:
    out = {}
    for name in PASS_FIELDS:
        value = getattr(line, name, None)
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip() == "":
                continue
            out[name] = value
        elif isinstance(value, date):
            out[name] = value.isoformat()
        elif isinstance(value, int):
            out[name] = str(value)
        else:
            out[name] = value
    return out


def _said_unit(item: dict, unit: str | None, received: Decimal,
                rejected: Decimal) -> SaidUnit | None:
    """The line's said unit when it is not the order line's own: an order line is in the item's stock unit."""
    said = unit.strip() if isinstance(unit, str) else None
    if not said or said == item["unit"]:
        return None
    return SaidUnit(said, item["unit"], received, rejected)


def _order_quantity(ctx: Ctx, item: dict, qty: Decimal, unit: str) -> Decimal:
    """A quantity said in `unit`, in the order line's unit, as stock would convert it."""
    return core_units.stock_quantity(ctx, item, qty, unit).stock_quantity


def _request(ctx: Ctx, inp: ReceivePurchaseOrderInput) -> ReceiptRequest:
    order = find_order(ctx, inp.order)
    if order["status"] == "cancelled":
        raise Refusal(f"{order['number']} is cancelled, so nothing can be received.", "order_cancelled")
    if order["status"] == "closed" or order.get("closed_at") is not None:
        raise Refusal(f"{order['number']} is closed, so nothing can be received.", "order_closed")
    supplier = _supplier_row(ctx, order["supplier_id"])
    warehouse_id, warehouse_name = None, None
    if inp.warehouse is not None and inp.warehouse.strip() != "":
        found = _resolve_warehouse(ctx, inp.warehouse.strip())
        warehouse_id = found.get("warehouse") or found.get("id")
        warehouse_name = found.get("name")
    progress = _progress_map(line_progress(ctx, order["id"]))
    resolved: list[ResolvedLine] = []
    accepted_by_line: dict[str, Decimal] = {}
    for position, line in enumerate(inp.lines):
        said = line.item.strip() if isinstance(line.item, str) else line.item
        if said == "":
            said = None
        if said is None and line.line is None:
            raise Refusal("Name the item or the order line's number.", "line_missing",
                          field=f"lines.{position}")
        if said is None:
            numbered = [one for one in order_lines(ctx, order["id"])
                        if one["line_no"] == line.line]
            if not numbered:
                raise Refusal(f"{order['number']} has no line {line.line}.", "line_unknown")
            order_line = numbered[0]
        else:
            order_line = line_of(ctx, order, said, line.line)
        item = _item_row(ctx, order_line["item_id"])
        if order_line.get("account_id") is not None:
            raise Refusal(f"{item['name']} is a service line on {order['number']}; "
                          "services are billed, not received.", "service_line_not_received")
        try:
            received = to_decimal(line.received)
        except Exception:
            raise Refusal("The received quantity is not an exact quantity.", "bad_quantity",
                          field=f"lines.{position}.received") from None
        if received <= 0:
            raise Refusal(f"The received quantity {fmt_qty(received)} must be more than zero.",
                          "bad_quantity", field=f"lines.{position}.received")
        try:
            rejected = to_decimal(line.rejected) if line.rejected is not None else Decimal(0)
        except Exception:
            raise Refusal(f"{item['name']}: the rejected quantity is not an exact quantity.",
                          "bad_rejected") from None
        if rejected < 0 or rejected > received:
            raise Refusal(f"{item['name']}: rejected {fmt_qty(rejected)} is more than received "
                          f"{fmt_qty(received)}.", "bad_rejected")
        said = _said_unit(item, line.unit, received, rejected)
        if said is not None:
            received = _order_quantity(ctx, item, received, said.unit)
            rejected = _order_quantity(ctx, item, rejected, said.unit) if rejected else Decimal(0)
        accepted = received - rejected
        rate = net_rate(order_line)
        rows = progress.get(order_line["line_no"], {})
        if isinstance(rows, dict) and "still_due" in rows:
            still_due = to_decimal(rows["still_due"])
        else:
            still_due = to_decimal(order_line["quantity"])
        total_for_line = accepted_by_line.get(order_line["id"], Decimal(0)) + accepted
        if total_for_line > still_due:
            raise Refusal(f"{item['name']}: {fmt_qty(still_due)} still to receive on "
                          f"{order['number']}; {fmt_qty(total_for_line)} asked.",
                          "over_receipt", next_action="change_purchase_order")
        accepted_by_line[order_line["id"]] = total_for_line
        reason = line.reason.strip() if isinstance(line.reason, str) and line.reason.strip() else None
        resolved.append(ResolvedLine(order_line, item, received, rejected, accepted, rate, reason,
                                     _pass_fields(line), said))
    receipt_date = inp.date or ctx.today
    if receipt_date > ctx.today:
        raise Refusal("A receipt can't be dated in the future.", "future_date")
    filled = []
    if inp.date is None:
        iso = receipt_date.isoformat()
        filled.append({"field": "date", "value": iso, "why": "today",
                       "text": f"{iso}: you did not send date, so today is used."})
    return ReceiptRequest(order, supplier, tuple(resolved), receipt_date, warehouse_id,
                          warehouse_name, tuple(filled))


def _line_values(ctx: Ctx, request: ReceiptRequest) -> list:
    """Each accepted line's value (`receipt_value.line_value`), after the earlier lines of the same receipt; None
    for a line with nothing accepted."""
    keys = [resolved.order_line["id"] for resolved in request.lines]
    after = line_balance.read(ctx, keys)
    found: dict = {}
    out: list = []
    for index, resolved in enumerate(request.lines):
        key = resolved.order_line["id"]
        if resolved.accepted <= 0:
            out.append(None)
            continue
        if key not in found:
            found[key] = receipt_value.terms(ctx, resolved.order_line)
        got = receipt_value.line_value(ctx, resolved.order_line, resolved.accepted, resolved.rate,
                                       request.receipt_date, after[key], ctx.currency, found[key])
        if got.value <= 0:
            raise Refusal(f"{resolved.item['name']}: these units come in at {fmt(got.value, ctx.currency)}, so "
                          "they can't be received. Cancel the bill that took them first.", "receipt_value_not_positive")
        after[key] = line_balance.changed(after[key], receipts=(
            line_balance.ReceiptRow(f"new-{index}", resolved.accepted, got.value),))
        out.append((got, found[key]))
    return out


def _stock_in(request: ReceiptRequest, values: list) -> list[dict]:
    """The stock lines of a receipt: each accepted line with its stated value."""
    stock_in: list[dict] = []
    for resolved, got in zip(request.lines, values):
        if resolved.accepted > 0:
            one: dict = {"item": resolved.order_line["item_id"], "qty": fmt_qty(resolved.accepted),
                         "rate": format(resolved.rate, "f")}
            if got is not None and got[0].value != got[0].price:
                one["value"] = format(got[0].value, "f")
            line_warehouse = request.warehouse_id or resolved.order_line.get("warehouse_id")
            if line_warehouse is not None:
                one["warehouse"] = line_warehouse
            one.update(resolved.passed)
            stock_in.append(one)
    return stock_in


def plan_receipt(ctx: Ctx, request: ReceiptRequest) -> ReceiptPlan:
    order = request.order
    period = dict(ledger.open_period(ctx, request.receipt_date))
    srnb = ledger.account_by_type(ctx, "stock_received_not_billed")
    values = _line_values(ctx, request)
    stock_in = _stock_in(request, values)
    stock_lines: list = [None] * len(request.lines)
    ledger_lines: list = []
    stock_read: list[tuple[str, str]] = []
    if stock_in:
        try:
            out = _stock_preview(ctx, request.receipt_date, stock_in)
        except Refusal as error:
            _own_line(error, request)
            raise
        answered = out.get("lines", [])
        if len(answered) != len(stock_in):
            raise Refusal("The stock service answered with a different number of lines, "
                          "so nothing was saved.", "stale")
        cursor = 0
        for index, resolved in enumerate(request.lines):
            if resolved.accepted > 0:
                stock_lines[index] = answered[cursor]
                cursor += 1
        for entry in out.get("ledger_lines", []):
            ledger_lines.append(ledger.Line(entry["account"], debit=to_decimal(entry.get("debit", 0)),
                                            credit=to_decimal(entry.get("credit", 0))))
        stock_read = [(str(table), str(key)) for table, key in out.get("read_set", [])]
    defaulted = None
    rejected_wid, rejected_wname = request.warehouse_id, request.warehouse_name
    if not stock_in and request.warehouse_id is None:
        defaulted = _default_warehouse(ctx, request)
        rejected_wid, rejected_wname = defaulted["id"], defaulted["value"]
    planned: list[PlannedLine] = []
    line_values = values
    values: list[Decimal] = []
    for index, resolved in enumerate(request.lines):
        if resolved.accepted > 0 and stock_lines[index] is not None:
            value = _line_value(stock_lines[index], ctx.currency)
            wid, wname = _line_warehouse(stock_lines[index])
            cards = _line_cards(stock_lines[index])
        else:
            value = quantize(Decimal(0), ctx.currency)
            wid, wname, cards = rejected_wid, rejected_wname, []
        with localcontext() as precision:
            precision.prec = 60
            rejected_value = quantize(resolved.rejected * resolved.rate, ctx.currency)
        got = line_values[index]
        planned.append(PlannedLine(value, rejected_value, wid, wname, cards,
                                   got[0] if got is not None else None, got[1] if got is not None else None))
        values.append(value)
    total = quantize(sum(values, Decimal(0)), ctx.currency)
    posting = list(ledger_lines)
    if total != 0:
        posting.append(ledger.Line(srnb["id"], credit=total))
    if posting:
        ledger.check_post(ctx, request.receipt_date, VOUCHER, None, posting)
    accounts = {srnb["id"]: srnb}
    for entry in ledger_lines:
        if entry.account_id not in accounts:
            row = ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id,
                m.account.c.id == entry.account_id)).mappings().first()
            if row is None:
                raise Refusal("The stock service named an account that is not in these books.",
                              "account_unknown")
            accounts[entry.account_id] = dict(row)
    rows: set[tuple[str, str]] = {
        ("company", ctx.company_id), ("party", request.supplier["id"]),
        ("purchase_order", order["id"]), ("fiscal_period", period["id"]),
        ("fiscal_year", period["fiscal_year_id"]), ("account", srnb["id"])}
    for resolved in request.lines:
        rows.add(("purchase_order_line", resolved.order_line["id"]))
        rows.add(("item", resolved.item["id"]))
    for entry in ledger_lines:
        rows.add(("account", entry.account_id))
    every_line = order_lines(ctx, order["id"])
    for one in every_line:
        rows.add(("purchase_order_line", one["id"]))
    rows.update(stock_read)
    progress = _progress_map(line_progress(ctx, order["id"]))
    accepted_this: dict[str, Decimal] = {}
    rejected_this: dict[str, Decimal] = {}
    for resolved in request.lines:
        key = resolved.order_line["id"]
        accepted_this[key] = accepted_this.get(key, Decimal(0)) + resolved.accepted
        rejected_this[key] = rejected_this.get(key, Decimal(0)) + resolved.rejected
    ordered = Decimal(0)
    received_now = Decimal(0)
    rejected_now = Decimal(0)
    missing = Decimal(0)
    warnings: list[str] = []
    for one in every_line:
        if one.get("account_id") is not None:
            continue
        ordered += to_decimal(one["quantity"])
        rows_progress = progress.get(one["line_no"], {})
        if not isinstance(rows_progress, dict):
            rows_progress = {}
        now_received = to_decimal(rows_progress.get("received", 0)) + accepted_this.get(one["id"], Decimal(0))
        now_rejected = to_decimal(rows_progress.get("rejected", 0)) + rejected_this.get(one["id"], Decimal(0))
        received_now += now_received
        rejected_now += now_rejected
        # A rejected unit has arrived, so only what never came is still missing.
        left = to_decimal(one["quantity"]) - now_received - now_rejected
        if left > 0:
            missing += left
            item = _item_row(ctx, one["item_id"])
            warnings.append(f"{fmt_qty(left)} of {item['name']} still missing")
    names = {line.warehouse_name for line in planned if line.warehouse_name}
    ids = {line.warehouse_id for line in planned if line.warehouse_id}
    filled = None
    if defaulted is not None:
        filled = {"value": defaulted["value"], "why": defaulted["why"], "text": defaulted["text"]}
    elif request.warehouse_id is None and len(names) == 1:
        name = next(iter(names))
        # A line that stock gives no reason for took the warehouse of the order's line.
        reasons = {answer.get("why") or "order" for answer in stock_lines if answer is not None}
        why = next(iter(reasons)) if len(reasons) == 1 else "mixed"
        filled = {"value": name, "why": why,
                  "text": f"{name}: you did not name a warehouse, {WAREHOUSE_WORDS[why]}"}
    header_id = next(iter(ids)) if len(ids) == 1 else None
    keys = [resolved.order_line["id"] for resolved in request.lines]
    after = line_balance.read(ctx, keys)
    stock = line_balance.stock_lines(ctx, keys)
    for index, (resolved, line) in enumerate(zip(request.lines, planned)):
        key = resolved.order_line["id"]
        if resolved.accepted > 0 and key in stock:
            after[key] = line_balance.changed(after[key], receipts=(
                line_balance.ReceiptRow(f"new-{index}", resolved.accepted, line.value),))
    closings = tuple(line_balance.planned(ctx, request.receipt_date, after, rows))
    return ReceiptPlan(request, period, srnb, accounts, planned, stock_lines, total, posting,
                       sorted(rows), ordered, received_now, rejected_now, missing, warnings, filled,
                       header_id, closings)


def preview_receipt(ctx: Ctx, request: ReceiptRequest) -> Preview:
    from erpclaw_core.contracts import ApprovalNeeds

    plan = plan_receipt(ctx, request)
    sh = Shown(ctx.currency)
    sh.title("Receive goods against an order")
    sh.line("Order", plan.request.order["number"])
    sh.line("Supplier", plan.request.supplier["name"])
    when = plan.request.receipt_date
    sh.line("Date", f"{when.day} {when:%b %Y}")
    names = {line.warehouse_name for line in plan.lines if line.warehouse_name}
    if names:
        sh.line("Warehouse", ", ".join(sorted(names)))
    for resolved, planned in zip(plan.request.lines, plan.lines):
        rate_text = sh.unit_price(resolved.rate)
        value_text = sh.amount(planned.value)
        said = resolved.said
        accepted_words = fmt_qty(resolved.accepted) if said is None else said.words(
            said.received - said.rejected, resolved.accepted)
        rejected_words = fmt_qty(resolved.rejected) if said is None else said.words(
            said.rejected, resolved.rejected)
        if planned.worth is not None:
            for label, text in receipt_value.words(resolved.item["name"], accepted_words, rate_text, planned.worth,
                                                   planned.terms, ctx.currency, value_text):
                sh.line(label, text)
        else:
            sh.line(resolved.item["name"], f"{accepted_words} accepted at {rate_text} = {value_text}")
        if resolved.rejected > 0:
            rejected_text = sh.amount(planned.rejected_value)
            if resolved.reason:
                sh.line(f"Rejected {resolved.item['name']}",
                        f"{rejected_words} rejected: {rejected_text} ({resolved.reason})")
            else:
                sh.line(f"Rejected {resolved.item['name']}",
                        f"{rejected_words} rejected: {rejected_text}")
        for card_row in planned.card_rows:
            if isinstance(card_row, dict):
                sh.line(str(card_row.get("label", "")), str(card_row.get("value", "")))
    total_text = sh.amount(plan.total)
    sh.line("Total", f"{total_text} {ctx.currency}")
    line_balance.show(sh, list(plan.closings), ctx.currency)
    received_text = f"{fmt_qty(plan.received_now)} of {fmt_qty(plan.ordered)} received"
    if plan.rejected_now > 0:
        received_text += f", {fmt_qty(plan.rejected_now)} rejected"
    if plan.missing > 0:
        received_text += f", {fmt_qty(plan.missing)} still missing"
    sh.line("Received", received_text)
    for entry in plan.posting:
        account = plan.accounts[entry.account_id]
        if entry.debit:
            side, amount = "debit", entry.debit
        else:
            side, amount = "credit", entry.credit
        amount_text = sh.amount(amount)
        sh.book(f"{account['number']} {account['name']}: {side} {amount_text} {ctx.currency}")
    for warning in plan.warnings:
        sh.warning(warning)
    for entry in plan.request.filled:
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    if plan.warehouse_filled is not None:
        sh.filled("warehouse", plan.warehouse_filled["value"], plan.warehouse_filled["why"],
                  plan.warehouse_filled["text"])
    card = sh.card()
    token = hashlib.sha256(json.dumps(
        {"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def receipt_read_set(ctx: Ctx, request: ReceiptRequest) -> list[tuple[str, str]]:
    return plan_receipt(ctx, request).read_set


def _result(ctx: Ctx, number: str, order_number: str, status: str, total) -> Result:
    sh = Shown(ctx.currency)
    amount_text = sh.amount(total, "total", number)
    text = f"Received goods on {order_number} as {number}: {amount_text} {ctx.currency}."
    return Result(text, {"number": number, "order": order_number, "status": status},
                  [amount_text], sh.amounts)


def commit_receipt(ctx: Ctx, inp: ReceivePurchaseOrderInput, operation_key: str) -> Result:
    hint = find_order(ctx, inp.order)
    locked = lock_order(ctx, hint["id"])
    request = _request(ctx, inp)
    plan = plan_receipt(ctx, request)
    stock_in = _stock_in(request, [(line.worth, line.terms) if line.worth is not None else None
                                   for line in plan.lines])
    receipt_id = new_id()
    entry_ids: list[str] = []
    if stock_in:
        try:
            out = _stock_receive(ctx, receipt_id, request.receipt_date, stock_in)
        except Refusal as error:
            _own_line(error, request)
            raise
        answered = out.get("lines", [])
        if len(answered) != len(stock_in):
            raise Refusal("The stock service answered with a different number of lines, "
                          "so nothing was saved.", "stale")
        cursor = 0
        for index, resolved in enumerate(request.lines):
            if resolved.accepted > 0:
                if _line_value(answered[cursor], ctx.currency) != plan.lines[index].value:
                    raise Refusal("The stock value changed; nothing was saved. Ask for a fresh card.",
                                  "stale")
                cursor += 1
        entry_ids = _line_entries(answered, out.get("entry_ids", []))
    number = next_number(ctx, "PRN", request.receipt_date)
    ctx.conn.execute(purchase_receipt.insert().values(
        id=receipt_id, company_id=ctx.company_id, number=number, order_id=request.order["id"],
        supplier_id=request.supplier["id"], receipt_date=request.receipt_date,
        warehouse_id=plan.header_warehouse, currency=ctx.currency, total=plan.total,
        status="open", operation_key=operation_key, created_at=now()))
    cursor = 0
    for position, resolved in enumerate(request.lines, 1):
        if resolved.accepted > 0:
            entry_id: str | None = entry_ids[cursor]
            cursor += 1
        else:
            entry_id = None
        ctx.conn.execute(purchase_receipt_line.insert().values(
            id=new_id(), company_id=ctx.company_id, receipt_id=receipt_id,
            order_line_id=resolved.order_line["id"], currency=ctx.currency, line_no=position,
            received=resolved.received, rejected=resolved.rejected, accepted=resolved.accepted,
            rate=resolved.rate, amount=plan.lines[position - 1].value, reason=resolved.reason,
            stock_entry_id=entry_id, tax_left_out=_left_out(plan.lines[position - 1], ctx.currency)))
    if plan.posting:
        ledger.post(ctx, request.receipt_date, VOUCHER, receipt_id, plan.posting,
                    operation_key=operation_key)
    line_balance.settle(ctx, [resolved.order_line["id"] for resolved in request.lines], VOUCHER, receipt_id,
                        request.receipt_date)
    status = recompute_status(ctx, locked)
    if not isinstance(status, str):
        order = find_order(ctx, request.order["number"])
        status = order["status"]
    audit(ctx, "receive_purchase_order", "purchase_receipt", receipt_id,
          detail={"number": number, "total": str(plan.total)})
    return _result(ctx, number, request.order["number"], status, plan.total)


def _left_out(line: PlannedLine, currency: str) -> Decimal | None:
    """What a receipt line keeps as the tax its value leaves out: empty when its value holds the full price because
    its taxes are not known; 0.00 for a line with nothing accepted."""
    if line.worth is None:
        return quantize(Decimal(0), currency)
    left = line.worth.left_out
    return None if left is None else quantize(left, currency)


def find_receipt_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(purchase_receipt).where(
        purchase_receipt.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    stored = dict(row)
    order = ctx.conn.execute(select(purchase_order).where(
        purchase_order.c.company_id == ctx.company_id,
        purchase_order.c.id == stored["order_id"])).mappings().first()
    order_number = dict(order)["number"] if order is not None else stored["order_id"]
    status = dict(order)["status"] if order is not None else "submitted"
    return _result(ctx, stored["number"], order_number, status, stored["total"])


def preview(ctx: Ctx, inp: ReceivePurchaseOrderInput) -> Preview:
    return preview_receipt(ctx, _request(ctx, inp))


def read_set(ctx: Ctx, inp: ReceivePurchaseOrderInput) -> list[tuple[str, str]]:
    return receipt_read_set(ctx, _request(ctx, inp))


def commit(ctx: Ctx, inp: ReceivePurchaseOrderInput, key: str) -> Result:
    return commit_receipt(ctx, inp, key)


CONTRACT = WriteContract(
    NAME, "purchases", "write",
    "Receive goods against a purchase order, with rejected quantities kept out of stock.",
    ReceivePurchaseOrderInput, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=find_receipt_by_key, moves_money=True, policy_class="routine", amounts=("total",))

CONTRACTS = [CONTRACT]

DECLARES = {
    "approval_amounts": [NAME],
    "posting_types": {VOUCHER: PostingType(
        moves="protected", label="a purchase receipt", undo="cancel the purchase receipt",
        undo_action="cancel_purchase_receipt", source="that receipt")},
    "uses": ["stock.preview_receive?", "stock.receive_in?", "stock.list_warehouses?", "stock.move_bin_stock?"],
    "tool_areas": {NAME: ToolPlace(area="purchase_orders", place=120)},
}
