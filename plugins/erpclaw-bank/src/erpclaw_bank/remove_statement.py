"""Remove a draft statement, so a file imported wrongly can be imported again.

`remove_statement` takes one draft statement of one bank account. A statement
with a reconcile run is refused, and so is one with a line that the closing of
another statement counts, or that a line of another file is marked as the same
as. So is one holding a line from a bank feed: the feed keeps that line as
imported into the statement, so removing it would lose the bank line for good. The commit writes each full row to
audit_log before its delete, as the unlink service does, and deletes the
links, then the lines, then the statement. A posting a line was linked to is
never touched: it stays in the books and the card names it. Once removed, the
file's digest and its line numbers and references are gone, so the same file
imports again.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.payables import paying_account

from . import tables as t

NAME = "remove_statement"
BOOKS_LINE = "Nothing in the books changes."
CARD_LINE_CAP = 20


class RemoveStatement(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account of the statement, by name or number.")
    statement: str = Field(min_length=1, max_length=200,
                           description="The imported statement name, e.g. march.csv.")
    first_line_date: date | None = Field(
        default=None,
        description="The date of the statement's first line, YYYY-MM-DD. Leave this out unless two "
                    "draft statements share the name.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Removing a draft statement posts nothing, so it takes no date."""
        return True


def _lines_word(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


@dataclass
class LinkedPosting:
    link: dict
    line: dict
    ref: str  # the books line, as the reconcile card names it: posting seq and line number
    posting_date: date | None
    voucher_type: str | None
    memo: str | None


@dataclass
class RemovePlan:
    account: dict
    statement: dict
    lines: list[dict]
    linked: list[LinkedPosting]


def _account_text(account: dict) -> str:
    return f"{account['number']} {account['name']}"


def _statements_named(ctx: Ctx, account_id: str, name: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.account_id == account_id,
        t.statement.c.name == name).order_by(
        t.statement.c.created_at.desc(), t.statement.c.id.desc())).mappings()]


def _drafts_of(ctx: Ctx, account_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.account_id == account_id,
        t.statement.c.status == "draft").order_by(
        t.statement.c.created_at.desc(), t.statement.c.id.desc())).mappings()]


def _first_line_date(ctx: Ctx, statement_id: str) -> date | None:
    return ctx.conn.execute(select(t.statement_line.c.line_date).where(
        t.statement_line.c.company_id == ctx.company_id,
        t.statement_line.c.statement_id == statement_id).order_by(
        t.statement_line.c.line_no).limit(1)).scalar()


def _run_of(ctx: Ctx, statement_id: str) -> dict | None:
    row = ctx.conn.execute(select(t.run).where(
        t.run.c.company_id == ctx.company_id,
        t.run.c.statement_id == statement_id)).mappings().first()
    return None if row is None else dict(row)


def _refuse_reconciled(ctx: Ctx, statement: dict, run: dict | None) -> None:
    run_date = (run or statement)["statement_date"]
    raise Refusal(f"{statement['name']} is reconciled (reconcile run dated {run_date.isoformat()}), "
                  "so it cannot be removed.", "statement_reconciled", field="statement")


def _refuse_unknown(ctx: Ctx, account: dict, name: str) -> None:
    names = list(dict.fromkeys(row["name"] for row in _drafts_of(ctx, account["id"])))
    raise Refusal(f"I can't find a draft statement named {name} for {_account_text(account)}.",
                  "statement_unknown", options=names, field="statement",
                  choices=[{"label": n, "ref": {"statement": n}} for n in names])


def _pick(ctx: Ctx, account: dict, inp: RemoveStatement) -> dict:
    """The one draft statement the input names, or the refusal that says why there is none."""
    found = _statements_named(ctx, account["id"], inp.statement)
    drafts = [row for row in found if row["status"] == "draft"]
    if not drafts:
        reconciled = [row for row in found if row["status"] == "reconciled"]
        if reconciled:
            _refuse_reconciled(ctx, reconciled[0], _run_of(ctx, reconciled[0]["id"]))
        _refuse_unknown(ctx, account, inp.statement)
    firsts = {row["id"]: _first_line_date(ctx, row["id"]) for row in drafts}
    if inp.first_line_date is not None:
        drafts = [row for row in drafts if firsts[row["id"]] == inp.first_line_date]
        if not drafts:
            _refuse_unknown(ctx, account, inp.statement)
    if len(drafts) > 1:
        labels = []
        choices = []
        for row in drafts:
            first = firsts[row["id"]]
            label = (f"{row['name']}, imported {row['created_at'].date().isoformat()}, "
                     f"{_lines_word(row['line_count'])}")
            if first is not None:
                label += f", first line {first.isoformat()}"
            labels.append(label)
            choices.append({"label": label, "ref": {
                "statement": row["name"],
                "first_line_date": None if first is None else first.isoformat()}})
        raise Refusal(f"{len(drafts)} draft statements on {_account_text(account)} are named "
                      f"{inp.statement}: {'; '.join(labels)}. Which one?",
                      "statement_ambiguous", options=labels, field="statement", choices=choices)
    return drafts[0]


def _linked(ctx: Ctx, lines: list[dict]) -> list[LinkedPosting]:
    by_id = {line["id"]: line for line in lines}
    if not by_id:
        return []
    links = [dict(r) for r in ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id,
        t.link.c.statement_line_id.in_(list(by_id))).order_by(t.link.c.id)).mappings()]
    postings = {}
    posting_ids = sorted({link["posting_id"] for link in links})
    if posting_ids:
        postings = {r["id"]: dict(r) for r in ctx.conn.execute(select(
            m.posting.c.id, m.posting.c.seq, m.posting.c.posting_date, m.posting.c.voucher_type,
            m.posting.c.memo).where(m.posting.c.company_id == ctx.company_id,
                                    m.posting.c.id.in_(posting_ids))).mappings()}
    out = []
    for link in links:
        posting = postings.get(link["posting_id"])
        seq = posting["seq"] if posting is not None else "?"
        out.append(LinkedPosting(
            link, by_id[link["statement_line_id"]], f"{seq}.{link['books_line_no']}",
            posting["posting_date"] if posting is not None else None,
            posting["voucher_type"] if posting is not None else None,
            posting["memo"] if posting is not None else None))
    out.sort(key=lambda x: (x.line["line_no"], x.ref, x.link["id"]))
    return out


def _plan(ctx: Ctx, inp: RemoveStatement) -> RemovePlan:
    account = paying_account(ctx, inp.account, field="account")
    statement = _pick(ctx, account, inp)
    run = _run_of(ctx, statement["id"])
    if run is not None or statement["status"] != "draft":
        _refuse_reconciled(ctx, statement, run)
    lines = [dict(r) for r in ctx.conn.execute(select(t.statement_line).where(
        t.statement_line.c.company_id == ctx.company_id,
        t.statement_line.c.statement_id == statement["id"]).order_by(
        t.statement_line.c.line_no)).mappings()]
    fed = [line for line in lines if line["feed_line_id"] is not None]
    if fed:
        name = statement["name"]
        held, kept, back = (("1 line", "that line", "it") if len(fed) == 1
                            else (f"{len(fed)} lines", "those lines", "them"))
        raise Refusal(f"{name} holds {held} from your bank feed, so it cannot be removed: the feed keeps "
                      f"{kept} as imported and would not bring {back} back. Reconcile {name} as it is instead.",
                      "statement_has_fed_lines", field="statement")
    _refuse_what_stands(ctx, account, statement, lines)
    return RemovePlan(account, statement, lines, _linked(ctx, lines))


def _refuse_what_stands(ctx: Ctx, account: dict, statement: dict, lines: list[dict]) -> None:
    """A closing that counts a line of the file, or a line of another file marked as the same as one of its lines,
    stands on the file: it stays until that closing is opened again, or that mark is taken back."""
    from . import outstanding
    from .reconcile import read_account

    read = read_account(ctx, account)
    mine = {line["id"]: line for line in lines}
    counted = [line for line in lines if outstanding.counted(read.acc, line["id"])]
    if counted:
        line = counted[0]
        day = min(r.day for r in read.acc.closings if r.day >= line["line_date"])
        raise Refusal(f"Line {line['line_no']} of {statement['name']} is counted by the closing of "
                      f"{day.isoformat()}, so {statement['name']} cannot be removed. Open that closing again first.",
                      "statement_counted", field="statement")
    for other in read.lines.values():
        if other["id"] not in mine and other["same_as_line_id"] in mine:
            name = read.statements[other["statement_id"]]["name"]
            raise Refusal(f"Line {other['line_no']} of {name} is marked as the same as line "
                          f"{mine[other['same_as_line_id']]['line_no']} of {statement['name']}, so "
                          f"{statement['name']} cannot be removed. Take that mark back first.",
                          "statement_line_marked", field="statement")


def _posting_text(sh: Shown, item: LinkedPosting) -> str:
    text = f"books line {item.ref}"
    details = [d for d in (item.voucher_type,
                           item.posting_date.isoformat() if item.posting_date is not None else None,
                           item.memo) if d]
    if details:
        text += f" ({', '.join(details)})"
    return text


def _done_text(plan: RemovePlan) -> str:
    text = (f"Removed {plan.statement['name']} from {_account_text(plan.account)}: "
            f"{_lines_word(len(plan.lines))}, total {plan.statement['total_amount']:f}.")
    if plan.linked:
        refs = ", ".join(item.ref for item in plan.linked)
        text += f" Unlinked books line{'s' if len(plan.linked) != 1 else ''} {refs}; they stay in the books."
    return text


def preview_remove_statement(ctx: Ctx, inp: RemoveStatement) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    statement = plan.statement
    sh.line("Account", _account_text(plan.account))
    if "Read_as" in plan.account:
        sh.filled("account", _account_text(plan.account), "read_as", plan.account["Read_as"])
    sh.line("Statement", f"{statement['name']}, imported {statement['created_at'].date().isoformat()}")
    sh.line("Lines", _lines_word(len(plan.lines)))
    sh.line("Total", f"{sh.amount(Decimal(statement['total_amount']))} {ctx.currency}")
    for item in plan.linked[:CARD_LINE_CAP]:
        line = item.line
        sh.line(f"Matched line {line['line_no']}",
                f"{line['line_date'].isoformat()} {sh.amount(Decimal(line['amount']))}, linked to "
                f"{_posting_text(sh, item)}; the link goes, the posting stays")
    if len(plan.linked) > CARD_LINE_CAP:
        sh.line("More", f"…and {len(plan.linked) - CARD_LINE_CAP} more matched lines")
    sh.book(BOOKS_LINE)
    sh.title("Remove a statement")
    return Preview(sh.card(), state_token(
        plan.account["id"], statement["id"], statement["status"], statement["line_count"],
        statement["total_amount"], statement["file_sha256"],
        [(line["id"], line["line_no"], line["status"], line["amount"]) for line in plan.lines],
        [(item.link["id"], item.link["posting_id"], item.link["books_line_no"]) for item in plan.linked]))


def read_set_remove_statement(ctx: Ctx, inp: RemoveStatement) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return ([("company", ctx.company_id), ("account", plan.account["id"]),
             ("bank_statement", plan.statement["id"])]
            + [("bank_statement_line", line["id"]) for line in plan.lines]
            + [("bank_line_link", item.link["id"]) for item in plan.linked])


def _kept(row: dict) -> dict:
    return {key: (value if value is None or isinstance(value, (str, int, bool)) else str(value))
            for key, value in row.items()}


def commit_remove_statement(ctx: Ctx, inp: RemoveStatement, key: str) -> Result:
    plan = _plan(ctx, inp)
    statement = plan.statement
    for item in plan.linked:
        audit(ctx, NAME, "bank_line_link", item.link["id"],
              detail={**_kept(item.link), "statement": statement["name"]})
        ctx.conn.execute(t.link.delete().where(
            t.link.c.company_id == ctx.company_id, t.link.c.id == item.link["id"]))
    if any(line["same_as_line_id"] is not None for line in plan.lines):  # a mark between two lines of the file
        ctx.conn.execute(t.statement_line.update().where(
            t.statement_line.c.company_id == ctx.company_id, t.statement_line.c.statement_id == statement["id"],
            t.statement_line.c.same_as_line_id.is_not(None)).values(same_as_line_id=None))
    for line in plan.lines:
        audit(ctx, NAME, "bank_statement_line", line["id"],
              detail={**_kept(line), "statement": statement["name"]})
        ctx.conn.execute(t.statement_line.delete().where(
            t.statement_line.c.company_id == ctx.company_id, t.statement_line.c.id == line["id"]))
    audit(ctx, NAME, "bank_statement", statement["id"], detail=_kept(statement))
    ctx.conn.execute(t.statement.delete().where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.id == statement["id"]))
    return Result(_done_text(plan), {
        "name": statement["name"], "lines": len(plan.lines),
        "total": f"{statement['total_amount']:f}",
        "unlinked": [item.ref for item in plan.linked]})


def remove_statement_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    stored = json.loads(row["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


REMOVE_STATEMENT_CONTRACT = WriteContract(
    NAME, "bank", "write",
    "Remove a draft bank statement imported by mistake, with its lines and their links, so the file "
    "can be imported again. A reconciled statement, or one holding lines from a bank feed, stays. "
    "Nothing posts; a posting a line was linked to stays in the books.",
    RemoveStatement, preview=preview_remove_statement, commit=commit_remove_statement,
    find_by_operation_key=remove_statement_by_key, read_set=read_set_remove_statement,
    moves_money=False, policy_class="deletion",
    no_date_reason={"en": "removing a draft statement posts nothing."}, amounts=())

CONTRACTS = [REMOVE_STATEMENT_CONTRACT]
SERVICES: list = []

DECLARES = {
    "tool_areas": {NAME: {"area": "bank", "place": 500}},
}
