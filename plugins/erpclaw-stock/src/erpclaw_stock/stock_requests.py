"""Store requests between warehouses.

One warehouse asks another for goods. The ask moves no stock and posts
nothing; a later move sends the goods against it. This module holds the
write that records the ask and the read that shows it with what was
sent so far.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, CardAmount, Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result

from . import service as s
from . import tables as t
from .opening_stock import _warehouse

NAME = "request_stock"
READ_NAME = "get_stock_request"


def _request_tables():
    """The store request tables, as the stock tables module defines them."""
    return t.request, t.request_line


def same_warehouse(source: dict, target: dict) -> bool:
    """Whether two warehouse rows are the same warehouse."""
    return source["id"] == target["id"]


def _move_table():
    """The move table, which names the request each move sends against."""
    return t.move


def _number(value):
    return s.parse_qty(value)


Number = Annotated[Decimal, BeforeValidator(_number)]


class RequestLine(Input):
    item: str = Field(min_length=1, max_length=200,
                      description="The item name exactly as said.")
    quantity: Number = Field(description="How many are asked for, in the item's stock unit.")


class RequestStock(Input):
    source: str = Field(min_length=1, max_length=140,
                        description="The warehouse that should send the goods.")
    target: str = Field(min_length=1, max_length=140,
                        description="The warehouse that asks for the goods.")
    lines: list[RequestLine] = Field(min_length=1, max_length=20)

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class GetStockRequest(Input):
    request: str = Field(min_length=1, max_length=40,
                         description="The request number, such as REQ-2026-00001.")


@dataclass
class PlannedLine:
    item: dict
    qty: Decimal
    qty_text: str


@dataclass
class RequestPlan:
    when: date
    source: dict
    target: dict
    lines: list[PlannedLine]
    read_set: list[tuple[str, str]]


def _plan(ctx: Ctx, inp: RequestStock) -> RequestPlan:
    source = _warehouse(ctx, inp.source)
    target = _warehouse(ctx, inp.target)
    if same_warehouse(source, target):
        raise Refusal(f"{source['name']} cannot ask itself for stock; name two warehouses.",
                      "same_warehouse")
    seen: set[str] = set()
    planned: list[PlannedLine] = []
    rows: set[tuple[str, str]] = {("company", ctx.company_id), ("stock_warehouse", source["id"]),
                                  ("stock_warehouse", target["id"])}
    for line in inp.lines:
        item = masters.find_item(ctx, line.item)
        if item["kind"] != "stock":
            raise Refusal(f"{item['name']} is a service item, so it cannot be asked for as stock.",
                          "item_not_stock")
        if item["id"] in seen:
            raise Refusal(f"{item['name']} appears twice in that request; give one quantity for it.",
                          "request_duplicate")
        seen.add(item["id"])
        rows.add(("item", item["id"]))
        planned.append(PlannedLine(item, line.quantity, fmt_qty(line.quantity)))
    return RequestPlan(ctx.today, source, target, planned, sorted(rows))


def preview_request(ctx: Ctx, inp: RequestStock) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Ask for stock")
    sh.line("From", plan.source["name"])
    sh.line("To", plan.target["name"])
    for line in plan.lines:
        sh.line(line.item["name"], f"{line.qty_text} {line.item['unit']}")
    sh.book("Nothing posts to the books: a request moves no stock.")
    card = sh.card()
    for pos, line in enumerate(plan.lines):
        card.amounts.append(CardAmount("lines", 2 + pos, line.item["name"], "quantity", line.qty_text,
                                       ctx.currency))
    token = hashlib.sha256(json.dumps(
        {"card": card.as_dict(), "rows": plan.read_set, "source": plan.source["id"],
         "target": plan.target["id"],
         "lines": [(line.item["id"], str(line.qty)) for line in plan.lines]},
        sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def request_read_set(ctx: Ctx, inp: RequestStock) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read_set


def commit_request(ctx: Ctx, inp: RequestStock, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = _plan(ctx, inp)
    s.check_fresh(ctx, [], plan.read_set)
    number = next_number(ctx, "REQ", plan.when)
    request_tbl, line_tbl = _request_tables()
    request_id = new_id()
    ctx.conn.execute(request_tbl.insert().values(
        id=request_id, company_id=ctx.company_id, number=number, request_date=plan.when,
        source_warehouse_id=plan.source["id"], target_warehouse_id=plan.target["id"],
        created_at=now()))
    for pos, line in enumerate(plan.lines, 1):
        ctx.conn.execute(line_tbl.insert().values(
            id=new_id(), company_id=ctx.company_id, request_id=request_id, line_no=pos,
            item_id=line.item["id"], qty=line.qty_text))
    return Result(f"Asked {plan.source['name']} for stock: {number}.", {"number": number}, [], [])


def find_request(ctx: Ctx, number: str) -> dict:
    """The request row for its number, or a refusal when unknown."""
    request_tbl, _ = _request_tables()
    row = ctx.conn.execute(select(request_tbl).where(
        request_tbl.c.company_id == ctx.company_id, request_tbl.c.number == number.strip()
    )).mappings().first()
    if row is None:
        raise Refusal(f"I can't find a stock request called '{number}'.", "request_unknown")
    return dict(row)


def _sent_by_item(ctx: Ctx, request_id: str, target_id: str) -> dict[str, Decimal]:
    """What live moves for the request brought into the target, by item.

    Only `in` entries of moves that name the request count, and a move
    whose entries were reversed counts nothing.
    """
    move_tbl = _move_table()
    voucher_ids = [r[0] for r in ctx.conn.execute(select(move_tbl.c.voucher_id).where(
        move_tbl.c.company_id == ctx.company_id, move_tbl.c.request_id == request_id)).all()]
    if not voucher_ids:
        return {}
    entry = t.entry
    rows = ctx.conn.execute(select(entry.c.item_id, entry.c.qty, entry.c.id).where(
        entry.c.company_id == ctx.company_id, entry.c.voucher_id.in_(voucher_ids),
        entry.c.direction == "in", entry.c.warehouse_id == target_id)).all()
    if not rows:
        return {}
    reversed_ids = {r[0] for r in ctx.conn.execute(select(entry.c.reverses_entry_id).where(
        entry.c.company_id == ctx.company_id,
        entry.c.reverses_entry_id.in_([r[2] for r in rows]))).all()} if rows else set()
    sent: dict[str, Decimal] = {}
    for item_id, qty, entry_id in rows:
        if entry_id in reversed_ids:
            continue
        sent[item_id] = sent.get(item_id, Decimal(0)) + qty
    return sent


def open_quantities(ctx: Ctx, number: str) -> dict[str, Decimal]:
    """Each line's still-open quantity by item id: asked less sent."""
    header = find_request(ctx, number)
    _, line_tbl = _request_tables()
    lines = ctx.conn.execute(select(line_tbl).where(
        line_tbl.c.company_id == ctx.company_id, line_tbl.c.request_id == header["id"]
    ).order_by(line_tbl.c.line_no)).mappings().all()
    sent = _sent_by_item(ctx, header["id"], header["target_warehouse_id"])
    out: dict[str, Decimal] = {}
    for line in lines:
        asked = line["qty"]
        got = sent.get(line["item_id"], Decimal(0))
        rest = asked - got
        out[line["item_id"]] = rest if rest > 0 else Decimal(0)
    return out


def run_get_request(ctx: Ctx, inp: GetStockRequest) -> Result:
    header = find_request(ctx, inp.request)
    _, line_tbl = _request_tables()
    lines = ctx.conn.execute(select(line_tbl).where(
        line_tbl.c.company_id == ctx.company_id, line_tbl.c.request_id == header["id"]
    ).order_by(line_tbl.c.line_no)).mappings().all()
    source = s.warehouse(ctx, header["source_warehouse_id"])
    target = s.warehouse(ctx, header["target_warehouse_id"])
    sent = _sent_by_item(ctx, header["id"], header["target_warehouse_id"])
    names: dict[str, str] = {}
    units: dict[str, str] = {}
    for line in lines:
        item = s.company_item(ctx, line["item_id"])
        names[line["item_id"]] = item["name"]
        units[line["item_id"]] = item["unit"]
    filled = all(sent.get(line["item_id"], Decimal(0)) >= line["qty"]
                   for line in lines) if lines else False
    status = "filled" if filled else "open"
    parts = [f"{header['number']} from {source['name']} to {target['name']}: {status}."]
    amounts: list[Amount] = []
    figures: list[str] = []
    for line in lines:
        asked_text = fmt_qty(line["qty"])
        got_text = fmt_qty(sent.get(line["item_id"], Decimal(0)))
        parts.append(f"{names[line['item_id']]}: asked {asked_text} {units[line['item_id']]}, "
                     f"sent {got_text} {units[line['item_id']]}.")
        amounts.append(Amount("requested", names[line["item_id"]], asked_text, ctx.currency,
                              kind="quantity"))
        amounts.append(Amount("sent", names[line["item_id"]], got_text, ctx.currency, kind="quantity"))
        figures += [asked_text, got_text]
    return Result(" ".join(parts),
                  {"number": header["number"], "source": source["name"], "target": target["name"],
                   "status": status}, figures, amounts)


REQUEST_STOCK = WriteContract(
    NAME, "stock", "write", "Ask another warehouse for goods; it moves no stock.",
    RequestStock, preview=preview_request, commit=commit_request,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    read_set=request_read_set,
    amounts=(), moves_money=False, policy_class="routine",
    no_date_reason={"en": "asking for stock posts nothing."})

GET_STOCK_REQUEST = Contract(
    READ_NAME, "stock", "read", "Show a store request with asked and sent quantities.",
    GetStockRequest, run=run_get_request, amounts=("requested", "sent"))

CONTRACTS = [REQUEST_STOCK, GET_STOCK_REQUEST]
SERVICES = []

DECLARES = {
    "series": ["REQ"],
    "tool_areas": {"request_stock": ToolPlace(area="stock", place=80),
                   "get_stock_request": ToolPlace(area="stock", place=90)},
}
