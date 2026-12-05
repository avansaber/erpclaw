"""Hold a submitted supplier bill so payments skip it, and release it again.

Holding moves no posting: it flags the bill's open payable item through the core payables, with an optional
release date from which payment may take the bill again, and keeps the owner's words as the bill's hold reason.
Releasing clears both. Each is a card the owner approves; the card's read set binds the bill, its item and each
payment standing on it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import datetime as dt
import hashlib
import json
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, payables
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Amount, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.db import Runtime
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.payable_tables import supplier_payable

from . import bills, submit
from . import tables as t

HOLD_NAME = "hold_bill"
RELEASE_NAME = "release_bill"

_current = t.purchase_bill.info["runtime"]
if "hold_reason" not in _current.update:
    t.purchase_bill.info["runtime"] = Runtime(
        insert=_current.insert, update=(*_current.update, "hold_reason"),
        delete=_current.delete, lock=_current.lock)

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


class HoldBillInput(Input):
    bill: str = Field(max_length=30, description="The bill number the owner named, e.g. BILL-2026-00003.")
    reason: str | None = Field(default=None, max_length=200,
                               description="Why the bill waits, only if the owner said why.")
    release_date: dt.date | None = Field(
        default=None,
        description="The date from which payment may take the bill again, YYYY-MM-DD; empty means until released.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Holding posts nothing, so it takes no posting date; the release date only ends the wait."""
        return True


class ReleaseBillInput(Input):
    bill: str = Field(max_length=30, description="The bill number the owner named, e.g. BILL-2026-00003.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Releasing posts nothing, so it takes no posting date."""
        return True


@dataclass(frozen=True)
class HoldPlan:
    """A bill with its supplier and its open payable rows, checked before its card: the item the hold flags,
    what the bill still owes, each payment standing on it, and the rows the card binds."""
    bill: dict
    supplier: dict
    item: dict | None
    owed: Decimal
    functional_owed: Decimal
    live: list
    read_set: list


def _bill_items(ctx: Ctx, bill: dict, *, lock: bool = False) -> list[dict]:
    """The bill's open payable rows, oldest first: its own row, or the goods receipt row it took over."""
    q = select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id,
        supplier_payable.c.supplier_id == bill["supplier_id"],
        supplier_payable.c.status == "open",
        ((supplier_payable.c.source_type == bills.VOUCHER) & (supplier_payable.c.source_id == bill["id"]))
        | ((supplier_payable.c.source_type == payables.DELIVERY)
           & (supplier_payable.c.source_number == bill["number"]))).order_by(
        supplier_payable.c.posting_date, supplier_payable.c.source_number, supplier_payable.c.id)
    return [dict(r) for r in ctx.conn.execute(ledger.for_update(ctx, q) if lock else q).mappings()]


def _plan_from_bill(ctx: Ctx, bill: dict, *, lock: bool = False) -> HoldPlan:
    supplier = payables._supplier(ctx, bill["supplier_id"])
    rows = _bill_items(ctx, bill, lock=lock)
    item = rows[0] if rows else None
    owed = quantize(sum((to_decimal(r["outstanding"]) for r in rows), Decimal(0)), bill["currency"])
    functional = quantize(sum((to_decimal(r["functional_outstanding"]) for r in rows), Decimal(0)), ctx.currency)
    live = bills.live_bill_payments(ctx, item["id"]) if item is not None else []
    bound: set = {("company", ctx.company_id), ("party", supplier["id"]), ("purchase_bill", bill["id"])}
    if item is not None:
        bound.add(("supplier_payable", item["id"]))
    bound.update(("supplier_payment", entry["payment_id"]) for entry in live)
    return HoldPlan(bill, supplier, item, owed, functional, live, sorted(bound))


def _plan(ctx: Ctx, said: str, *, lock: bool = False) -> HoldPlan:
    return _plan_from_bill(ctx, submit.find_bill(ctx, said, ("submitted",)), lock=lock)


def _refuse_unless_holdable(plan: HoldPlan) -> None:
    bill = plan.bill
    if bill["status"] != "submitted":
        if bill["status"] == "draft":
            raise Refusal(f"{bill['number']} is still a draft. Submit it before holding it.", "bill_not_open")
        raise Refusal(f"{bill['number']} is {bill['status']}, so it cannot be held.", "bill_not_open")
    if plan.item is None:
        raise Refusal(f"{bill['number']} has no open payable, so there is nothing to hold.", "bill_not_open")


def _refuse_if_held(plan: HoldPlan, until: date | None) -> None:
    assert plan.item is not None
    if plan.item["on_hold"] and plan.item["hold_until"] == until:
        when = f" until {_display(until)}" if until is not None else " until it is released"
        raise Refusal(f"{plan.bill['number']} is already held{when}.", "already_held")


def _refuse_unless_held(ctx: Ctx, plan: HoldPlan) -> None:
    bill = plan.bill
    if bill["status"] == "draft":
        raise Refusal(f"{bill['number']} is a draft, so it is not on hold.", "bill_not_held")
    if bill["status"] != "submitted":
        raise Refusal(f"{bill['number']} is {bill['status']}, so it is not on hold.", "bill_not_held")
    if plan.item is None or not payables.is_held(plan.item, ctx.today):
        release = plan.item.get("hold_until") if plan.item is not None else None
        if plan.item is not None and plan.item.get("on_hold") and release is not None \
                and release <= ctx.today:
            raise Refusal(f"{bill['number']} is not held from {_display(release)} on.", "bill_not_held")
        raise Refusal(f"{bill['number']} is not on hold.", "bill_not_held")


def _outstanding_line(sh: Shown, ctx: Ctx, plan: HoldPlan) -> None:
    bill_currency = plan.bill.get("currency") or ctx.currency
    if bill_currency == ctx.currency:
        sh.line("Outstanding", f"{sh.amount(plan.owed)} {ctx.currency}")
    else:
        sh.line("Outstanding", f"{fmt(plan.owed, bill_currency)} {bill_currency} = "
                               f"{sh.amount(plan.functional_owed)} {ctx.currency}")


def _token(card, read_set) -> str:
    return hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": read_set},
                                     sort_keys=True).encode()).hexdigest()


def preview_hold(ctx: Ctx, inp: HoldBillInput) -> Preview:
    plan = _plan(ctx, inp.bill)
    _refuse_unless_holdable(plan)
    _refuse_if_held(plan, inp.release_date)
    bill, sh = plan.bill, Shown(ctx.currency)
    sh.line("Bill", bill["number"])
    sh.line("Supplier", plan.supplier["name"])
    _outstanding_line(sh, ctx, plan)
    sh.line("Release date", _display(inp.release_date) if inp.release_date is not None else "until released")
    if inp.reason:
        sh.line("Reason", inp.reason)
    sh.book("The posting stays; only payment waits.")
    if inp.release_date is not None and inp.release_date <= ctx.today:
        sh.warning(f"{bill['number']} is not held from {_display(inp.release_date)} on; payment may take it.")
    sh.title("Hold a bill")
    card = sh.card()
    return Preview(card, _token(card, plan.read_set))


def read_set_hold(ctx: Ctx, inp: HoldBillInput) -> list:
    return _plan(ctx, inp.bill).read_set


def _result(ctx: Ctx, plan: HoldPlan, held: bool, until: date | None) -> Result:
    sh = Shown(ctx.currency)
    bill_currency = plan.bill.get("currency") or ctx.currency
    out = sh.amount(plan.functional_owed, "outstanding", plan.bill["number"])
    total = f"{out} {ctx.currency}" if bill_currency == ctx.currency else \
        f"{fmt(plan.owed, bill_currency)} {bill_currency} = {out} {ctx.currency}"
    if held:
        if until is not None and until <= ctx.today:
            tail = f"it is not held from {_display(until)} on, so payment may take it"
        elif until is not None:
            tail = f"payment will skip it until {_display(until)}"
        else:
            tail = "payment will skip it until it is released"
        text = f"Held {plan.bill['number']} ({total} outstanding); {tail}."
    else:
        text = f"Released {plan.bill['number']} ({total} outstanding); payment may take it again."
    return Result(text, {"number": plan.bill["number"]}, [total], sh.amounts)


def _locked_bill(ctx: Ctx, said: str) -> dict:
    found = submit.find_bill(ctx, said, ("submitted",))
    row = ctx.conn.execute(ledger.for_update(ctx, select(t.purchase_bill).where(
        t.purchase_bill.c.company_id == ctx.company_id,
        t.purchase_bill.c.id == found["id"]))).mappings().first()
    if row is None:
        raise Refusal("That bill does not exist in this company.", "bill_unknown")
    return dict(row)


def commit_hold(ctx: Ctx, inp: HoldBillInput, key: str) -> Result:
    plan = _plan_from_bill(ctx, _locked_bill(ctx, inp.bill), lock=True)
    _refuse_unless_holdable(plan)
    _refuse_if_held(plan, inp.release_date)
    assert plan.item is not None
    payables.set_hold(ctx, source_type=plan.item["source_type"], source_id=plan.item["source_id"],
                      on=True, until=inp.release_date)
    res = ctx.conn.execute(t.purchase_bill.update().where(
        t.purchase_bill.c.company_id == ctx.company_id, t.purchase_bill.c.id == plan.bill["id"],
        t.purchase_bill.c.status == "submitted").values(hold_reason=inp.reason))
    if res.rowcount != 1:
        raise Refusal("That bill changed while it was being held; nothing was saved.", "conflict")
    audit(ctx, "hold_bill", "purchase_bill", plan.bill["id"], detail={"number": plan.bill["number"]})
    return _result(ctx, plan, True, inp.release_date)


def preview_release(ctx: Ctx, inp: ReleaseBillInput) -> Preview:
    plan = _plan(ctx, inp.bill)
    _refuse_unless_held(ctx, plan)
    bill, sh = plan.bill, Shown(ctx.currency)
    sh.line("Bill", bill["number"])
    sh.line("Supplier", plan.supplier["name"])
    _outstanding_line(sh, ctx, plan)
    sh.book("Payment may take this bill again.")
    sh.title("Release a bill")
    card = sh.card()
    return Preview(card, _token(card, plan.read_set))


def read_set_release(ctx: Ctx, inp: ReleaseBillInput) -> list:
    return _plan(ctx, inp.bill).read_set


def commit_release(ctx: Ctx, inp: ReleaseBillInput, key: str) -> Result:
    plan = _plan_from_bill(ctx, _locked_bill(ctx, inp.bill), lock=True)
    _refuse_unless_held(ctx, plan)
    assert plan.item is not None
    payables.set_hold(ctx, source_type=plan.item["source_type"], source_id=plan.item["source_id"],
                      on=False, until=None)
    res = ctx.conn.execute(t.purchase_bill.update().where(
        t.purchase_bill.c.company_id == ctx.company_id, t.purchase_bill.c.id == plan.bill["id"],
        t.purchase_bill.c.status == "submitted").values(hold_reason=None))
    if res.rowcount != 1:
        raise Refusal("That bill changed while it was being released; nothing was saved.", "conflict")
    audit(ctx, "release_bill", "purchase_bill", plan.bill["id"], detail={"number": plan.bill["number"]})
    return _result(ctx, plan, False, None)


def _by_key(ctx: Ctx, key: str) -> Result | None:
    """A hold or release by its operation key, from its outcome row (neither writes a key of its own)."""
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


HOLD_CONTRACT = WriteContract(
    HOLD_NAME, "purchases", "write",
    "Hold a submitted supplier bill by its number, so payments skip it; the posting stays.",
    HoldBillInput, preview=preview_hold, commit=commit_hold, read_set=read_set_hold,
    find_by_operation_key=_by_key, amounts=("outstanding",), moves_money=False,
    no_date_reason={"en": "holding a bill posts nothing; only payment waits."})

RELEASE_CONTRACT = WriteContract(
    RELEASE_NAME, "purchases", "write",
    "Release a held supplier bill by its number, so payments may take it again.",
    ReleaseBillInput, preview=preview_release, commit=commit_release, read_set=read_set_release,
    find_by_operation_key=_by_key, amounts=("outstanding",), moves_money=False,
    no_date_reason={"en": "releasing a bill posts nothing; payment may take it again."})

CONTRACTS = [HOLD_CONTRACT, RELEASE_CONTRACT]

DECLARES = {"tool_areas": {HOLD_NAME: ToolPlace(area="purchases", place=140),
                           RELEASE_NAME: ToolPlace(area="purchases", place=150)}}
