"""Stock write-offs, behind the existing planned-release gate.

One owner-approved stock voucher records the actual FIFO/moving-average issue.
No selling price is a cost, no default warehouse settles an ambiguous holder,
and no zero-cost movement creates an empty ledger posting.

A write-off may name a lot, a serial number, a unit or a scan instead of only
typing the item. A named lot is taken; none named takes the lots in
first-expiry order, and an expired lot may be written off. Scans resolve
through the barcode store, quantities convert through the company units, and
lots come from the lot store; the stock count shares the warehouse rule and
the move carrier below. Where bins of the warehouse hold the item, the
write-off names the bin the goods leave, and the bin's quantity goes down
with the entry.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import Field, StringConstraints
from sqlalchemy import select

from erpclaw_core import integration, ledger, masters, models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import fmt_qty
from erpclaw_core.numbering import next_number
from erpclaw_core.units import stock_quantity

from . import service as s, tables as t
from .barcodes import resolve_barcode, scan_line
from .bin_rule import LineBin, at_bin, check_taken, follow, line_bin
from .entry_posting import EntryPostingError, entry_posting_lines
from .lots import find_lot, lots_on_hand
from .opening_stock import Number, _warehouse

NAME = "write_off_stock"
VOUCHER = "stock_write_off"
Reason = Annotated[str, StringConstraints(strip_whitespace=False, max_length=140)]


def carry_move_extras(move: s.Move, *, lot: dict | None = None, unit: str | None = None,
                      unit_qty: Decimal | None = None) -> None:
    """Carry the line's lot and unit on its move for the entry writer. A move
    the service already filled keeps its own; without the lot columns the
    values ride along and the writer ignores them."""
    if lot is not None:
        if getattr(move, "lot_id", None) is None:
            setattr(move, "lot_id", lot["id"])
        if getattr(move, "lot_number", None) is None:
            setattr(move, "lot_number", lot["number"])
        if getattr(move, "lot_expiry", None) is None:
            setattr(move, "lot_expiry", lot.get("expiry_date"))
    if unit is not None:
        if getattr(move, "unit", None) is None:
            setattr(move, "unit", unit)
        if getattr(move, "unit_qty", None) is None:
            setattr(move, "unit_qty", unit_qty)


def _format_day(value) -> str:
    """A lot expiry for a card: 30 Jun 2027."""
    if isinstance(value, str):
        value = dt.date.fromisoformat(value)
    if isinstance(value, dt.datetime):
        value = value.date()
    return f"{value.day} {value:%b %Y}"


class WriteOffStock(Input):
    item: str | None = Field(default=None, min_length=1, max_length=200)
    quantity: Number
    warehouse: str | None = Field(default=None, min_length=1, max_length=140)
    reason: Reason | None = None  # opaque owner text, including its spacing
    date: dt.date | None = None
    scan: str | None = Field(default=None, min_length=1, max_length=64,
                             description="The barcode text scanned for this write-off.")
    lot: str | None = Field(default=None, min_length=1, max_length=60,
                            description="The lot or batch number on the goods, only if the owner named one.")
    serial: str | None = Field(default=None, min_length=1, max_length=60,
                               description="The serial number of a single unit.")
    unit: str | None = Field(default=None, min_length=1, max_length=20,
                             description="The unit the quantity is in, e.g. box. Leave out for the item's stock unit.")
    bin: str | None = Field(default=None, min_length=1, max_length=40,
                            description="The bin the goods leave, only if the owner named one.")


@dataclass
class WriteOffPlan:
    date: dt.date
    period: dict
    item: dict
    move: s.Move
    moves: list[s.Move]
    accounts: dict[str, dict]
    lines: list[ledger.Line]
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]
    serial: str | None = None
    unit: str | None = None
    unit_qty: Decimal | None = None
    bin: LineBin | None = None


def holder_warehouse(ctx: Ctx, item: dict, said: str | None) -> dict:
    """Count/write-off rule: one positive holder, or ask; never sales defaults."""
    s.stock_item(ctx, item["id"])
    if said is not None:
        return _warehouse(ctx, said)
    warehouses = s.warehouses(ctx)
    if not warehouses:
        raise Refusal("These books have no warehouses; add a warehouse before recording stock movements.", "no_warehouse")
    quantities = {wh["id"]: s.on_hand(ctx, item["id"], wh["id"])[0] for wh in warehouses}
    holders = [wh for wh in warehouses if quantities[wh["id"]] > 0]
    if len(holders) == 1:
        return holders[0]
    choices = holders or warehouses
    labels = [f"{wh['name']} ({fmt_qty(quantities[wh['id']])} on hand)" for wh in choices]
    lead = f"{item['name']} is held in more than one warehouse" if holders else f"No warehouse holds {item['name']} on the books"
    raise Refusal(f"{lead}: {'; '.join(labels)}. Which warehouse?", "warehouse_ambiguous" if holders else "warehouse_missing",
                  options=labels, field="warehouse", choices=[{"label": label, "ref": wh["name"]}
                                                              for label, wh in zip(labels, choices)])


def _write_off_lot(ctx: Ctx, item: dict, wh: dict, lot: str, qty: Decimal) -> dict:
    """The named lot's row, after the write-off's lot rules: an unknown lot
    holds nothing, and a lot that holds less than asked is short, in the same
    words as the service's pick."""
    try:
        lot_row = find_lot(ctx, item["id"], lot)
    except Refusal as exc:
        if exc.code != "lot_unknown":
            raise
        lot_row = None
    if lot_row is None:
        raise Refusal(f"Lot {lot.strip()} of {item['name']} holds 0 in {wh['name']}, less than {fmt_qty(qty)}.",
                      "lot_short", field="lot", lot=lot.strip(), on_hand="0")
    hands = [h for h in lots_on_hand(ctx, item["id"], wh["id"], valued=False) if h.qty > 0]
    held = next((h.qty for h in hands if h.lot_id == lot_row["id"]), Decimal(0))
    if held < qty:
        raise Refusal(f"Lot {lot.strip()} of {item['name']} holds {fmt_qty(held)} in {wh['name']}, "
                      f"less than {fmt_qty(qty)}.", "lot_short",
                      field="lot", lot=lot.strip(), on_hand=fmt_qty(held))
    return lot_row


def plan_write_off(ctx: Ctx, inp: WriteOffStock, *, lock: bool = False) -> WriteOffPlan:
    """Resolve and value the complete write-off without writing or allocating."""
    if inp.item is None and inp.scan is None:
        raise Refusal("Name the item or scan its barcode.", "item_or_scan_required", field="item")
    if inp.scan is not None:
        if inp.item is None and inp.unit is None:
            try:
                found = resolve_barcode(ctx, inp.scan)
            except Refusal as exc:
                exc.data.setdefault("field", "scan")
                raise
            item, unit_name = found["item"], found["unit"]
        else:
            named = masters.find_item(ctx, inp.item) if inp.item is not None else None
            try:
                found = scan_line(ctx, inp.scan, named, inp.unit, "scan")
            except Refusal as exc:
                exc.data.setdefault("field", "scan")
                raise
            item, unit_name = found["item"], found["unit"]
    else:
        item = masters.find_item(ctx, inp.item)
        unit_name = inp.unit
    if item["kind"] != "stock":
        raise Refusal(f"{item['name']} is not kept in stock, so it cannot be written off as stock.", "item_not_stock")
    wh = holder_warehouse(ctx, item, inp.warehouse)
    when = inp.date or ctx.today
    period = ledger.open_period(ctx, when)
    counter = ledger.account_by_type(ctx, "stock_write_off")
    if unit_name is None or unit_name.strip() == "":
        qty, unit, unit_qty = inp.quantity, None, None
    else:
        try:
            out = stock_quantity(ctx, item, inp.quantity, unit_name.strip())
        except Refusal as exc:
            exc.data["field"] = "unit"
            raise
        qty, unit, unit_qty = out.stock_quantity, unit_name.strip(), inp.quantity
    lot_row = None
    if inp.lot is not None or inp.serial is not None:
        # An issue the books cannot cover is short before any lot or serial
        # rule is read, as the service reads them.
        snapshot = s._pair(ctx, {}, item["id"], wh["id"], when, lock=lock)
        if qty <= snapshot.qty:
            if inp.lot is not None and not item.get("lot_tracked"):
                raise Refusal(f"{item['name']} is not tracked by lot, so it takes no lot number ({inp.lot.strip()}).",
                              "lot_not_tracked", field="lot", item=item["name"], lot=inp.lot.strip())
            if inp.serial is not None and not item.get("serial_tracked"):
                raise Refusal(f"{item['name']} is not tracked by serial number, so it takes none ({inp.serial.strip()}).",
                              "serial_not_tracked", field="serial", item=item["name"], serial=inp.serial.strip())
            if inp.serial is not None and qty != 1:
                raise Refusal(f"Serial {inp.serial.strip()} is one unit: give quantity 1.",
                              "serial_quantity", field="quantity", serial=inp.serial.strip())
            if bool(item.get("lot_tracked")) and inp.lot is not None:
                lot_row = _write_off_lot(ctx, item, wh, inp.lot, qty)
    request = {"item": item["id"], "warehouse": wh["id"], "qty": qty}
    if inp.lot is not None:
        request["lot"] = inp.lot.strip()
    if inp.serial is not None:
        request["serial"] = inp.serial.strip()
    moves = s._issue_moves(ctx, [request], when, lock=lock, first_line=1, sale=False)
    for mv in moves:
        carry_move_extras(mv, lot=lot_row, unit=unit, unit_qty=unit_qty)
    move = moves[0]
    # the head is locked now, so the bins read below cannot move under this write-off
    place = line_bin(ctx, item["id"], wh["id"], inp.bin, required=True, into=False, field="bin")
    check_taken(ctx, item["id"], wh["id"], place, sum((mv.qty for mv in moves), Decimal(0)))
    inventory = s._inventory_account_row(ctx, move.pair.account, wh["name"])
    accounts = {inventory["id"]: inventory, counter["id"]: counter}
    try:
        posting = entry_posting_lines("write_off", moves, ctx.currency, {"stock_write_off": counter["id"]})
    except EntryPostingError as exc:
        raise Refusal(f"That quantity and its book cost cannot form a stock write-off: {exc}.", "write_off_value") from None
    lines = [ledger.Line(row["account"], debit=Decimal(row["debit"]), credit=Decimal(row["credit"])) for row in posting]
    if lines:
        ledger.check_post(ctx, when, VOUCHER, None, lines)
    rows = {("company", ctx.company_id), ("fiscal_year", period["fiscal_year_id"]), ("fiscal_period", period["id"]),
            ("item", item["id"]), ("stock_item", move.pair.item["id"]), ("stock_warehouse", wh["id"]),
            ("account", inventory["id"]), ("account", counter["id"])}
    for p in {id(mv.pair): mv.pair for mv in moves}.values():
        if p.head is not None:
            rows.add(("stock_head", p.head["id"]))
    if place is not None:
        rows.update(place.read_set)
    mode, external = integration.system_of_record(ctx, "accounting")
    codes = {}
    if mode == "external" and lines:
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids)
        )).scalars())
    return WriteOffPlan(when, dict(period), item, move, moves, accounts, lines, sorted(rows), mode, external, codes,
                        serial=inp.serial.strip() if inp.serial is not None else None, unit=unit, unit_qty=unit_qty,
                        bin=place)


def preview_write_off(ctx: Ctx, inp: WriteOffStock) -> Preview:
    plan = plan_write_off(ctx, inp)
    mv = plan.move
    total = sum((one.qty for one in plan.moves), Decimal(0))
    before = mv.qty_after + mv.qty
    sh = Shown(ctx.currency)
    sh.title("Write off stock")
    sh.line("Date", f"{plan.date.day} {plan.date:%b %Y}")
    source = mv.pair.wh["name"] if plan.bin is None else f"bin {plan.bin.code} of {mv.pair.wh['name']}"
    held = f"{fmt_qty(before)} on hand" if plan.bin is None else \
        f"{fmt_qty(plan.bin.qty)} in the bin, {fmt_qty(before)} on hand"
    if plan.unit is None:
        sh.line(at_bin(plan.item["name"], plan.bin), f"{fmt_qty(total)} {plan.item['unit']} from {source} ({held})")
    else:
        sh.line(at_bin(plan.item["name"], plan.bin), f"{fmt_qty(plan.unit_qty)} {plan.unit} ({fmt_qty(total)} "
                f"{plan.item['unit']}) from {source} ({held})")
    tracked = bool(plan.item.get("lot_tracked"))
    for row in plan.moves:
        number = getattr(row, "lot_number", None)
        if number is not None:
            expiry = getattr(row, "lot_expiry", None)
            when = f", expiring {_format_day(expiry)}" if expiry is not None else ", no expiry date"
            sh.line(f"Lot {number}", f"{fmt_qty(row.qty)} {plan.item['unit']} from lot {number}{when}")
        elif tracked:
            sh.line("No lot", f"{fmt_qty(row.qty)} {plan.item['unit']} with no lot")
    if plan.serial is not None:
        sh.line(f"Serial {plan.serial}", plan.serial)
    sh.line("Reason", inp.reason if inp.reason is not None else "No reason given")
    method = "FIFO" if mv.pair.item["method"] == "fifo" else "Moving average"
    sh.line("Stock cost", f"{method}: {sh.amount(sum((one.value for one in plan.moves), Decimal(0)))} {ctx.currency}")
    if not plan.lines:
        sh.line("Accounting destination", "No ledger posting")
        sh.book(f"The stock cost is less than {s.smallest_unit(ctx.currency)}; stock moves, but nothing posts to the ledger.")
    else:
        # Actual card fields enter core's approval digest; a state token alone does not.
        sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
                f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
        for line in plan.lines:
            account = plan.accounts[line.account_id]
            side, value = ("debit", line.debit) if line.debit else ("credit", line.credit)
            mapped = f" (external account {plan.codes[line.account_id]})" if plan.mode == "external" else ""
            sh.book(f"{account['number']} {account['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    # the approval amount: the stock cost that posts, nothing when it is below the smallest unit
    posted = sum((line.debit for line in plan.lines), Decimal(0))
    return Preview(card, token, needs=ApprovalNeeds(amount=posted))


def write_off_read_set(ctx: Ctx, inp: WriteOffStock) -> list[tuple[str, str]]:
    return plan_write_off(ctx, inp).read_set


def commit_write_off(ctx: Ctx, inp: WriteOffStock, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_write_off(ctx, inp, lock=True)
    s.check_fresh(ctx, list({id(mv.pair): mv.pair for mv in plan.moves}.values()), plan.read_set)
    voucher_id = new_id()
    if plan.lines:
        ledger.check_post(ctx, plan.date, VOUCHER, voucher_id, plan.lines)
    # First write follows all quantity, role, date, cost, destination and freshness checks.
    number = next_number(ctx, "SW", plan.date)
    ctx.conn.execute(t.voucher.insert().values(id=voucher_id, company_id=ctx.company_id, kind="write_off",
        number=number, posting_date=plan.date, reason=inp.reason, created_at=now()))
    written = []
    for line_no, mv in enumerate(plan.moves, 1):
        mv.line_no = line_no
        values = dict(id=new_id(), company_id=ctx.company_id, voucher_id=voucher_id, line_no=mv.line_no,
                      item_id=plan.item["id"], warehouse_id=mv.pair.wh["id"], currency=ctx.currency,
                      qty_moved=s.qty_text(mv.qty), counted_qty=None, books_qty=None, rate=None,
                      direction="out", value=mv.value)
        lot_id = getattr(mv, "lot_id", None)
        if lot_id is not None and "lot_id" in t.voucher_line.c:
            values["lot_id"] = lot_id
        if plan.unit is not None and "unit" in t.voucher_line.c:
            values["unit"] = plan.unit
            values["unit_qty"] = s.qty_text(plan.unit_qty)
        if plan.bin is not None:
            values["bin_id"] = plan.bin.bin_id
        ctx.conn.execute(t.voucher_line.insert().values(**values))
        written.append(s._entry_id(ctx, mv, plan.date, VOUCHER, voucher_id))
    follow(ctx, plan.item["id"], plan.move.pair.wh["id"], plan.bin, -sum((mv.qty for mv in plan.moves), Decimal(0)),
           written)
    if plan.lines:
        ledger.post(ctx, plan.date, VOUCHER, voucher_id, plan.lines, operation_key=key)
    sh = Shown(ctx.currency)
    total = sum((one.qty for one in plan.moves), Decimal(0))
    amount = sh.amount(sum((one.value for one in plan.moves), Decimal(0)), "value", number)
    no_post = " No ledger posting was needed." if not plan.lines else ""
    source = plan.move.pair.wh["name"] if plan.bin is None else f"bin {plan.bin.code} of {plan.move.pair.wh['name']}"
    if plan.unit is None:
        wrote = f"Wrote off {fmt_qty(total)} {plan.item['unit']} of {plan.item['name']} from {source}: "
    else:
        wrote = (f"Wrote off {fmt_qty(plan.unit_qty)} {plan.unit} ({fmt_qty(total)} {plan.item['unit']}) of "
                 f"{plan.item['name']} from {source}: ")
    return Result(f"{wrote}{amount} {ctx.currency} at book cost, {number}, dated {plan.date.day} {plan.date:%b %Y}.{no_post}",
                  {"voucher_type": VOUCHER, "voucher_id": voucher_id, "number": number,
                   "posting_date": plan.date.isoformat()}, [amount], sh.amounts)


def find_write_off(ctx: Ctx, key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == NAME
    )).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(NAME, "stock", "write", "Write off damaged, expired or lost stock at its actual book cost.",
    WriteOffStock, preview=preview_write_off, commit=commit_write_off, find_by_operation_key=find_write_off,
    read_set=write_off_read_set, planned=None, amounts=("value",), moves_money=True, policy_class="routine")
