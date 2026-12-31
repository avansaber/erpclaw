"""Record a spend that is already paid, under one expense account.

One action, `record_expense`: the posting is a paid-now pair of lines (debit
the expense account, credit the bank or cash account), with no party on
either line and no payable row.

A receipt photo the person holds may go on the card by its name: the card
shows it beside the rows, and the approved commit keeps it with the expense.
An amount read from a photo comes in its own field and posts only from a
card that shows that photo; code computes nothing from it.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import accounts, dimensions, ledger, payables, principals
from erpclaw_core import attachments as core_attachments
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.accounts import SPECIAL_LEAVES
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, state_token
from erpclaw_core.money import PLAIN, MoneyError, to_amount, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

from . import tables as t

NAME = "record_expense"
VOUCHER = "supplier_expense"
RECENT_PHOTO = dt.timedelta(minutes=30)  # a held photo this new is one the person just sent
KIND_WORDS = {"image/jpeg": "JPEG", "image/png": "PNG", "application/pdf": "PDF"}
BOTH_AMOUNTS = ("Send the amount the person said or the amount read from the photo, not both; nothing was "
                "changed.")
NO_AMOUNT = "Say the amount paid; nothing was changed."
RECEIPT_MISSING = ("An amount read from a photo needs that photo on the card. Say which photo it is; nothing was "
                   "changed.")
UNKNOWN_TEXT = "No held upload has that name. Upload the file first; nothing was changed."
EXPIRED_TEXT = "The upload expired after 24 hours. Upload the file again; nothing was changed."


def _plain_amount(value):
    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("The amount must be an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("The amount must be an exact plain number.")
    return value


PlainAmount = Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})]


class RecordExpenseInput(Input):
    amount: PlainAmount | None = Field(
        default=None,
        description="The amount paid as exact decimal text, e.g. 45.00, as the owner said it. Leave out when you "
                    "send amount_read.")
    account: str = Field(
        max_length=200, description=("If the owner named an account, send it as said; if not, choose "
                                     "the expense account that fits what was bought; the card shows it."))
    paid_from: str | None = Field(
        default=None, max_length=200,
        description=("The bank or cash account the money was paid from, only if the owner named one: "
                     "its name in the owner's words (e.g. bank, cash), or its number if the owner "
                     "said one. Never send the number and the name together."))
    date: dt.date | None = Field(
        default=None, description="The date paid, only if the owner said one.")
    note: str | None = Field(
        default=None, max_length=500, description="What it was for, in the owner's words.")
    dimensions: dict[str, str] | None = Field(
        default=None, description="The tags for this expense, kind name to value name, at most 5.")
    amount_read: PlainAmount | None = Field(
        default=None,
        description="Only when the person sent a receipt photo: the total paid as the photo prints it, as exact "
                    "decimal text. Never add up lines yourself; if the photo shows no total, ask the person. Then "
                    "leave amount out.")
    receipt: str | None = Field(
        default=None, max_length=200,
        description="The receipt photo's file name, when the person sent or named one. Leave out when there is "
                    "none.")


@dataclass
class ExpensePlan:
    amount: Decimal
    expense: dict
    paid_from: dict
    spent_on: dt.date
    period: dict
    note: str | None
    defaulted: bool
    tags: dict | None = None  # the expense's tags, kind name to value row
    read: bool = False  # the amount was read from the photo, not said
    receipt: dict | None = None  # the held upload the card shows and the commit keeps
    receipt_filled: bool = False  # no photo was named: the one held photo was taken


def _amount(ctx: Ctx, value) -> Decimal:
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError as exc:
        raise Refusal(f"The amount must be a plain amount in {ctx.currency}: {exc}.", "bad_amount") from None
    if amount <= 0:
        raise Refusal("The amount must be more than zero.", "bad_amount")
    return amount


def _expense_account(ctx: Ctx, said: str) -> dict:
    row = accounts.find_account(ctx, said)
    if row["is_group"] or row["frozen"] or row["root_type"] != "expense" or row["number"] in SPECIAL_LEAVES:
        raise Refusal(f"{row['number']} {row['name']} is not a usable expense account.", "account_not_expense",
                      field="account")
    return row


def _preparer(ctx: Ctx) -> str:
    """The person whose held photos the card reads: the card's preparer on the card path (also at approval, when
    another person approves), else the signed-in person."""
    preparer_id = ctx.extra.get("preparer_id")
    if preparer_id is None:
        return ctx.actor
    return principals.by_id(ctx.conn, preparer_id)["name"]


def _expired(ctx: Ctx, person: str, name: str) -> bool:
    """Whether the person holds an expired upload of this name."""
    return ctx.conn.execute(select(m.upload.c.id).where(
        m.upload.c.company_id == ctx.company_id, m.upload.c.person == person,
        m.upload.c.name == name, m.upload.c.expires_at <= now()).limit(1)).first() is not None


def _receipt(ctx: Ctx, inp: RecordExpenseInput, read: bool) -> tuple[dict | None, bool]:
    """The held photo the card shows, and whether it was filled in. Named: the newest held upload of that name.
    Not named with a read amount: the one held photo, else `receipt_missing`. Not named with a said amount: none."""
    person = _preparer(ctx)
    held = core_uploads.held(ctx, person)
    if inp.receipt is not None:
        matches = [u for u in held if u["name"] == inp.receipt]
        if not matches:
            if _expired(ctx, person, inp.receipt):
                raise Refusal(EXPIRED_TEXT, "upload_expired", field="receipt")
            raise Refusal(UNKNOWN_TEXT, "upload_unknown", options=sorted({u["name"] for u in held}),
                          field="receipt")
        newest = max(matches, key=lambda row: (row["created_at"], row["id"]))
        core_attachments.check_carriable(newest["name"], newest["media_type"])
        return newest, False
    if not read:
        return None, False
    photos = [u for u in held if core_attachments.carriable(u["media_type"])]
    if len(photos) == 1:
        return photos[0], True
    raise Refusal(RECEIPT_MISSING, "receipt_missing", options=sorted({u["name"] for u in photos}),
                  field="receipt")


def _plan(ctx: Ctx, inp: RecordExpenseInput) -> ExpensePlan:
    if inp.amount is not None and inp.amount_read is not None:
        raise Refusal(BOTH_AMOUNTS, "bad_amount", field="amount")
    if inp.amount is None and inp.amount_read is None:
        raise Refusal(NO_AMOUNT, "bad_amount", field="amount")
    read = inp.amount_read is not None
    amount = _amount(ctx, inp.amount_read if read else inp.amount)
    expense = _expense_account(ctx, inp.account)
    paid_from = payables.paying_account(ctx, inp.paid_from, field="paid_from")
    defaulted = not inp.paid_from
    spent_on = inp.date or ctx.today
    if spent_on > ctx.today:
        raise Refusal("An expense can't be dated in the future.", "future_date")
    try:
        tags = dimensions.validate(ctx, inp.dimensions)
    except Refusal as refusal:
        refusal.data["field"] = "dimensions"
        raise
    mapping = {name: row["name"] for name, row in tags.items()} or None
    period = dict(ledger.open_period(ctx, spent_on))
    lines = [ledger.Line(expense["id"], debit=amount, dimensions=mapping),
             ledger.Line(paid_from["id"], credit=amount)]
    ledger.check_post(ctx, spent_on, VOUCHER, None, lines)
    receipt, receipt_filled = _receipt(ctx, inp, read)
    return ExpensePlan(amount, expense, paid_from, spent_on, period, inp.note or None, defaulted, tags,
                       read, receipt, receipt_filled)


def _same_receipt(ctx: Ctx, sha256: str) -> list[str]:
    """The expenses that already keep a file of these bytes, by number."""
    rows = ctx.conn.execute(
        select(t.expense.c.number).distinct()
        .select_from(m.file_object.join(t.expense, t.expense.c.id == m.file_object.c.voucher_id))
        .where(m.file_object.c.company_id == ctx.company_id, m.file_object.c.voucher_type == VOUCHER,
               m.file_object.c.sha256 == sha256)
        .order_by(t.expense.c.number)).scalars().all()
    return list(rows)


def _unkept_photos(ctx: Ctx) -> list[str]:
    """The names of the photos the preparer held in the last 30 minutes, newest last."""
    since = now() - RECENT_PHOTO
    return list(dict.fromkeys(
        u["name"] for u in core_uploads.held(ctx, _preparer(ctx))
        if core_attachments.carriable(u["media_type"]) and u["created_at"] >= since))


def _budget_preview(ctx, plan):
    lines = [{"account_id": plan.expense["id"], "date": plan.spent_on.isoformat(),
              "debit": str(plan.amount), "credit": "0",
              "dimensions": {name: row["name"] for name, row in (plan.tags or {}).items()}}]
    try:
        return call_service(ctx, "expenses", "budgets.spend_left", {"lines": lines})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def preview_expense(ctx: Ctx, inp: RecordExpenseInput) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record an expense")
    amount_text = f"{sh.amount(plan.amount)} {ctx.currency}"
    sh.line("Amount", f"{amount_text} (read from the photo: check it)" if plan.read else amount_text)
    receipt = plan.receipt
    if receipt is not None:
        kind = KIND_WORDS.get(receipt["media_type"], receipt["media_type"])
        sh.line("Receipt", f"{receipt['name']} ({kind})")
        sh.photo(receipt["name"], receipt["media_type"], receipt["size"], receipt["sha256"])
    sh.line("Expense account", f"{plan.expense['number']} {plan.expense['name']}")
    sh.line("Paid from", f"{plan.paid_from['number']} {plan.paid_from['name']}")
    sh.line("Date", f"{plan.spent_on:%d %b %Y}")
    if plan.note:
        sh.line("Note", plan.note)
    if plan.tags:
        sh.line("Tags", dimensions.card_tags({name: row["name"] for name, row in plan.tags.items()}))
    sh.line("Supplier", "No supplier owes anything: this was paid at once.")
    expense_row = f"{plan.expense['name']} +{sh.amount(plan.amount)}"
    if plan.tags:
        expense_row += f"; tags {dimensions.card_tags({name: row['name'] for name, row in plan.tags.items()})}"
    sh.book(expense_row)
    sh.book(f"{plan.paid_from['name']} -{sh.amount(plan.amount)}")
    if plan.defaulted:
        label = f"{plan.paid_from['number']} {plan.paid_from['name']}"
        sh.filled("paid_from", label, "only_one",
                  f"{label}: you did not name an account, and it is the only bank account.")
    elif "Read_as" in plan.paid_from:
        sh.filled("paid_from", f"{plan.paid_from['number']} {plan.paid_from['name']}",
                  "read_as", plan.paid_from["Read_as"])
    if receipt is not None and plan.receipt_filled:
        sh.filled("receipt", receipt["name"], "only_one",
                  f"{receipt['name']}: you named no photo, and it is the only one you hold.")
    if receipt is not None:
        numbers = _same_receipt(ctx, receipt["sha256"])
        if numbers:
            sh.warning(f"The same receipt photo is already kept with {sh.listed(numbers)}.")
    elif not plan.read:
        unkept = _unkept_photos(ctx)
        if unkept:
            sh.warning(f"You sent a photo that this card does not keep: {sh.listed(unkept)}.")
    parts: list = [plan.amount, plan.expense["id"], plan.paid_from["id"], plan.spent_on, plan.note or ""]
    parts += ["read" if plan.read else "said"]
    if receipt is not None:
        parts += [(receipt["id"], receipt["name"], receipt["size"], receipt["sha256"])]
    parts += [f"{name}={row['id']}" for name, row in sorted((plan.tags or {}).items())]
    budget = _budget_preview(ctx, plan)
    show_budget_rows(sh, budget["rows"])
    card = dimensions.untagged(ctx, sh.card(), [(plan.expense["id"], plan.tags)])
    return Preview(card, state_token(*parts), needs=ApprovalNeeds(amount=plan.amount),
                   policy_class="ask" if budget["asks"] else None)


def read_set_expense(ctx: Ctx, inp: RecordExpenseInput) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("company", ctx.company_id), ("fiscal_period", plan.period["id"]),
            ("account", plan.expense["id"]), ("account", plan.paid_from["id"]),
            *[("dimension_value", row["id"]) for row in (plan.tags or {}).values()],
            *([("upload", plan.receipt["id"])] if plan.receipt is not None else []),
            *map(tuple, _budget_preview(ctx, plan)["read_set"])]


def _expense_result(ctx: Ctx, exp: dict) -> Result:
    expense_acct = dict(ctx.conn.execute(select(m.account).where(
        m.account.c.id == exp["account_id"])).mappings().one())
    paid_from_acct = dict(ctx.conn.execute(select(m.account).where(
        m.account.c.id == exp["paid_from_id"])).mappings().one())
    amount = to_decimal(exp["amount"])
    sh = Shown(ctx.currency)
    shown = sh.amount(amount, "amount", exp["number"])
    text = (f"Recorded expense {exp['number']}: {shown} {ctx.currency} for {expense_acct['name']}, "
            f"paid from {paid_from_acct['name']} on {exp['spent_on']:%d %b %Y}.")
    kept = ctx.conn.execute(select(m.attachment.c.name).where(
        m.attachment.c.company_id == ctx.company_id, m.attachment.c.voucher_type == VOUCHER,
        m.attachment.c.voucher_id == exp["id"], m.attachment.c.operation_key == exp["operation_key"])
        .order_by(m.attachment.c.name)).scalars().all()
    if kept:
        text += f" The receipt photo {', '.join(kept)} is kept with it."
    return Result(text, {"number": exp["number"], "amount": format(amount, "f")}, [shown], sh.amounts)


def commit_expense(ctx: Ctx, inp: RecordExpenseInput, key: str) -> Result:
    plan = _plan(ctx, inp)
    voucher_id = new_id()
    number = next_number(ctx, "EXP", plan.spent_on)
    ctx.conn.execute(t.expense.insert().values(
        id=voucher_id, company_id=ctx.company_id, number=number, spent_on=plan.spent_on,
        account_id=plan.expense["id"], amount=plan.amount, paid_from_id=plan.paid_from["id"],
        note=plan.note, currency=ctx.currency, operation_key=key, created_at=now(),
        dimension_set_id=dimensions.set_for(ctx, inp.dimensions)))
    mapping = {name: row["name"] for name, row in (plan.tags or {}).items()} or None
    lines = [ledger.Line(plan.expense["id"], debit=plan.amount, dimensions=mapping),
             ledger.Line(plan.paid_from["id"], credit=plan.amount)]
    posted = ledger.post(ctx, plan.spent_on, VOUCHER, voucher_id, lines, operation_key=key)
    try:
        call_service(ctx, "expenses", "budgets.check_spend", {
            "posting_ids": [posted.posting_id], "operation_key": key, "document": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
    audit(ctx, "record_expense", "purchase_expense", voucher_id,
          detail={"number": number, "amount": str(plan.amount), "posting_id": posted.posting_id})
    if plan.receipt is not None:
        # the photo the card showed, kept in the same commit: a refused attach rolls the posting back too
        core_attachments.attach(ctx, person=ctx.actor, voucher_type=VOUCHER, voucher_id=voucher_id,
                                upload_ids=[plan.receipt["id"]], operation_key=key)
    exp = dict(ctx.conn.execute(select(t.expense).where(t.expense.c.id == voucher_id)).mappings().one())
    return _expense_result(ctx, exp)


def expense_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.expense).where(t.expense.c.operation_key == key)).mappings().first()
    return None if row is None else _expense_result(ctx, dict(row))
