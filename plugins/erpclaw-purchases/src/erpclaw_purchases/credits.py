"""Supplier credits: a supplier takes back part of a submitted bill, by item and quantity.

The credit reverses the bill line's own posting by quantity, cumulatively: after c of a line's b units are
credited in all, the credited total is round(A x c / b) of the line's amount A, and, for a goods line, its received
not billed part is round(K x c / b) of the line's clearing K; each credit takes that less what earlier credits took,
so when c reaches b the line's posting is reversed exactly. The rest of a goods line's share is its own price gap,
reversed on the price variance account; a covered line's share goes back to its expense account.

A bill with tax gives back a share of each tax row it stored, of its base and of its amount, by the same rule and
each one alone, against what earlier credits stored below zero for that row: the tax is never worked out again.
The credit stores its shares as tax rows of its own (voucher `supplier_credit`, one row for each tax and credit
line, below zero) and credits each tax's own account; a share below zero (three or more taxes in one price can
store one) debits it. A tax in the price is inside the line's share, so the price gap and an expense share are the
line's share less those taxes; a tax on top is added to the total. The Tax app must be on to store the rows.

The total lowers what the supplier is owed: first on the bill it names (held or not: a credit is not a payment),
then on the supplier's other open items, oldest first, held ones left out. Whatever no item takes stays open as the
supplier's credit, and the supplier's next bills take it first, through `takes_for` and `apply_takes`.

The read service `payable_credits` gives what the credits took off one payable item, from their allocations, so
the supplier payment checks count it beside the payments. The read service `supplier_credits` lists the credits
dated on or before a date, with what each took off each payable item, so dated reads count them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
from datetime import date
from decimal import Decimal
import hashlib
import json
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema, model_validator
from sqlalchemy import select

from erpclaw_core import dimensions, ledger, masters, payables
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (ApprovalNeeds, Input as ContractInput, Preview, Result, Service, ServiceModel,
                                    Shown, WriteContract)
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.money import canonical, fmt_qty, quantize, share_of, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import call_service, is_enabled

from . import bill_goods, bill_lines, line_balance, submit
from . import order_tables as ot
from . import tables as t

NAME = "record_supplier_credit"
VOUCHER = "supplier_credit"
SERIES = "PCN"
TITLE = "Record a supplier credit"


def _exact(value):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(value, (float, bool)):
        raise ValueError("a quantity must be exact (text or integer), never floating point")
    return value


Quantity = Annotated[Decimal, BeforeValidator(_exact), WithJsonSchema({"type": "string"})]


class CreditLineInput(ContractInput):
    item: str | None = Field(default=None, max_length=200, description="The item on the bill, as the owner said it.")
    bill_line: int | None = Field(default=None, ge=1, le=99, description=(
        "The line's number on the bill, only if the owner named one (the item is on two lines)."))
    quantity: Quantity = Field(description="How many units the supplier credits, as exact decimal text, e.g. 2.")

    @model_validator(mode="after")
    def _names_a_line(self):
        if self.item is None and self.bill_line is None:
            raise ValueError("a credit line names its item or its bill line")
        return self


class RecordSupplierCreditInput(ContractInput):
    bill: str = Field(max_length=30, description="The bill the supplier credits, e.g. BILL-2026-00003.")
    lines: list[CreditLineInput] = Field(min_length=1, max_length=20)
    date: dt.date | None = Field(default=None, description="The credit's date, only if the owner said one.")
    reason: str | None = Field(default=None, max_length=200,
                               description="Why the supplier credits, in the owner's words, only if said.")


@dataclass
class TaxShare:
    """One tax row of a bill line and the share of it that a credit line gives back, base and amount."""
    tax_rate_id: str
    name: str
    included: bool
    account_id: str
    base: Decimal
    amount: Decimal


@dataclass
class CreditPart:
    """One credited line: the bill line, how many units, the money it takes back and where that goes."""
    bill_line: dict
    number: int
    item: dict
    quantity: Decimal
    amount: Decimal
    clearing: Decimal | None  # the received not billed part of a goods line; None for a covered line
    expense: dict | None  # a covered line's expense account
    tags: dict | None  # the bill line's tags, kind name to value name
    shared: bool  # the item sits on more than one line of the bill
    taxes: list[TaxShare] = field(default_factory=list)  # the shares of the bill line's tax rows

    @property
    def included(self) -> Decimal:
        """The shares of the taxes in the price: they are inside the line's share."""
        return sum((tax.amount for tax in self.taxes if tax.included), Decimal(0))

    @property
    def on_top(self) -> Decimal:
        """The shares of the taxes on top of the price: the total adds them."""
        return sum((tax.amount for tax in self.taxes if not tax.included), Decimal(0))


@dataclass
class Allocation:
    item: dict
    amount: Decimal


@dataclass
class CreditPlan:
    bill: dict
    supplier: dict
    when: date
    parts: list[CreditPart]
    total: Decimal
    allocations: list[Allocation]
    rest: Decimal
    outstanding_after: Decimal
    posting: list[ledger.Line]
    books: list[tuple[str, str, Decimal]]  # account label, debit or credit, amount
    reason: str | None
    filled: list[dict] = field(default_factory=list)
    read_set: list[tuple[str, str]] = field(default_factory=list)
    closings: tuple = ()  # the closing amounts of the order lines this credit brings to all billed


@dataclass(frozen=True)
class Take:
    """Part of an open credit that a new bill's item takes."""
    credit_id: str
    number: str
    amount: Decimal


# ---------------------------------------------------------------- open credits: the rest the next bills take

def _allocations_of(ctx: Ctx, credits_named) -> list[dict]:
    """The allocations of the credits that `credits_named` (a condition on the credit table) picks, joined rather
    than named one by one: the books can hold more credits than one statement can carry as parameters."""
    a, c = ot.supplier_credit_allocation, ot.supplier_credit
    return [dict(r) for r in ctx.conn.execute(select(
        a.c.credit_id, a.c.payable_id, a.c.currency, a.c.amount).select_from(a.join(
            c, (c.c.company_id == a.c.company_id) & (c.c.id == a.c.credit_id))).where(
        a.c.company_id == ctx.company_id, credits_named)).mappings()]


def open_credits(ctx: Ctx, supplier_id: str) -> list[dict]:
    """The supplier's credits with a rest, oldest first (by date, then number), each with its `rest`: its total
    less what its allocations took. Books currency only."""
    c = ot.supplier_credit
    rows = [dict(r) for r in ctx.conn.execute(select(c).where(
        c.c.company_id == ctx.company_id, c.c.supplier_id == supplier_id, c.c.currency == ctx.currency).order_by(
        c.c.credit_date, c.c.number)).mappings()]
    taken: dict[str, Decimal] = {}
    for r in _allocations_of(ctx, ot.supplier_credit.c.supplier_id == supplier_id):
        taken[r["credit_id"]] = taken.get(r["credit_id"], Decimal(0)) + to_decimal(r["amount"])
    out = []
    for row in rows:
        rest = to_decimal(row["total"]) - taken.get(row["id"], Decimal(0))
        if rest > 0:
            out.append({**row, "rest": quantize(rest, ctx.currency)})
    return out


def takes_for(ctx: Ctx, supplier_id: str, owed: Decimal) -> tuple[Take, ...]:
    """What a new item owing `owed` takes from the supplier's open credits, oldest first, up to what it owes."""
    left = to_decimal(owed)
    out = []
    for credit in open_credits(ctx, supplier_id):
        if left <= 0:
            break
        take = min(credit["rest"], left)
        out.append(Take(credit["id"], credit["number"], take))
        left -= take
    return tuple(out)


def _allocate(ctx: Ctx, credit_id: str, item_id: str, amount: Decimal) -> None:
    payables.apply_credit(ctx, item_id=item_id, amount=amount, source_type=VOUCHER, source_id=credit_id)
    ctx.conn.execute(ot.supplier_credit_allocation.insert().values(
        id=new_id(), company_id=ctx.company_id, credit_id=credit_id, payable_id=item_id,
        currency=ctx.currency, amount=quantize(amount, ctx.currency), created_at=now()))


def bill_item(ctx: Ctx, bill_id: str) -> dict | None:
    """A bill's own payable item, whatever its status, or None."""
    row = ctx.conn.execute(select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.source_type == payables.BILL,
        supplier_payable.c.source_id == bill_id)).mappings().first()
    return dict(row) if row is not None else None


def apply_takes(ctx: Ctx, bill_id: str, takes) -> Decimal:
    """Lower a new bill's own item by each take, in the caller's transaction, with one allocation row each.
    Returns what they took in all."""
    if not takes:
        return Decimal(0)
    item = bill_item(ctx, bill_id)
    if item is None:
        raise Refusal("The bill's payable changed; nothing was saved. Ask for a fresh card.", "stale")
    for take in takes:
        _allocate(ctx, take.credit_id, item["id"], take.amount)
    return sum((take.amount for take in takes), Decimal(0))


class PayableCreditsIn(ServiceModel):
    payable_id: str = Field(min_length=1, max_length=36)


class PayableCreditsOut(ServiceModel):
    amount: str
    functional_amount: str


def payable_credits(ctx: Ctx, inp: PayableCreditsIn) -> dict:
    """What the supplier credits took off one payable item of these books: the sum of their allocations to it, as
    its amount and its books amount. A credit lowers an item in the books currency only, so the two are the same;
    an allocation in another currency is refused. Zero when no credit took any."""
    a = ot.supplier_credit_allocation
    found = ctx.conn.execute(select(a.c.currency, a.c.amount).where(
        a.c.company_id == ctx.company_id, a.c.payable_id == inp.payable_id)).all()
    if any(currency != ctx.currency for currency, _ in found):
        raise Refusal("A supplier credit's allocation is not in the books currency.", "payment_source")
    taken = canonical(quantize(sum((to_decimal(amount) for _, amount in found), Decimal(0)), ctx.currency),
                      ctx.currency)
    return {"amount": taken, "functional_amount": taken}


class SupplierPayableCreditsIn(ServiceModel):
    supplier_id: str = Field(min_length=1, max_length=36)


class SupplierPayableCredit(ServiceModel):
    payable_id: str
    amount: str
    functional_amount: str


class SupplierPayableCreditsOut(ServiceModel):
    items: list[SupplierPayableCredit]


def supplier_payable_credits(ctx: Ctx, inp: SupplierPayableCreditsIn) -> dict:
    """What `payable_credits` gives, for every open item of one supplier that a credit took from, read with one
    join: the books can hold more items than one statement can carry as parameters."""
    a = ot.supplier_credit_allocation
    found = ctx.conn.execute(select(a.c.payable_id, a.c.currency, a.c.amount).select_from(a.join(
        supplier_payable, (supplier_payable.c.company_id == a.c.company_id)
        & (supplier_payable.c.id == a.c.payable_id))).where(
        a.c.company_id == ctx.company_id, supplier_payable.c.supplier_id == inp.supplier_id,
        supplier_payable.c.status == "open")).all()
    if any(currency != ctx.currency for _, currency, _ in found):
        raise Refusal("A supplier credit's allocation is not in the books currency.", "payment_source")
    taken: dict[str, Decimal] = {}
    for payable_id, _, amount in found:
        taken[payable_id] = taken.get(payable_id, Decimal(0)) + to_decimal(amount)
    items = []
    for payable_id, total in taken.items():
        text = canonical(quantize(total, ctx.currency), ctx.currency)
        items.append({"payable_id": payable_id, "amount": text, "functional_amount": text})
    return {"items": items}


class SupplierCreditsIn(ServiceModel):
    as_of: dt.date
    supplier_id: str | None = Field(default=None)


class SupplierCreditTaken(ServiceModel):
    payable_id: str
    amount: str


class SupplierCreditRow(ServiceModel):
    number: str
    credit_id: str | None = None  # the voucher id its posting carries
    supplier_id: str
    supplier: str
    credit_date: dt.date
    total: str
    taken: list[SupplierCreditTaken]


class SupplierCreditsOut(ServiceModel):
    credits: list[SupplierCreditRow]


def supplier_credits(ctx: Ctx, inp: SupplierCreditsIn) -> dict:
    """Each supplier credit dated on or before the date, with its number, supplier, date, total and what it took
    off each payable item. A credit stands from its own date; no tool reverses one, so the date alone decides.
    Books money only: an allocation in another currency is refused."""
    c = ot.supplier_credit
    q = (select(c.c.id, c.c.number, c.c.supplier_id, c.c.credit_date, c.c.total,
                m.party.c.name.label("supplier_name"))
         .select_from(c.join(m.party, (m.party.c.company_id == c.c.company_id)
                                    & (m.party.c.id == c.c.supplier_id)))
         .where(c.c.company_id == ctx.company_id, c.c.credit_date <= inp.as_of)
         .order_by(c.c.credit_date, c.c.number))
    if inp.supplier_id is not None:
        q = q.where(c.c.supplier_id == inp.supplier_id)
    rows = list(ctx.conn.execute(q).mappings())
    if not rows:
        return {"credits": []}
    named = c.c.credit_date <= inp.as_of
    if inp.supplier_id is not None:
        named = named & (c.c.supplier_id == inp.supplier_id)
    listed = {r["id"] for r in rows}
    allocs = [r for r in _allocations_of(ctx, named) if r["credit_id"] in listed]
    if any(r["currency"] != ctx.currency for r in allocs):
        raise Refusal("A supplier credit's allocation is not in the books currency.", "payment_source")
    by_credit: dict[str, list[dict]] = {}
    for r in allocs:
        by_credit.setdefault(r["credit_id"], []).append({
            "payable_id": r["payable_id"],
            "amount": format(quantize(to_decimal(r["amount"]), ctx.currency), "f")})
    for takes in by_credit.values():
        takes.sort(key=lambda e: e["payable_id"])
    return {"credits": [{
        "number": r["number"],
        "credit_id": r["id"],
        "supplier_id": r["supplier_id"],
        "supplier": r["supplier_name"],
        "credit_date": r["credit_date"].isoformat(),
        "total": format(quantize(to_decimal(r["total"]), ctx.currency), "f"),
        "taken": by_credit.get(r["id"], []),
    } for r in rows]}


def credits_on_bill(ctx: Ctx, bill: dict) -> list[str]:
    """The numbers of the credits that name the bill, or that lowered its own item."""
    c, a = ot.supplier_credit, ot.supplier_credit_allocation
    named = set(ctx.conn.execute(select(c.c.number).where(
        c.c.company_id == ctx.company_id, c.c.bill_id == bill["id"])).scalars())
    item = bill_item(ctx, bill["id"])
    if item is not None:
        named.update(ctx.conn.execute(select(c.c.number).select_from(a).join(
            c, (c.c.company_id == a.c.company_id) & (c.c.id == a.c.credit_id)).where(
            a.c.company_id == ctx.company_id, a.c.payable_id == item["id"])).scalars())
    return sorted(named)


# ---------------------------------------------------------------- the plan

def _bill(ctx: Ctx, said: str) -> dict:
    bill = submit.find_bill(ctx, said, ("submitted",))
    if bill["status"] == "draft":
        raise Refusal(f"{bill['number']} is still a draft. Submit it before recording a credit against it.",
                      "bill_not_open")
    if bill["status"] != "submitted":
        raise Refusal(f"{bill['number']} is {bill['status']}, so no credit can be recorded against it.",
                      "bill_not_open")
    currency = bill.get("currency") or ctx.currency
    if currency != ctx.currency:
        raise Refusal(f"{bill['number']} is in {currency}; a supplier credit is in {ctx.currency} only.",
                      "credit_currency")
    if not tax_can_store(ctx, bill):
        raise Refusal(f"{bill['number']} carries tax, and the Tax app is switched off. Switch the Tax app on, then "
                      "record the credit.", "credit_tax_app_off")
    return bill


def _carries_tax(taxed: list[dict]) -> bool:
    return any(to_decimal(row["amount"]) != 0 for row in taxed)


def tax_can_store(ctx: Ctx, bill: dict) -> bool:
    """Whether a credit on the bill can store its tax shares: the bill carries no tax, or the Tax app is on. The
    tax reads still answer with the app off, but the store does not."""
    taxed, _ = submit._stored_taxes(ctx, bill["id"])
    return not _carries_tax(taxed) or is_enabled(ctx.conn, "tax")


def _numbered(lines: list[dict]) -> list[tuple[int, dict]]:
    return [(ln["line_no"] or n, ln) for n, ln in enumerate(lines, 1)]


def _no_item(ctx: Ctx, bill: dict, number: int) -> Refusal:
    receipt = bill_lines.taken_receipt(ctx, bill)
    if receipt is not None:
        named = f"goods receipt {receipt}" if receipt else "a goods receipt"
        return Refusal(f"{bill['number']} took over {named}; its lines hold the goods of that delivery, so they "
                       "cannot be credited in ERPClaw yet.", "credit_line_no_item")
    return Refusal(f"Line {number} of {bill['number']} is an account line with no item, so it cannot be credited "
                   "in ERPClaw yet.", "credit_line_no_item")


def _pick_line(ctx: Ctx, bill: dict, numbered: list[tuple[int, dict]], inp: CreditLineInput,
               n: int) -> tuple[int, dict]:
    """The bill line one credit line names: by its number, else by its item; two lines of one item ask which."""
    if inp.bill_line is not None:
        hit = [(no, ln) for no, ln in numbered if no == inp.bill_line]
        if not hit:
            raise Refusal(f"{bill['number']} has no line {inp.bill_line}.", "line_unknown",
                          field=f"lines.{n}.bill_line")
        number, line = hit[0]
        if line["item_id"] is None:
            raise _no_item(ctx, bill, number)
        if inp.item is not None:
            item = masters.find_item(ctx, inp.item)
            if item["id"] != line["item_id"]:
                raise Refusal(f"Line {number} of {bill['number']} is not {item['name']}.", "line_unknown",
                              field=f"lines.{n}.bill_line")
        return number, line
    if all(ln["item_id"] is None for _, ln in numbered):
        raise _no_item(ctx, bill, numbered[0][0])
    assert inp.item is not None
    item = masters.find_item(ctx, inp.item)
    on = [(no, ln) for no, ln in numbered if ln["item_id"] == item["id"]]
    if not on:
        raise Refusal(f"{item['name']} is not on {bill['number']}.", "item_not_on_bill", field=f"lines.{n}.item")
    if len(on) > 1:
        labels = [f"line {no}: {fmt_qty(to_decimal(ln['quantity']))} x {item['name']}" for no, ln in on]
        raise Refusal(f"{item['name']} is on {len(on)} lines of {bill['number']}: {'; '.join(labels)}. "
                      "Which line?", "line_ambiguous", options=labels, field=f"lines.{n}.bill_line",
                      choices=[{"label": lb, "ref": no} for lb, (no, _) in zip(labels, on)])
    return on[0]


def _credited_before(ctx: Ctx, line_ids: list[str], *, taxes: bool = False) -> dict[str, dict]:
    """Per bill line, what earlier credits took: quantity, amount and clearing; with `taxes`, also of each tax
    row, by tax: the base and the amount, from the credits' own tax rows (stored below zero, so taken back here
    as above zero), each joined by its credit and the credit line's number to the bill line."""
    out = {lid: {"quantity": Decimal(0), "amount": Decimal(0), "clearing": Decimal(0), "taxes": {}}
           for lid in line_ids}
    if not line_ids:
        return out
    cl = ot.supplier_credit_line
    owners: dict[tuple[str, int], str] = {}
    for row in ctx.conn.execute(select(cl.c.credit_id, cl.c.line_no, cl.c.bill_line_id, cl.c.quantity,
                                       cl.c.amount, cl.c.clearing).where(
            cl.c.company_id == ctx.company_id, cl.c.bill_line_id.in_(line_ids))).mappings():
        slot = out[row["bill_line_id"]]
        slot["quantity"] += to_decimal(row["quantity"])
        slot["amount"] += to_decimal(row["amount"])
        if row["clearing"] is not None:
            slot["clearing"] += to_decimal(row["clearing"])
        owners[(row["credit_id"], row["line_no"])] = row["bill_line_id"]
    if not taxes or not owners:
        return out
    credit_ids = sorted({credit_id for credit_id, _ in owners})
    rows = call_service(ctx, "purchases", "tax.stored_lines_batch", {
        "vouchers": [{"voucher_type": VOUCHER, "voucher_id": cid} for cid in credit_ids]})["rows"]
    for row in rows:
        line_id = owners.get((row["voucher_id"], row["line_no"]))
        if row["kind"] != "tax" or row["voucher_type"] != VOUCHER or line_id is None:
            continue
        taken = out[line_id]["taxes"].setdefault(row["tax_rate_id"], {"base": Decimal(0), "amount": Decimal(0)})
        taken["base"] -= to_decimal(row["base"])
        taken["amount"] -= to_decimal(row["amount"])
    return out


def _account(ctx: Ctx, account_id: str) -> dict:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal(f"I can't find an account called '{account_id}'.", "account_unknown")
    return dict(row)


def _parts(ctx: Ctx, bill: dict, inp: RecordSupplierCreditInput) -> list[CreditPart]:
    numbered = _numbered(submit.bill_lines(ctx, bill["id"]))
    if not numbered:
        raise Refusal(f"{bill['number']} has no lines to credit.", "bill_not_open")
    picked = []
    for n, line_in in enumerate(inp.lines):
        number, line = _pick_line(ctx, bill, numbered, line_in, n)
        picked.append((n, line_in, number, line))
    taxed, _ = submit._stored_taxes(ctx, bill["id"])
    by_line: dict[int, list[dict]] = {}
    for row in taxed:
        by_line.setdefault(row["line_no"], []).append(row)
    before = _credited_before(ctx, [line["id"] for _, _, _, line in picked], taxes=bool(taxed))
    received = ledger.account_by_type(ctx, bill_goods.STOCK_RECEIVED_ROLE)
    names = dimensions.names_of(ctx, [line["dimension_set_id"] for _, _, _, line in picked])
    items: dict[str, dict] = {}
    parts = []
    for n, line_in, number, line in picked:
        try:
            quantity = bill_goods.parse_qty(line_in.quantity)
        except Refusal as refusal:
            refusal.data["field"] = f"lines.{n}.quantity"
            raise
        if line["item_id"] not in items:
            items[line["item_id"]] = dict(ctx.conn.execute(select(m.item).where(
                m.item.c.company_id == ctx.company_id, m.item.c.id == line["item_id"])).mappings().one())
        item = items[line["item_id"]]
        billed = to_decimal(line["quantity"])
        slot = before[line["id"]]
        left = billed - slot["quantity"]
        if quantity > left:
            raise Refusal(f"Line {number} of {bill['number']} billed {fmt_qty(billed)} {item['name']} and "
                          f"{fmt_qty(slot['quantity'])} are credited already, so at most {fmt_qty(left)} can be "
                          f"credited, not {fmt_qty(quantity)}.", "credit_above_billed",
                          field=f"lines.{n}.quantity")
        done = slot["quantity"] + quantity
        amount = share_of(line["amount"], done, billed, slot["amount"], ctx.currency)
        if amount <= 0:
            raise Refusal(f"{fmt_qty(quantity)} of {item['name']} on line {number} of {bill['number']} comes to "
                          f"{quantize(Decimal(0), ctx.currency)}; credit more units.", "bad_quantity",
                          field=f"lines.{n}.quantity")
        clearing = expense = None
        if line["account_id"] == received["id"]:
            cleared = to_decimal(line["cleared"]) if line["cleared"] is not None else Decimal(0)
            clearing = share_of(cleared, done, billed, slot["clearing"], ctx.currency)
        else:
            expense = _account(ctx, line["account_id"])
        shares = []
        for row in by_line.get(number, []):
            taken = slot["taxes"].setdefault(row["tax_rate_id"], {"base": Decimal(0), "amount": Decimal(0)})
            base = share_of(row["base"], done, billed, taken["base"], ctx.currency)
            tax = share_of(row["amount"], done, billed, taken["amount"], ctx.currency)
            taken["base"] += base
            taken["amount"] += tax
            shares.append(TaxShare(row["tax_rate_id"], row["name"], bool(row["included"]),
                                   row["liability_account_id"], base, tax))
        slot["quantity"] = done
        slot["amount"] += amount
        if clearing is not None:
            slot["clearing"] += clearing
        tags = names.get(line["dimension_set_id"]) if line["dimension_set_id"] else None
        shared = sum(1 for _, ln in numbered if ln["item_id"] == line["item_id"]) > 1
        parts.append(CreditPart(line, number, item, quantity, amount, clearing, expense, tags or None, shared,
                                shares))
    return parts


def _leg(account_id: str, amount: Decimal, dimensions_: dict | None = None) -> tuple[ledger.Line, str, Decimal]:
    """A credit leg of `amount`; one below zero changes its side. With its card side and amount above zero."""
    if amount >= 0:
        return ledger.Line(account_id, credit=amount, dimensions=dimensions_), "credit", amount
    return ledger.Line(account_id, debit=-amount, dimensions=dimensions_), "debit", -amount


def _posting(ctx: Ctx, supplier: dict, parts: list[CreditPart],
             total: Decimal) -> tuple[list[ledger.Line], list[tuple[str, str, Decimal]], set]:
    """One payable debit, one received not billed credit, the gap legs and the expense legs, each grouped by
    account and tag set, and one leg for each tax account; with each leg's card row and the accounts it reads.
    A leg of 0.00 is not posted; a leg below zero changes its side."""
    payable = payables.payable_account(ctx)
    lines = [ledger.Line(payable["id"], debit=total, party_id=supplier["id"])]
    books = [(f"{payable['number']} {payable['name']} ({supplier['name']})", "debit", total)]
    accounts = {payable["id"]}
    cleared = sum((p.clearing for p in parts if p.clearing is not None), Decimal(0))
    if cleared != 0:
        received = ledger.account_by_type(ctx, bill_goods.STOCK_RECEIVED_ROLE)
        lines.append(ledger.Line(received["id"], credit=cleared))
        books.append((f"{received['number']} {received['name']}", "credit", cleared))
        accounts.add(received["id"])
    gaps: dict[tuple, Decimal] = {}
    for part in parts:
        if part.clearing is not None:
            key = tuple(sorted((part.tags or {}).items()))
            gaps[key] = gaps.get(key, Decimal(0)) + part.amount - part.included - part.clearing
    if any(gap != 0 for gap in gaps.values()):
        variance = ledger.account_by_type(ctx, bill_goods.VARIANCE_ROLE)
        accounts.add(variance["id"])
        for key in sorted(gaps, key=str):
            gap = gaps[key]
            if gap == 0:
                continue
            mapping = dict(key) or None
            label = f"{variance['number']} {variance['name']}"
            if mapping:
                label += f"; tags {dimensions.card_tags(mapping)}"
            leg, side, shown_amount = _leg(variance["id"], gap, mapping)
            lines.append(leg)
            books.append((label, side, shown_amount))
    expenses: dict[tuple, Decimal] = {}
    shown: dict[str, dict] = {}
    for part in parts:
        if part.expense is not None:
            key = (part.expense["id"], tuple(sorted((part.tags or {}).items())))
            expenses[key] = expenses.get(key, Decimal(0)) + part.amount - part.included
            shown[part.expense["id"]] = part.expense
    for account_id, tag_key in sorted(expenses, key=lambda k: (shown[k[0]]["number"], str(k[1]))):
        account = shown[account_id]
        mapping = dict(tag_key) or None
        amount = expenses[(account_id, tag_key)]
        if amount == 0:
            continue
        leg, side, shown_amount = _leg(account_id, amount, mapping)
        lines.append(leg)
        label = f"{account['number']} {account['name']}"
        if mapping:
            label += f"; tags {dimensions.card_tags(mapping)}"
        books.append((label, side, shown_amount))
        accounts.add(account_id)
    taxes: dict[str, Decimal] = {}
    for part in parts:
        for tax in part.taxes:
            taxes[tax.account_id] = taxes.get(tax.account_id, Decimal(0)) + tax.amount
    for account_id in sorted(taxes, key=lambda a: _account(ctx, a)["number"]):
        amount = taxes[account_id]
        if amount == 0:
            continue
        account = _account(ctx, account_id)
        leg, side, shown_amount = _leg(account_id, amount)
        lines.append(leg)
        books.append((f"{account['number']} {account['name']}", side, shown_amount))
        accounts.add(account_id)
    return lines, books, accounts


def _allocations(ctx: Ctx, bill: dict, supplier: dict, total: Decimal) -> tuple[dict | None, list[Allocation]]:
    """The named bill's own item first, up to what it owes, held or not; then the supplier's other open items in
    the books currency, oldest first, held ones left out. Returns the named item and the allocations."""
    named = bill_item(ctx, bill["id"])
    left = total
    out: list[Allocation] = []
    if named is not None and named["status"] == "open":
        take = min(left, to_decimal(named["outstanding"]))
        if take > 0:
            out.append(Allocation(named, take))
            left -= take
    for item in payables.open_items(ctx, supplier["id"], exclude_held=True):
        if left <= 0:
            break
        if named is not None and item["id"] == named["id"]:
            continue
        if (item.get("currency") or ctx.currency) != ctx.currency:
            continue
        take = min(left, to_decimal(item["outstanding"]))
        if take > 0:
            out.append(Allocation(item, take))
            left -= take
    return named, out


def _plan(ctx: Ctx, inp: RecordSupplierCreditInput) -> CreditPlan:
    bill = _bill(ctx, inp.bill)
    supplier = payables.supplier(ctx, bill["supplier_id"])
    when = inp.date or ctx.today
    if when > ctx.today:
        raise Refusal("A supplier credit can't be dated in the future.", "future_date", field="date")
    if when < bill["bill_date"]:
        raise Refusal(f"A supplier credit can't be dated before its bill ({bill['bill_date']:%d %b %Y}).",
                      "date_before_bill", field="date")
    period = dict(ledger.open_period(ctx, when))
    parts = _parts(ctx, bill, inp)
    total = quantize(sum((p.amount + p.on_top for p in parts), Decimal(0)), ctx.currency)
    posting, books, accounts = _posting(ctx, supplier, parts, total)
    ledger.check_post(ctx, when, VOUCHER, None, posting)
    named, allocations = _allocations(ctx, bill, supplier, total)
    rest = quantize(total - sum((a.amount for a in allocations), Decimal(0)), ctx.currency)
    owed = to_decimal(named["outstanding"]) if named is not None and named["status"] == "open" else Decimal(0)
    named_take = sum((a.amount for a in allocations if named is not None and a.item["id"] == named["id"]),
                     Decimal(0))
    after = quantize(owed - named_take, ctx.currency)
    rows: set = {("company", ctx.company_id), ("party", supplier["id"]), ("purchase_bill", bill["id"]),
                 ("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"])}
    rows.update(("account", account_id) for account_id in accounts)
    for part in parts:
        rows.add(("purchase_bill_line", part.bill_line["id"]))
        rows.add(("item", part.item["id"]))
        if part.bill_line["order_line_id"] is not None:
            rows.add(("purchase_order_line", part.bill_line["order_line_id"]))
        for row in dimensions.validate(ctx, part.tags).values():
            rows.add(("dimension_value", row["id"]))
    rows.update(("purchase_order", order_id) for order_id in _order_ids(ctx, parts))
    if named is not None:
        rows.add(("supplier_payable", named["id"]))
    rows.update(("supplier_payable", item["id"]) for item in payables.open_items(ctx, supplier["id"]))
    filled = []
    if inp.date is None:
        iso = when.isoformat()
        filled.append({"field": "date", "value": iso, "why": "today",
                       "text": f"{iso}: you did not send date, so today is used."})
    reason = inp.reason.strip() if inp.reason and inp.reason.strip() else None
    closings = tuple(line_balance.planned(ctx, when, _after_credit(ctx, parts), rows))
    return CreditPlan(bill, supplier, when, parts, total, allocations, rest, after, posting, books, reason,
                      filled, sorted(rows), closings)


def _after_credit(ctx: Ctx, parts: list[CreditPart]) -> dict:
    """The rows of each order line the credit touches, with the credited units and their clearing taken off."""
    gone: dict[str, list] = {}
    for part in parts:
        order_line_id = part.bill_line["order_line_id"]
        if order_line_id is None:
            continue
        gone.setdefault(order_line_id, []).append(line_balance.BillRow(
            part.bill_line["receipt_line_id"], -part.quantity, -(part.clearing or Decimal(0))))
    after = line_balance.read(ctx, list(gone))
    return {key: line_balance.changed(rows, bills=tuple(gone[key])) for key, rows in after.items()}


def _order_ids(ctx: Ctx, parts: list[CreditPart]) -> list[str]:
    line_ids = [p.bill_line["order_line_id"] for p in parts if p.bill_line["order_line_id"] is not None]
    if not line_ids:
        return []
    ol = ot.purchase_order_line
    found = dict(ctx.conn.execute(select(ol.c.id, ol.c.order_id).where(
        ol.c.company_id == ctx.company_id, ol.c.id.in_(line_ids))).all())
    return list(dict.fromkeys(found[lid] for lid in line_ids if lid in found))


# ---------------------------------------------------------------- the card

def preview(ctx: Ctx, inp: RecordSupplierCreditInput) -> Preview:
    plan = _plan(ctx, inp)
    sh, ccy = Shown(ctx.currency), ctx.currency
    sh.title(TITLE)
    sh.line("Bill", f"{plan.bill['number']}, {sh.amount(plan.bill['total'])} {ccy}")
    sh.line("Supplier", plan.supplier["name"])
    for part in plan.parts:
        value = (f"{fmt_qty(part.quantity)} x {part.item['name']} @ "
                 f"{sh.unit_price(part.bill_line['rate'])} = {sh.amount(part.amount)}")
        if part.shared:
            value += f" (line {part.number})"
        sh.line("Credit", value)
    for name, included, amount, of in _tax_rows(plan.parts):
        if included:
            sh.line("Tax", f"{name}, in the price: {sh.amount(amount)} of the {sh.amount(of)}")
        else:
            sh.line("Tax", f"{name}, on top: {sh.amount(amount)}")
    sh.line("Total credit", f"{sh.amount(plan.total)} {ccy}")
    for allocation in plan.allocations:
        sh.line(f"Applied to {allocation.item['source_number']}", f"{sh.amount(allocation.amount)} {ccy}")
    if plan.rest > 0:
        sh.line("Left as credit", f"{sh.amount(plan.rest)} {ccy}; {plan.supplier['name']}'s next bills take it "
                                  "first")
    sh.line("Outstanding after", f"{sh.amount(plan.outstanding_after)} {ccy}")
    line_balance.show(sh, list(plan.closings), ccy)
    sh.line("Date", f"{plan.when:%d %b %Y}")
    if plan.reason:
        sh.line("Reason", plan.reason)
    for label, side, amount in plan.books:
        sh.book(f"{label}: {side} {sh.amount(amount)} {ccy}")
    for entry in plan.filled:
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def _tax_rows(parts: list[CreditPart]) -> list[tuple[str, bool, Decimal, Decimal]]:
    """One row for each tax, by name: its name, whether it is in the price, its share in all, and the line shares
    it sits in."""
    rows: dict[str, list] = {}
    for part in parts:
        for tax in part.taxes:
            row = rows.setdefault(tax.tax_rate_id, [tax.name, tax.included, Decimal(0), Decimal(0)])
            row[2] += tax.amount
            row[3] += part.amount
    return sorted((tuple(row) for row in rows.values()), key=lambda row: row[0])


def read_set(ctx: Ctx, inp: RecordSupplierCreditInput) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read_set


# ---------------------------------------------------------------- the commit

def _result(ctx: Ctx, credit: dict) -> Result:
    """A credit's result from its stored rows: the commit and the read-back say the same."""
    sh, ccy = Shown(ctx.currency), ctx.currency
    bill = dict(ctx.conn.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.company_id == ctx.company_id,
        t.purchase_bill.c.id == credit["bill_id"])).mappings().one())
    a = ot.supplier_credit_allocation
    rows = ctx.conn.execute(select(a.c.amount, supplier_payable.c.id, supplier_payable.c.source_number,
                                   supplier_payable.c.posting_date).join(
        supplier_payable, (supplier_payable.c.company_id == a.c.company_id)
        & (supplier_payable.c.id == a.c.payable_id)).where(
        a.c.company_id == ctx.company_id, a.c.credit_id == credit["id"])).mappings().all()
    named = bill_item(ctx, bill["id"])
    named_id = named["id"] if named is not None else None
    rows = sorted(rows, key=lambda r: (r["id"] != named_id, r["posting_date"], r["source_number"]))
    figures = []
    total = f"{sh.amount(credit['total'], 'total', credit['number'])} {ccy}"
    figures.append(total)
    text = f"Recorded supplier credit {credit['number']} against {bill['number']}: {total}"
    applied = []
    for row in rows:
        shown = f"{sh.amount(row['amount'], 'applied', row['source_number'])} {ccy}"
        figures.append(shown)
        applied.append(f"{shown} to {row['source_number']}")
    if applied:
        text += f"; applied {', '.join(applied)}"
    rest = to_decimal(credit["total"]) - sum((to_decimal(r["amount"]) for r in rows), Decimal(0))
    if rest > 0:
        left = f"{sh.amount(rest)} {ccy}"
        figures.append(left)
        text += f"; {left} stays as credit for the supplier's next bills"
    owed = to_decimal(named["outstanding"]) if named is not None and named["status"] == "open" else Decimal(0)
    outstanding = f"{sh.amount(owed, 'outstanding', bill['number'])} {ccy}"
    figures.append(outstanding)
    text += f"; {bill['number']} now has {outstanding} outstanding."
    return Result(text, {"number": credit["number"], "total": str(credit["total"])}, figures, sh.amounts)


def commit(ctx: Ctx, inp: RecordSupplierCreditInput, key: str) -> Result:
    plan = _plan(ctx, inp)
    credit_id = new_id()
    number = next_number(ctx, "PCN", plan.when)
    ctx.conn.execute(ot.supplier_credit.insert().values(
        id=credit_id, company_id=ctx.company_id, number=number, bill_id=plan.bill["id"],
        supplier_id=plan.supplier["id"], credit_date=plan.when, currency=ctx.currency, total=plan.total,
        operation_key=key, created_at=now()))
    tax_lines = []
    for n, part in enumerate(plan.parts, 1):
        line_id = new_id()
        ctx.conn.execute(ot.supplier_credit_line.insert().values(
            id=line_id, company_id=ctx.company_id, credit_id=credit_id, bill_line_id=part.bill_line["id"],
            currency=ctx.currency, line_no=n, quantity=part.quantity, amount=part.amount,
            clearing=part.clearing if part.clearing else None))
        taxes = [{"tax_id": tax.tax_rate_id, "base": _text(-tax.base, ctx.currency),
                  "amount": _text(-tax.amount, ctx.currency)}
                 for tax in part.taxes if tax.base != 0 or tax.amount != 0]
        if taxes:
            tax_lines.append({"line_no": n, "line_id": line_id, "owner_type": "supplier_credit_line", "taxes": taxes})
    ledger.post(ctx, plan.when, VOUCHER, credit_id, plan.posting, operation_key=key)
    if tax_lines and is_enabled(ctx.conn, "tax"):  # off only for a bill whose taxes all came to 0.00
        call_service(ctx, "purchases", "tax.store", {
            "voucher_type": VOUCHER, "voucher_id": credit_id, "posting_date": plan.when.isoformat(),
            "direction": "in", "lines": tax_lines, "currency": ctx.currency})
    for allocation in plan.allocations:
        _allocate(ctx, credit_id, allocation.item["id"], allocation.amount)
    line_balance.settle(ctx, [p.bill_line["order_line_id"] for p in plan.parts if p.bill_line["order_line_id"]],
                        VOUCHER, credit_id, plan.when)
    bill_goods.recompute_orders(ctx, _order_ids(ctx, plan.parts))
    audit(ctx, NAME, VOUCHER, credit_id, detail={
        "number": number, "bill": plan.bill["number"], "total": str(plan.total), "reason": plan.reason})
    stored = dict(ctx.conn.execute(select(ot.supplier_credit).where(
        ot.supplier_credit.c.id == credit_id)).mappings().one())
    return _result(ctx, stored)


def _text(value: Decimal, currency: str) -> str:
    return canonical(quantize(value, currency), currency)


def credit_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(ot.supplier_credit).where(
        ot.supplier_credit.c.company_id == ctx.company_id,
        ot.supplier_credit.c.operation_key == key)).mappings().first()
    return None if row is None else _result(ctx, dict(row))


CONTRACT = WriteContract(
    NAME, "purchases", "write",
    "Record a supplier's credit against a submitted bill: which items and how many units come off. Code computes "
    "every amount and applies it to what the supplier is owed.",
    RecordSupplierCreditInput, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=credit_by_key, moves_money=True, policy_class="ask",
    amounts=("total", "applied", "outstanding"),
    planned=None)

CONTRACTS = [CONTRACT]

# The readers the supplier payment check asks: what credits took off one payable item (payables.credited), or off
# each open item of one supplier (payables.credited_items).
# The dated reader: each credit dated on or before a date, with what each took off each item.
SERVICES = [Service(payables.CREDITS_READ, "read", PayableCreditsIn, PayableCreditsOut, payable_credits),
            Service("supplier_payable_credits", "read", SupplierPayableCreditsIn, SupplierPayableCreditsOut,
                    supplier_payable_credits),
            Service("supplier_credits", "read", SupplierCreditsIn, SupplierCreditsOut, supplier_credits)]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="purchases", place=600)},
    "rights": {NAME: "reverse"},
    "approval_amounts": [NAME],
    "posting_types": {VOUCHER: PostingType(moves="protected", label="a supplier credit",
                                           undo="record a new bill for the amount")},
}
