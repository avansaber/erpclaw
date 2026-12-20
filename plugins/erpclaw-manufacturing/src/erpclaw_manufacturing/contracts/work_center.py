"""Work centers: where an operation runs, with one hour rate of machine and overhead cost in the books currency and
one expense account that cost is absorbed on; saved, changed, archived and listed by card. Nothing here posts.

The account is a usable expense leaf, as an expense line's is, and never a cost-of-goods-sold account: stock's
posting check owns those, so a cost absorbed on one would make the posting differ from stock's own lines. A rate
change writes no bill of materials revision: a revision stores the work center, never its rate, and its read prices
each operation at the rate of the day. An archived work center stays on the revisions that name it, and no new
revision may name it.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, model_validator
from sqlalchemy import select

from erpclaw_core import accounts, models as m
from erpclaw_core.accounts import SPECIAL_LEAVES
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import MoneyError, canonical, fmt, to_amount
from erpclaw_core.textkey import text_key

from erpclaw_manufacturing import tables as t

ADD, CHANGE, ARCHIVE = "add_work_center", "change_work_center", "archive_work_center"
LANGUAGE = "en"
TEXT = {"en": {
    "duplicate": "A work center named {name} already exists.",
    "unknown": "No work center named {name}.",
    "archived": "{name} is archived and cannot be used on a new bill of materials.",
    "not_expense": "{account} is not a usable expense account.",
    "cogs": "{account} is a cost of goods sold account; a work center needs an expense account.",
    "rate": "The hour rate {value} is not a plain amount in {currency}.",
    "nothing": "Say what should change: a new name, hour rate or expense account.",
    "add_title": "Add a work center", "change_title": "Change a work center", "archive_title": "Archive a work center",
    "center": "Work center", "name": "Name", "hour_rate": "Hour rate", "account": "Expense account",
    "active": "Active", "yes": "yes", "no": "no",
    "rate_value": "{rate} {currency} an hour of machine and overhead cost",
    "rate_change": "{before} to {after} {currency} an hour of machine and overhead cost",
    "from_to": "{before} to {after}",
    "add_book": "Saving a work center moves no stock and posts nothing.",
    "change_book": "Changing a work center moves no stock and posts nothing; bills of materials read its rate as it "
                   "is on the day they are read, and no revision is written.",
    "archive_book": "Archiving moves no stock and posts nothing; bills of materials already saved keep {name}, and "
                    "new ones cannot use it.",
    "added": "Added work center {name}: {rate} {currency} an hour of machine and overhead cost, absorbed on "
             "{account}.",
    "changed": "Changed work center {name}: {changes}.",
    "renamed": "name {before} to {after}", "rate_changed": "hour rate {before} to {after} {currency}",
    "account_changed": "expense account {before} to {after}",
    "archived_done": "Archived work center {name}: bills of materials already saved keep it, and new ones cannot "
                     "use it.",
    "centers": "Work centers ({count}).", "no_centers": "There are no work centers.",
    "center_row": "{n}. {name}: {rate} {currency} an hour, absorbed on {account}, {state}",
    "is_active": "active", "is_archived": "archived",
}}


def say(key, **values):
    return TEXT[LANGUAGE][key].format(**values)


def _exact_text(value):
    """Exact text as sent; a whole number is read as its digits, and a float or a true/false is never a value."""
    if isinstance(value, (bool, float)):
        raise ValueError("a figure must be sent as exact text, never a floating point number")
    if isinstance(value, int):
        return str(value)
    return value


ExactText = Annotated[str, BeforeValidator(_exact_text)]


# ---------------------------------------------------------------- the shared reads and checks

def centers(ctx: Ctx) -> list[dict]:
    """Every work center of the company, active and archived."""
    return [dict(r) for r in ctx.conn.execute(select(t.work_center).where(
        t.work_center.c.company_id == ctx.company_id).order_by(t.work_center.c.name)).mappings()]


def find_center(ctx: Ctx, said: str) -> dict:
    """The work center the text names: its id or its name as stored, else its name compared by its text key."""
    said = said.strip()
    rows = centers(ctx)
    for row in rows:
        if said in (row["id"], row["name"]):
            return row
    named = [row for row in rows if text_key(row["name"]) == text_key(said)]
    if len(named) == 1:
        return named[0]
    raise Refusal(say("unknown", name=said), "mfg_unknown_work_center", field="work_center", value=said)


def usable_center(ctx: Ctx, said: str) -> dict:
    """The named work center, which a new bill of materials may use: it is not archived."""
    row = find_center(ctx, said)
    if not row["active"]:
        raise Refusal(say("archived", name=row["name"]), "mfg_work_center_archived", field="work_center")
    return row


def _name_free(ctx: Ctx, name: str, *, other_than: str | None = None) -> None:
    for row in centers(ctx):
        if row["id"] != other_than and text_key(row["name"]) == text_key(name):
            raise Refusal(say("duplicate", name=row["name"]), "mfg_duplicate_work_center", field="name")


def expense_account(ctx: Ctx, said: str) -> dict:
    """The account the text names, if a work center may absorb its cost there: a leaf expense account that is not
    frozen and not one of the fixed leaves an expense line may not use, and never a cost-of-goods-sold account."""
    account = accounts.find_account(ctx, said)
    label = f"{account['number']} {account['name']}"
    if account["is_group"] or account["frozen"] or account["root_type"] != "expense" \
            or account["number"] in SPECIAL_LEAVES:
        raise Refusal(say("not_expense", account=label), "account_not_expense", field="expense_account")
    if account["account_type"] == "cost_of_goods_sold":
        raise Refusal(say("cogs", account=label), "mfg_cogs_account", field="expense_account")
    return account


def hour_rate(ctx: Ctx, said: str) -> str:
    """The hour rate as stored: a plain amount of zero or more at the books currency's scale."""
    try:
        return canonical(to_amount(said, ctx.currency), ctx.currency)
    except MoneyError:
        raise Refusal(say("rate", value=said, currency=ctx.currency), "bad_amount", field="hour_rate",
                      value=said) from None


def _account_label(ctx: Ctx, account_id: str) -> str:
    row = ctx.conn.execute(select(m.account.c.number, m.account.c.name).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).one()
    return f"{row.number} {row.name}"


def _account_number(ctx: Ctx, account_id: str) -> str:
    return ctx.conn.execute(select(m.account.c.number).where(m.account.c.company_id == ctx.company_id,
                                                             m.account.c.id == account_id)).scalar_one()


def committed(ctx: Ctx, key: str, name: str) -> Result | None:
    """A committed card's result by its operation key, from its outcome row (the master rows carry no key)."""
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == name)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


def token(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _center_data(ctx: Ctx, row: dict) -> dict:
    return {"name": row["name"], "hour_rate": row["hour_rate"],
            "account": _account_number(ctx, row["expense_account_id"]), "active": row["active"]}


def _read_set(ctx: Ctx, *account_ids: str) -> list[tuple[str, str]]:
    """The company, every work center (a name taken meanwhile makes the card stale) and the accounts named."""
    return [("company", ctx.company_id), *(("mfg_work_center", row["id"]) for row in centers(ctx)),
            *(("account", a) for a in account_ids)]


# ---------------------------------------------------------------- add_work_center

class AddWorkCenter(Input):
    name: str = Field(min_length=1, max_length=100, description="The work center's name, e.g. Press.")
    hour_rate: ExactText = Field(
        min_length=1, max_length=40,
        description="The machine and overhead cost of one hour there, in the books currency, as exact text, "
                    "e.g. 60.00.")
    expense_account: str = Field(
        min_length=1, max_length=200,
        description="The expense account the absorbed cost goes to: its number or its name.")
    active: bool = Field(default=True, description="false only if the owner says it is not in use yet.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _plan_add(ctx: Ctx, inp: AddWorkCenter) -> tuple[str, dict]:
    _name_free(ctx, inp.name)
    return hour_rate(ctx, inp.hour_rate), expense_account(ctx, inp.expense_account)


def preview_add(ctx: Ctx, inp: AddWorkCenter) -> Preview:
    rate, account = _plan_add(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("add_title"))
    sh.line(say("center"), inp.name)
    sh.line(say("hour_rate"), say("rate_value", rate=sh.amount(Decimal(rate)), currency=ctx.currency))
    sh.line(say("account"), f"{account['number']} {account['name']}")
    sh.line(say("active"), say("yes") if inp.active else say("no"))
    sh.book(say("add_book"))
    return Preview(sh.card(), token(inp.name, rate, account["id"], inp.active))


def read_set_add(ctx: Ctx, inp: AddWorkCenter) -> list[tuple[str, str]]:
    _, account = _plan_add(ctx, inp)
    return _read_set(ctx, account["id"])


def commit_add(ctx: Ctx, inp: AddWorkCenter, key: str) -> Result:
    rate, account = _plan_add(ctx, inp)
    row = {"id": new_id(), "company_id": ctx.company_id, "name": inp.name, "hour_rate": rate,
           "expense_account_id": account["id"], "active": inp.active, "created_at": now()}
    ctx.conn.execute(t.work_center.insert().values(**row))
    return Result(say("added", name=inp.name, rate=fmt(Decimal(rate), ctx.currency), currency=ctx.currency,
                      account=f"{account['number']} {account['name']}"), _center_data(ctx, row))


# ---------------------------------------------------------------- change_work_center

class ChangeWorkCenter(Input):
    work_center: str = Field(min_length=1, max_length=100, description="The work center to change, by its name.")
    name: str | None = Field(default=None, min_length=1, max_length=100,
                             description="Its new name, only if the owner renames it.")
    hour_rate: ExactText | None = Field(
        default=None, min_length=1, max_length=40,
        description="Its new hour rate of machine and overhead cost, in the books currency, as exact text.")
    expense_account: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="Its new expense account for the absorbed cost: its number or its name.")

    @model_validator(mode="after")
    def _something_changes(self):
        if self.name is None and self.hour_rate is None and self.expense_account is None:
            raise ValueError(say("nothing"))
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _plan_change(ctx: Ctx, inp: ChangeWorkCenter) -> tuple[dict, str | None, str | None, dict | None]:
    row = find_center(ctx, inp.work_center)
    if inp.name is not None:
        _name_free(ctx, inp.name, other_than=row["id"])
    rate = None if inp.hour_rate is None else hour_rate(ctx, inp.hour_rate)
    account = None if inp.expense_account is None else expense_account(ctx, inp.expense_account)
    return row, inp.name, rate, account


def preview_change(ctx: Ctx, inp: ChangeWorkCenter) -> Preview:
    row, name, rate, account = _plan_change(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("change_title"))
    sh.line(say("center"), row["name"])
    if name is not None:
        sh.line(say("name"), say("from_to", before=row["name"], after=name))
    if rate is not None:
        before = sh.amount(Decimal(row["hour_rate"]))
        sh.line(say("hour_rate"), say("rate_change", before=before, after=sh.amount(Decimal(rate)),
                                      currency=ctx.currency))
    if account is not None:
        sh.line(say("account"), say("from_to", before=_account_label(ctx, row["expense_account_id"]),
                                    after=f"{account['number']} {account['name']}"))
    sh.book(say("change_book"))
    return Preview(sh.card(), token(row, name, rate, None if account is None else account["id"]))


def read_set_change(ctx: Ctx, inp: ChangeWorkCenter) -> list[tuple[str, str]]:
    row, _, _, account = _plan_change(ctx, inp)
    return _read_set(ctx, row["expense_account_id"], *([] if account is None else [account["id"]]))


def commit_change(ctx: Ctx, inp: ChangeWorkCenter, key: str) -> Result:
    row, name, rate, account = _plan_change(ctx, inp)
    changes = []
    if name is not None:
        changes.append(say("renamed", before=row["name"], after=name))
    if rate is not None:
        changes.append(say("rate_changed", before=fmt(Decimal(row["hour_rate"]), ctx.currency),
                           after=fmt(Decimal(rate), ctx.currency), currency=ctx.currency))
    if account is not None:
        changes.append(say("account_changed", before=_account_label(ctx, row["expense_account_id"]),
                           after=f"{account['number']} {account['name']}"))
    after = {**row, "name": row["name"] if name is None else name, "hour_rate": rate or row["hour_rate"],
             "expense_account_id": row["expense_account_id"] if account is None else account["id"]}
    ctx.conn.execute(t.work_center.update().where(t.work_center.c.company_id == ctx.company_id,
                                                  t.work_center.c.id == row["id"]).values(
        name=after["name"], hour_rate=after["hour_rate"], expense_account_id=after["expense_account_id"]))
    return Result(say("changed", name=after["name"], changes="; ".join(changes)), _center_data(ctx, after))


# ---------------------------------------------------------------- archive_work_center

class ArchiveWorkCenter(Input):
    work_center: str = Field(min_length=1, max_length=100, description="The work center to archive, by its name.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _plan_archive(ctx: Ctx, inp: ArchiveWorkCenter) -> dict:
    return usable_center(ctx, inp.work_center)


def preview_archive(ctx: Ctx, inp: ArchiveWorkCenter) -> Preview:
    row = _plan_archive(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("archive_title"))
    sh.line(say("center"), row["name"])
    sh.book(say("archive_book", name=row["name"]))
    return Preview(sh.card(), token(row))


def read_set_archive(ctx: Ctx, inp: ArchiveWorkCenter) -> list[tuple[str, str]]:
    return [("company", ctx.company_id), ("mfg_work_center", _plan_archive(ctx, inp)["id"])]


def commit_archive(ctx: Ctx, inp: ArchiveWorkCenter, key: str) -> Result:
    row = _plan_archive(ctx, inp)
    ctx.conn.execute(t.work_center.update().where(t.work_center.c.company_id == ctx.company_id,
                                                  t.work_center.c.id == row["id"]).values(active=False))
    return Result(say("archived_done", name=row["name"]), {"name": row["name"], "active": False})


# ---------------------------------------------------------------- list_work_centers

class ListWorkCenters(Input):
    pass


def run_list(ctx: Ctx, inp: ListWorkCenters) -> Result:
    rows = sorted(centers(ctx), key=lambda row: (text_key(row["name"]), row["name"]))
    if not rows:
        return Result(say("no_centers"), {"count": 0, "work_centers": []})
    names = {r.id: (r.number, r.name) for r in ctx.conn.execute(select(m.account.c.id, m.account.c.number,
        m.account.c.name).where(m.account.c.company_id == ctx.company_id,
                                m.account.c.id.in_([row["expense_account_id"] for row in rows])))}
    sh = Shown(ctx.currency)
    listed, text = [], [say("centers", count=len(rows))]
    for n, row in enumerate(rows, 1):
        number, account = names[row["expense_account_id"]]
        listed.append({"name": row["name"], "hour_rate": row["hour_rate"], "account": number,
                       "account_name": account, "active": row["active"]})
        text.append(say("center_row", n=n, name=row["name"], currency=ctx.currency,
                        rate=sh.amount(Decimal(row["hour_rate"]), "hour_rate", of=row["name"]),
                        account=f"{number} {account}",
                        state=say("is_active") if row["active"] else say("is_archived")))
    return Result("\n".join(text), {"count": len(rows), "work_centers": listed}, [], sh.amounts)


CONTRACTS = [
    WriteContract(
        ADD, "manufacturing", "write",
        "Add a work center: its name, the machine and overhead cost of one hour there in the books currency, and "
        "the expense account that cost is absorbed on.", AddWorkCenter,
        preview=preview_add, commit=commit_add, find_by_operation_key=lambda ctx, key: committed(ctx, key, ADD),
        read_set=read_set_add, moves_money=False, no_date_reason={"en": "saving a work center posts nothing."}, policy_class="ask"),
    WriteContract(
        CHANGE, "manufacturing", "write",
        "Change a work center's name, hour rate or expense account. Bills of materials read the new rate from "
        "then on.", ChangeWorkCenter,
        preview=preview_change, commit=commit_change,
        find_by_operation_key=lambda ctx, key: committed(ctx, key, CHANGE), read_set=read_set_change,
        moves_money=False, no_date_reason={"en": "changing a work center posts nothing."}, policy_class="ask"),
    WriteContract(
        ARCHIVE, "manufacturing", "write",
        "Archive a work center: bills of materials already saved keep it, and new ones cannot use it.",
        ArchiveWorkCenter, preview=preview_archive, commit=commit_archive,
        find_by_operation_key=lambda ctx, key: committed(ctx, key, ARCHIVE), read_set=read_set_archive,
        moves_money=False, no_date_reason={"en": "archiving a work center posts nothing."}, policy_class="ask"),
    Contract("list_work_centers", "manufacturing", "read",
             "List the work centers with their hour rates, expense accounts and whether each is active.",
             ListWorkCenters, run=run_list, amounts=("hour_rate",)),
]
