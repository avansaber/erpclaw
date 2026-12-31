"""Delivery reversal using stored facts and exact mirrors behind its approved stock card."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
import datetime as dt
from decimal import Decimal, localcontext
import hashlib
import json
from typing import Annotated

from pydantic import Field

from sqlalchemy import select

from erpclaw_core import integration, ledger, models as m, payables
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.core_contracts import reversal_document
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import fmt_qty, to_amount

from . import service as s, tables as t

NAME = "reverse_goods_received"
VOUCHER = "stock_goods_received"


@dataclass(frozen=True)
class ReverseGoodsReceived:
    voucher_id: str
    reversal_date: date


@dataclass
class ReversalPlan:
    request: ReverseGoodsReceived
    voucher: dict
    header: dict
    supplier: dict
    posting: dict
    moves: list[s.Move]
    mirror: list[ledger.Line]
    total: Decimal
    payable: dict | None
    items: dict[str, dict]
    accounts: dict[str, dict]
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]


def _inconsistent() -> Refusal:
    return Refusal("That delivery's stored stock, settlement and posting do not agree; nothing was saved.",
                   "goods_received_inconsistent")


def _document(ctx: Ctx, request: ReverseGoodsReceived) -> tuple[dict, dict]:
    if (not isinstance(request, ReverseGoodsReceived) or not isinstance(request.voucher_id, str)
            or not request.voucher_id or request.voucher_id.strip() != request.voucher_id
            or len(request.voucher_id) > 36 or not isinstance(request.reversal_date, date)
            or isinstance(request.reversal_date, datetime)):
        raise Refusal("A delivery reversal needs its resolved document and reversal date.", "goods_received_input")
    voucher = ctx.conn.execute(select(t.voucher).where(t.voucher.c.company_id == ctx.company_id,
        t.voucher.c.id == request.voucher_id)).mappings().first()
    if voucher is None or voucher["kind"] != "goods_received":
        raise Refusal("There is no such goods-received document in these books.", "goods_received_missing")
    header = ctx.conn.execute(select(t.goods_received).where(t.goods_received.c.company_id == ctx.company_id,
        t.goods_received.c.voucher_id == request.voucher_id)).mappings().first()
    if header is None or header["number"] != voucher["number"] or header["settlement"] not in ("paid_now", "still_owed"):
        raise _inconsistent()
    return dict(voucher), dict(header)


def plan_reverse_goods_received(ctx: Ctx, request: ReverseGoodsReceived, *, lock: bool = False) -> ReversalPlan:
    """Recompute before effects, locking stock heads before the owed item's row."""
    voucher, header = _document(ctx, request)
    supplier = payables.supplier(ctx, header["supplier_id"])
    moves = s._reverse_moves(ctx, VOUCHER, voucher["id"], request.reversal_date, lock=lock)
    posting = ledger.posting_for_voucher(ctx, VOUCHER, voucher["id"])
    if posting["posting_date"] != voucher["posting_date"]:
        raise _inconsistent()
    mirror = ledger.check_reverse(ctx, posting["id"], request.reversal_date)
    period = dict(ledger.open_period(ctx, request.reversal_date))
    rows = {("company", ctx.company_id), ("party", supplier["id"]), ("stock_voucher", voucher["id"]),
            ("stock_goods_received", header["id"]), ("posting", posting["id"]),
            ("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"])}
    rows.update(("ledger_entry", key) for key in ctx.conn.execute(select(m.ledger_entry.c.id).where(
        m.ledger_entry.c.company_id == ctx.company_id, m.ledger_entry.c.posting_id == posting["id"])).scalars())
    items, inventory = {}, {}
    with localcontext() as precision:
        precision.prec = 60
        for move in moves:
            original, pair = move.original, move.pair
            if (original is None or original["direction"] != "in" or original["against_entry_id"] is not None
                    or move.direction != "out" or move.value <= 0):
                raise _inconsistent()
            inventory[pair.account] = inventory.get(pair.account, Decimal(0)) + move.value
            if pair.item["item_id"] not in items:
                items[pair.item["item_id"]] = s.company_item(ctx, pair.item["item_id"])
            rows.update({("item", pair.item["item_id"]), ("stock_item", pair.item["id"]),
                         ("stock_warehouse", pair.wh["id"]), ("stock_ledger_entry", original["id"])})
            if pair.head is not None:
                rows.add(("stock_head", pair.head["id"]))
            if move.take_layer is not None:
                rows.add(("stock_layer", move.take_layer))
        total = to_amount(sum(inventory.values(), Decimal(0)), ctx.currency)
    # The forward producer stores one inventory debit per account and one
    # settlement credit. Mirror those immutable lines, never reselect today's
    # payable/bank/counter role. Refuse inconsistent restored headers/rows.
    party = supplier["id"] if header["settlement"] == "still_owed" else None
    expected = [(key, Decimal(0), value, None) for key, value in inventory.items()]
    expected.append((header["account_id"], total, Decimal(0), party))
    actual = [(line.account_id, line.debit, line.credit, line.party_id) for line in mirror]
    if sorted(actual, key=repr) != sorted(expected, key=repr):
        raise _inconsistent()
    payable = None
    if header["settlement"] == "still_owed":
        payable = payables.check_close_item(ctx, VOUCHER, voucher["id"], lock=lock)
        if (payable["supplier_id"] != supplier["id"] or payable["source_number"] != voucher["number"]
                or payable["currency"] != ctx.currency or to_amount(payable["amount"], ctx.currency) != total):
            raise _inconsistent()
        rows.add(("supplier_payable", payable["id"]))
    rows.update(s.reversal_bin_rows(ctx, moves))  # the bins the mirrors take the goods out of
    accounts = {}
    for line in mirror:
        row = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
            m.account.c.id == line.account_id)).mappings().first()
        if row is None:
            raise _inconsistent()
        accounts[line.account_id] = dict(row)
        rows.add(("account", line.account_id))
    mode, external = integration.system_of_record(ctx, "accounting")
    codes = {}
    if mode == "external":
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids))).scalars())
    return ReversalPlan(request, voucher, header, supplier, posting, moves, mirror, total, payable,
                        items, accounts, sorted(rows), mode, external, codes)


def preview_reverse_goods_received(ctx: Ctx, request: ReverseGoodsReceived) -> Preview:
    plan = plan_reverse_goods_received(ctx, request)
    sh = Shown(ctx.currency)
    sh.title("Reverse goods received")
    sh.line("Delivery", f"{plan.voucher['number']} from {plan.supplier['name']}")
    sh.line("Original date", f"{plan.voucher['posting_date'].day} {plan.voucher['posting_date']:%b %Y}")
    sh.line("Reversal date", f"{request.reversal_date.day} {request.reversal_date:%b %Y}")
    counter = plan.accounts[plan.header["account_id"]]
    sh.line("Settlement", f"Paid from {counter['name']} ({counter['number']})" if plan.payable is None else
            f"Still owed to {plan.supplier['name']}; this delivery's untouched payable will be closed.")
    for move in plan.moves:
        item = plan.items[move.pair.item["item_id"]]
        sh.line(item["name"], f"Remove {fmt_qty(move.qty)} {item['unit']} from {move.pair.wh['name']}: "
                f"{sh.amount(move.value)} {ctx.currency}; {fmt_qty(move.qty_after)} {item['unit']} remain.")
    for said in s.bins_words(ctx, plan.moves):  # the bins that give the goods back, or the stock outside bins
        sh.line("Bins", said)
    sh.line("Total reversed", f"{sh.amount(plan.total)} {ctx.currency}")
    if plan.payable is not None:
        sh.line("Delivery payable", f"{sh.amount(plan.payable['outstanding'])} {ctx.currency} outstanding becomes "
                f"{sh.amount(Decimal(0))} {ctx.currency}; status reversed.")
    sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
            f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
    for line in plan.mirror:
        account = plan.accounts[line.account_id]
        mapped = f" (external account {plan.codes[line.account_id]})" if plan.mode == "external" else ""
        party = f" ({plan.supplier['name']})" if line.party_id else ""
        side, value = ("debit", line.debit) if line.debit else ("credit", line.credit)
        sh.book(f"{account['number']} {account['name']}{party}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def reverse_goods_received_read_set(ctx: Ctx, request: ReverseGoodsReceived) -> list[tuple[str, str]]:
    return plan_reverse_goods_received(ctx, request).read_set


def _authorize(ctx: Ctx) -> None:
    from erpclaw_core.plugins import owner_of_contract
    from erpclaw_core.approvals import committing

    payables.authorize(ctx)
    approval_id = committing(ctx)
    contract = ctx.conn.execute(select(m.approval.c.contract).where(m.approval.c.id == approval_id,
        m.approval.c.company_id == ctx.company_id)).scalar_one_or_none() if approval_id else None
    if contract != NAME or owner_of_contract(NAME) != "stock":
        raise Refusal("A delivery reverses only inside its own approved stock card.", "not_approved")


def commit_reverse_goods_received(ctx: Ctx, request: ReverseGoodsReceived, operation_key: str) -> Result:
    _authorize(ctx)
    plan = plan_reverse_goods_received(ctx, request, lock=True)
    s.check_fresh(ctx, [], plan.read_set)
    # One caller-owned savepoint: immutable stock mirrors, exact original ledger
    # mirror, and (only when owed) core's locked, conditional payable close.
    for move in plan.moves:  # each mirror takes its goods out of the bin its receipt line put them into
        s.mirror_entry(ctx, move, request.reversal_date, VOUCHER + ":reversal", plan.voucher["id"])
    ledger.reverse(ctx, plan.posting["id"], request.reversal_date)
    if plan.payable is not None:
        payables.close_item(ctx, VOUCHER, plan.voucher["id"])
    sh = Shown(ctx.currency)
    amount = sh.amount(plan.total, "value", plan.voucher["number"])
    return Result(f"Reversed goods received {plan.voucher['number']}, dated {request.reversal_date.day} "
        f"{request.reversal_date:%b %Y}: {amount} {ctx.currency}.",
        {"voucher_type": VOUCHER + ":reversal", "voucher_id": plan.voucher["id"],
         "number": plan.voucher["number"], "posting_date": request.reversal_date.isoformat()}, [amount], sh.amounts)


def find_reverse_goods_received(ctx: Ctx, operation_key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == operation_key, outcome.c.status == "committed",
        approval.c.contract == NAME)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**amount) for amount in result.get("amounts", [])])


class ReverseGoodsReceivedInput(Input):
    delivery: str = Field(min_length=1, max_length=40,
                          description="The stored GR number as the owner said it, or its trailing digits.")
    date: dt.date | None = Field(
        default=None, description="The reversal date from the owner's words; defaults to today, or to the "
                                  "delivery's own day when that is after today.")


def _request(ctx: Ctx, inp: ReverseGoodsReceivedInput) -> ReverseGoodsReceived:
    voucher = reversal_document(ctx, t.voucher, inp.delivery, "delivery", t.voucher.c.kind == "goods_received")
    header = ctx.conn.execute(select(t.goods_received.c.id).where(
        t.goods_received.c.company_id == ctx.company_id,
        t.goods_received.c.voucher_id == voucher["id"])).first()
    if header is None:
        raise Refusal("There is no such delivery in these books.", "goods_received_inconsistent")
    when = s.undo_day(ctx, inp.date, voucher["posting_date"])
    if when > ctx.today and when != voucher["posting_date"]:
        raise Refusal("A reversal can't be dated in the future.", "future_date")
    if when < voucher["posting_date"]:
        raise Refusal("A reversal cannot be dated before its delivery.", "reversal_before_original")
    return ReverseGoodsReceived(voucher["id"], when)


def preview(ctx: Ctx, inp: ReverseGoodsReceivedInput) -> Preview:
    request = _request(ctx, inp)
    try:
        previewed = preview_reverse_goods_received(ctx, request)
    except Refusal as exc:
        if exc.code == "already_reversed":
            number = ctx.conn.execute(select(t.voucher.c.number).where(
                t.voucher.c.company_id == ctx.company_id, t.voucher.c.id == request.voucher_id)).scalar_one()
            raise Refusal(f"{number} is already reversed.", "already_reversed") from None
        raise

    # The public card puts its total immediately after the document dates.
    total = next(i for i in reversed(range(len(previewed.card.lines)))
                 if previewed.card.lines[i][0] == "Total reversed")
    order = [0, 1, 2, total] + [i for i in range(3, len(previewed.card.lines)) if i != total]
    previewed.card.lines = [previewed.card.lines[i] for i in order]
    previewed.card.amounts = [replace(a, index=order.index(a.index)) if a.where == "lines" else a
                            for a in previewed.card.amounts]
    voucher, _ = _document(ctx, request)
    previewed.card.lines.append(("Original entries",
        f"The original entries stay; reversing entries are added on {request.reversal_date.isoformat()}."))
    if inp.date is None and request.reversal_date > ctx.today:
        iso = request.reversal_date.isoformat()
        previewed.card.filled_in.append({"field": "date", "value": iso, "why": "original_day",
                                         "text": s.undo_day_words(iso, voucher["number"])})
    original_period = ledger.find_period(ctx, voucher["posting_date"])
    reversal_period = ledger.find_period(ctx, request.reversal_date)
    if original_period["id"] != reversal_period["id"]:
        previewed.card.warnings.append(
            f"{voucher['number']} stays in the period beginning {original_period['start_date']}; "
            f"this reversal is in the period beginning {reversal_period['start_date']}.")
    return previewed


def read_set(ctx: Ctx, inp: ReverseGoodsReceivedInput) -> list[tuple[str, str]]:
    request = _request(ctx, inp)
    rows = reverse_goods_received_read_set(ctx, request)
    voucher, _ = _document(ctx, request)
    period = ledger.find_period(ctx, voucher["posting_date"])
    return sorted(set(rows) | {("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"])})


def commit_goods_reversal(ctx: Ctx, inp: ReverseGoodsReceivedInput, key: str) -> Result:
    _authorize(ctx)
    return commit_reverse_goods_received(ctx, _request(ctx, inp), key)


CONTRACT = WriteContract(NAME, "stock", "write", "Reverse a stored goods-received delivery by its GR number.",
                         ReverseGoodsReceivedInput, preview=preview, commit=commit_goods_reversal, read_set=read_set,
                         find_by_operation_key=find_reverse_goods_received,
                         planned=None,
                         moves_money=True, policy_class="ask", amounts=("value",))
