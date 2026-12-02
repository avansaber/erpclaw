"""Make a supplier bill for another plugin, inside that plugin's own approved card.

Two services in the engine's pair form: `preview_make_bill` (a read) runs every check the write runs and writes
nothing; `make_bill` (a write) records and submits the bill. Both take the same input and give the same output:
the bill's figures, the posting lines and the rows read, so the caller's card shows the books rows and binds what
it read. A made bill is always submitted, in the books currency, with no tax and no goods receipt.

A normal bill is a bill as `record_bill` records it: each line names an expense account. An opening bill is a bill
brought in from earlier books: its lines name no account and it gives no bill date; each line posts against the
temporary opening account (the account of role `opening_clearing`) on the books' start, and the bill keeps its
original date, its own due date and its old number, unique among that supplier's opening bills. Its reference is
the old number unless one is sent, so a bill recorded later by hand with that reference gets the duplicate warning.

`bill_state` reads one bill's number, status, total, what is still owed on it, whether it is an opening bill and
which plugin made it.
"""
from __future__ import annotations

import datetime as dt
from datetime import timedelta
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, StringConstraints, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import ledger, models as m, payables, setup
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.makers import card_plugin
from erpclaw_core.money import MoneyError, canonical, to_amount, to_decimal
from erpclaw_core.previews import CardRow, PostingLine, PreviewBase

from . import bills
from . import tables as t
from .suppliers import refuse_if_blocked

OPENING_ROLE = "opening_clearing"
DEFAULT_DAYS = 30
OPENING_FIELDS_TEXT = ("An opening bill names no account and no date; it posts against the temporary opening account "
                       "on the books' start.")

Amount = Annotated[Decimal, BeforeValidator(bills._plain_amount), WithJsonSchema({"type": "string"})]
OldNumber = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class MakeBillLine(ServiceModel):
    """One line: an expense account (none for an opening bill), its amount as exact decimal text, a note and the
    line's tags."""

    account_id: str | None = Field(default=None, max_length=36)
    amount: Amount
    note: str | None = Field(default=None, max_length=500)
    dimensions: dict[str, str] | None = None


class OpeningIn(ServiceModel):
    """The bill as the earlier books held it: its own date and its number there."""

    original_date: dt.date
    old_number: OldNumber


class MakeBillIn(ServiceModel):
    supplier_id: str = Field(min_length=1, max_length=36)
    lines: list[MakeBillLine] = Field(min_length=1, max_length=20)
    bill_date: dt.date | None = None
    due_date: dt.date | None = None
    reference: str | None = Field(default=None, max_length=200)
    opening: OpeningIn | None = None


class MadeBillOut(PreviewBase):
    """The bill as it posts: none for `bill_id` and `number` in the preview; amounts as exact decimal text."""

    bill_id: str | None = None
    number: str | None = None
    total: str
    bill_date: dt.date
    due_date: dt.date
    warnings: list[str] = []


class BillStateIn(ServiceModel):
    bill_id: str = Field(min_length=1, max_length=36)


class BillStateOut(ServiceModel):
    number: str
    status: str
    total: str
    outstanding: str
    opening: bool
    made_by: str | None = None


def _account(ctx: Ctx, account_id: str, n: int) -> dict:
    row = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                                   m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal(f"Line {n} names an account these books do not have.", "account_unknown",
                      field=f"lines.{n}.account_id")
    return dict(row)


def _amount(ctx: Ctx, value, n: int) -> Decimal:
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError:
        raise Refusal("The amount must be a plain amount above zero.", "bad_amount",
                      field=f"lines.{n}.amount") from None
    if amount <= 0:
        raise Refusal("The amount must be a plain amount above zero.", "bad_amount", field=f"lines.{n}.amount")
    return amount


def _due(supplier: dict, start: dt.date) -> dt.date:
    days = supplier.get("payment_days")
    return start + timedelta(days=days if days is not None else DEFAULT_DAYS)


def _check_dimensions(inp: MakeBillIn) -> None:
    """A bill line takes no tags yet: a tagged line is refused, never made without its tags."""
    for n, line in enumerate(inp.lines, 1):
        if line.dimensions:
            raise Refusal("A bill line can't carry tags yet; send the line without tags.", "bill_tags_unavailable",
                          field=f"lines.{n}.dimensions")


def _taken(ctx: Ctx, supplier: dict, old_number: str) -> None:
    """Refuse an old number that is already one of this supplier's opening bills (a cancelled one frees it)."""
    pb = t.purchase_bill
    row = ctx.conn.execute(select(pb.c.number).where(
        pb.c.company_id == ctx.company_id, pb.c.supplier_id == supplier["id"], pb.c.opening.is_(True),
        pb.c.old_number == old_number, pb.c.status != "cancelled").order_by(pb.c.number).limit(1)).first()
    if row is not None:
        raise Refusal(f"{old_number} is already an opening bill of {supplier['name']} ({row.number}).",
                      "opening_number_taken", field="opening.old_number")


def _request(ctx: Ctx, inp: MakeBillIn, maker: str | None) -> bills.BillRequest:
    """The bill request for these inputs, after every refusal of its mode."""
    supplier = payables._supplier(ctx, inp.supplier_id)
    _check_dimensions(inp)
    reference = inp.reference.strip() if inp.reference and inp.reference.strip() else None
    if inp.opening is None:
        refuse_if_blocked(supplier, ctx.today, "no bill can be recorded")
        lines = []
        for n, line in enumerate(inp.lines, 1):
            if line.account_id is None:
                raise Refusal(f"Line {n} names no expense account.", "account_missing",
                              field=f"lines.{n}.account_id")
            account = _account(ctx, line.account_id, n)
            bills._check_expense(account)
            note = line.note.strip() if line.note else None
            lines.append(bills.ResolvedLine(account["id"], _amount(ctx, line.amount, n), note or None))
        bill_date = inp.bill_date or ctx.today
        if bill_date > ctx.today:
            raise Refusal("A bill can't be dated in the future.", "future_date", field="bill_date")
        due_date = inp.due_date or _due(supplier, bill_date)
        if due_date < bill_date:
            raise Refusal("The due date can't be before the bill date.", "due_before_bill", field="due_date")
        return bills.BillRequest(supplier["id"], tuple(lines), bill_date, due_date, reference, True,
                                 currency=ctx.currency, maker=maker)
    if inp.bill_date is not None or any(line.account_id is not None for line in inp.lines):
        raise Refusal(OPENING_FIELDS_TEXT, "opening_fields")
    clearing = ledger.account_by_type(ctx, OPENING_ROLE)
    original = inp.opening.original_date
    if original > ctx.today:
        raise Refusal("An opening bill's original date can't be in the future.", "future_date",
                      field="opening.original_date")
    old_number = inp.opening.old_number
    _taken(ctx, supplier, old_number)
    lines = []
    for n, line in enumerate(inp.lines, 1):
        note = line.note.strip() if line.note else None
        lines.append(bills.ResolvedLine(clearing["id"], _amount(ctx, line.amount, n), note or None))
    due_date = inp.due_date or _due(supplier, original)
    return bills.BillRequest(supplier["id"], tuple(lines), setup.books_start(ctx), due_date,
                             reference or old_number, True, currency=ctx.currency, maker=maker, opening=True,
                             original_date=original, old_number=old_number)


def _output(ctx: Ctx, request: bills.BillRequest, plan: bills.BillPlan, bill_id: str | None = None,
            number: str | None = None) -> dict:
    accounts = {ln.account["id"]: ln.account for ln in plan.lines}
    accounts[plan.payable["id"]] = plan.payable
    missing = {ln.account_id for ln in plan.posting} - set(accounts)
    if missing:
        accounts.update({row["id"]: dict(row) for row in ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id.in_(missing))).mappings()})
    supplier = plan.supplier["name"]
    zero = canonical(Decimal(0), ctx.currency)
    lines = [PostingLine(account_number=accounts[ln.account_id]["number"],
                         account_name=accounts[ln.account_id]["name"],
                         debit=canonical(to_decimal(ln.debit), ctx.currency) if ln.debit else zero,
                         credit=canonical(to_decimal(ln.credit), ctx.currency) if ln.credit else zero,
                         party=supplier if ln.party_id else "").model_dump()
             for ln in plan.posting]
    total = canonical(plan.total, ctx.currency)
    rows = [("Supplier", supplier), ("Bill date", request.bill_date.isoformat()),
            ("Due", request.due_date.isoformat())]
    if request.opening:
        rows += [("Old number", request.old_number or ""), ("Original date", request.original_date.isoformat())]
    if request.reference:
        rows.append(("Reference", request.reference))
    rows.append(("Total", f"{total} {ctx.currency}"))
    warnings = []
    if plan.duplicate is not None:
        warnings.append(f"{supplier} already has a bill with reference {request.reference} "
                        f"({plan.duplicate['number']}).")
    return {"bill_id": bill_id, "number": number, "total": total, "bill_date": request.bill_date.isoformat(),
            "due_date": request.due_date.isoformat(), "lines": lines,
            "read_set": [list(row) for row in plan.read_set],
            "card_rows": [CardRow(label=label, value=value).model_dump() for label, value in rows],
            "warnings": warnings}


def preview_make_bill(ctx: Ctx, inp: MakeBillIn) -> dict:
    """Every check of `make_bill`, the books' own posting check included; writes nothing."""
    request = _request(ctx, inp, None)
    return _output(ctx, request, bills.plan_bill(ctx, request))


def make_bill(ctx: Ctx, inp: MakeBillIn) -> dict:
    """Record and submit the bill inside the caller's approved card. The chain head is taken first, so an old number
    is checked under the lock that every posting of these books takes."""
    ledger.lock_chain(ctx)
    request = _request(ctx, inp, card_plugin(ctx))
    plan = bills.plan_bill(ctx, request)
    number = bills.commit_bill(ctx, request, None).data["number"]
    bill_id = ctx.conn.execute(select(t.purchase_bill.c.id).where(
        t.purchase_bill.c.company_id == ctx.company_id, t.purchase_bill.c.number == number)).scalar_one()
    return _output(ctx, request, plan, bill_id, number)


def bill_state(ctx: Ctx, inp: BillStateIn) -> dict:
    """One bill of these books: its number, status, total, what its payable items still owe, whether it is an
    opening bill and which plugin made it."""
    row = ctx.conn.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.company_id == ctx.company_id, t.purchase_bill.c.id == inp.bill_id)).mappings().first()
    if row is None:
        raise Refusal("These books have no such bill.", "bill_unknown", field="bill_id")
    bill = dict(row)
    currency = bill.get("currency") or ctx.currency
    owed, _ = bills._stored_owed(ctx, {**bill, "currency": currency})
    return {"number": bill["number"], "status": bill["status"], "total": canonical(to_decimal(bill["total"]), currency),
            "outstanding": canonical(owed, currency), "opening": bool(bill["opening"]), "made_by": bill["made_by"]}


PREVIEW = Service("preview_make_bill", "read", MakeBillIn, MadeBillOut, preview_make_bill)
MAKE = Service("make_bill", "write", MakeBillIn, MadeBillOut, make_bill)
STATE = Service("bill_state", "read", BillStateIn, BillStateOut, bill_state)
SERVICES = [PREVIEW, MAKE, STATE]
