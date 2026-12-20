"""Record a tip received, thank the giver, and list the tips.

One action, `tip_jar_record_tip`: a tip received is a pair of lines (debit
the account the cash went into, credit an income account), both named by the
person and resolved among the company's accounts. `tip_jar_thank_tip` marks
one tip as thanked and posts nothing. `tip_jar_list_tips` lists them. A
tip's amount is read from its own posting, never copied to the tip's row.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, Shown, WriteContract
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import PLAIN, MoneyError, quantize, to_amount, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.voucher_numbers import VoucherNumbersIn, VoucherNumbersOut

from . import tables as t

RECORD = "tip_jar_record_tip"
THANK = "tip_jar_thank_tip"
LIST = "tip_jar_list_tips"
VOUCHER = "tip_jar_tip"
SERIES = "TIP"
TOTAL = "tip_jar_tips_total"


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _plain_amount(value):
    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("The amount must be an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("The amount must be an exact plain number.")
    return value


class RecordTipInput(Input):
    amount: Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})] = Field(
        description="The tip received as exact decimal text, e.g. 25.00.")
    cash_account: str = Field(
        max_length=200, description="The account the cash went into, by number or name, exactly as the owner said it.")
    income_account: str = Field(
        max_length=200, description="The income account for the tip, by number or name, exactly as the owner said it.")
    date: dt.date | None = Field(
        default=None, description="The date received, only if the owner said one.")
    note: str | None = Field(
        default=None, max_length=500, description="What the tip was for, in the owner's words.")


def _amounts(ctx: Ctx, tip_ids: list[str]) -> dict[str, Decimal]:
    """Each tip's amount, from its own posting: the debit to the account the cash went into."""
    p, e = m.posting, m.ledger_entry
    found: dict[str, Decimal] = {}
    for tip_id, debit in ctx.conn.execute(select(p.c.voucher_id, e.c.debit).join(
            e, (e.c.posting_id == p.c.id) & (e.c.company_id == p.c.company_id)).where(
            p.c.company_id == ctx.company_id, p.c.voucher_type == VOUCHER, p.c.voucher_id.in_(tip_ids))).all():
        found[tip_id] = found.get(tip_id, Decimal("0")) + to_decimal(debit)
    return found


@dataclass
class TipPlan:
    amount: Decimal
    cash: dict
    income: dict
    received_on: dt.date
    period: dict
    note: str | None


def _resolve(ctx: Ctx, said: str, field: str) -> dict:
    try:
        return find_account(ctx, said)
    except Refusal as refusal:
        refusal.data["field"] = field
        raise


def _plan(ctx: Ctx, inp: RecordTipInput) -> TipPlan:
    try:
        amount = to_amount(inp.amount, ctx.currency)
    except MoneyError as exc:
        raise Refusal(f"The amount must be a plain amount in {ctx.currency}: {exc}.", "bad_amount") from None
    if amount <= 0:
        raise Refusal("The amount must be more than zero.", "bad_amount")
    cash = _resolve(ctx, inp.cash_account, "cash_account")
    income = _resolve(ctx, inp.income_account, "income_account")
    for acc in (cash, income):
        if acc["account_type"] == "stock":
            raise Refusal(f"{acc['number']} {acc['name']} can only be changed by stock actions: "
                          "goods received, opening stock, a stock count.", "stock_account")
    received_on = inp.date or ctx.today
    if received_on > ctx.today:
        raise Refusal("A tip can't be dated in the future.", "future_date")
    period = dict(ledger.open_period(ctx, received_on))
    lines = [ledger.Line(cash["id"], debit=amount), ledger.Line(income["id"], credit=amount)]
    ledger.check_post(ctx, received_on, VOUCHER, None, lines)
    return TipPlan(amount, cash, income, received_on, period, inp.note or None)


def preview_record_tip(ctx: Ctx, inp: RecordTipInput) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record a tip received")
    sh.line("Amount", f"{sh.amount(plan.amount)} {ctx.currency}")
    sh.line("Cash account", f"{plan.cash['number']} {plan.cash['name']}")
    sh.line("Income account", f"{plan.income['number']} {plan.income['name']}")
    sh.line("Date", f"{plan.received_on:%d %b %Y}")
    if plan.note:
        sh.line("Note", plan.note)
    for acc, debit in ((plan.cash, True), (plan.income, False)):
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        sh.book(f"{acc['name']} ({acc['number']}) {sign}{sh.amount(plan.amount)}")
    return Preview(sh.card(), _token(plan.amount, plan.cash["id"], plan.income["id"], plan.received_on,
                                     plan.note or ""))


def read_set_record_tip(ctx: Ctx, inp: RecordTipInput) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("company", ctx.company_id), ("fiscal_period", plan.period["id"]),
            ("account", plan.cash["id"]), ("account", plan.income["id"])]


def _tip_result(ctx: Ctx, row: dict) -> Result:
    cash = dict(ctx.conn.execute(select(m.account).where(m.account.c.id == row["account_id"])).mappings().one())
    income = dict(ctx.conn.execute(select(m.account).where(m.account.c.id == row["income_id"])).mappings().one())
    amount = _amounts(ctx, [row["id"]])[row["id"]]
    sh = Shown(ctx.currency)
    shown = sh.amount(amount, "amount", row["number"])
    text = (f"Recorded tip {row['number']}: {shown} {ctx.currency} received on "
            f"{row['received_on']:%d %b %Y}, into {cash['name']} from {income['name']}.")
    return Result(text, {"number": row["number"], "amount": format(amount, "f")}, [shown], sh.amounts)


def commit_record_tip(ctx: Ctx, inp: RecordTipInput, key: str) -> Result:
    plan = _plan(ctx, inp)
    voucher_id = new_id()
    number = next_number(ctx, SERIES, plan.received_on)
    ctx.conn.execute(t.tip.insert().values(
        id=voucher_id, company_id=ctx.company_id, number=number, received_on=plan.received_on,
        account_id=plan.cash["id"], income_id=plan.income["id"], thanked=False, operation_key=key,
        created_at=now(), note=plan.note))
    lines = [ledger.Line(plan.cash["id"], debit=plan.amount),
             ledger.Line(plan.income["id"], credit=plan.amount)]
    posted = ledger.post(ctx, plan.received_on, VOUCHER, voucher_id, lines, operation_key=key)
    audit(ctx, RECORD, t.tip.name, voucher_id,
          detail={"number": number, "amount": str(plan.amount), "posting_id": posted.posting_id})
    row = dict(ctx.conn.execute(select(t.tip).where(t.tip.c.id == voucher_id)).mappings().one())
    return _tip_result(ctx, row)


def record_tip_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.tip).where(t.tip.c.operation_key == key)).mappings().first()
    return None if row is None else _tip_result(ctx, dict(row))


RECORD_TIP = WriteContract(
    RECORD, "tip_jar", "write",
    "Record a tip received: debit the account the cash went into, credit an income account.",
    RecordTipInput, preview=preview_record_tip, commit=commit_record_tip,
    find_by_operation_key=record_tip_by_key, read_set=read_set_record_tip,
    amounts=("amount",), moves_money=True)


class ThankTipInput(Input):
    tip: str = Field(max_length=30, description="The tip's number, as the tip list shows it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Thanking a tip posts nothing, so it takes no date."""
        return True


def _tip_by_number(ctx: Ctx, number: str) -> dict:
    row = ctx.conn.execute(select(t.tip).where(
        t.tip.c.company_id == ctx.company_id, t.tip.c.number == number.strip())).mappings().first()
    if row is None:
        known = [r for (r,) in ctx.conn.execute(select(t.tip.c.number).where(
            t.tip.c.company_id == ctx.company_id).order_by(t.tip.c.number)).all()]
        raise Refusal(f"There is no tip numbered {number.strip()}.", "tip_unknown",
                      field="tip", options=known)
    return dict(row)


def preview_thank_tip(ctx: Ctx, inp: ThankTipInput) -> Preview:
    from erpclaw_core.core_contracts import NOTHING_POSTED

    row = _tip_by_number(ctx, inp.tip)
    sh = Shown(ctx.currency)
    sh.title("Thank a tip")
    sh.line("Tip", row["number"])
    sh.line("Date", f"{row['received_on']:%d %b %Y}")
    sh.line("Thanked", "Yes" if row["thanked"] else "Not yet")
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), _token(row["id"], row["thanked"]))


def read_set_thank_tip(ctx: Ctx, inp: ThankTipInput) -> list[tuple[str, str]]:
    row = _tip_by_number(ctx, inp.tip)
    return [("company", ctx.company_id), (t.tip.name, row["id"])]


def commit_thank_tip(ctx: Ctx, inp: ThankTipInput, key: str) -> Result:
    row = _tip_by_number(ctx, inp.tip)
    ctx.conn.execute(t.tip.update().where(t.tip.c.id == row["id"]).values(thanked=True))
    audit(ctx, THANK, t.tip.name, row["id"], detail={"number": row["number"]})
    return Result(f"Marked tip {row['number']} as thanked.", {"number": row["number"]})


def thank_tip_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed thank by its operation key, from its outcome row (the tip row carries the record's key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


THANK_TIP = WriteContract(
    THANK, "tip_jar", "write", "Mark one tip as thanked.",
    ThankTipInput, preview=preview_thank_tip, commit=commit_thank_tip,
    find_by_operation_key=thank_tip_by_key, read_set=read_set_thank_tip,
    moves_money=False, no_date_reason={"en": "thanking a tip posts nothing."})


class ListTipsInput(Input):
    pass


def _tip_line(ctx: Ctx, sh: Shown, row: dict, amount: Decimal) -> tuple[str, str]:
    shown = sh.amount(amount, "amount", row["number"])
    thanked = "thanked" if row["thanked"] else "not thanked yet"
    line = f"{row['number']}: {shown} {ctx.currency} on {row['received_on']:%d %b %Y} ({thanked})."
    if row.get("note"):
        line += f" Note: {row['note']}"
    return line, shown


def run_list_tips(ctx: Ctx, inp: ListTipsInput) -> Result:
    rows = [dict(r) for r in ctx.conn.execute(select(t.tip).where(
        t.tip.c.company_id == ctx.company_id).order_by(t.tip.c.received_on, t.tip.c.number)).mappings()]
    if not rows:
        return Result("No tips recorded.", {"tips": []})
    amounts = _amounts(ctx, [row["id"] for row in rows])
    sh = Shown(ctx.currency)
    paired = [_tip_line(ctx, sh, row, amounts[row["id"]]) for row in rows]
    lines = [line for line, _ in paired]
    figures = [shown for _, shown in paired]
    data = [{"number": row["number"], "amount": format(amounts[row["id"]], "f"),
             "received_on": row["received_on"].isoformat(), "thanked": row["thanked"],
             "note": row.get("note")} for row in rows]
    return Result("Tips received:\n" + "\n".join(lines), {"tips": data}, figures, sh.amounts)


LIST_TIPS = Contract(
    LIST, "tip_jar", "read", "List the tips received.",
    ListTipsInput, run=run_list_tips, amounts=("amount",))


def run_tips_total(ctx: Ctx, period, _customer, _city) -> MetricResult:
    """The sum of the tips received in the period; no tips is no data, never zero."""
    rows = ctx.conn.execute(select(t.tip.c.id, t.tip.c.number).where(
        t.tip.c.company_id == ctx.company_id, t.tip.c.received_on >= period.start,
        t.tip.c.received_on <= period.end).order_by(t.tip.c.received_on, t.tip.c.number)).all()
    if not rows:
        return MetricResult(TOTAL, "Tips total", period, f"tips received {period.label}", None)
    amounts = _amounts(ctx, [tip_id for tip_id, _ in rows])
    total = quantize(sum((amounts[tip_id] for tip_id, _ in rows), Decimal("0")), ctx.currency)
    return MetricResult(TOTAL, "Tips total", period, f"tips received {period.label}", total,
                        rows=[MetricRow(number, amounts[tip_id]) for tip_id, number in rows],
                        row_count=len(rows), method="the sum of the tips received in the period")


TIPS_TOTAL = Metric(TOTAL, "Tips total", "the sum of the tips received in the period", run_tips_total)


def voucher_numbers_fn(ctx: Ctx, inp: VoucherNumbersIn) -> dict:
    """Each asked tip pair's number, and the one tip posting the asked number names."""
    numbers: list[dict] = []
    ids = list(dict.fromkeys(p.voucher_id for p in inp.pairs if p.voucher_type == VOUCHER))
    if ids:
        found = {row.id: row.number for row in ctx.conn.execute(
            select(t.tip.c.id, t.tip.c.number).where(
                t.tip.c.company_id == ctx.company_id, t.tip.c.id.in_(ids))).all()}
        for pair in inp.pairs:
            if pair.voucher_type == VOUCHER and pair.voucher_id in found:
                numbers.append({"voucher_type": VOUCHER, "voucher_id": pair.voucher_id,
                                "number": found[pair.voucher_id]})
    posting = None
    if inp.number is not None:
        row_id = ctx.conn.execute(select(t.tip.c.id).where(
            t.tip.c.company_id == ctx.company_id, t.tip.c.number == inp.number)).scalar_one_or_none()
        if row_id is not None:
            posting = {"voucher_type": VOUCHER, "voucher_id": row_id}
    return {"numbers": numbers, "posting": posting}


VOUCHER_NUMBERS = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
