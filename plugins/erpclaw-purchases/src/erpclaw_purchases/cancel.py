"""Cancel a submitted supplier bill and delete a draft bill.

`cancel_bill` posts the exact mirror of the bill's posting, closes its open
payable and marks it cancelled; `delete_draft_bill` removes a draft and its
lines. The mirror itself is posted by `bills.py`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Service, ServiceModel, Shown, WriteContract
from erpclaw_core.db import Runtime
from erpclaw_core.makers import ask_before_cancel
from erpclaw_core.money import fmt, quantize, to_decimal

from . import bills, line_balance, submit
from . import tables as t

CANCEL_NAME = "cancel_bill"
DELETE_NAME = "delete_draft_bill"

# The runtime role deletes a draft's lines and the draft; the database
# trigger refuses every other delete, so submitted rows stay fixed.
_current = t.purchase_bill.info["runtime"]
if not _current.delete:
    t.purchase_bill.info["runtime"] = Runtime(
        insert=_current.insert, update=_current.update, delete=True, lock=_current.lock)
_line_current = t.purchase_bill_line.info["runtime"]
if not _line_current.delete:
    t.purchase_bill_line.info["runtime"] = Runtime(
        insert=_line_current.insert, update=_line_current.update, delete=True,
        lock=_line_current.lock)


class CancelBillInput(Input):
    bill: str = Field(max_length=30, description="The bill number the owner named, e.g. BILL-2026-00003.")
    date: dt.date | None = Field(default=None, description="The reversal date, only if the owner said one (ISO).")


class DeleteDraftBillInput(Input):
    bill: str = Field(max_length=30, description="The draft bill's number as the owner named it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Deleting a draft posts nothing, so it takes no date."""
        return True


def _cancel_plan(ctx: Ctx, inp: CancelBillInput) -> bills.BillCancelPlan:
    return bills.plan_bill_cancel(ctx, submit.find_bill(ctx, inp.bill, ("submitted",)), inp.date or ctx.today)


def _maker_lines(ctx: Ctx, bill: dict) -> list[str]:
    """What the plugin that made the bill says before it is cancelled: nothing for a bill this plugin recorded."""
    return ask_before_cancel(ctx, "purchases", bill.get("made_by"), bills.VOUCHER, bill["id"], bill["number"])


def _mirror_books(sh: Shown, ctx: Ctx, plan: bills.BillCancelPlan) -> None:
    """Each mirrored line as the card shows it: the account by name, the
    supplier for a payable line, the sign, and both amounts for a foreign line."""
    bill_currency = plan.bill.get("currency") or ctx.currency
    for ln in plan.mirror:
        acc = plan.accounts[ln.account_id]
        who = plan.supplier["name"] if ln.party_id else f"{acc['number']} {acc['name']}"
        home_line = (ln.currency or ctx.currency) == ctx.currency
        if home_line:
            sign, amount = ("+", ln.debit) if to_decimal(ln.debit) > 0 else ("-", ln.credit)
            sh.book(f"{acc['name']} ({who}) {sign}{sh.amount(amount)}")
        else:
            assert ln.currency is not None
            if to_decimal(ln.debit) > 0:
                foreign_text = fmt(ln.debit, ln.currency)
                functional_text = sh.amount(ln.functional_debit or Decimal(0))
                sh.book(f"{acc['name']} ({who}) +{foreign_text} {ln.currency} = "
                        f"{functional_text} {ctx.currency}")
            else:
                foreign_text = fmt(ln.credit, ln.currency)
                functional_text = sh.amount(ln.functional_credit or Decimal(0))
                sh.book(f"{acc['name']} ({who}) -{foreign_text} {ln.currency} = "
                        f"{functional_text} {ctx.currency}")
    _ = bill_currency


def preview_cancel(ctx: Ctx, inp: CancelBillInput) -> Preview:
    plan = _cancel_plan(ctx, inp)
    bill, sh = plan.bill, Shown(ctx.currency)
    bill_currency = bill.get("currency") or ctx.currency
    home = bill_currency == ctx.currency
    sh.line("Bill", bill["number"])
    sh.line("Supplier", plan.supplier["name"])
    if home:
        sh.line("Total", f"{sh.amount(bill['total'])} {ctx.currency}")
    else:
        functional = bill.get("functional_total") or bill["total"]
        sh.line("Total", f"{fmt(bill['total'], bill_currency)} {bill_currency} = "
                         f"{sh.amount(functional)} {ctx.currency}")
    sh.line("Dated", f"{bill['bill_date']:%d %b %Y}")
    sh.line("Status now", bill["status"])
    sh.line("Reversal date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    outstanding = to_decimal(plan.payable["outstanding"])
    zero = quantize(Decimal(0), ctx.currency)
    if home:
        sh.line("Payable", f"{sh.amount(outstanding)} {ctx.currency} outstanding becomes "
                           f"{sh.amount(zero)} {ctx.currency}; status reversed.")
    else:
        sh.line("Payable", f"{fmt(outstanding, bill_currency)} {bill_currency} outstanding becomes "
                           f"{fmt(Decimal(0), bill_currency)} {bill_currency}; status reversed.")
    _mirror_books(sh, ctx, plan)
    for words in plan.warnings:
        sh.warning(words)
    sh.book(f"The original entries stay; reversing entries are added on {plan.when:%d %b %Y}.")
    line_balance.show_back(sh, ctx, list(plan.turned), ctx.currency)
    line_balance.show(sh, list(plan.closings), ctx.currency)
    if ledger.find_period(ctx, plan.original["posting_date"])["id"] != ledger.find_period(ctx, plan.when)["id"]:
        sh.warning(f"{bill['number']} stays in the figures of {plan.original['posting_date']:%B %Y}; "
                   f"the reversal is dated {plan.when:%d %b %Y}. To take it out of "
                   f"{plan.original['posting_date']:%B %Y} instead, give a date in that month.")
    for line in _maker_lines(ctx, bill):
        sh.warning(line)
    sh.title("Cancel a supplier bill")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    # the approval amount: the cancelled bill's total in the books currency, as its Total line shows it
    total = to_decimal(bill["total"] if home else (bill.get("functional_total") or bill["total"]))
    return Preview(card, token, needs=ApprovalNeeds(amount=total))


def read_set_cancel(ctx: Ctx, inp: CancelBillInput) -> list[tuple[str, str]]:
    return _cancel_plan(ctx, inp).read_set


def commit_cancel(ctx: Ctx, inp: CancelBillInput, key: str) -> Result:
    bill = submit.find_bill(ctx, inp.bill, ("submitted",))
    _maker_lines(ctx, bill)
    return bills.commit_bill_cancel(ctx, bill["id"], inp.date or ctx.today, key)


def cancel_by_key(ctx: Ctx, key: str) -> Result | None:
    return bills.find_bill_cancel_by_key(ctx, key)


def _delete_bill(ctx: Ctx, said: str) -> tuple[dict, dict, list[dict]]:
    """The draft the owner named, with its supplier and lines, or the refusal
    when it is not a draft."""
    bill = submit.find_bill(ctx, said, ("draft",))
    if bill["company_id"] != ctx.company_id:
        raise Refusal("That bill belongs to another company.", "bill_unknown")
    if bill["status"] == "submitted":
        raise Refusal(f"{bill['number']} is submitted, so it cannot be deleted. "
                      "Cancel it with cancel_bill.", "not_a_draft")
    if bill["status"] != "draft":
        raise Refusal(f"{bill['number']} is {bill['status']}, so it cannot be deleted.", "not_a_draft")
    supplier = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id,
        m.party.c.id == bill["supplier_id"])).mappings().first()
    if supplier is None:
        raise Refusal("That bill's supplier is not in these books.", "supplier_unknown")
    lines = [dict(r) for r in ctx.conn.execute(select(t.purchase_bill_line).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.bill_id == bill["id"])).mappings()]
    return bill, dict(supplier), lines


def preview_delete(ctx: Ctx, inp: DeleteDraftBillInput) -> Preview:
    bill, supplier, lines = _delete_bill(ctx, inp.bill)
    sh = Shown(ctx.currency)
    bill_currency = bill.get("currency") or ctx.currency
    home = bill_currency == ctx.currency
    sh.line("Bill", bill["number"])
    sh.line("Supplier", supplier["name"])
    if home:
        sh.line("Total", f"{sh.amount(bill['total'])} {ctx.currency}")
    else:
        functional = bill.get("functional_total") or bill["total"]
        sh.line("Total", f"{fmt(bill['total'], bill_currency)} {bill_currency} = "
                         f"{sh.amount(functional)} {ctx.currency}")
    sh.line("Dated", f"{bill['bill_date']:%d %b %Y}")
    sh.line("Due", f"{bill['due_date']:%d %b %Y}")
    if bill["reference"]:
        sh.line("Reference", bill["reference"])
    sh.book("Nothing posts to the books; the draft and its lines are removed.")
    sh.title("Delete a draft supplier bill")
    card = sh.card()
    rows = sorted({("company", ctx.company_id), ("party", supplier["id"]),
                   ("purchase_bill", bill["id"])}
                  | {("purchase_bill_line", ln["id"]) for ln in lines})
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": rows},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def read_set_delete(ctx: Ctx, inp: DeleteDraftBillInput) -> list[tuple[str, str]]:
    bill, supplier, lines = _delete_bill(ctx, inp.bill)
    return sorted({("company", ctx.company_id), ("party", supplier["id"]),
                   ("purchase_bill", bill["id"])}
                  | {("purchase_bill_line", ln["id"]) for ln in lines})


def _delete_result(ctx: Ctx, number: str, total: Decimal, bill_currency: str,
                   functional_total=None) -> Result:
    sh = Shown(ctx.currency)
    home = bill_currency == ctx.currency
    if home:
        total_text = f"{sh.amount(total, 'total', number)} {ctx.currency}"
    else:
        functional = functional_total if functional_total is not None else total
        total_text = (f"{fmt(total, bill_currency)} {bill_currency} = "
                      f"{sh.amount(functional, 'total', number)} {ctx.currency}")
    return Result(f"Deleted draft bill {number} ({total_text}).",
                  {"number": number}, [total_text], sh.amounts)


class VoucherLineIdsIn(ServiceModel):
    voucher_type: Literal["supplier_bill"]
    voucher_id: str


class VoucherLineIdsOut(ServiceModel):
    line_ids: list[str]


def voucher_line_ids(ctx: Ctx, inp: VoucherLineIdsIn) -> dict:
    """Read the company's line IDs for one supplier bill."""
    line = t.purchase_bill_line.c
    ids = ctx.conn.execute(select(line.id).where(
        line.company_id == ctx.company_id, line.bill_id == inp.voucher_id).order_by(line.id)).scalars().all()
    return {"line_ids": ids}


SERVICES = [Service("voucher_line_ids", "read", VoucherLineIdsIn, VoucherLineIdsOut, voucher_line_ids)]


def commit_delete(ctx: Ctx, inp: DeleteDraftBillInput, key: str) -> Result:
    bill, _supplier, lines = _delete_bill(ctx, inp.bill)
    number = bill["number"]
    total = to_decimal(bill["total"])
    bill_currency = bill.get("currency") or ctx.currency
    functional_total = bill.get("functional_total")
    from erpclaw_core.plugins import call_service

    try:
        call_service(ctx, "purchases", "tax.remove_unposted",
                     {"voucher_type": "supplier_bill", "voucher_id": bill["id"],
                      "voucher_line_ids": [line["id"] for line in lines]})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
    ctx.conn.execute(t.purchase_bill_line.delete().where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.bill_id == bill["id"]))
    res = ctx.conn.execute(t.purchase_bill.delete().where(
        t.purchase_bill.c.company_id == ctx.company_id,
        t.purchase_bill.c.id == bill["id"],
        t.purchase_bill.c.status == "draft"))
    if res.rowcount != 1:
        raise Refusal("That bill changed while it was being deleted; nothing was saved.", "conflict")
    audit(ctx, "delete_draft_bill", "purchase_bill", bill["id"], detail={"number": number})
    return _delete_result(ctx, number, total, bill_currency, functional_total)


def delete_by_key(ctx: Ctx, key: str) -> Result | None:
    """A deleted draft by its operation key, from its outcome row (its own rows are gone)."""
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    result = json.loads(dict(row)["result_json"])
    return Result(result.get("text") or "", result.get("data") or {},
                  result.get("figures") or [],
                  [Amount(**a) for a in result.get("amounts") or []])


CANCEL_CONTRACT = WriteContract(
    CANCEL_NAME, "purchases", "write",
    "Cancel a submitted supplier bill by its number, reversing what it posted.",
    CancelBillInput, preview=preview_cancel, commit=commit_cancel,
    find_by_operation_key=cancel_by_key, read_set=read_set_cancel,
    amounts=("total",), moves_money=True, policy_class="ask")

DELETE_CONTRACT = WriteContract(
    DELETE_NAME, "purchases", "write",
    "Delete a draft supplier bill by its number.",
    DeleteDraftBillInput, preview=preview_delete, commit=commit_delete,
    find_by_operation_key=delete_by_key, read_set=read_set_delete,
    amounts=("total",), moves_money=False, policy_class="deletion",
    no_date_reason={"en": "Deleting a draft posts nothing to the books."})
