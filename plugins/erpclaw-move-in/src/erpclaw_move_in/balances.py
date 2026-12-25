"""Opening balances from a trial balance file.

The file must balance as exported. Balance-sheet rows that are not control
or stock accounts post to their accounts; receivable, payable and stock rows
are check rows that stay out of the posting and are tied later to the open
items and the stock that came in; income and expense rows are refused unless
the card ticks them into the opening balance equity account. A plug line on
that account balances the posting.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import (
    Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract)
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import quantize
from erpclaw_core.opening_position import (
    BALANCES_ALREADY_IMPORTED_TEXT, BALANCES_CHECK_ROLES, opening_ways)
from erpclaw_core.plugins import call_service

from erpclaw_move_in import batches
from erpclaw_move_in import card as card_frame
from erpclaw_move_in import column_map, csv_file
from erpclaw_move_in.batches import find_batch, refuse_if_signed_off
from erpclaw_move_in.card import (
    COLUMN_MAP_DESCRIPTION, FILE_DESCRIPTION, SOURCE_DESCRIPTION)
from erpclaw_move_in.held import HeldFile, held_file
from erpclaw_move_in.tables import batch as batch_table

NAME = "import_movein_balances"
KIND = "balances"

INCOME_DESCRIPTION = "true moves the income and expense rows into the opening balance equity account"

TRADING_ROOTS = ("income", "expense")


class ImportMoveinBalances(Input):
    file: str = Field(min_length=1, max_length=200, description=FILE_DESCRIPTION)
    source: Literal["spreadsheet"] = Field(default="spreadsheet", description=SOURCE_DESCRIPTION)
    column_map: dict[str, str] = Field(min_length=1, max_length=30, description=COLUMN_MAP_DESCRIPTION)
    income_to_equity: bool = Field(default=False, description=INCOME_DESCRIPTION)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Opening balances post on the books' start, so the card takes no date."""
        return True


@dataclass
class _Row:
    number: int
    debit: Decimal
    credit: Decimal
    account: dict
    role: str  # "posted", "check" or "equity"


@dataclass
class _Plan:
    held: HeldFile
    header: tuple[str, ...]
    source: str
    rows: list[_Row]
    column_map: dict[str, str]
    income_to_equity: bool
    file_debit: Decimal
    file_credit: Decimal
    plug: Decimal  # signed: posted debits minus posted credits
    service_lines: list[dict[str, Any]]
    service_out: dict | None
    read_set: list[tuple[str, str]]
    equity: dict
    clearing: dict


def _vocabulary():
    """This file kind's fields: the account by our number or name, and the two amounts."""
    return column_map.Vocabulary(kind=KIND, fields={
        "account": column_map.FieldSpec(required=True, type=column_map.TEXT, length=200,
                                        label="the account name"),
        "debit": column_map.FieldSpec(required=True, type=column_map.DECIMAL,
                                       negative="; put it in the other column."),
        "credit": column_map.FieldSpec(required=True, type=column_map.DECIMAL,
                                        negative="; put it in the other column."),
    })


def _batch_read_rows(ctx: Ctx) -> list[tuple[str, str]]:
    """Every committed batch row: the dedup and the second-file check read them."""
    ids = ctx.conn.execute(select(batch_table.c.id).where(
        batch_table.c.company_id == ctx.company_id, batch_table.c.state == "committed")).scalars().all()
    return [("movein_batch", key) for key in ids]


def _join_names(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _resolve_account(ctx: Ctx, said: str, number: int) -> dict:
    """The books' account for the cell: our number first, else our name."""
    try:
        return find_account(ctx, said)
    except Refusal as exc:
        if exc.code == "account_unknown":
            raise Refusal(f"Row {number}: {said} is not an account of these books. "
                          "If it is an account of yours, add it first. If it is a total row, take it out of the file.",
                          "import_row") from None
        if exc.code == "account_missing":
            raise Refusal(f"Row {number}: the row names no account.", "import_row") from None
        if exc.code == "account_ambiguous":
            raise Refusal(f"Row {number}: {exc.message}", "import_row",
                          options=list(exc.options), capability=exc.capability, **exc.data) from None
        raise


def _plan(ctx: Ctx, inp: ImportMoveinBalances) -> _Plan:
    held = held_file(ctx, inp.file)
    parsed = csv_file.parse(held.data, held.name)
    vocabulary = _vocabulary()
    checked = column_map.check_map(vocabulary, parsed.header, dict(inp.column_map))
    # File order, not the model's: stored args sort their keys, so the card must read the same at approval.
    checked = {column: checked[column] for column in parsed.header if column in checked}
    batches.check_new_file(ctx, held)
    refuse_if_signed_off(ctx)
    if opening_ways(ctx).get("ledger") == "hand":
        raise Refusal("The opening position already holds bank balances; "
                      "import the rest by hand or wipe the books first.", "open_items_by_opening")
    earlier = find_batch(ctx, KIND)
    if earlier is not None:
        raise Refusal(BALANCES_ALREADY_IMPORTED_TEXT.format(
            f"batch {earlier['number']}, {earlier['file_name']}"), "balances_already_imported")
    equity = ledger.account_by_type(ctx, "opening_balance")
    clearing = ledger.account_by_type(ctx, "opening_clearing")
    positions = {field: list(parsed.header).index(column) for column, field in checked.items()}
    specs = vocabulary.fields
    rows: list[_Row] = []
    seen: set[str] = set()
    for entry in parsed.rows:
        cells = entry.cells
        said = column_map.parse_cell(specs["account"], "account", entry.number,
                                     cells[positions["account"]] if positions["account"] < len(cells) else "",
                                     ctx=ctx, date_format=None)
        if said is None:
            raise Refusal(f"Row {entry.number}: the row names no account.", "import_row")
        account = _resolve_account(ctx, said, entry.number)
        label = f"{account['number']} {account['name']}"
        if account["is_group"]:
            raise Refusal(f"Row {entry.number}: {label} is a group; "
                          "give the balances of its accounts.", "import_row")
        if account["frozen"]:
            raise Refusal(f"Row {entry.number}: {label} is frozen.", "import_row")
        if account["account_type"] == "opening_clearing":
            raise Refusal(f"Row {entry.number}: {label} belongs to this move; "
                          "leave it out of the file.", "import_row")
        if account["id"] in seen:
            raise Refusal(f"Row {entry.number}: {label} appears twice in this file.", "import_row")
        seen.add(account["id"])
        debit = column_map.parse_cell(specs["debit"], "debit", entry.number,
                                      cells[positions["debit"]] if positions["debit"] < len(cells) else "",
                                      ctx=ctx, date_format=None) or Decimal(0)
        credit = column_map.parse_cell(specs["credit"], "credit", entry.number,
                                       cells[positions["credit"]] if positions["credit"] < len(cells) else "",
                                       ctx=ctx, date_format=None) or Decimal(0)
        if debit > 0 and credit > 0:
            raise Refusal(f"Row {entry.number}: a row holds a debit or a credit, not both.",
                          "import_row")
        if debit == 0 and credit == 0:
            raise Refusal(f"Row {entry.number}: the row holds no amount.", "import_row")
        rows.append(_Row(entry.number, debit, credit, account, ""))
    file_debit = sum((row.debit for row in rows), Decimal(0))
    file_credit = sum((row.credit for row in rows), Decimal(0))
    if file_debit != file_credit:
        raise Refusal(f"Debits {format(file_debit, 'f')} and credits {format(file_credit, 'f')} "
                      "do not match.", "movein_out_of_balance")
    if not inp.income_to_equity:
        for row in rows:
            if row.account["root_type"] in TRADING_ROOTS:
                kind = "an income" if row.account["root_type"] == "income" else "an expense"
                raise Refusal(f"Row {row.number}: {row.account['number']} {row.account['name']} "
                              f"is {kind} account. Export the trial balance as of the first day of "
                              "the year, or tick income_to_equity to move income and expense rows into "
                              f"{equity['number']} {equity['name']}.", "movein_income_expense")
    for row in rows:
        # The clearing account never reaches this list: its rows refuse above.
        if row.account["account_type"] in BALANCES_CHECK_ROLES:
            row.role = "check"
        elif row.account["root_type"] in TRADING_ROOTS:
            row.role = "equity"
        else:
            row.role = "posted"
    posted = [row for row in rows if row.role != "check"]
    plug = sum((row.debit for row in posted), Decimal(0)) - sum(
        (row.credit for row in posted), Decimal(0))
    if plug == 0:
        plug = abs(plug)
    plug = quantize(plug, ctx.currency)
    service_lines: list[dict[str, Any]] = []
    for row in posted:
        target = equity["id"] if row.role == "equity" else row.account["id"]
        line: dict[str, Any] = {"account_id": target}
        if row.debit > 0:
            line["debit"] = {"value": format(row.debit, "f"), "currency": ctx.currency}
        if row.credit > 0:
            line["credit"] = {"value": format(row.credit, "f"), "currency": ctx.currency}
        service_lines.append(line)
    if plug > 0:
        service_lines.append({"account_id": equity["id"],
                              "credit": {"value": format(plug, "f"), "currency": ctx.currency}})
    elif plug < 0:
        service_lines.append({"account_id": equity["id"],
                              "debit": {"value": format(-plug, "f"), "currency": ctx.currency}})
    service_out = None
    if len(service_lines) >= 2:
        service_out = call_service(ctx, "move_in", "core.preview_opening_balances",
                                   {"lines": service_lines, "source_label": held.name})
    read_set = ([] if service_out is None else [(row[0], row[1]) for row in service_out["read_set"]]
                + _batch_read_rows(ctx))
    return _Plan(held, parsed.header, inp.source, rows, checked, inp.income_to_equity, file_debit,
                 file_credit, plug, service_lines, service_out, sorted(read_set), equity, clearing)


def _role_words(row: _Row, equity: dict) -> str:
    if row.role == "posted":
        return "posts"
    if row.role == "equity":
        return f"moves to {equity['number']} {equity['name']}"
    ties = {"receivable": "the open invoices", "payable": "the open bills", "stock": "the stock file"}
    return f"check row, tied to {ties.get(row.account['account_type'], 'the open items')}"


def _plug_line(sh: Shown, plan: _Plan) -> None:
    size = sh.amount(abs(plan.plug))
    checks = [row for row in plan.rows if row.role == "check"]
    if not checks:
        sh.line("Equity plug", f"{size} {sh.currency}; no check rows in this file")
        return
    net = sum((row.debit for row in checks), Decimal(0)) - sum(
        (row.credit for row in checks), Decimal(0))
    numbers = _join_names([row.account["number"] for row in checks])
    clearing = f"{plan.clearing['number']} {plan.clearing['name']}"
    tail = (f"their balances come from the open items and the stock file, through {clearing}, "
            f"and the sign-off moves {plan.clearing['number']} into {plan.equity['number']}")
    if len(checks) == 1:
        head = f"the check row {numbers} nets {format(net, 'f')}"
        tail = tail.replace("their balances come", "its balance comes", 1).replace(
            "the open items and the stock file", "the open items or the stock file", 1)
    else:
        head = f"the check rows {numbers} net {format(net, 'f')}"
    sh.line("Equity plug", f"{size} {sh.currency}; {head}; {tail}")


def _posts_line(plan: _Plan) -> str | None:
    if plan.service_out is not None:
        return None
    checks = [row for row in plan.rows if row.role == "check"]
    if len(checks) == len(plan.rows):
        if len(checks) == 1:
            return "No row posts: the 1 row is a check row."
        return f"No row posts: the {len(checks)} rows are check rows."
    return "Only one row posts: a voucher needs two lines."


def _build_card(ctx: Ctx, plan: _Plan) -> Shown:
    sh = Shown(ctx.currency)
    sh.title("Import opening balances")
    card_frame.head(sh, file=plan.held.name, kind=KIND, source=plan.source,
                    column_map=plan.column_map, header=plan.header, count=len(plan.rows))
    sh.line("Total debit", f"{sh.amount(plan.file_debit)} {ctx.currency}")
    sh.line("Total credit", f"{sh.amount(plan.file_credit)} {ctx.currency}")
    _plug_line(sh, plan)

    def render(row: _Row) -> str:
        debit = sh.amount(row.debit)
        credit = sh.amount(row.credit)
        return (f"{row.account['number']} {row.account['name']}: {_role_words(row, plan.equity)}; "
                f"{debit} {ctx.currency}, {credit} {ctx.currency}")

    card_frame.rows(sh, plan.rows, render)
    sh.line("Tie", "After the move, the balance of each account equals the source's. This holds for "
                   "a move on the first day of a year: an export of another day leaves this year's "
                   "income and expense out.")
    posts = _posts_line(plan)
    if posts is not None:
        sh.line("Posts", posts)
        card_frame.nothing_posted(sh)
    else:
        for line in plan.service_out["lines"]:
            number, name = line["account_number"], line["account_name"]
            if Decimal(line["credit"]) > 0:
                sh.book(f"{number} {name}: credit {sh.amount(Decimal(line['credit']))} {ctx.currency}")
            else:
                sh.book(f"{number} {name}: debit {sh.amount(Decimal(line['debit']))} {ctx.currency}")
    return sh


def preview_balances(ctx: Ctx, inp: ImportMoveinBalances) -> Preview:
    plan = _plan(ctx, inp)
    card = _build_card(ctx, plan).card()
    token = hashlib.sha256(
        (json.dumps(card.as_dict(), sort_keys=True) + "|" + plan.held.sha256).encode()
    ).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.file_debit))


def balances_read_set(ctx: Ctx, inp: ImportMoveinBalances) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read_set


def commit_balances(ctx: Ctx, inp: ImportMoveinBalances, key: str) -> Result:
    from erpclaw_core import approvals

    approval_id = approvals.committing(ctx)
    row = ctx.conn.execute(select(m.approval).where(m.approval.c.id == approval_id)
                           ).mappings().first() if approval_id else None
    if (row is None or row["status"] != "consumed" or row["company_id"] != ctx.company_id
            or row["contract"] != NAME or row["operation_key"] != key
            or ImportMoveinBalances.model_validate_json(row["args_json"]) != inp):
        raise Refusal("Opening balances need their own approved card.", "not_approved")
    ledger.lock_chain(ctx)
    plan = _plan(ctx, inp)
    number = None
    if len(plan.service_lines) >= 2:
        made = call_service(ctx, "move_in", "core.make_opening_balances",
                            {"lines": plan.service_lines, "source_label": plan.held.name})
        number = made["number"]
    stored = [{"row_no": row.number, "account_id": row.account["id"],
               "label": f"{row.account['number']} {row.account['name']}",
               "debit": row.debit, "credit": row.credit, "row_role": row.role} for row in plan.rows]
    batch = batches.record(ctx, KIND, plan.held, inp.source, dict(inp.column_map), stored,
                           debit=plan.file_debit, credit=plan.file_credit, plug=plan.plug,
                           income_to_equity=inp.income_to_equity, voucher_number=number,
                           operation_key=key)
    sh = Shown(ctx.currency)
    total = sh.amount(plan.file_debit, "total")
    size = sh.amount(abs(plan.plug), "value")
    if number is None:
        text = (f"Imported the opening balances of {plan.held.name} as batch {batch}: "
                f"no voucher posted; debits and credits {total} {ctx.currency}; "
                f"equity plug {size} {ctx.currency}.")
    else:
        text = (f"Imported the opening balances of {plan.held.name} as batch {batch}: "
                f"{number}; debits and credits {total} {ctx.currency}; "
                f"equity plug {size} {ctx.currency}.")
    return Result(text, {"batch": batch, "debit": format(plan.file_debit, "f"),
                         "credit": format(plan.file_credit, "f"), "plug": format(plan.plug, "f"),
                         "number": number},
                  [format(plan.file_debit, "f"), format(abs(plan.plug), "f")], sh.amounts)


def find_balances(ctx: Ctx, key: str) -> Result | None:
    raw = ctx.conn.execute(select(m.operation_outcome.c.result_json).join(
        m.approval, m.approval.c.id == m.operation_outcome.c.approval_id).where(
        m.operation_outcome.c.company_id == ctx.company_id, m.operation_outcome.c.key == key,
        m.operation_outcome.c.status == "committed", m.approval.c.contract == NAME)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(
    NAME, "move_in", "write",
    "Import the opening balances from a trial balance CSV file: each balance-sheet row posts to its "
    "account, receivable, payable and stock rows stay as check rows tied to the open items and the "
    "stock file, and income and expense rows move into the opening balance equity account only with "
    "income_to_equity. Posts one opening voucher with an equity plug.",
    ImportMoveinBalances, preview=preview_balances, commit=commit_balances,
    read_set=balances_read_set, find_by_operation_key=find_balances, moves_money=True, policy_class="ask",
    amounts=("total", "value"), no_date_reason={"en": "Opening balances post on the books' start."},
    planned=None)

CONTRACTS = [CONTRACT]

DECLARES = {"tool_areas": {NAME: ToolPlace(area="move_in", place=80)},
            "uses": ["core.preview_opening_balances?", "core.make_opening_balances?"],
            "approval_amounts": [NAME]}
