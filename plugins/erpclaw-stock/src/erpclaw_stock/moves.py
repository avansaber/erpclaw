"""Stock moves between warehouses, at the source's book cost.

One approved voucher carries goods from a source warehouse to a target warehouse. Each line leaves the source by its
item's cost method, as a write-off values it (FIFO takes, or the moving average), and enters the target at that same
value as one new layer, with the same lots and serials, so the total stock value does not change. The posting debits
the target's inventory account and credits the source's; both lines show even when the two warehouses share one
account, and a move of zero value posts nothing. A move may name a store request: then its warehouses are the
request's, each item is on it, and no line sends more than the request still has open. Where bins of the source hold
an item, its line names the bin the goods leave; a line may name the target's bin they go into, else they arrive
unassigned. Each bin's quantity moves with the entries.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import integration, ledger, masters, models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.money import fmt_qty
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.units import stock_quantity

from . import lots, serials, service as s, tables as t
from .bin_rule import LineBin, at_bin, check_taken, follow, line_bin
from .opening_stock import Number, _warehouse
from .stock_requests import find_request, open_quantities, same_warehouse

NAME = "move_stock"
VOUCHER = "stock_move"
SERIES = "MV"
ZERO = Decimal(0)
METHODS = {"fifo": "FIFO", "moving_average": "moving average"}


class MoveLine(Input):
    item: str = Field(min_length=1, max_length=200, description="The item name as stored.")
    quantity: Number = Field(description="How many to move, in the line's unit.")
    unit: str | None = Field(default=None, min_length=1, max_length=20,
                             description="A unit of the item's category; left out, its stock unit.")
    lot: str | None = Field(default=None, min_length=1, max_length=60,
                            description="The lot to move; left out, lots go by first expiry.")
    serial: str | None = Field(default=None, min_length=1, max_length=60,
                               description="The serial number of the one unit to move.")
    from_bin: str | None = Field(default=None, min_length=1, max_length=40,
                                 description="The source's bin the goods leave, only if the owner named one.")
    to_bin: str | None = Field(default=None, min_length=1, max_length=40,
                               description="The target's bin the goods go into, only if the owner named one.")


class MoveStock(Input):
    source: str | None = Field(default=None, min_length=1, max_length=140,
                               description="The warehouse that sends; left out, the request's.")
    target: str | None = Field(default=None, min_length=1, max_length=140,
                               description="The warehouse that receives; left out, the request's.")
    lines: list[MoveLine] = Field(min_length=1, max_length=20)
    request: str | None = Field(default=None, min_length=1, max_length=40,
                                description="The store request sent against, such as REQ-2026-00001.")
    date: dt.date | None = Field(default=None, description="The move date; left out, today.")


@dataclass
class Line:
    """One line of the move: the item, the quantity as said and in stock units, and its moves at each end."""
    number: int
    item: dict
    said: Decimal
    unit: str
    stock_qty: Decimal
    converted: bool
    lot_tracked: bool
    outs: list[s.Move] = field(default_factory=list)
    ins: list[s.Move] = field(default_factory=list)
    from_bin: LineBin | None = None
    to_bin: LineBin | None = None

    @property
    def value(self) -> Decimal:
        return sum((mv.value for mv in self.outs), ZERO)

    @property
    def method(self) -> str:
        return METHODS[self.outs[0].pair.item["method"]]


@dataclass
class MovePlan:
    date: dt.date
    source: dict
    target: dict
    request: dict | None
    filled: list[str]
    lines: list[Line]
    pairs: list[s.Pair]
    accounts: dict[str, dict]
    posting: list[ledger.Line]
    total: Decimal
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]


def _request(ctx: Ctx, said: str, source: dict | None,
             target: dict | None) -> tuple[dict, dict, dict, list[str]]:
    """The named request, and the move's warehouses checked against it (a warehouse left out is the request's).

    Two moves against one request meet on the source head, which the approval locks before the card is recomputed,
    so the second sees the first one's quantities without a lock of its own here.
    """
    request = find_request(ctx, said)
    asked_from = s.warehouse(ctx, request["source_warehouse_id"])
    asked_to = s.warehouse(ctx, request["target_warehouse_id"])
    filled = [name for name, given in (("source", source), ("target", target)) if given is None]
    source, target = source or asked_from, target or asked_to
    if not (same_warehouse(source, asked_from) and same_warehouse(target, asked_to)):
        raise Refusal(f"{request['number']} asks for stock from {asked_from['name']} to {asked_to['name']}, "
                      f"not from {source['name']} to {target['name']}.", "request_warehouses_differ",
                      request=request["number"], source=asked_from["name"], target=asked_to["name"])
    return request, source, target, filled


def _asked(ctx: Ctx, request: dict) -> dict[str, Decimal]:
    """What the request asks for, by item, in its line order."""
    return dict(ctx.conn.execute(select(t.request_line.c.item_id, t.request_line.c.qty).where(
        t.request_line.c.company_id == ctx.company_id, t.request_line.c.request_id == request["id"]
    ).order_by(t.request_line.c.line_no)).all())


def _arrival(ctx: Ctx, pairs: dict, out: s.Move, target: dict, when: dt.date, *, lock: bool) -> s.Move:
    """The target's side of one issued move: the same quantity, value, lot and serial, as one new layer."""
    p = s._pair(ctx, pairs, out.pair.item["item_id"], target["id"], when, lock=lock)
    mv = s.Move(p, "in", out.qty, out.value, out.line_no, layer=p.item["method"] == "fifo", lot_id=out.lot_id,
                lot_number=out.lot_number, lot_expiry=out.lot_expiry, serial_id=out.serial_id,
                serial_number=out.serial_number)
    s._apply(p, mv)
    return mv


def plan_move(ctx: Ctx, inp: MoveStock, *, lock: bool = False) -> MovePlan:
    """Check, resolve and value the whole move without writing or taking a number."""
    when = inp.date or ctx.today
    period = ledger.open_period(ctx, when)
    source = _warehouse(ctx, inp.source) if inp.source is not None else None
    target = _warehouse(ctx, inp.target) if inp.target is not None else None
    request, filled, asked, left = None, [], {}, {}
    if inp.request is not None:
        request, source, target, filled = _request(ctx, inp.request, source, target)
        asked, left = _asked(ctx, request), open_quantities(ctx, request["number"])
    for name, given in (("source", source), ("target", target)):
        if given is None:
            words = "sends" if name == "source" else "receives"
            raise Refusal(f"Which warehouse {words} the stock?", "warehouse_missing", field=name)
    if same_warehouse(source, target):
        raise Refusal(f"{source['name']} cannot send stock to itself; name two warehouses.", "same_warehouse")
    lines: list[Line] = []
    sending: dict[str, Decimal] = {}
    for number, said in enumerate(inp.lines, 1):
        item = masters.find_item(ctx, said.item)
        if item["kind"] != "stock":
            raise Refusal(f"{item['name']} is a service item, so it cannot be moved as stock.", "item_not_stock")
        if request is not None and item["id"] not in asked:
            names = [s.company_item(ctx, item_id)["name"] for item_id in asked]
            raise Refusal(f"{item['name']} is not on {request['number']}; it asks for {', '.join(names)}.",
                          "request_item_unknown", item=item["name"], options=names, field=f"lines.{number - 1}.item",
                          choices=[{"label": name, "ref": name} for name in names])
        qty, unit = said.quantity, item["unit"]
        if said.unit is not None:
            qty, unit = stock_quantity(ctx, item, said.quantity, said.unit).stock_quantity, said.unit.strip()
        if request is not None:
            sending[item["id"]] = sending.get(item["id"], ZERO) + qty
            if sending[item["id"]] > left[item["id"]]:
                rest, wanted = fmt_qty(left[item["id"]]), fmt_qty(asked[item["id"]])
                raise Refusal(f"Only {rest} of the {wanted} {item['name']} asked for in {request['number']} are "
                              "still open.", "request_exceeded", item=item["name"], open=rest, asked=wanted)
        marks = lots.item_marks(ctx, item["id"])
        lots.check_allowed(item["name"], marks, said.lot, None)
        if said.lot is not None and marks.tracked:
            lots.find_lot(ctx, item["id"], said.lot)
        lines.append(Line(number, item, said.quantity, unit, qty, said.unit is not None, marks.tracked))
    issued = s._issue_moves(ctx, [{"item": line.item["id"], "warehouse": source["id"], "qty": line.stock_qty,
                                   "lot": said.lot, "serial": said.serial}
                                  for line, said in zip(lines, inp.lines)], when, lock=lock, sale=False)
    arriving: dict = {}
    for line in lines:
        line.outs = [mv for mv in issued if mv.line_no == line.number]
        line.ins = [_arrival(ctx, arriving, mv, target, when, lock=lock) for mv in line.outs]
    # both heads of each line are locked now, so the bins read below cannot move under this move
    taken: dict[tuple[str, str], Decimal] = {}
    for line, said in zip(lines, inp.lines):
        at = f"lines.{line.number - 1}"
        line.from_bin = line_bin(ctx, line.item["id"], source["id"], said.from_bin, required=True, into=False,
                                 field=f"{at}.from_bin")
        line.to_bin = line_bin(ctx, line.item["id"], target["id"], said.to_bin, required=False, into=True,
                               field=f"{at}.to_bin")
        if line.from_bin is not None:
            key = (line.item["id"], line.from_bin.bin_id)
            taken[key] = taken.get(key, ZERO) + line.stock_qty
            check_taken(ctx, line.item["id"], source["id"], line.from_bin, taken[key])
    pairs = list({id(mv.pair): mv.pair for line in lines for mv in (*line.outs, *line.ins)}.values())
    accounts = {row["id"]: row for row in (s._inventory_account_row(ctx, wh["account_id"], wh["name"])
                                           for wh in (target, source))}
    total = sum((line.value for line in lines), ZERO)
    posting = []
    if total != 0:
        posting = [ledger.Line(target["account_id"], debit=total), ledger.Line(source["account_id"], credit=total)]
        ledger.check_post(ctx, when, VOUCHER, None, posting)
    rows = {("company", ctx.company_id), ("fiscal_year", period["fiscal_year_id"]), ("fiscal_period", period["id"]),
            ("stock_warehouse", source["id"]), ("stock_warehouse", target["id"])}
    rows |= {("item", line.item["id"]) for line in lines} | {("account", aid) for aid in accounts}
    for p in pairs:
        rows |= {("stock_item", p.item["id"]), ("account", p.account)}
        if p.head is not None:
            rows.add(("stock_head", p.head["id"]))
    if request is not None:
        rows.add((t.request.name, request["id"]))
    for line in lines:
        for place in (line.from_bin, line.to_bin):
            if place is not None:
                rows.update(place.read_set)
    mode, external = integration.system_of_record(ctx, "accounting")
    codes: dict[str, str] = {}
    if mode == "external" and posting:
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids))).scalars())
    return MovePlan(when, source, target, request, filled, lines, pairs, accounts, posting, total, sorted(rows),
                    mode, external, codes)


def _row(sh: Shown, row: dict) -> None:
    """A lot row as its maker gives it: its quantity figures, then the line."""
    for figure in row.get("figures", []):
        sh.quantity(figure["text"])
    sh.line(row["label"], row["value"])


def preview_move(ctx: Ctx, inp: MoveStock) -> Preview:
    plan = plan_move(ctx, inp)
    source, target = plan.source["name"], plan.target["name"]
    sh = Shown(ctx.currency)
    sh.title("Move stock")
    sh.line("Date", f"{plan.date.day} {plan.date:%b %Y}")
    sh.line("From", source)
    sh.line("To", target)
    if plan.request is not None:
        sh.line("Request", plan.request["number"])
    for line in plan.lines:
        said, value = sh.quantity(fmt_qty(line.said)), sh.amount(line.value)
        sh.line(line.item["name"], f"{said} {line.unit} from {source} to {target} at book cost ({line.method}): "
                f"{value} {ctx.currency}")
        if line.converted:
            said, stock_text = sh.quantity(fmt_qty(line.said)), sh.quantity(fmt_qty(line.stock_qty))
            row = lots.unit_card_row(said, line.unit, stock_text, line.item["unit"])
            sh.line(row["label"], row["value"])
        if line.lot_tracked:
            for row in lots.lot_card_rows([lots.Pick(mv.lot_id, mv.lot_number, mv.lot_expiry, mv.qty)
                                           for mv in line.outs], line.item["unit"]):
                _row(sh, row)
        for mv in line.outs:
            if mv.serial_number is not None:
                row = serials.issue_row(mv.serial_number)
                sh.line(row["label"], row["value"])
        for place, wh, sign, words in ((line.from_bin, source, -1, "out of"), (line.to_bin, target, 1, "into")):
            if place is not None:
                after = sh.quantity(fmt_qty(place.qty + sign * line.stock_qty))
                sh.line(at_bin(line.item["name"], place), f"{fmt_qty(line.stock_qty)} {line.item['unit']} {words} "
                        f"bin {place.code} of {wh}: {after} {line.item['unit']} there after the move")
    sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    if not plan.posting:
        sh.line("Accounting destination", "No ledger posting")
        sh.book(f"The moved stock is worth less than {s.smallest_unit(ctx.currency)} at book cost; stock moves, "
                "but nothing posts to the ledger.")
    else:
        sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
                f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
        for posting_line in plan.posting:
            account = plan.accounts[posting_line.account_id]
            side, value = ("debit", posting_line.debit) if posting_line.debit else ("credit", posting_line.credit)
            mapped = f" (external account {plan.codes[posting_line.account_id]})" if plan.mode == "external" else ""
            sh.book(f"{account['number']} {account['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    if inp.date is None:
        iso = plan.date.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    for name in plan.filled:
        shown = plan.source["name"] if name == "source" else plan.target["name"]
        sh.filled(name, shown, "from_request",
                  f"{shown}: you did not send {name}, and {plan.request['number']} names it.")
    card = sh.card()
    moves = [(mv.pair.item["item_id"], mv.pair.wh["id"], mv.direction, str(mv.qty), str(mv.value), mv.line_no,
              mv.lot_id, mv.serial_id) for line in plan.lines for mv in (*line.outs, *line.ins)]
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set, "moves": moves},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def move_read_set(ctx: Ctx, inp: MoveStock) -> list[tuple[str, str]]:
    return plan_move(ctx, inp).read_set


def commit_move(ctx: Ctx, inp: MoveStock, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_move(ctx, inp, lock=True)
    s.check_fresh(ctx, plan.pairs, plan.read_set)
    voucher_id = new_id()
    if plan.posting:
        ledger.check_post(ctx, plan.date, VOUCHER, voucher_id, plan.posting)
    number = next_number(ctx, "MV", plan.date)
    ctx.conn.execute(t.voucher.insert().values(id=voucher_id, company_id=ctx.company_id, kind="move",
                                               number=number, posting_date=plan.date, reason=None, created_at=now()))
    ctx.conn.execute(t.move.insert().values(id=new_id(), company_id=ctx.company_id, voucher_id=voucher_id,
                                            source_warehouse_id=plan.source["id"],
                                            target_warehouse_id=plan.target["id"],
                                            request_id=plan.request["id"] if plan.request is not None else None))
    for line in plan.lines:
        outs = [s._entry_id(ctx, mv, plan.date, VOUCHER, voucher_id) for mv in line.outs]
        ins = [s._entry_id(ctx, mv, plan.date, VOUCHER, voucher_id) for mv in line.ins]
        follow(ctx, line.item["id"], plan.source["id"], line.from_bin, -line.stock_qty, outs)
        follow(ctx, line.item["id"], plan.target["id"], line.to_bin, line.stock_qty, ins)
    if plan.posting:
        ledger.post(ctx, plan.date, VOUCHER, voucher_id, plan.posting, operation_key=key)
    sh = Shown(ctx.currency)
    amount = sh.amount(plan.total, "value", number)
    no_post = " No ledger posting was needed." if not plan.posting else ""
    return Result(f"Moved stock {number}: {amount} {ctx.currency} at book cost.{no_post}",
                  {"voucher_type": VOUCHER, "voucher_id": voucher_id, "number": number,
                   "posting_date": plan.date.isoformat()}, [amount], sh.amounts)


CONTRACT = WriteContract(NAME, "stock", "write", "Move stock from one warehouse to another at book cost.",
    MoveStock, preview=preview_move, commit=commit_move,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    read_set=move_read_set, planned=None, amounts=("value",), moves_money=True, policy_class="routine")

CONTRACTS = [CONTRACT]
SERVICES = []

DECLARES = {
    "series": [SERIES],
    "voucher_types": [VOUCHER],
    "posting_types": {VOUCHER: PostingType(moves="protected", label="a stock move", undo="cancel the stock movement",
                                           undo_action="cancel_stock_movement", source="that stock move")},
    "tool_areas": {NAME: ToolPlace(area="stock", place=70)},
    "approval_amounts": [NAME],
}
