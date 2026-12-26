"""Cover a posted service bill with a purchase order, attaching each line by item.

A 3.0-form bill (account and amount, already posted) carries no item, so
the caller names the item of each bill line with its quantity and rate.
Code checks quantity times rate against the line's amount, then runs the
same quantity and price checks as a goods bill line, with the service
base (ordered). Cover posts nothing: the bill's posting already debited
the expense. Stock lines are refused: cover is for service lines only.
A bill used by a landed cost that is not reversed is refused: its freight
already went into stock, and an item on its line would let a supplier credit
take that freight back. A bill that took over a delivery is refused too: its
lines hold the delivery's goods on the stock account, and a credit of an item
put on such a line would take that value out of the stock account while the
goods stay in stock.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Amount, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.db import Runtime
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import PLAIN, canonical, fmt_qty, fmt_rate, to_decimal

from . import bill_goods, bill_lines, bills, progress, submit
from . import match as matchbox
from . import tables as t

NAME = "cover_bill_with_order"
BOOK_LINE = "No posting: the bill already posted."

# A submitted service line takes its order link with item, quantity and
# rate once from null; the bill-line trigger refuses every other change.
_current = t.purchase_bill_line.info["runtime"]
_cover_new = tuple(c for c in ("order_line_id", "item_id", "quantity", "rate")
                   if c not in _current.update)
if _cover_new:
    t.purchase_bill_line.info["runtime"] = Runtime(
        insert=_current.insert, update=(*_current.update, *_cover_new),
        delete=_current.delete, lock=_current.lock)


def _plain_number(value):
    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("A quantity or rate is an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("A quantity or rate is an exact plain number.")
    return value


Number = Annotated[Decimal, BeforeValidator(_plain_number), WithJsonSchema({"type": "string"})]


class CoverLineInput(Input):
    bill_line: int = Field(description="The line's number on the bill, starting at 1.")
    item: str = Field(max_length=200, description="The item of this bill line, as the owner said it.")
    quantity: Number = Field(description="How many of the item this bill line covers, e.g. 10.")
    rate: Number = Field(description="The unit rate, e.g. 28.00; quantity times rate is the line amount.")


class CoverBillWithOrder(Input):
    bill: str = Field(max_length=30, description="The posted bill's number, e.g. BILL-2026-00001.")
    order: str = Field(max_length=30, description="The service order's number, e.g. PO-2026-00001.")
    lines: list[CoverLineInput] = Field(min_length=1, max_length=20)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Covering posts nothing, so it takes no posting date."""
        return True


@dataclass(frozen=True)
class CoverLine:
    """One bill line resolved: what it covers, with its match verdict."""

    bill_line_no: int
    bill_line_id: str
    item_id: str
    item_name: str
    quantity: Decimal
    rate: Decimal
    amount: Decimal
    order_line_id: str
    order_line_no: int
    ordered_qty: Decimal
    billed_before: Decimal
    billed_after: Decimal
    verdict: str


@dataclass(frozen=True)
class CoverPlan:
    """The bill with its order and every covered line, checked before its card."""
    bill: dict
    order: dict
    lines: tuple
    total: Decimal
    read_set: tuple


def _bill_line(ctx: Ctx, bill: dict, number: int, field_path: str) -> dict:
    for line in submit.bill_lines(ctx, bill["id"]):
        if line["line_no"] == number:
            return line
    raise Refusal(f"{bill['number']} has no line {number}.", "bill_line_unknown", field=field_path)


def _supplier_name(ctx: Ctx, supplier_id: str) -> str:
    name = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id)).scalar_one_or_none()
    return name or supplier_id


def _plan(ctx: Ctx, inp: CoverBillWithOrder) -> CoverPlan:
    bill = submit.find_bill(ctx, inp.bill, ("submitted",))
    if bill["status"] == "draft":
        raise Refusal(f"{bill['number']} is still a draft. Submit it before covering it.", "bill_not_open")
    if bill["status"] != "submitted":
        raise Refusal(f"{bill['number']} is {bill['status']}, so it cannot be covered.", "bill_not_open")
    bills.refuse_if_landed(ctx, bill["number"], "its lines cannot be covered with an order", "cover the bill")
    bill_lines.refuse_if_took_over(ctx, bill, "its lines hold the goods of that delivery and cannot be covered "
                                   "with an order")
    order = progress.find_order(ctx, inp.order)
    supplier_name = _supplier_name(ctx, bill["supplier_id"])
    if order["supplier_id"] != bill["supplier_id"]:
        raise Refusal(f"{order['number']} is not an order of {supplier_name}.", "order_other_supplier")
    bill_currency = bill.get("currency") or ctx.currency
    order_currency = order.get("currency") or ctx.currency
    if bill_currency != order_currency:
        raise Refusal(f"Covering needs the bill in {order_currency}, "
                      f"but {bill['number']} is in {bill_currency}.", "goods_line_currency")
    settings = matchbox.read_settings(ctx)
    seen: set[int] = set()
    prelim: list[tuple] = []
    for n, sent in enumerate(inp.lines):
        field = f"lines.{n}"
        if sent.bill_line in seen:
            raise Refusal(f"{bill['number']} line {sent.bill_line} is named twice; "
                          "each bill line is covered once.", "bill_line_covered",
                          field=f"{field}.bill_line")
        seen.add(sent.bill_line)
        try:
            qty = bill_goods.parse_qty(sent.quantity)
        except Refusal as exc:
            exc.data["field"] = f"{field}.quantity"
            raise
        try:
            rate = bill_goods.parse_rate(sent.rate)
        except Refusal as exc:
            exc.data["field"] = f"{field}.rate"
            raise
        line = _bill_line(ctx, bill, sent.bill_line, f"{field}.bill_line")
        if line["order_line_id"] is not None:
            raise Refusal(f"{bill['number']} line {sent.bill_line} is already covered; "
                          "each bill line is covered once.", "bill_line_covered",
                          field=f"{field}.bill_line")
        if line["item_id"] is not None or line["quantity"] is not None or line["rate"] is not None:
            raise Refusal(f"{bill['number']} line {sent.bill_line} already names an item; "
                          "only plain lines can be covered.", "bill_line_covered",
                          field=f"{field}.bill_line")
        try:
            order_line = progress.line_of(ctx, order, sent.item)
        except Refusal as exc:
            exc.data.setdefault("field", f"{field}.item")
            raise
        if not bill_goods.is_service_order_line(ctx, order_line):
            raise Refusal(f"{order['number']} line {order_line['line_no']} is goods kept in stock; "
                          "record the bill against the order instead.", "cover_stock_line",
                          next_action="record_bill", field=f"{field}.item")
        computed = qty * rate
        if computed != to_decimal(line["amount"]):
            raise Refusal(f"{fmt_qty(qty)} x {fmt_rate(rate, bill_currency)} = "
                          f"{canonical(computed, bill_currency)}, but the bill line is "
                          f"{canonical(to_decimal(line['amount']), bill_currency)}.",
                          "cover_amount_differs", field=field)
        prelim.append((sent, line, order_line, qty, rate, computed))
    totals: dict[str, Decimal] = {}
    for _sent, _line, order_line, qty, _rate, _computed in prelim:
        totals[order_line["id"]] = totals.get(order_line["id"], Decimal(0)) + qty
    checked: dict[str, Decimal] = {}
    resolved: list[CoverLine] = []
    for sent, line, order_line, qty, rate, computed in prelim:
        key = order_line["id"]
        if key not in checked:
            ordered_qty = to_decimal(order_line["quantity"])
            before = bill_goods.billed_on_order_line(ctx, key)
            matchbox.check_quantity(item=_item_name(ctx, order_line["item_id"]),
                                    order=order["number"], ordered=ordered_qty,
                                    received=ordered_qty, billed_before=before,
                                    this_bill=totals[key], pct=settings["qty_pct"])
            checked[key] = before
        else:
            ordered_qty = to_decimal(order_line["quantity"])
            before = checked[key]
        base_rate = progress.net_rate(order_line)
        matchbox.check_price(item=_item_name(ctx, order_line["item_id"]), order=order["number"],
                             bill_rate=rate, base_rate=base_rate, pct=settings["price_pct"],
                             currency=bill_currency, quantity=qty, own=matchbox.own_rate(order_line))
        after = before + totals[key]
        resolved.append(CoverLine(
            bill_line_no=sent.bill_line, bill_line_id=line["id"],
            item_id=order_line["item_id"], item_name=_item_name(ctx, order_line["item_id"]),
            quantity=qty, rate=rate, amount=computed, order_line_id=key,
            order_line_no=order_line["line_no"], ordered_qty=ordered_qty,
            billed_before=before, billed_after=after,
            verdict=matchbox.verdict(billed_after=after, base=ordered_qty, received=False)))
    bound: set = {("company", ctx.company_id), ("party", bill["supplier_id"]),
                  ("purchase_bill", bill["id"]), ("purchase_order", order["id"]),
                  (matchbox.TABLE, ctx.company_id)}
    bound.update(("purchase_bill_line", line.bill_line_id) for line in resolved)
    bound.update(("purchase_order_line", line.order_line_id) for line in resolved)
    bound.update(("item", line.item_id) for line in resolved)
    total = sum((line.amount for line in resolved), Decimal(0))
    return CoverPlan(bill, order, tuple(resolved), total, tuple(sorted(bound)))


def _item_name(ctx: Ctx, item_id: str) -> str:
    row = ctx.conn.execute(select(m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).scalar_one_or_none()
    return row or item_id


def preview(ctx: Ctx, inp: CoverBillWithOrder) -> Preview:
    plan = _plan(ctx, inp)
    bill_currency = plan.bill.get("currency") or ctx.currency
    sh = Shown(ctx.currency)
    sh.line("Bill", plan.bill["number"])
    sh.line("Order", plan.order["number"])
    for line in plan.lines:
        rate_shown = sh.unit_price(line.rate)
        amount_shown = sh.amount(line.amount)
        sh.line(line.item_name, f"{rate_shown}, {amount_shown}")
    sh.line("Total", f"{sh.amount(plan.total)} {bill_currency}")
    for line in plan.lines:
        sh.line("Match", line.verdict)
    sh.book(BOOK_LINE)
    sh.title("Cover a bill with an order")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def read_set(ctx: Ctx, inp: CoverBillWithOrder) -> list[tuple[str, str]]:
    return list(_plan(ctx, inp).read_set)


def _locked_bill(ctx: Ctx, bill_id: str) -> dict:
    row = ctx.conn.execute(ledger.for_update(ctx, select(t.purchase_bill).where(
        t.purchase_bill.c.company_id == ctx.company_id,
        t.purchase_bill.c.id == bill_id))).mappings().first()
    if row is None:
        raise Refusal("That bill does not exist in this company.", "bill_unknown")
    return dict(row)


def _locked_bill_line(ctx: Ctx, line_id: str) -> dict:
    row = ctx.conn.execute(ledger.for_update(ctx, select(t.purchase_bill_line).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.id == line_id))).mappings().first()
    if row is None:
        raise Refusal("That bill line does not exist in this company.", "bill_line_unknown")
    return dict(row)


def commit(ctx: Ctx, inp: CoverBillWithOrder, key: str) -> Result:
    bill = submit.find_bill(ctx, inp.bill, ("submitted",))
    _locked_bill(ctx, bill["id"])
    progress.lock_order(ctx, progress.find_order(ctx, inp.order)["id"])
    for n, sent in enumerate(inp.lines):
        line = _bill_line(ctx, bill, sent.bill_line, f"lines.{n}.bill_line")
        _locked_bill_line(ctx, line["id"])
    plan = _plan(ctx, inp)
    for line in plan.lines:
        updated = ctx.conn.execute(t.purchase_bill_line.update().where(
            t.purchase_bill_line.c.company_id == ctx.company_id,
            t.purchase_bill_line.c.id == line.bill_line_id,
            t.purchase_bill_line.c.order_line_id.is_(None)).values(
            order_line_id=line.order_line_id, item_id=line.item_id,
            quantity=line.quantity, rate=line.rate))
        if updated.rowcount != 1:
            raise Refusal("That bill changed while it was being covered; nothing was saved.", "conflict")
    progress.recompute_status(ctx, plan.order)
    audit(ctx, NAME, "purchase_bill", plan.bill["id"],
          detail={"number": plan.bill["number"], "order": plan.order["number"]})
    count = len(plan.lines)
    return Result(f"Covered {plan.bill['number']} with {plan.order['number']}: "
                  f"{count} line{'s' if count != 1 else ''} attached, no posting.",
                  {"number": plan.bill["number"]})


def _by_key(ctx: Ctx, key: str) -> Result | None:
    """A cover by its operation key, from the outcome row (no key is stored)."""
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    result = json.loads(dict(row)["result_json"])
    return Result(result.get("text") or "", result.get("data") or {},
                  result.get("figures") or [],
                  [Amount(**entry) for entry in result.get("amounts") or []])


COVER_BILL_WITH_ORDER = WriteContract(
    NAME, "purchases", "write",
    "Attach the lines of a posted service bill to a service order's lines by item, "
    "so the order counts them as billed; the bill already posted.",
    CoverBillWithOrder, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=_by_key, amounts=(), moves_money=False, policy_class="routine",
    no_date_reason={"en": "covering a bill posts nothing; the bill already posted."})

CONTRACTS = [COVER_BILL_WITH_ORDER]

DECLARES = {"tool_areas": {NAME: ToolPlace(area="purchases", place=510)}}
