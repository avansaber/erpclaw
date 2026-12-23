"""Cancel a purchase receipt that no bill line and no return names.

The card mirrors the receipt posting through the ledger reversal and
reverses the stock movements through the stock reverse pair, then moves
the order status back. Goods the receipt put away into a bin leave that
same bin: the card names each bin and what leaves it, and the part that
leaves the stock outside bins.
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

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty, quantize, to_decimal
from erpclaw_core.plugins import call_service

from .order_tables import (purchase_order, purchase_order_line, purchase_receipt,
                           purchase_receipt_line, purchase_return, purchase_return_line)
from . import line_balance
from .progress import lock_order, receipt_line_totals, recompute_status
from .tables import purchase_bill, purchase_bill_line

NAME = "cancel_purchase_receipt"
VOUCHER = "purchase_receipt"
REVERSAL_VOUCHER = "purchase_receipt_reversal"


class CancelPurchaseReceiptInput(Input):
    receipt: str = Field(max_length=40, description="The purchase receipt number as said.")
    date: dt.date | None = Field(default=None, description="The reversal date, only if one was said.")


@dataclass(frozen=True)
class CancelLine:
    receipt_line: dict
    order_line: dict
    item: dict


@dataclass(frozen=True)
class CancelRequest:
    receipt: dict
    lines: tuple[CancelLine, ...]
    order: dict
    supplier: dict
    reversal_date: date
    filled: tuple


@dataclass
class CancelPlan:
    request: CancelRequest
    period: dict
    original: dict | None
    mirror: list
    accounts: dict[str, dict]
    total: Decimal
    read_set: list[tuple[str, str]]
    stock_touched: bool
    card_rows: list
    turned: tuple = ()  # the closing rows of this receipt that the cancel turns back
    closings: tuple = ()  # the closing amounts the cancel itself makes


def _find_receipt(ctx: Ctx, said: str) -> dict:
    sought = said.strip().upper()
    rows = [dict(row) for row in ctx.conn.execute(select(purchase_receipt).where(
        purchase_receipt.c.company_id == ctx.company_id)).mappings()]
    exact = [row for row in rows if row["number"].upper() == sought]
    if exact:
        return exact[0]
    tail = [row for row in rows if sought.isdigit() and row["number"].endswith(f"-{int(sought):05d}")]
    if len(tail) == 1:
        return tail[0]
    raise Refusal(f"I can't find purchase receipt '{said}'.", "receipt_unknown")


def _lock_receipt(ctx: Ctx, receipt_id: str) -> dict:
    row = ctx.conn.execute(ledger.for_update(ctx, select(purchase_receipt).where(
        purchase_receipt.c.company_id == ctx.company_id,
        purchase_receipt.c.id == receipt_id))).mappings().first()
    if row is None:
        raise Refusal("That purchase receipt does not exist in this company.", "receipt_unknown")
    return dict(row)


def _item_row(ctx: Ctx, item_id: str) -> dict:
    row = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).mappings().first()
    if row is None:
        raise Refusal("That receipt names an item that is no longer in these books.", "item_unknown")
    return dict(row)


def _supplier_row(ctx: Ctx, supplier_id: str) -> dict:
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id)).mappings().first()
    if row is None:
        raise Refusal("That receipt's supplier is not in these books.", "supplier_unknown")
    return dict(row)


def _receipt_lines(ctx: Ctx, receipt_id: str) -> list[dict]:
    return [dict(row) for row in ctx.conn.execute(select(purchase_receipt_line).where(
        purchase_receipt_line.c.company_id == ctx.company_id,
        purchase_receipt_line.c.receipt_id == receipt_id).order_by(
        purchase_receipt_line.c.line_no)).mappings()]


def _order_row(ctx: Ctx, order_id: str) -> dict:
    row = ctx.conn.execute(select(purchase_order).where(
        purchase_order.c.company_id == ctx.company_id,
        purchase_order.c.id == order_id)).mappings().first()
    if row is None:
        raise Refusal("That receipt's order is not in these books.", "order_unknown")
    return dict(row)


def _request(ctx: Ctx, inp: CancelPurchaseReceiptInput) -> CancelRequest:
    receipt = _find_receipt(ctx, inp.receipt)
    if receipt["status"] == "cancelled":
        raise Refusal(f"{receipt['number']} is already cancelled.", "already_cancelled")
    stored_lines = _receipt_lines(ctx, receipt["id"])
    line_ids = [line["id"] for line in stored_lines]
    if line_ids:
        totals = {lid: receipt_line_totals(ctx, lid) for lid in line_ids}
        billed_ids = [lid for lid, sums in totals.items() if sums["billed"] > 0]
        if billed_ids:
            billed = ctx.conn.execute(select(purchase_bill.c.number).select_from(
                purchase_bill_line.join(
                    purchase_bill,
                    (purchase_bill.c.company_id == purchase_bill_line.c.company_id)
                    & (purchase_bill.c.id == purchase_bill_line.c.bill_id))).where(
                purchase_bill_line.c.company_id == ctx.company_id,
                purchase_bill_line.c.receipt_line_id.in_(billed_ids),
                purchase_bill.c.status != "cancelled").order_by(
                purchase_bill.c.number).limit(1)).scalar_one_or_none()
            raise Refusal(f"{receipt['number']} is billed on {billed}; cancel the bill first.",
                          "receipt_billed")
        returned_ids = [lid for lid, sums in totals.items() if sums["returned"] > 0]
        if returned_ids:
            returned = ctx.conn.execute(select(purchase_return.c.number).select_from(
                purchase_return_line.join(
                    purchase_return,
                    (purchase_return.c.company_id == purchase_return_line.c.company_id)
                    & (purchase_return.c.id == purchase_return_line.c.return_id))).where(
                purchase_return_line.c.company_id == ctx.company_id,
                purchase_return_line.c.receipt_line_id.in_(returned_ids)).order_by(
                purchase_return.c.number).limit(1)).scalar_one_or_none()
            raise Refusal(f"{receipt['number']} is returned on {returned}; "
                          "a returned receipt stays in the books.", "receipt_returned")
    order = _order_row(ctx, receipt["order_id"])
    supplier = _supplier_row(ctx, receipt["supplier_id"])
    order_lines = {row["id"]: dict(row) for row in ctx.conn.execute(select(purchase_order_line).where(
        purchase_order_line.c.company_id == ctx.company_id,
        purchase_order_line.c.order_id == order["id"])).mappings()}
    lines = []
    for stored in stored_lines:
        order_line = order_lines.get(stored["order_line_id"])
        if order_line is None:
            raise Refusal("That receipt names an order line that is no longer in these books.",
                          "order_unknown")
        lines.append(CancelLine(stored, order_line, _item_row(ctx, order_line["item_id"])))
    reversal_date = inp.date or ctx.today
    if reversal_date > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date")
    filled = []
    if inp.date is None:
        iso = reversal_date.isoformat()
        filled.append({"field": "date", "value": iso, "why": "today",
                       "text": f"{iso}: you did not send date, so today is used."})
    return CancelRequest(receipt, tuple(lines), order, supplier, reversal_date, tuple(filled))


def _leave(item: dict, qty: Decimal, place: str) -> dict:
    goods = f"{fmt_qty(qty)} {item['unit']} of {item['name']}"
    return {"label": "Bins", "value": f"{goods} {'leaves' if qty == 1 else 'leave'} {place}."}


def _bin_rows(ctx: Ctx, request: CancelRequest, previewed: dict) -> tuple[list[dict], list]:
    """The card's bin rows, and the bin rows they are read from. Where the receipt put no goods away into a bin,
    stock's own words as they come: where bins hold the item, the goods leave the stock outside bins and the bins
    keep what they hold. Where it did, the cancel takes them out of the bins they went into, so the words name every
    place, item by item in the receipt's order: each bin with what leaves it, in code order, then what leaves the
    stock outside bins, said only where bins of the warehouse hold the item."""
    parts = previewed.get("bins") or []
    if not parts:
        return list(previewed.get("card_rows", [])), []
    items: dict[str, dict] = {}
    for line in request.lines:
        items.setdefault(line.item["id"], line.item)
    rank = {item_id: n for n, item_id in enumerate(items)}
    leaving: dict[tuple[str, str], Decimal] = {}
    for mirror in previewed.get("mirror_entries", []):
        pair = (mirror["item"], mirror["warehouse"])
        leaving[pair] = leaving.get(pair, Decimal(0)) + to_decimal(mirror["qty"])
    in_bins: dict[tuple[str, str], dict[str, Decimal]] = {}
    for part in parts:
        held = in_bins.setdefault((part["item"], part["warehouse"]), {})
        held[part["code"]] = held.get(part["code"], Decimal(0)) + to_decimal(part["qty"])
    places = {pair: call_service(ctx, "purchases", "stock.bin_quantities",
                                 {"item": pair[0], "warehouse": pair[1]}) for pair in leaving}
    rows, read = [], []
    for pair in sorted(leaving, key=lambda p: (rank[p[0]], places[p]["warehouse_name"])):
        item, found, held = items[pair[0]], places[pair], in_bins.get(pair, {})
        where = found["warehouse_name"]
        rows.extend(_leave(item, held[code], f"bin {code} of {where}") for code in sorted(held))
        rest = leaving[pair] - sum(held.values(), Decimal(0))
        if rest > 0 and (held or sum((to_decimal(b["qty"]) for b in found["bins"]), Decimal(0)) > 0):
            rows.append(_leave(item, rest, f"stock outside bins in {where}"))
        read.extend(found["read_set"])
    return rows, read


def plan_cancel(ctx: Ctx, request: CancelRequest) -> CancelPlan:
    period = dict(ledger.open_period(ctx, request.reversal_date))
    touched = any(line.receipt_line.get("stock_entry_id") for line in request.lines)
    total = quantize(to_decimal(request.receipt["total"]), ctx.currency)
    original, mirror, stock_read, card_rows = None, [], [], []
    if touched:
        previewed = call_service(ctx, "purchases", "stock.preview_reverse", {
            "original": {"voucher_type": VOUCHER, "voucher": request.receipt["id"]},
            "reversal_date": request.reversal_date.isoformat()})
        card_rows, bin_read = _bin_rows(ctx, request, previewed)
        stock_read = [(str(table), str(key)) for table, key in [*previewed.get("read_set", []), *bin_read]]
        original = ledger.posting_for_voucher(ctx, VOUCHER, request.receipt["id"])
        mirror = ledger.check_reverse(ctx, original["id"], request.reversal_date)
    accounts: dict[str, dict] = {}
    for entry in mirror:
        if entry.account_id not in accounts:
            row = ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id,
                m.account.c.id == entry.account_id)).mappings().first()
            if row is None:
                raise Refusal("The receipt posting names an account that is not in these books.",
                              "account_unknown")
            accounts[entry.account_id] = dict(row)
    rows: set[tuple[str, str]] = {
        ("company", ctx.company_id), ("party", request.supplier["id"]),
        ("purchase_order", request.order["id"]), ("purchase_receipt", request.receipt["id"]),
        ("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"])}
    for line in request.lines:
        rows.add(("purchase_receipt_line", line.receipt_line["id"]))
        rows.add(("purchase_order_line", line.order_line["id"]))
        rows.add(("item", line.item["id"]))
    if original is not None:
        rows.add(("posting", original["id"]))
        entry_ids = ctx.conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.company_id == ctx.company_id,
            m.ledger_entry.c.posting_id == original["id"])).scalars()
        rows.update(("ledger_entry", key) for key in entry_ids)
    for entry in mirror:
        rows.add(("account", entry.account_id))
    rows.update(stock_read)
    turned = tuple(line_balance.standing_rows(ctx, VOUCHER, request.receipt["id"]))
    line_balance.check_back(ctx, turned, request.reversal_date, rows)
    after = line_balance.after_cancel(ctx, VOUCHER, request.receipt["id"],
                                      [line.order_line["id"] for line in request.lines],
                                      receipt_line_ids=[line.receipt_line["id"] for line in request.lines])
    closings = tuple(line_balance.planned(ctx, request.reversal_date, after, rows))
    return CancelPlan(request, period, original, mirror, accounts, total, sorted(rows), touched, card_rows,
                      turned, closings)


def preview_cancel(ctx: Ctx, request: CancelRequest) -> Preview:
    from erpclaw_core.contracts import ApprovalNeeds

    plan = plan_cancel(ctx, request)
    sh = Shown(ctx.currency)
    sh.title("Cancel a purchase receipt")
    sh.line("Receipt", plan.request.receipt["number"])
    sh.line("Order", plan.request.order["number"])
    for line in plan.request.lines:
        value_text = sh.amount(line.receipt_line["amount"])
        sh.line(line.item["name"],
                f"{fmt_qty(to_decimal(line.receipt_line['accepted']))} accepted: {value_text}")
    for row in plan.card_rows:
        sh.line(row["label"], row["value"])
    total_text = sh.amount(plan.total)
    sh.line("Total", f"{total_text} {ctx.currency}")
    for entry in plan.mirror:
        account = plan.accounts[entry.account_id]
        if entry.debit:
            side, amount = "debit", entry.debit
        else:
            side, amount = "credit", entry.credit
        amount_text = sh.amount(amount)
        sh.book(f"{account['number']} {account['name']}: {side} {amount_text} {ctx.currency}")
    if plan.mirror:
        sh.book(f"The original entries stay; reversing entries are added on "
                f"{plan.request.reversal_date:%d %b %Y}.")
    else:
        sh.book("Nothing was posted for this receipt; only its status changes.")
    line_balance.show_back(sh, ctx, list(plan.turned), ctx.currency)
    line_balance.show(sh, list(plan.closings), ctx.currency)
    if plan.original is not None and ledger.find_period(
            ctx, plan.original["posting_date"])["id"] != ledger.find_period(
            ctx, plan.request.reversal_date)["id"]:
        sh.warning(f"{plan.request.receipt['number']} stays in the figures of "
                   f"{plan.original['posting_date']:%B %Y}; the reversal is dated "
                   f"{plan.request.reversal_date:%d %b %Y}.")
    for entry in plan.request.filled:
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    card = sh.card()
    token = hashlib.sha256(json.dumps(
        {"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def cancel_read_set(ctx: Ctx, request: CancelRequest) -> list[tuple[str, str]]:
    return plan_cancel(ctx, request).read_set


def _result(ctx: Ctx, number: str, total) -> Result:
    sh = Shown(ctx.currency)
    amount_text = sh.amount(total, "total", number)
    text = (f"Cancelled purchase receipt {number} ({amount_text} {ctx.currency}); "
            "the original entries are kept.")
    return Result(text, {"number": number}, [amount_text], sh.amounts)


def commit_cancel(ctx: Ctx, inp: CancelPurchaseReceiptInput, operation_key: str) -> Result:
    hint = _find_receipt(ctx, inp.receipt)
    locked_order = lock_order(ctx, hint["order_id"])
    _lock_receipt(ctx, hint["id"])
    request = _request(ctx, inp)
    plan = plan_cancel(ctx, request)
    if plan.stock_touched:
        call_service(ctx, "purchases", "stock.reverse_movements", {
            "original": {"voucher_type": VOUCHER, "voucher": request.receipt["id"]},
            "reversal_date": request.reversal_date.isoformat(),
            "reversal": {"voucher_type": REVERSAL_VOUCHER, "voucher": request.receipt["id"]}})
    if plan.original is not None:
        ledger.reverse(ctx, plan.original["id"], request.reversal_date)
    changed = ctx.conn.execute(purchase_receipt.update().where(
        purchase_receipt.c.id == request.receipt["id"],
        purchase_receipt.c.status == "open").values(
        status="cancelled", cancel_operation_key=operation_key))
    if changed.rowcount != 1:
        raise Refusal("That receipt changed while it was being cancelled; nothing was saved.",
                      "conflict")
    # After the mirror: the opposite rows of the receipt's closing amounts, then the closing amount of the cancel.
    line_balance.turn_back(ctx, VOUCHER, request.receipt["id"], request.reversal_date)
    line_balance.settle(ctx, [line.order_line["id"] for line in request.lines], VOUCHER + ":reversal",
                        request.receipt["id"], request.reversal_date)
    recompute_status(ctx, locked_order)
    audit(ctx, "cancel_purchase_receipt", "purchase_receipt", request.receipt["id"],
          detail={"number": request.receipt["number"]})
    return _result(ctx, request.receipt["number"], plan.total)


def find_cancel_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(purchase_receipt).where(
        purchase_receipt.c.cancel_operation_key == key)).mappings().first()
    if row is None:
        return None
    stored = dict(row)
    return _result(ctx, stored["number"], stored["total"])


def preview(ctx: Ctx, inp: CancelPurchaseReceiptInput) -> Preview:
    return preview_cancel(ctx, _request(ctx, inp))


def read_set(ctx: Ctx, inp: CancelPurchaseReceiptInput) -> list[tuple[str, str]]:
    return cancel_read_set(ctx, _request(ctx, inp))


def commit(ctx: Ctx, inp: CancelPurchaseReceiptInput, key: str) -> Result:
    return commit_cancel(ctx, inp, key)


CONTRACT = WriteContract(
    NAME, "purchases", "write",
    "Cancel a purchase receipt that no bill line and no return names.",
    CancelPurchaseReceiptInput, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=find_cancel_by_key, moves_money=True, policy_class="ask", amounts=("total",))

CONTRACTS = [CONTRACT]

DECLARES = {
    "approval_amounts": [NAME],
    "rights": {NAME: "reverse"},
    "uses": ["stock.preview_reverse?", "stock.reverse_movements?"],
    "tool_areas": {NAME: ToolPlace(area="purchase_orders", place=130)},
}
