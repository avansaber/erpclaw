"""Send goods back to a supplier against a purchase receipt, and list the returns.

A return names a purchase receipt (`PRN-`) and takes part of its accepted lines back out of stock
through the stock plugin's return pair. It debits stock received not billed by the receipt cost,
credits inventory by what left stock, and posts the gap between the two to the price variance
account. It moves no payable: the supplier credit is a second card. An orderless goods receipt
(`GR-`) has its own undo instead. A line may name the bin its goods leave; a line with none takes the
stock outside bins, which must cover the item's lines with no bin together.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import datetime as dt
import hashlib
import json
from decimal import Decimal

from pydantic import Field, model_validator
from sqlalchemy import select

from erpclaw_core import ledger, models as m
from erpclaw_core import units as core_units
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.masters import find_item, find_supplier
from erpclaw_core.money import MoneyError, fmt_qty, quantize, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service

from .order_tables import (purchase_order, purchase_order_line, purchase_receipt, purchase_receipt_line,
                           purchase_return, purchase_return_line)
from . import line_balance
from .progress import lock_order, recompute_status
from .receipt_reads import _money, _names, _show, find_purchase_receipt
from .tables import purchase_bill, purchase_bill_line

RETURN_NAME = "return_to_supplier"
LIST_NAME = "list_supplier_returns"
VOUCHER = "purchase_return"

_ZERO = Decimal(0)


def _stock(ctx: Ctx, service: str, payload: dict) -> dict:
    return call_service(ctx, "purchases", f"stock.{service}", payload)


class ReturnLineInput(Input):
    item: str | None = Field(default=None, min_length=1, max_length=200, description=(
        "The item as the owner named it; or line, the receipt line's number."))
    line: int | None = Field(default=None, ge=1, description=(
        "The receipt line's number, when the item is on two lines."))
    quantity: str = Field(max_length=20, description="How many go back, e.g. 2.")
    reason: str | None = Field(default=None, max_length=500, description=(
        "Why the goods go back, in the owner's words."))
    lot: str | None = Field(default=None, max_length=200, description="The lot, if the owner named one.")
    serial: str | None = Field(default=None, max_length=200, description="The serial, if the owner named one.")
    unit: str | None = Field(default=None, max_length=200, description="The unit, if the owner named one.")
    scan: str | None = Field(default=None, max_length=200, description="The scan, if the owner named one.")
    bin: str | None = Field(default=None, max_length=40, description=(
        "The bin the goods leave from, if the owner named one."))

    @model_validator(mode="after")
    def _item_or_line(self):
        if self.item is None and self.line is None:
            raise ValueError("Name the item or the receipt line number.")
        return self


class ReturnToSupplierInput(Input):
    receipt: str = Field(max_length=30, description=(
        "The purchase receipt's number (PRN-2026-00001) as the owner said it."))
    lines: list[ReturnLineInput] = Field(min_length=1, max_length=20)
    date: dt.date | None = Field(default=None, description="The return date, only if the owner said one.")


@dataclass(frozen=True)
class AskedLine:
    receipt_line: dict
    item_id: str
    item_name: str
    unit: str
    qty: Decimal
    reason: str | None
    extra: dict
    said: str | None = None


@dataclass(frozen=True)
class ReturnRequest:
    receipt: dict
    asked: tuple[AskedLine, ...]
    when: date
    filled: tuple = ()


@dataclass
class PlannedLine:
    asked: AskedLine
    receipt_cost: Decimal
    cost: Decimal
    ledger_lines: list[dict]
    card_rows: list[dict]
    left_after: Decimal


@dataclass
class ReturnPlan:
    request: ReturnRequest
    receipt: dict
    order: dict
    supplier: dict
    lines: list[PlannedLine]
    total: Decimal
    billed: set[str]
    posting: list
    accounts: dict[str, dict]
    read_set: list[tuple[str, str]]
    closings: tuple = ()  # the closing amounts of the order lines this return brings to all billed


def _parse_qty(raw: object, where: str) -> Decimal:
    try:
        qty = to_decimal(raw)
    except MoneyError:
        raise Refusal("A return quantity is a positive number, e.g. 2.", "bad_quantity",
                      field=where) from None
    if qty <= 0:
        raise Refusal("A return quantity is a positive number, e.g. 2.", "bad_quantity", field=where)
    return qty


def _receipt_lines(ctx: Ctx, receipt_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(purchase_receipt_line).where(
        purchase_receipt_line.c.company_id == ctx.company_id,
        purchase_receipt_line.c.receipt_id == receipt_id).order_by(
        purchase_receipt_line.c.line_no)).mappings()]


def _scan_unit(ctx: Ctx, scan: str, item: dict, unit: str | None) -> str | None:
    """The unit a scanned line is said in: the line's own, else the scan's (a piece code is in the stock
    unit). None when stock must judge the scan in its own words: an unknown code, a code of another item,
    or a scan in another unit than the line's."""
    try:
        found = _stock(ctx, "resolve_barcode", {"text": scan})
        if (found.get("item") or {}).get("id") != item["id"]:
            return None
        of_scan = found.get("unit") or item["unit"]
        if unit is None:
            return of_scan
        if (core_units.stock_quantity(ctx, item, Decimal(1), unit).factor
                != core_units.stock_quantity(ctx, item, Decimal(1), of_scan).factor):
            return None
    except Refusal:
        return None
    return unit


def _in_order_unit(ctx: Ctx, item: dict, qty: Decimal, unit: str | None, scan: str | None,
                   extra: dict) -> tuple[Decimal, dict, str | None]:
    """The line's quantity in the receipt's unit (an order line is in the item's stock unit), the fields
    stock gets with it, and the card's words for a quantity said in another unit ("1 box (12 each)").
    Stock gets the quantity in the receipt's unit and no other unit, so it takes it back at the receipt's
    cost for each of those units."""
    said = unit
    if scan is not None:
        said = _scan_unit(ctx, scan, item, unit)
        if said is None:
            return qty, extra, None
    if said is None:
        return qty, extra, None
    stock_qty = core_units.stock_quantity(ctx, item, qty, said).stock_quantity
    rest = {k: v for k, v in extra.items() if k not in ("unit", "scan")}
    if said == item["unit"]:
        return stock_qty, rest, None
    return stock_qty, rest, f"{fmt_qty(qty)} {said} ({fmt_qty(stock_qty)} {item['unit']})"


def _request(ctx: Ctx, inp: ReturnToSupplierInput) -> ReturnRequest:
    when = inp.date or ctx.today
    if when > ctx.today:
        raise Refusal("A return can't be dated in the future.", "future_date")
    filled = () if inp.date else ({"field": "date", "value": when.isoformat(), "why": "default",
                                   "text": "No date was read from your words; the card uses its default date."},)
    said = inp.receipt.strip()
    if said.upper().startswith("GR"):
        raise Refusal(f"{said} is not a purchase receipt against an order. "
                      "Undo it with reverse_goods_received.", "return_needs_order_receipt",
                      next_action="reverse_goods_received")
    receipt = find_purchase_receipt(ctx, said)
    lines = _receipt_lines(ctx, receipt["id"])
    order_line_ids = list({ln["order_line_id"] for ln in lines})
    order_lines = {r.id: r.item_id for r in ctx.conn.execute(
        select(purchase_order_line.c.id, purchase_order_line.c.item_id).where(
            purchase_order_line.c.company_id == ctx.company_id,
            purchase_order_line.c.id.in_(order_line_ids))).mappings()} if order_line_ids else {}
    item_ids = list(set(order_lines.values()))
    items = {r.id: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(item_ids))).mappings()} if item_ids else {}
    for ln in lines:
        ln["_item"] = items[order_lines[ln["order_line_id"]]]
    asked: list[AskedLine] = []
    for pos, entry in enumerate(inp.lines):
        qty = _parse_qty(entry.quantity, f"lines.{pos}.quantity")
        extra = {k: v for k, v in (("lot", entry.lot), ("serial", entry.serial), ("unit", entry.unit),
                                           ("scan", entry.scan), ("bin", entry.bin)) if v is not None}
        if entry.line is not None:
            hit = [ln for ln in lines if ln["line_no"] == entry.line]
            if not hit:
                raise Refusal(f"{receipt['number']} has no line {entry.line}.", "receipt_line_unknown")
            if entry.item is not None:
                item = find_item(ctx, entry.item)
                if hit[0]["_item"]["id"] != item["id"]:
                    raise Refusal(f"Line {entry.line} of {receipt['number']} is not {item['name']}.",
                                  "receipt_line_unknown")
            resolved = hit[0]
        else:
            item = find_item(ctx, entry.item or "")
            on = [ln for ln in lines if ln["_item"]["id"] == item["id"]]
            if not on:
                raise Refusal(f"{receipt['number']} has no {item['name']} on it.", "item_not_on_receipt")
            if len(on) > 1:
                labels = [f"line {ln['line_no']}: {fmt_qty(to_decimal(ln['accepted']))} accepted"
                          for ln in on]
                raise Refusal(f"{item['name']} is on {len(on)} lines of {receipt['number']}: "
                              f"{'; '.join(labels)}. Which line?", "line_ambiguous", options=labels,
                              field="line", choices=[{"label": lb, "ref": ln["line_no"]}
                                                     for lb, ln in zip(labels, on)])
            resolved = on[0]
        unit = (entry.unit or "").strip() or None
        scan = (entry.scan or "").strip() or None
        qty, extra, said = _in_order_unit(ctx, resolved["_item"], qty, unit, scan, extra)
        asked.append(AskedLine(resolved, resolved["_item"]["id"], resolved["_item"]["name"],
                               resolved["_item"].get("unit") or "", qty, entry.reason, extra, said))
    return ReturnRequest(receipt, tuple(asked), when, filled)


def _fresh_receipt(ctx: Ctx, receipt_id: str, *, lock: bool) -> dict:
    query = select(purchase_receipt).where(purchase_receipt.c.company_id == ctx.company_id,
                                           purchase_receipt.c.id == receipt_id)
    row = ctx.conn.execute(ledger.for_update(ctx, query) if lock else query).mappings().first()
    if row is None:
        raise Refusal("That receipt does not exist in this company.", "receipt_unknown")
    return dict(row)


def _stock_line_numbers(lines: list[dict]) -> dict[str, int]:
    """Each accepted receipt line's stock line: stock numbers the receipt's accepted lines in order."""
    return {ln["id"]: pos for pos, ln in enumerate(
        [ln for ln in sorted(lines, key=lambda r: r["line_no"]) if ln["stock_entry_id"] is not None], 1)}


def _summed(raw: list[dict]) -> dict[str, Decimal]:
    """Ledger lines from the stock service, summed per account as debit less credit."""
    net: dict[str, Decimal] = {}
    for ln in raw:
        net[ln["account"]] = net.get(ln["account"], _ZERO) + to_decimal(ln["debit"]) - to_decimal(ln["credit"])
    return {a: v for a, v in net.items() if v != 0}


def _bin_field(error: Refusal, pos: int) -> None:
    """Stock names the bin field of the one line it got; on the card it is the return line's own."""
    if error.data.get("field") == "bin":
        error.data["field"] = f"lines.{pos}.bin"


def _stock_line(ctx: Ctx, service: str, payload: dict, pos: int) -> dict:
    try:
        return _stock(ctx, service, payload)
    except Refusal as error:
        _bin_field(error, pos)
        raise


def _named_bin(asked: AskedLine) -> bool:
    return bool((asked.extra.get("bin") or "").strip())


def _pair_bins(ctx: Ctx, item_id: str, head_row: str, warehouses: list[str]) -> dict | None:
    """The bin figures of the warehouse whose stock head of the item is this row: stock names the head a return
    takes from in its read set, and the bin figures name it in theirs."""
    for warehouse_id in warehouses:
        found = _stock(ctx, "bin_quantities", {"item": item_id, "warehouse": warehouse_id})
        if ["stock_head", head_row] in found["read_set"]:
            return found
    return None


def _receipt_bins(request: ReturnRequest, receipt_bins: list[dict | None]) -> None:
    """Return lines that name no bin and leave the bin their receipt put the goods into (stock says which, with
    what it holds): two or more such lines of one item and bin must fit in it together, so the commit cannot refuse
    what the card allowed. The first line that goes past it is refused as `bin_required`, in stock's words."""
    groups: dict[tuple[str, str], list[int]] = {}
    for pos, asked in enumerate(request.asked):
        if receipt_bins[pos] is not None:
            groups.setdefault((asked.item_id, receipt_bins[pos]["code"]), []).append(pos)
    for (_, code), positions in groups.items():
        held, taken = to_decimal(receipt_bins[positions[0]]["held"]), _ZERO
        for pos in positions:
            asked = request.asked[pos]
            taken += asked.qty
            if taken > held:
                raise Refusal(f"The receipt put {asked.item_name} into bin {code}, which now holds {fmt_qty(held)} "
                              f"{asked.unit}; this return takes {fmt_qty(taken)}. Name the bin the goods leave "
                              "from.", "bin_required", item=asked.item_name, bins=[code], field=f"lines.{pos}.bin")


def _outside_bins(ctx: Ctx, request: ReturnRequest, heads: list[str | None],
                  warehouses: dict[str, list[str]], receipt_bins: list[dict | None]) -> set[tuple[str, str]]:
    """Return lines that name no bin, and whose receipt put the goods into no bin, take the stock outside bins of
    their warehouse. Stock checks each line on its own; two or more such lines of one item and warehouse must fit
    there together, so the commit, which writes the lines one after another, cannot refuse what the card allowed.
    The first line that goes past it is refused as `bin_required`, in stock's words. Gives the rows the figures came
    from."""
    _receipt_bins(request, receipt_bins)
    groups: dict[tuple[str, str], list[int]] = {}
    for pos, asked in enumerate(request.asked):
        if heads[pos] is not None and not _named_bin(asked) and receipt_bins[pos] is None:
            groups.setdefault((asked.item_id, heads[pos]), []).append(pos)
    rows: set[tuple[str, str]] = set()
    for (item_id, head_row), positions in groups.items():
        if len(positions) < 2:
            continue
        found = _pair_bins(ctx, item_id, head_row, warehouses[item_id])
        if found is None:
            continue
        rows.update(tuple(r) for r in found["read_set"])
        held = [b for b in found["bins"] if to_decimal(b["qty"]) > 0]
        if not held:
            continue
        outside, taken = to_decimal(found["unassigned_qty"]), _ZERO
        for pos in positions:
            asked = request.asked[pos]
            taken += asked.qty
            if taken <= outside:
                continue
            unit = asked.unit
            places = ", ".join(f"{b['code']} ({b['qty']} {unit})" for b in held)
            word = "bin" if len(held) == 1 else "bins"
            left = fmt_qty(max(outside, _ZERO))
            raise Refusal(f"{asked.item_name} in {found['warehouse_name']} is in {word} {places}; only {left} {unit} "
                          "are outside a bin. Name the bin the goods leave from.", "bin_required",
                          item=asked.item_name, warehouse=found["warehouse_name"], bins=[b["code"] for b in held],
                          outside=left, field=f"lines.{pos}.bin")
    return rows


def plan_return(ctx: Ctx, request: ReturnRequest, *, lock: bool = False) -> ReturnPlan:
    receipt = _fresh_receipt(ctx, request.receipt["id"], lock=lock)
    if receipt["status"] == "cancelled":
        raise Refusal(f"{receipt['number']} is cancelled, so nothing can be returned against it.",
                      "receipt_cancelled")
    lines = _receipt_lines(ctx, receipt["id"])
    accepted = {ln["id"]: to_decimal(ln["accepted"]) for ln in lines}
    by_id = {ln["id"]: ln for ln in lines}
    returned_rows = ctx.conn.execute(select(purchase_return_line).where(
        purchase_return_line.c.company_id == ctx.company_id,
        purchase_return_line.c.receipt_line_id.in_(list(by_id)))).mappings() if by_id else []
    returned = {lid: _ZERO for lid in by_id}
    for row in returned_rows:
        returned[row["receipt_line_id"]] += to_decimal(row["quantity"])
    asked_qty: dict[str, Decimal] = {}
    for asked in request.asked:
        asked_qty[asked.receipt_line["id"]] = asked_qty.get(asked.receipt_line["id"], _ZERO) + asked.qty
    for lid, qty in asked_qty.items():
        left = accepted[lid] - returned[lid]
        if qty > left:
            ln = by_id[lid]
            item = next(a.item_name for a in request.asked if a.receipt_line["id"] == lid)
            raise Refusal(f"Line {ln['line_no']} of {receipt['number']} has {fmt_qty(left)} of {item} still "
                          f"to return (of {fmt_qty(accepted[lid])} accepted), less than {fmt_qty(qty)}.",
                          "return_above_received")
    bill_rows = [dict(r) for r in ctx.conn.execute(select(
        purchase_bill_line.c.id, purchase_bill_line.c.receipt_line_id, purchase_bill_line.c.bill_id).where(
        purchase_bill_line.c.company_id == ctx.company_id,
        purchase_bill_line.c.receipt_line_id.in_(list(by_id)))).mappings()] if by_id else []
    billed_bill_ids = [b["bill_id"] for b in bill_rows]
    live_bills = set(ctx.conn.execute(select(purchase_bill.c.id).where(
        purchase_bill.c.company_id == ctx.company_id, purchase_bill.c.status == "submitted",
        purchase_bill.c.id.in_(billed_bill_ids))).scalars()) if billed_bill_ids else set()
    billed = {b["receipt_line_id"] for b in bill_rows if b["bill_id"] in live_bills}
    stock_lines = _stock_line_numbers(lines)
    srnb = ledger.account_by_type(ctx, "stock_received_not_billed")
    variance = ledger.account_by_type(ctx, "purchase_price_variance")
    planned, read_set, on_hand, heads, stocked, receipt_bins = [], set(), {}, [], {}, []
    for pos, asked in enumerate(request.asked):
        lid = asked.receipt_line["id"]
        payload = {"voucher_type": VOUCHER, "voucher": "preview",
                   "posting_date": request.when.isoformat(),
                   "original": {"voucher": receipt["id"], "line": stock_lines[lid]},
                   "qty": fmt_qty(asked.qty), **asked.extra}
        out = _stock_line(ctx, "preview_return_out", payload, pos)
        if asked.item_id not in on_hand:
            held = _stock(ctx, "stock_on_hand", {"item": asked.item_id})
            on_hand[asked.item_id] = (sum((to_decimal(w["qty"]) for w in held["warehouses"]), _ZERO),
                                      [tuple(r) for r in held["read_set"]])
            stocked[asked.item_id] = [w["warehouse"] for w in held["warehouses"] if to_decimal(w["qty"]) > 0]
        total_held, held_rows = on_hand[asked.item_id]
        read_set.update(tuple(r) for r in out["read_set"])
        read_set.update(held_rows)
        heads.append(next((r[1] for r in out["read_set"] if r[0] == "stock_head"), None))
        receipt_bins.append(out.get("receipt_bin"))
        planned.append(PlannedLine(asked, to_decimal(out["receipt_cost"]), to_decimal(out["cost"]),
                                   out["ledger_lines"], out.get("card_rows") or [], total_held - asked.qty))
    read_set.update(_outside_bins(ctx, request, heads, stocked, receipt_bins))
    total = sum((p.receipt_cost for p in planned), _ZERO)
    cost = sum((p.cost for p in planned), _ZERO)
    inventory = _summed([ln for p in planned for ln in p.ledger_lines])
    posting = [ledger.Line(srnb["id"], debit=total)] if total != 0 else []
    for account_id in sorted(inventory):
        net = inventory[account_id]
        posting.append(ledger.Line(account_id, debit=net if net > 0 else _ZERO,
                                   credit=-net if net < 0 else _ZERO))
    gap = cost - total
    if gap > 0:
        posting.append(ledger.Line(variance["id"], debit=gap))
    elif gap < 0:
        posting.append(ledger.Line(variance["id"], credit=-gap))
    if not posting:
        raise Refusal("That return comes to nothing at the currency's smallest unit.", "nothing_to_return")
    ledger.check_post(ctx, request.when, VOUCHER, None, posting)
    account_ids = list({ln.account_id for ln in posting})
    accounts = {r.id: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(account_ids))).mappings()}
    order = dict(ctx.conn.execute(select(purchase_order).where(
        purchase_order.c.company_id == ctx.company_id,
        purchase_order.c.id == receipt["order_id"])).mappings().one())
    supplier = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == receipt["supplier_id"])).mappings().one())
    period = dict(ledger.open_period(ctx, request.when))
    read_set.update({("purchase_receipt", receipt["id"]), ("purchase_order", order["id"]),
                     ("party", supplier["id"]), ("account", srnb["id"]), ("account", variance["id"]),
                     ("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"])})
    read_set.update(("purchase_receipt_line", lid) for lid in by_id)
    read_set.update(("item", a.item_id) for a in request.asked)
    read_set.update(("account", a) for a in inventory)
    read_set.update(("purchase_bill_line", b["id"]) for b in bill_rows)
    read_set.update(("purchase_bill", bid) for bid in billed_bill_ids)
    closings = tuple(line_balance.planned(ctx, request.when, _after_return(ctx, by_id, planned), read_set))
    return ReturnPlan(request, receipt, order, supplier, planned, total, billed, posting, accounts,
                      sorted(read_set), closings)


def _after_return(ctx: Ctx, by_id: dict, planned: list) -> dict:
    """The rows of each order line the return touches, with the return's units and values taken off."""
    back: dict[str, tuple] = {}
    for item in planned:
        lid = item.asked.receipt_line["id"]
        qty, value = back.get(lid, (_ZERO, _ZERO))
        back[lid] = (qty + item.asked.qty, value + item.receipt_cost)
    after = line_balance.read(ctx, [by_id[lid]["order_line_id"] for lid in back])
    return {key: line_balance.changed(rows, returned=back) for key, rows in after.items()}


def _preview_card(ctx: Ctx, plan: ReturnPlan) -> Preview:
    from erpclaw_core.contracts import ApprovalNeeds

    sh = Shown(ctx.currency)
    sh.title("Return goods to a supplier")
    sh.line("Receipt", plan.receipt["number"])
    sh.line("Supplier", plan.supplier["name"])
    sh.line("Date", _show(plan.request.when))
    for item in plan.lines:
        value = f"{sh.amount(item.receipt_cost)} {ctx.currency}"
        if item.asked.said:
            value = f"{item.asked.said}: {value}"
        if item.asked.reason:
            value += f", {item.asked.reason}"
        sh.line(item.asked.item_name, value)
    sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    for item in plan.lines:
        unit = f" {item.asked.unit}" if item.asked.unit else ""
        sh.line(f"{item.asked.item_name} on hand after", f"{fmt_qty(item.left_after)}{unit}")
    for item in plan.lines:
        for row in item.card_rows:
            sh.line(row["label"], row["value"])
    line_balance.show(sh, list(plan.closings), ctx.currency)
    if plan.billed:
        sh.line("Supplier credit", "The supplier credit is a second card.")
    for line in plan.posting:
        account = plan.accounts[line.account_id]
        side, value = ("debit", line.debit) if line.debit else ("credit", line.credit)
        sh.book(f"{account['number']} {account['name']}: {side} {sh.amount(value)} {ctx.currency}")
    for entry in plan.request.filled:
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                       sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def preview(ctx: Ctx, inp: ReturnToSupplierInput) -> Preview:
    return _preview_card(ctx, plan_return(ctx, _request(ctx, inp)))


def read_set(ctx: Ctx, inp: ReturnToSupplierInput) -> list[tuple[str, str]]:
    return plan_return(ctx, _request(ctx, inp)).read_set


def _result(ctx: Ctx, number: str, receipt_number: str, supplier_name: str, total: Decimal) -> Result:
    sh = Shown(ctx.currency)
    total_text = f"{sh.amount(total, 'total', number)} {ctx.currency}"
    return Result(f"Returned goods to {supplier_name} against {receipt_number} as {number}: {total_text}.",
                  {"number": number, "total": format(quantize(total, ctx.currency), "f")},
                  [total_text], sh.amounts)


def commit(ctx: Ctx, inp: ReturnToSupplierInput, key: str) -> Result:
    request = _request(ctx, inp)
    number = next_number(ctx, "RTN", request.when)
    ledger.lock_chain(ctx)
    order = lock_order(ctx, request.receipt["order_id"])
    plan = plan_return(ctx, request, lock=True)
    rid = new_id()
    ctx.conn.execute(purchase_return.insert().values(
        id=rid, company_id=ctx.company_id, number=number, receipt_id=plan.receipt["id"],
        supplier_id=plan.receipt["supplier_id"], return_date=request.when, currency=ctx.currency,
        total=plan.total, operation_key=key, created_at=now()))
    stock_lines = _stock_line_numbers(_receipt_lines(ctx, plan.receipt["id"]))
    outs = []
    for pos, item in enumerate(plan.lines):
        payload = {"voucher_type": VOUCHER, "voucher": rid, "posting_date": request.when.isoformat(),
                   "original": {"voucher": plan.receipt["id"],
                                "line": stock_lines[item.asked.receipt_line["id"]]},
                   "qty": fmt_qty(item.asked.qty), **item.asked.extra}
        outs.append(_stock_line(ctx, "return_out", payload, pos))
    receipt_total = sum((to_decimal(o["receipt_cost"]) for o in outs), _ZERO)
    cost_total = sum((to_decimal(o["cost"]) for o in outs), _ZERO)
    inventory = _summed([ln for o in outs for ln in o["ledger_lines"]])
    srnb = ledger.account_by_type(ctx, "stock_received_not_billed")
    variance = ledger.account_by_type(ctx, "purchase_price_variance")
    posting = [ledger.Line(srnb["id"], debit=receipt_total)] if receipt_total != 0 else []
    for account_id in sorted(inventory):
        net = inventory[account_id]
        posting.append(ledger.Line(account_id, debit=net if net > 0 else _ZERO,
                                   credit=-net if net < 0 else _ZERO))
    gap = cost_total - receipt_total
    if gap > 0:
        posting.append(ledger.Line(variance["id"], debit=gap))
    elif gap < 0:
        posting.append(ledger.Line(variance["id"], credit=-gap))
    for pos, (item, out) in enumerate(zip(plan.lines, outs), 1):
        ctx.conn.execute(purchase_return_line.insert().values(
            id=new_id(), company_id=ctx.company_id, return_id=rid,
            receipt_line_id=item.asked.receipt_line["id"], currency=ctx.currency, line_no=pos,
            quantity=item.asked.qty, value=to_decimal(out["receipt_cost"]), cost=to_decimal(out["cost"]),
            reason=item.asked.reason, stock_entry_id=out["entry_id"]))
    ledger.post(ctx, request.when, VOUCHER, rid, posting)
    line_balance.settle(ctx, [item.asked.receipt_line["order_line_id"] for item in plan.lines], VOUCHER, rid,
                        request.when)
    recompute_status(ctx, order)
    audit(ctx, "return_to_supplier", "purchase_return", rid,
          detail={"number": number, "receipt": plan.receipt["number"], "total": str(receipt_total)})
    return _result(ctx, number, plan.receipt["number"], plan.supplier["name"], receipt_total)


def return_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(purchase_return).where(
        purchase_return.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    found = dict(row)
    receipt = dict(ctx.conn.execute(select(purchase_receipt).where(
        purchase_receipt.c.id == found["receipt_id"])).mappings().one())
    supplier = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == found["supplier_id"])).scalar_one_or_none()
    return _result(ctx, found["number"], receipt["number"], supplier or found["supplier_id"],
                   to_decimal(found["total"]))


class ListSupplierReturns(Input):
    supplier: str | None = Field(default=None, max_length=200, description=(
        "Supplier name, if the owner named one."))
    receipt: str | None = Field(default=None, max_length=30, description=(
        "A purchase receipt number, to list only its returns."))


def run_list_returns(ctx: Ctx, inp: ListSupplierReturns) -> Result:
    who, supplier_id = "", None
    if inp.supplier is not None:
        supplier = find_supplier(ctx, inp.supplier)
        supplier_id = supplier["id"]
        who = f" for {supplier['name']}"
    receipt_id, receipt_number = None, None
    if inp.receipt is not None:
        receipt = find_purchase_receipt(ctx, inp.receipt)
        receipt_id, receipt_number = receipt["id"], receipt["number"]
        who += f" on {receipt_number}"
    query = select(purchase_return).where(purchase_return.c.company_id == ctx.company_id)
    if supplier_id is not None:
        query = query.where(purchase_return.c.supplier_id == supplier_id)
    if receipt_id is not None:
        query = query.where(purchase_return.c.receipt_id == receipt_id)
    rows = [dict(r) for r in ctx.conn.execute(query).mappings()]
    if not rows:
        return Result(f"Supplier returns{who}: none.", {"count": 0, "rows": []})
    rows.sort(key=lambda r: (r["return_date"], r["number"]), reverse=True)
    more = len(rows) > 50
    shown = rows[:50]
    receipt_nos = {r.id: r.number for r in ctx.conn.execute(select(
        purchase_receipt.c.id, purchase_receipt.c.number).where(
        purchase_receipt.c.company_id == ctx.company_id,
        purchase_receipt.c.id.in_(list({r["receipt_id"] for r in shown})))).all()}
    supplier_names = _names(ctx, [{"supplier_id": r["supplier_id"]} for r in shown], "supplier_id", m.party)
    home = all(r["currency"] == ctx.currency for r in shown)
    sh = Shown(ctx.currency)
    total_all = sum((to_decimal(r["total"]) for r in shown), _ZERO)
    sum_text = f"{sh.amount(total_all, 'total')} {ctx.currency}" if home else ""
    head = f"Supplier returns{who}: {len(shown)}"
    if more:
        head += " (first 50 shown; ask for one supplier to narrow it)"
    text = [head + (f". Total {sum_text}." if home else ".")]
    for row in shown:
        rs = Shown(row["currency"])
        row_text = f"{rs.amount(to_decimal(row['total']), 'total', row['number'])} {row['currency']}"
        text.append(f"  {row['number']}  {_show(row['return_date'])}  "
                    f"{supplier_names.get(row['supplier_id'], row['supplier_id']):<18}  "
                    f"{receipt_nos.get(row['receipt_id'], '?'):<14}  {row_text:>14}")
        sh.amounts += rs.amounts
    data = {"count": len(shown),
            "rows": [{"number": r["number"], "receipt": receipt_nos.get(r["receipt_id"]),
                      "supplier": supplier_names.get(r["supplier_id"], r["supplier_id"]),
                      "date": r["return_date"].isoformat(),
                      "total": _money(r["total"], r["currency"])} for r in shown]}
    figures = [sum_text] if home else []
    return Result("\n".join(text), data, figures, sh.amounts)


RETURN_CONTRACT = WriteContract(RETURN_NAME, "purchases", "write",
    "Send goods back to a supplier against a purchase receipt. The supplier credit is a second card.",
    ReturnToSupplierInput, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=return_by_key,
    moves_money=True, policy_class="routine", amounts=("total",))

LIST_CONTRACT = Contract(LIST_NAME, "purchases", "read",
    "List returns to suppliers, newest first, for one supplier or one receipt.",
    ListSupplierReturns, run=run_list_returns, amounts=("total",))

CONTRACTS = [RETURN_CONTRACT, LIST_CONTRACT]
SERVICES: list = []
REPORTS: list = []

DECLARES: dict = {
    "tool_areas": {RETURN_NAME: ToolPlace(area="purchase_orders", place=160),
                   LIST_NAME: ToolPlace(area="purchase_orders", place=170)},
    "rights": {RETURN_NAME: "reverse"},
    "approval_amounts": [RETURN_NAME],
    "posting_types": {VOUCHER: PostingType(moves="protected", label="a supplier return",
                                           undo="receive the goods again against the order",
                                           undo_action=None, source=None, direct_lines_move=False)},
    # the bin move a return out of a bin makes is declared once for the plugin, with the receipt's (receipts.py)
    "uses": ["stock.preview_return_out?", "stock.return_out?", "stock.stock_on_hand?",
             "stock.resolve_barcode?", "stock.bin_quantities?"],
}
