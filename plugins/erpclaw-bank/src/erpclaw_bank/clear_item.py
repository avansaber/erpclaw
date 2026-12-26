"""Take a line off the list of what is not at the bank yet.

One action with three ways, and one stored link (`bank_set_against`) behind them:

- `against`: two lines of the list with opposite amounts, both open in full, no bank line on either, are set
  against each other. Both leave the list from the later of their two days. Their sum is 0.00, so no closing
  changes. A bill that was booked twice and put right by a journal is the usual case.
- `to_account` with a date: an old check that never comes. One entry (the bank against the account that the person
  names, a debt account for unclaimed checks first) is posted through the journal, and the old check and that entry
  are set against each other in the same step.
- `take_back`: the link goes, and both lines are on the list again.

The undo of either line of a link takes the link back (`unlink.py`), so the other line is back on the list. A
closing is never changed by any of this: the two lines of a link always come and go as +x and -x.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, replace
from decimal import Decimal
from types import SimpleNamespace

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.payables import paying_account
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

from . import outstanding as o
from . import reconcile as rec
from . import tables as t

NAME = "clear_bank_item"
CALLER = "bank"
JOURNAL_PREVIEW = "journal.preview_entry"
JOURNAL_MAKE = "journal.make_entry"
NEW = ("new", 0)  # the entry of a take-off, before it exists
NO_DATE = {"en": "setting two lines against each other posts nothing."}


class ClearBankItem(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account, by name or number.")
    item: str = Field(min_length=1, max_length=200,
                      description="The line to take off the list, as the card of the statement names it: a books "
                                  "line like 12.1, or an old check like old.1.")
    against: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="Another line of the list with the opposite amount, to set against the item. Both leave "
                    "the list.")
    to_account: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="The account that an old check that never comes is booked to. The usual account is a debt "
                    "account for unclaimed checks. The entry and the item then leave the list.")
    date: dt.date | None = Field(
        default=None, description="The day of that entry, YYYY-MM-DD. Leave this out unless the person names it.")
    take_back: bool | None = Field(
        default=None, description="True takes back the link of the item: both lines are on the list again.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Only the entry of a take-off has a day; setting lines against each other and taking that back post nothing."""
        return self.to_account is None


# ---------------------------------------------------------------- the plan


@dataclass
class ClearPlan:
    way: str                      # "against", "off" or "back"
    account: dict
    read: rec.Read
    acc: o.Account
    item: tuple
    other: tuple | None = None    # the line set against the item (against), or the partner of the link (back)
    row: dict | None = None       # the link that is taken back
    to_account: dict | None = None
    when: dt.date | None = None
    amount: Decimal | None = None  # the entry's amount on the bank account, signed
    memo: str = ""
    entry: dict | None = None     # the journal's own preview of the entry


def _names(plan_like) -> rec._Names:
    return rec._Names(plan_like)


def _debt_accounts(ctx: Ctx) -> list[dict]:
    """The accounts a debt for unclaimed checks can sit on: liability accounts that hold no role and no group."""
    rows = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.root_type == "liability",
        m.account.c.is_group.is_(False), m.account.c.frozen.is_(False), m.account.c.merged_into_id.is_(None),
        m.account.c.account_type.is_(None)).order_by(m.account.c.number)).mappings().all()
    return [dict(r) for r in rows]


def _which_way(ctx: Ctx) -> Refusal:
    debts = _debt_accounts(ctx)
    words = "The usual account is a debt account for unclaimed checks: say to_account, with the day of the entry. "
    if debts:
        words += "Your debt accounts: " + ", ".join(f"{a['number']} {a['name']}" for a in debts) + ". "
    else:
        words += "Your books have none. "
    words += "Or add one with add_account, as a liability account, then say it. "
    words += "To set two lines against each other say against; to take a link back say take_back."
    return Refusal(words, "account_needed", options=[f"{a['number']} {a['name']}" for a in debts],
                   field="to_account", choices=[{"label": f"{a['number']} {a['name']}", "ref": a["number"]}
                                                 for a in debts])


def _ref(read: rec.Read, said: str, where: str) -> tuple:
    ref = read.by_text.get(said)
    if ref is None:
        raise Refusal(f"No books line {said} in {read.account['number']} {read.account['name']}.",
                      "match_unknown", field=where)
    return ref


def _check_listed(read: rec.Read, acc: o.Account, ref: tuple, where: str) -> None:
    """The line is on the list in full: nothing of it is at the bank, and it is not set against another line."""
    n = _names(SimpleNamespace(read=read, acc=acc))
    listed = dict(o.the_list(acc, o.LAST_DAY)[0])
    amount = n.books[ref].amount
    if listed.get(ref) == amount:
        return
    doc = n.doc(ref)
    if ref in acc.against:
        raise Refusal(f"{doc} is set against {n.doc(acc.against[ref])} already. Take that back first.",
                      "already_set", field=where)
    if o.seen(acc, ref) != 0:
        raise Refusal(f"A bank line holds {doc}, so it is not on the list in full. Undo the pair first.",
                      "held", field=where)
    raise Refusal(f"{doc} is not on the list of what is not at the bank yet.", "not_listed", field=where)


def _plan(ctx: Ctx, inp: ClearBankItem) -> ClearPlan:
    account = paying_account(ctx, inp.account, field="account")
    ways = [x for x in (inp.against is not None, inp.to_account is not None, bool(inp.take_back)) if x]
    if not ways:
        raise _which_way(ctx)
    if len(ways) > 1:
        raise Refusal("Say one way only: against, to_account, or take_back.", "one_way", field="item")
    if inp.date is not None and inp.to_account is None:
        raise Refusal("A day goes with to_account only: the entry of an old check that never comes.",
                      "date_unused", field="date")
    read = rec.read_account(ctx, account)
    acc = read.acc
    item = _ref(read, inp.item, "item")
    if inp.take_back:
        for row in read.against_rows:
            a, b = (row["posting_id_a"], row["books_line_no_a"]), (row["posting_id_b"], row["books_line_no_b"])
            if item in (a, b) and a in read.info and b in read.info:
                return ClearPlan("back", account, read, acc, item, b if item == a else a, row)
        n = _names(SimpleNamespace(read=read, acc=acc))
        raise Refusal(f"{n.doc(item)} is not set against another line.", "not_set_against", field="item")
    if inp.against is not None:
        other = _ref(read, inp.against, "against")
        _check_listed(read, acc, item, "item")
        _check_listed(read, acc, other, "against")
        n = _names(SimpleNamespace(read=read, acc=acc))
        if item == other or n.books[item].amount != -n.books[other].amount:
            raise Refusal(f"{n.doc(item)} and {n.doc(other)} do not have opposite amounts.", "not_opposite",
                          field="against")
        try:
            o.check_set_against(acc, item, other)
        except o.Refused as exc:
            raise Refusal(str(exc), exc.code, field="against") from None
        return ClearPlan("against", account, read, acc, item, other)
    _check_listed(read, acc, item, "item")
    try:
        target = find_account(ctx, inp.to_account)
    except Refusal as err:
        err.data["field"] = "to_account"
        raise
    if target["id"] == account["id"]:
        raise Refusal(f"{account['number']} {account['name']} is the account of the list. Name the account that "
                      "the old check is booked to.", "same_account", field="to_account")
    when = inp.date or ctx.today
    n = _names(SimpleNamespace(read=read, acc=acc))
    amount = -n.books[item].amount          # the bank gets what the item was waiting for
    moment = now()
    acc = replace(acc, books=acc.books + (o.BooksLine(NEW, when, amount, moment, None, False, "new entry"),))
    try:
        o.check_set_against(acc, item, NEW)
    except o.Refused as exc:
        raise Refusal(str(exc), exc.code, field="item") from None
    memo = f"Taken off the list: {n.doc(item)}"[:200]
    money = {"value": format(abs(amount), "f"), "currency": ctx.currency}
    bank, other = {"account_id": account["id"]}, {"account_id": target["id"]}
    if amount > 0:
        bank["debit"], other["credit"] = money, money
    else:
        bank["credit"], other["debit"] = money, money
    arg = {"date": when.isoformat(), "memo": memo, "lines": [bank, other]}
    entry = call_service(ctx, CALLER, JOURNAL_PREVIEW, arg)
    plan = ClearPlan("off", account, read, read.acc, item, None, None, target, when, amount, memo, entry)
    plan.entry["arg"] = arg
    return plan


# ---------------------------------------------------------------- the card


def _later_day(read: rec.Read, a: tuple, b: tuple) -> dt.date:
    books = {x.ref: x for x in read.acc.books}
    return max(books[a].day, books[b].day)


def _day(d: dt.date) -> str:
    return f"{d.day} {d:%b %Y}"


def preview_clear_bank_item(ctx: Ctx, inp: ClearBankItem) -> Preview:
    plan = _plan(ctx, inp)
    read = plan.read
    n = _names(SimpleNamespace(read=read, acc=read.acc))
    sh = Shown(ctx.currency)
    if "Read_as" in plan.account:
        sh.filled("account", f"{plan.account['number']} {plan.account['name']}", "read_as", plan.account["Read_as"])
    policy = None
    # the amount of the item is the amount that a posting limit looks at, also when nothing is posted
    needs = ApprovalNeeds(amount=abs(n.books[plan.item].amount))

    def one(ref) -> str:
        b = n.books[ref]
        return f"{n.named(ref)} {rec._signed_shown(sh.amount(b.amount), b.amount)} of {rec._day(b.day)}"

    if plan.way == "against":
        sh.line("Item", one(plan.item))
        sh.line("Against", one(plan.other))
        sh.line("Leave the list", f"Both leave the list from {_day(_later_day(read, plan.item, plan.other))}. "
                                  "Together they come to nothing, so no closing changes")
        sh.line("Take back", "The undo of either line takes the link back, and the other line is on the list "
                             "again. So does clear_bank_item with take_back")
        sh.book("No ledger lines post; the two lines are only set against each other.")
        sh.title("Set two lines against each other")
        parts = [plan.account["id"], plan.way, str(plan.item), str(plan.other)]
    elif plan.way == "back":
        sh.line("Item", one(plan.item))
        sh.line("Set against", one(plan.other))
        sh.line("On the list again", "Both lines are on the list again, from their own days. No closing changes")
        kept = [r for r in (plan.item, plan.other) if not n.books[r].old_item]
        if len(kept) == 1:  # an old check and the entry that took it off: the entry stays in the books
            sh.line("The entry", f"{n.doc(kept[0])} stays in the books. Undo it if it was only there to take the "
                                 "old check off the list")
        sh.book("No ledger lines post; the link between the two lines goes.")
        sh.title("Take a link back")
        parts = [plan.account["id"], plan.way, str(plan.item), str(plan.other), plan.row["id"]]
    else:
        out = plan.entry
        target = plan.to_account
        sh.line("Item", one(plan.item))
        sh.line("Account", f"{target['number']} {target['name']}")
        if target["root_type"] == "income":
            sh.warning(f"{target['number']} {target['name']} is income. The usual account for an old check that "
                       "never comes is a debt account for unclaimed checks.")
        sh.line("Entry", f"{rec._signed_shown(sh.amount(plan.amount), plan.amount)} on {plan.account['number']} "
                         f"{plan.account['name']} on {_day(plan.when)}")
        sh.line("Leave the list", f"The item and this entry leave the list from {_day(max(plan.when, n.books[plan.item].day))}. "
                                  "Together they come to nothing, so no closing changes")
        sh.line("If the bank pays it", f"Undo that entry, then pair the bank line with {n.doc(plan.item)}")
        show_budget_rows(sh, out.get("budget_rows", ()))
        if inp.date is None:
            iso = plan.when.isoformat()
            sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
        for ln in out["lines"]:
            debit, credit = Decimal(ln["debit"]), Decimal(ln["credit"])
            side, value = ("debit", debit) if debit else ("credit", credit)
            sh.book(f"{ln['account_number']} {ln['account_name']}: {side} {sh.amount(value)} {ctx.currency}")
        sh.title("Take an item off the list")
        policy = "money_out" if plan.amount < 0 else ("ask" if out.get("budget_asks") else None)
        parts = [plan.account["id"], plan.way, str(plan.item), target["id"], plan.when.isoformat(),
                 format(plan.amount, "f"), plan.memo, json.dumps(out, sort_keys=True, default=str)]
    return Preview(sh.card(), state_token(*parts), needs=needs, policy_class=policy)


def read_set_clear_bank_item(ctx: Ctx, inp: ClearBankItem) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    read = plan.read
    refs = [r for r in (plan.item, plan.other) if r is not None]
    entries = sorted({read.info[r].entry_id for r in refs if read.info[r].entry_id})
    rows = ([("company", ctx.company_id), ("account", plan.account["id"])]
            + [("bank_statement_line", lid) for lid in read.lines]
            + [("bank_line_link", x["id"]) for x in read.links]
            + [("bank_reconcile_run", r["id"]) for r in read.runs]
            + [("bank_old_item", r["id"]) for r in read.old_rows]
            + [("bank_set_against", r["id"]) for r in read.against_rows]
            + [("ledger_entry", e) for e in entries])
    if plan.to_account is not None:
        rows.append(("account", plan.to_account["id"]))
        for entry in plan.entry.get("read_set", []):
            rows.append((entry["table"], entry["key"]) if isinstance(entry, dict) else (entry[0], entry[1]))
    return list(dict.fromkeys(rows))


# ---------------------------------------------------------------- the commit


def _insert_link(ctx: Ctx, plan: ClearPlan, a: tuple, b: tuple, key: str) -> str:
    link_id = new_id()
    ctx.conn.execute(t.set_against.insert().values(
        id=link_id, company_id=ctx.company_id, account_id=plan.account["id"], posting_id_a=a[0],
        books_line_no_a=a[1], posting_id_b=b[0], books_line_no_b=b[1], operation_key=key, created_at=now()))
    return link_id


def _bank_line_no(ctx: Ctx, posting_id: str, account_id: str) -> int:
    rows = ctx.conn.execute(select(m.ledger_entry.c.line_no).where(
        m.ledger_entry.c.posting_id == posting_id,
        m.ledger_entry.c.account_id == account_id).order_by(m.ledger_entry.c.line_no)).scalars().all()
    if len(rows) != 1:
        raise Refusal("The entry's bank line cannot be linked; nothing was saved.", "link_failed")
    return rows[0]


def commit_clear_bank_item(ctx: Ctx, inp: ClearBankItem, key: str) -> Result:
    plan = _plan(ctx, inp)
    n = _names(SimpleNamespace(read=plan.read, acc=plan.read.acc))
    item = n.doc(plan.item)
    if plan.way == "back":
        audit(ctx, NAME, "bank_set_against", plan.row["id"],
              detail={k: (v if v is None or isinstance(v, (str, int)) else str(v)) for k, v in plan.row.items()})
        ctx.conn.execute(t.set_against.delete().where(
            t.set_against.c.company_id == ctx.company_id, t.set_against.c.id == plan.row["id"]))
        return Result(f"{item} and {n.doc(plan.other)} are not set against each other any more. Both are on "
                      "the list again.", {"item": plan.read.info[plan.item].text,
                                          "other": plan.read.info[plan.other].text})
    if plan.way == "against":
        link_id = _insert_link(ctx, plan, plan.item, plan.other, key)
        audit(ctx, NAME, "bank_set_against", link_id,
              detail={"item": plan.read.info[plan.item].text, "against": plan.read.info[plan.other].text})
        return Result(f"{item} and {n.doc(plan.other)} are set against each other. Both left the list.",
                      {"item": plan.read.info[plan.item].text, "against": plan.read.info[plan.other].text})
    out = call_service(ctx, CALLER, JOURNAL_MAKE, plan.entry["arg"])
    number = out["number"]
    posting = ledger.posting_for_voucher(ctx, "journal", number)
    line_no = _bank_line_no(ctx, posting["id"], plan.account["id"])
    link_id = _insert_link(ctx, plan, plan.item, (posting["id"], line_no), key)
    audit(ctx, NAME, "bank_set_against", link_id, detail={"item": plan.read.info[plan.item].text, "number": number})
    sh = Shown(ctx.currency)
    shown = sh.amount(abs(plan.amount), "amount", number)
    return Result(f"Posted {number} for {shown} {ctx.currency}. {item} and {number} are set against each other: "
                  f"{item} is off the list.", {"number": number, "item": plan.read.info[plan.item].text},
                  [shown], sh.amounts)


def clear_bank_item_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    stored = json.loads(row["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {}, stored.get("figures") or [],
                  [Amount(**a) for a in stored.get("amounts") or []])


CLEAR_BANK_ITEM_CONTRACT = WriteContract(
    NAME, "bank", "write",
    "Take a line off the list of what is not at the bank yet. Say against, to set it against another line of the "
    "list with the opposite amount; to_account with a day, for an old check that never comes (one entry, and the "
    "check and the entry leave the list; the usual account is a debt account for unclaimed checks); or take_back "
    "to put a link back on the list.",
    ClearBankItem, preview=preview_clear_bank_item, commit=commit_clear_bank_item,
    find_by_operation_key=clear_bank_item_by_key, read_set=read_set_clear_bank_item,
    moves_money=True, no_date_reason=NO_DATE, policy_class="routine", amounts=("amount",))

CONTRACTS = [CLEAR_BANK_ITEM_CONTRACT]
SERVICES: list = []

DECLARES = {
    "tool_areas": {NAME: {"area": "bank", "place": 55}},
    "uses": ["journal.preview_entry?", "journal.make_entry?"],
    "approval_amounts": [NAME],
}
