"""Stock-owned opening balances, behind the existing planned-release gate.

The books' first fiscal date is authoritative. This producer only runs within
core's real approved-card commit; it never creates accounts or uses Trusted.
Chat rate grounding and database qualification remain separate activation gates.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import integration, ledger, masters, models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, ServiceModel, Shown, WriteContract
from erpclaw_core.money import fmt_qty
from erpclaw_core.numbering import next_number
from erpclaw_core.previews import CardRow, PostingLine, PreviewBase
from erpclaw_core.setup import books_start

from . import service as s, tables as t
from .entry_posting import EntryPostingError, entry_posting_lines

NAME = "record_opening_stock"
VOUCHER = "stock_opening"


def opening_stock_way(ctx: Ctx) -> str | None:
    """How opening stock entered, if at all: "file" when an opening stock voucher posts against the temporary
    opening account, "hand" for any other opening voucher, else none."""
    try:
        voucher_ids = ctx.conn.execute(select(t.voucher.c.id).where(
            t.voucher.c.company_id == ctx.company_id, t.voucher.c.kind == "opening")).scalars().all()
        if not voucher_ids:
            return None
        clearing_ids = ctx.conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.account_type == "opening_clearing")).scalars().all()
        if clearing_ids:
            hit = ctx.conn.execute(select(m.ledger_entry.c.id).join(
                m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).where(
                m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
                m.posting.c.voucher_id.in_(voucher_ids),
                m.ledger_entry.c.account_id.in_(clearing_ids)).limit(1)).first()
            if hit is not None:
                return "file"
        return "hand"
    except AssertionError as exc:
        if "Unexpected read boundary" not in str(exc):
            raise
        return None


def _number(value):
    # The stock parser rejects floats, bools, exponents, nonfinite and off-scale
    # values before Pydantic could coerce or round them.
    return s.parse_qty(value)


Number = Annotated[Decimal, BeforeValidator(_number)]


class OpeningLine(Input):
    item: str = Field(min_length=1, max_length=200)
    warehouse: str = Field(min_length=1, max_length=140)
    quantity: Number
    rate: Number  # always supplied by the owner; never the item's selling price


class RecordOpeningStock(Input):
    lines: list[OpeningLine] = Field(min_length=1, max_length=20)
    date: dt.date | None = None  # discrepancy only, never the posting date


@dataclass
class OpeningPlan:
    date: dt.date
    year: dict
    period: dict
    items: list[dict]
    moves: list[s.Move]
    rates: list[Decimal]
    accounts: dict[str, dict]
    lines: list[ledger.Line]
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]


def _books_start(ctx: Ctx) -> tuple[dt.date, dict, dict]:
    """The day the books start, with the fiscal year and the open period that hold it."""
    when = books_start(ctx)
    year = ctx.conn.execute(select(m.fiscal_year).where(
        m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.start_date <= when,
        m.fiscal_year.c.end_date >= when
    ).order_by(m.fiscal_year.c.start_date, m.fiscal_year.c.id).limit(1)).mappings().first()
    if year is None:
        raise Refusal("These books have no fiscal year for their first day; set up the books before opening stock.",
                      "no_fiscal_year")
    try:
        period = ledger.open_period(ctx, when)
    except Refusal as exc:
        if exc.code != "period_closed":
            raise
        raise Refusal(f"Opening stock is dated {when.day} {when:%b %Y}, when these books start, "
                      "and that period is closed. Ask your accountant how to bring in the opening value.", "opening_period_closed") from None
    return when, dict(year), dict(period)


def _warehouse(ctx: Ctx, said: str) -> dict:
    # Core's existing raw/exact/ambiguous/near-name rules, without choosing a
    # partial name or silently using the item's/company's default warehouse.
    return masters.match_noted(ctx, s.warehouses(ctx), said, "warehouse")


def _never_moved(ctx: Ctx, item: dict, wh: dict, *, lock: bool) -> bool:
    """The pair never moved (False), or each of its movements is undone and nothing is left (True): then the
    opening balance is the first figure that stands there, and no undone pair blocks its day. One movement that
    stands refuses."""
    head = s.head(ctx, item["id"], wh["id"], lock=lock)
    moved = ctx.conn.execute(select(t.entry.c.id).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.item_id == item["id"],
        t.entry.c.warehouse_id == wh["id"]
    ).limit(1)).first()
    if head is None and moved is None:
        return False
    if moved is not None and head is not None and head["qty"] == 0 and head["value"] == 0 \
            and _each_undone(ctx, item, wh):
        return True
    raise Refusal(f"{item['name']} already has stock movements in {wh['name']}, so it can't take an opening "
                  "balance there. Once each of them is undone, the opening balance can be recorded.",
                  "opening_stock_moved")


def _each_undone(ctx: Ctx, item: dict, wh: dict) -> bool:
    """Whether each stock entry of the pair is an undo or has one."""
    e, undo = t.entry, t.entry.alias("undo")
    standing = ctx.conn.execute(select(e.c.id).where(
        e.c.company_id == ctx.company_id, e.c.item_id == item["id"], e.c.warehouse_id == wh["id"],
        e.c.reverses_entry_id.is_(None),
        ~select(undo.c.id).where(undo.c.reverses_entry_id == e.c.id).exists()
    ).limit(1)).first()
    return standing is None


def _lot_refusal(item: dict) -> Refusal:
    return Refusal(f"{item['name']} is tracked by lot, and an opening stock balance takes no lot. "
                   "Receive it with its lots instead.", "opening_stock_lot")


def plan_opening(ctx: Ctx, inp: RecordOpeningStock, *, lock: bool = False) -> OpeningPlan:
    """Resolve and preflight the entire voucher; never allocate numbers or write."""
    if opening_stock_way(ctx) == "file":
        raise Refusal("Opening stock came from a file in this move; add this one by file too.",
                      "open_items_by_import")
    when, year, period = _books_start(ctx)
    counter = ledger.account_by_type(ctx, "opening_balance")
    accounts = {counter["id"]: counter}
    rows = {("company", ctx.company_id), ("fiscal_year", year["id"]),
            ("fiscal_period", period["id"]), ("account", counter["id"])}
    items, moves, rates, pairs = [], [], [], set()
    for n, line in enumerate(inp.lines, 1):
        item = masters.find_item(ctx, line.item)
        if item["kind"] != "stock":
            raise Refusal(f"{item['name']} is a service item, so it cannot have opening stock.", "item_not_stock")
        if item.get("lot_tracked"):
            raise _lot_refusal(item)
        wh = _warehouse(ctx, line.warehouse)
        pair = (item["id"], wh["id"])
        if pair in pairs:
            raise Refusal(f"{item['name']} in {wh['name']} appears twice in that opening stock; give one figure for it.", "duplicate_stock_pair")
        pairs.add(pair)
        undone = _never_moved(ctx, item, wh, lock=lock)
        mv = s._receipt_move(ctx, item["id"], wh["id"], line.quantity, line.rate, when, lock=lock,
                             each_undone=undone)
        mv.line_no = n
        # The existing movement path checks role/company; this lookup also gives
        # the card its stored account name. ledger.check_post checks frozen/group.
        account = s._inventory_account_row(ctx, mv.pair.account, wh["name"])
        accounts[account["id"]] = account
        rows.update({("item", item["id"]), ("stock_item", mv.pair.item["id"]),
                     ("stock_warehouse", wh["id"]), ("account", account["id"])})
        if mv.pair.head is not None:
            rows.add(("stock_head", mv.pair.head["id"]))
        items.append(item)
        moves.append(mv)
        rates.append(line.rate)
    try:
        posting = entry_posting_lines("opening", moves, ctx.currency, {"opening_balance": counter["id"]})
    except EntryPostingError as exc:
        raise Refusal(f"Those quantities and unit costs cannot form an opening-stock posting: {exc}.",
                      "opening_stock_value") from None
    lines = [ledger.Line(p["account"], debit=Decimal(p["debit"]), credit=Decimal(p["credit"])) for p in posting]
    ledger.check_post(ctx, when, VOUCHER, None, lines)
    mode, external = integration.system_of_record(ctx, "accounting")
    codes = {}
    if mode == "external":
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        mappings = ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids)
        )).scalars()
        rows.update(("account_map", key) for key in mappings)
    return OpeningPlan(when, year, period, items, moves, rates, accounts, lines, sorted(rows), mode, external, codes)


def preview_opening(ctx: Ctx, inp: RecordOpeningStock) -> Preview:
    plan = plan_opening(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record opening stock")
    sh.line("Date", f"Opening stock dated {plan.date.day} {plan.date:%b %Y} (when these books start)")
    if inp.date is not None and inp.date != plan.date:
        sh.line("Date you supplied", f"You said {inp.date.day} {inp.date:%b %Y}; opening stock always carries "
                "the date the books start.")
    for item, mv, rate in zip(plan.items, plan.moves, plan.rates):
        sh.line(item["name"], f"{fmt_qty(mv.qty)} {item['unit']} in {mv.pair.wh['name']} at "
                f"{sh.unit_price(rate)} {ctx.currency} per {item['unit']}: {sh.amount(mv.value)} {ctx.currency}")
    total = sum((ln.debit for ln in plan.lines), Decimal(0))
    sh.line("Total", f"{sh.amount(total)} {ctx.currency}")
    # Core digests the actual card, not Preview.state_token. Bind the destination
    # visibly; its setter takes the same company-chain lock as approval/posting.
    sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
            f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
    for ln in plan.lines:
        acc = plan.accounts[ln.account_id]
        side, value = ("debit", ln.debit) if ln.debit else ("credit", ln.credit)
        mapped = f" (external account {plan.codes[ln.account_id]})" if plan.mode == "external" else ""
        sh.book(f"{acc['number']} {acc['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set,
        "moves": [(mv.pair.item["id"], mv.pair.wh["id"], mv.pair.item["method"],
                   str(mv.qty), str(mv.value)) for mv in plan.moves]}, sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=total))


def opening_read_set(ctx: Ctx, inp: RecordOpeningStock) -> list[tuple[str, str]]:
    return plan_opening(ctx, inp).read_set


def write_opening_rows(ctx: Ctx, plan: OpeningPlan, voucher_id: str, number: str,
                       posting_type: str, posting_voucher_id: str) -> None:
    ctx.conn.execute(t.voucher.insert().values(id=voucher_id, company_id=ctx.company_id,
        kind="opening", number=number, posting_date=plan.date, reason=None, created_at=now()))
    for item, mv, rate in zip(plan.items, plan.moves, plan.rates):
        ctx.conn.execute(t.voucher_line.insert().values(id=new_id(), company_id=ctx.company_id,
            voucher_id=voucher_id, line_no=mv.line_no, item_id=item["id"], warehouse_id=mv.pair.wh["id"],
            currency=ctx.currency, qty_moved=mv.qty, counted_qty=None, books_qty=None,
            rate=rate, direction=mv.direction, value=mv.value))
        s._entry_id(ctx, mv, plan.date, posting_type, posting_voucher_id)

def next_opening_stock_number(ctx: Ctx, posting_date: dt.date) -> str:
    """The next number of the shared opening-stock series (hand and file openings are one series).
    The only caller of next_number with "OS"."""
    return next_number(ctx, "OS", posting_date)


def commit_opening(ctx: Ctx, inp: RecordOpeningStock, key: str) -> Result:
    # Core has claimed the card and locked chain/period/read-set before this call.
    s.authorize(ctx, None, NAME)
    plan = plan_opening(ctx, inp, lock=True)
    s.check_fresh(ctx, [mv.pair for mv in plan.moves], plan.read_set)
    voucher_id = new_id()
    ledger.check_post(ctx, plan.date, VOUCHER, voucher_id, plan.lines)
    # First write only after every line, account, period and complete posting is valid.
    # Opening stock has its own series in the company's fiscal year.
    number = next_opening_stock_number(ctx, plan.date)
    write_opening_rows(ctx, plan, voucher_id, number, VOUCHER, voucher_id)
    ledger.post(ctx, plan.date, VOUCHER, voucher_id, plan.lines, operation_key=key)
    sh = Shown(ctx.currency)
    total = sum((ln.debit for ln in plan.lines), Decimal(0))
    amount = sh.amount(total, "value", number)
    return Result(f"Recorded opening stock {number}, dated {plan.date.day} {plan.date:%b %Y}: "
                  f"{amount} {ctx.currency}.",
                  {"voucher_type": VOUCHER, "voucher_id": voucher_id, "number": number,
                   "posting_date": plan.date.isoformat()}, [amount], sh.amounts)


def find_opening(ctx: Ctx, key: str) -> Result | None:
    # The existing atomic outcome is the replay record, scoped to this company
    # and actual contract; a number prefix never identifies a voucher kind.
    o, a = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(o.c.result_json).join(a, a.c.id == o.c.approval_id).where(
        o.c.company_id == ctx.company_id, o.c.key == key, o.c.status == "committed", a.c.contract == NAME
    )).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


class OpeningFileLine(ServiceModel):
    item: str
    warehouse: str
    quantity: str
    rate: str


class OpeningFileInput(ServiceModel):
    lines: list[OpeningFileLine] = Field(min_length=1, max_length=500)


class OpeningFileDetail(ServiceModel):
    item: str
    warehouse: str
    quantity: str
    rate: str
    value: str


class OpeningFileOutput(PreviewBase):
    number: str | None = None
    voucher_id: str | None = None
    total: str
    details: list[OpeningFileDetail]


def _with_line(exc: Refusal, n: int) -> Refusal:
    data = dict(exc.data)
    data["line"] = n
    return Refusal(exc.message, exc.code, exc.options, capability=exc.capability, **data)


def plan_file_opening(ctx: Ctx, inp: OpeningFileInput, *, lock: bool = False) -> OpeningPlan:
    """Resolve and preflight a file's opening stock against the temporary opening account."""
    if opening_stock_way(ctx) == "hand":
        raise Refusal("The opening position already holds stock; import the rest by hand or wipe the books first.",
                      "open_items_by_opening")
    when, year, period = _books_start(ctx)
    counter = ledger.account_by_type(ctx, "opening_clearing")
    accounts = {counter["id"]: counter}
    rows = {("company", ctx.company_id), ("fiscal_year", year["id"]),
            ("fiscal_period", period["id"]), ("account", counter["id"])}
    items, moves, rates, pairs = [], [], [], set()
    for n, line in enumerate(inp.lines, 1):
        try:
            qty = s.parse_qty(line.quantity, "quantity")
            rate = s.parse_qty(line.rate, "rate")
        except Refusal as exc:
            raise _with_line(exc, n) from None
        try:
            item = masters.find_item(ctx, line.item)
            if item["kind"] != "stock":
                raise Refusal(f"{item['name']} is a service item, so it cannot have opening stock.",
                              "item_not_stock")
            if item.get("lot_tracked"):
                raise _lot_refusal(item)
            wh = _warehouse(ctx, line.warehouse)
            pair = (item["id"], wh["id"])
            if pair in pairs:
                raise Refusal(f"{item['name']} in {wh['name']} appears twice in that opening stock; "
                              "give one figure for it.", "duplicate_stock_pair")
            pairs.add(pair)
            undone = _never_moved(ctx, item, wh, lock=lock)
            mv = s._receipt_move(ctx, item["id"], wh["id"], qty, rate, when, lock=lock, each_undone=undone)
            mv.line_no = n
            account = s._inventory_account_row(ctx, mv.pair.account, wh["name"])
        except Refusal as exc:
            raise _with_line(exc, n) from None
        accounts[account["id"]] = account
        rows.update({("item", item["id"]), ("stock_item", mv.pair.item["id"]),
                     ("stock_warehouse", wh["id"]), ("account", account["id"])})
        if mv.pair.head is not None:
            rows.add(("stock_head", mv.pair.head["id"]))
        items.append(item)
        moves.append(mv)
        rates.append(rate)
    try:
        posting = entry_posting_lines("opening", moves, ctx.currency, {"opening_balance": counter["id"]})
    except EntryPostingError as exc:
        raise Refusal(f"Those quantities and unit costs cannot form an opening-stock posting: {exc}.",
                      "opening_stock_value") from None
    lines = [ledger.Line(p["account"], debit=Decimal(p["debit"]), credit=Decimal(p["credit"])) for p in posting]
    ledger.check_post(ctx, when, VOUCHER, None, lines)
    mode, external = integration.system_of_record(ctx, "accounting")
    codes = {}
    if mode == "external":
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        mappings = ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids))).scalars()
        rows.update(("account_map", key) for key in mappings)
    return OpeningPlan(when, year, period, items, moves, rates, accounts, lines, sorted(rows), mode, external, codes)


def _file_output(ctx: Ctx, plan: OpeningPlan, number: str | None, voucher_id: str | None) -> dict:
    total = sum((ln.debit for ln in plan.lines), Decimal(0))
    total_text = str(total)
    lines = [PostingLine(account_number=plan.accounts[ln.account_id]["number"],
                         account_name=plan.accounts[ln.account_id]["name"],
                         debit=str(ln.debit), credit=str(ln.credit)).model_dump()
             for ln in plan.lines]
    details = [{"item": item["name"], "warehouse": mv.pair.wh["name"], "quantity": str(mv.qty),
                "rate": str(rate), "value": str(mv.value)}
               for item, mv, rate in zip(plan.items, plan.moves, plan.rates)]
    rows = [("Date", plan.date.isoformat()), ("Total", f"{total_text} {ctx.currency}")]
    return {
        "number": number,
        "voucher_id": voucher_id,
        "total": total_text,
        "details": details,
        "lines": lines,
        "read_set": [list(r) for r in plan.read_set],
        "card_rows": [CardRow(label=label, value=value).model_dump() for label, value in rows],
    }


def preview_opening_stock(ctx: Ctx, inp: OpeningFileInput) -> dict:
    plan = plan_file_opening(ctx, inp, lock=False)
    return _file_output(ctx, plan, None, None)


def make_opening_stock(ctx: Ctx, inp: OpeningFileInput) -> dict:
    s.authorize(ctx, None, "make_opening_stock")
    plan = plan_file_opening(ctx, inp, lock=True)
    s.check_fresh(ctx, [mv.pair for mv in plan.moves], plan.read_set)
    voucher_id = new_id()
    ledger.check_post(ctx, plan.date, VOUCHER, voucher_id, plan.lines)
    number = next_opening_stock_number(ctx, plan.date)
    write_opening_rows(ctx, plan, voucher_id, number, VOUCHER, voucher_id)
    ledger.post(ctx, plan.date, VOUCHER, voucher_id, plan.lines)
    return _file_output(ctx, plan, number, voucher_id)


CONTRACT = WriteContract(NAME, "stock", "write", "Record the goods held when these books began, at the owner's cost.",
    RecordOpeningStock, preview=preview_opening, commit=commit_opening, find_by_operation_key=find_opening,
    read_set=opening_read_set, planned=None, amounts=("value",), moves_money=True, policy_class="routine")
