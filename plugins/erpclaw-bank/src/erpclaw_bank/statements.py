"""Import a statement file into a draft, and list imported statements.

`import_statement` reads a CSV, OFX or QBO file through the statement parsers
and stores a draft statement with draft lines. Nothing posts; matching to the
books is a separate step the owner approves. `list_statements` lists what was
imported. No party matching on import: `party_id` stays null in 3.0.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import StringIO

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import MoneyError, canonical, to_amount
from erpclaw_core.payables import paying_account

from . import tables as t
from .parsers import StatementParseError, _HEADER_TO_COLUMN, parse_csv, parse_ofx

FORMATS = ("csv", "ofx", "qbo")
PAGE_SIZE = 25
CARD_LINE_CAP = 20
MAX_BYTES = 200_000

BOOKS_LINE = "Nothing is posted; this only stores a draft statement."


class ImportStatement(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account to import into, by name or number.")
    file_name: str = Field(min_length=1, max_length=200,
                           description="The file name with its extension: csv, ofx or qbo.")
    content: str = Field(min_length=1, max_length=200000,
                         description="The full file content as text.")
    date_format: str | None = Field(
        default=None, max_length=40,
        description="The CSV date format, e.g. %Y-%m-%d. Leave this out unless the person names it; the books use the books date order.")
    delimiter: str | None = Field(
        default=None, max_length=3, description="The CSV delimiter. Leave this out unless the person names it; the books use a comma.")
    decimal_point: str | None = Field(
        default=None, max_length=3, description="The CSV decimal separator. Leave this out unless the person names it; the books use a point.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Importing a statement posts nothing, so it takes no date."""
        return True


class ListStatements(Input):
    account: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="The bank account to list statements for, by name or number. Leave empty for all accounts.")
    page: int = Field(default=1, ge=1, le=1000000,
                      description="Page number requested by the owner; the first page is 1.")


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _lines_word(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


@dataclass
class ImportedLine:
    position: int  # 1-based, in file order
    day: date
    amount: Decimal  # at the books scale
    description: str
    number: str | None
    reference: str | None
    info_text: str  # the JSON of the parsed info dict


@dataclass
class StatementPlan:
    account: dict
    file_name: str
    format: str
    sha: str
    statement_date: date
    start: Decimal | None
    start_text: str | None
    end: Decimal | None
    end_text: str | None
    imported: list[ImportedLine]
    skipped: int
    total: Decimal
    # The CSV date format the books filled in, its why code and its text; None when sent or not CSV.
    date_format: str | None = None
    date_format_why: str | None = None
    date_format_text: str | None = None


# The two reasons a CSV date format is filled in when the caller sends none.
READ_FROM_FILE = "read_from_file"
BOOKS_DATE_ORDER = "books_date_order"


def _default_date_format(ctx: Ctx) -> str:
    if ctx.date_order == "MDY":
        return "%m/%d/%Y"
    if ctx.date_order == "DMY":
        return "%d/%m/%Y"
    return "%Y-%m-%d"


_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _is_iso_date(cell: str) -> bool:
    """Whether the cell is a valid YYYY-MM-DD date: ISO by its shape, never guessed from the values."""
    if _ISO_DATE_RE.fullmatch(cell) is None:
        return False
    try:
        date.fromisoformat(cell)
    except ValueError:
        return False
    return True


def _first_date_cell(content: str, delimiter: str) -> str | None:
    """The first non-empty date cell of a CSV file, or None when there is none.

    The header gives the date column, as `parse_csv` reads it; fully empty rows
    are skipped, as `parse_csv` skips them. A best-effort peek only: anything
    amiss returns None and `parse_csv` raises the file's own error.
    """
    try:
        reader = csv.reader(StringIO(content), delimiter=delimiter)
        try:
            header = next(reader)
        except StopIteration:
            return None
        date_index: int | None = None
        for index, cell in enumerate(header):
            if _HEADER_TO_COLUMN.get(cell.strip().casefold()) == "date":
                date_index = index
                break
        if date_index is None:
            return None
        for row in reader:
            if all(not cell.strip() for cell in row):
                continue
            cell = row[date_index].strip() if date_index < len(row) else ""
            if cell:
                return cell
    except Exception:  # noqa: BLE001 - the peek never fails; parse_csv raises the file's error
        return None
    return None


def _plain_zero(value: Decimal) -> Decimal:
    return value.copy_abs() if value == 0 else value


def _balance(ctx: Ctx, label: str, text: str | None) -> Decimal | None:
    """A file's balance through the check of its lines: at the books scale, under 10^15, else bad_amount."""
    if text is None:
        return None
    try:
        return to_amount(text, ctx.currency, allow_negative=True)
    except MoneyError:
        raise Refusal(f"{label} {text} is not a plain amount in {ctx.currency}.",
                      "bad_amount", field="content") from None


def _plan(ctx: Ctx, inp: ImportStatement) -> StatementPlan:
    """Everything the card shows and the commit writes, in check order."""
    account = paying_account(ctx, inp.account, field="account")
    ext = inp.file_name.rsplit(".", 1)[1].lower() if "." in inp.file_name else ""
    if ext not in FORMATS:
        raise Refusal("ERPClaw imports CSV, OFX or QBO files.",
                      "statement_format_unknown", field="file_name")
    raw = inp.content.encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise Refusal("That file is over 2 MB.", "statement_too_large", field="content")
    filled: tuple[str, str, str] | None = None  # (format, why, text) when the books chose the format
    try:
        if ext == "csv":
            delimiter = inp.delimiter if inp.delimiter else ","
            if len(delimiter) != 1:
                raise Refusal(f"{inp.file_name} cannot be read: bad delimiter.",
                              "statement_unreadable", field="content")
            if inp.date_format:
                date_format = inp.date_format
            else:
                first = _first_date_cell(inp.content, delimiter)
                shown_first = f" {first}" if first is not None else ""
                if first is not None and _is_iso_date(first):
                    date_format = "%Y-%m-%d"
                    filled = (date_format, READ_FROM_FILE,
                              f"{date_format}: you did not send date_format; the file's first date"
                              f"{shown_first} is YYYY-MM-DD, so the file is read as ISO.")
                else:
                    date_format = _default_date_format(ctx)
                    filled = (date_format, BOOKS_DATE_ORDER,
                              f"{date_format}: you did not send date_format; the file's first date"
                              f"{shown_first} is not YYYY-MM-DD, so the books' date order is used.")
            parsed = parse_csv(inp.content, date_format=date_format, delimiter=delimiter,
                               decimal_point=inp.decimal_point if inp.decimal_point else ".")
        else:
            parsed = parse_ofx(inp.content, format=ext)
    except StatementParseError as err:
        if err.row_no is not None:
            text = f"Row {err.row_no} of {inp.file_name} cannot be read: {err.reason}."
        else:
            text = f"{inp.file_name} cannot be read: {err.reason}."
        raise Refusal(text, "statement_unreadable", field="content") from None
    days: list[date] = []
    for position, line in enumerate(parsed.lines, 1):
        day = date.fromisoformat(line.date)
        if day > ctx.today:
            raise Refusal(f"Line {position} is dated {line.date}, which is in the future.",
                          "future_date", field="content")
        days.append(day)
    amounts: list[Decimal] = []
    for position, line in enumerate(parsed.lines, 1):
        try:
            amounts.append(to_amount(line.amount, ctx.currency, allow_negative=True))
        except MoneyError:
            raise Refusal(f"Line {position} amount {line.amount} is not a plain amount "
                          f"in {ctx.currency}.", "bad_amount", field="content") from None
    sha = hashlib.sha256(raw).hexdigest()
    dup = ctx.conn.execute(select(t.statement.c.name).where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.account_id == account["id"],
        t.statement.c.file_sha256 == sha)).first()
    if dup is not None:
        raise Refusal(f"This file was already imported as {dup.name}.",
                      "statement_already_imported", field="file_name")
    stored = ctx.conn.execute(
        select(t.statement_line.c.number, t.statement_line.c.reference)
        .join(t.statement, t.statement.c.id == t.statement_line.c.statement_id)
        .where(t.statement.c.company_id == ctx.company_id,
               t.statement.c.account_id == account["id"])).all()
    have_numbers = {row.number for row in stored if row.number is not None}
    have_references = {row.reference for row in stored if row.reference is not None}
    imported: list[ImportedLine] = []
    skipped = 0
    for position, (line, day, amount) in enumerate(zip(parsed.lines, days, amounts), 1):
        if (line.number is not None and line.number in have_numbers) or \
                (line.reference is not None and line.reference in have_references):
            skipped += 1
            continue
        imported.append(ImportedLine(
            position, day, amount, line.description, line.number, line.reference,
            json.dumps(line.info, sort_keys=True)))
    # The end first: the file states it; an OFX start is the end less the file's lines.
    end = _balance(ctx, "End balance", parsed.end_balance)
    start = _balance(ctx, "Start balance", parsed.start_balance)
    if start is not None and end is not None:
        running = sum((line.amount for line in imported), Decimal(0))
        if start + running != end:
            def shown(value: Decimal) -> str:
                return canonical(value, ctx.currency)
            raise Refusal(f"Start {shown(start)} plus lines {shown(running)} is "
                          f"{shown(start + running)}, but the file says {shown(end)}.",
                          "statement_out_of_balance", field="content")
    if not imported:
        raise Refusal(f"Every line of {inp.file_name} is already imported.",
                      "statement_nothing_new", field="file_name")
    total = _plain_zero(sum((line.amount for line in imported), Decimal(0)))
    if parsed.end_date is not None:
        statement_date = date.fromisoformat(parsed.end_date)
    else:
        statement_date = max(line.day for line in imported)
    return StatementPlan(account, inp.file_name, ext, sha, statement_date,
                         _plain_zero(start) if start is not None else None, parsed.start_balance,
                         _plain_zero(end) if end is not None else None, parsed.end_balance,
                         imported, skipped, total, *(filled or (None, None, None)))


def _posted_text(name: str, count: int, total: str, number: str, acc_name: str) -> str:
    return (f"Imported {_lines_word(count)} from {name} into {number} {acc_name}. "
            f"Total {total}.")


def preview_import_statement(ctx: Ctx, inp: ImportStatement) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Account", f"{plan.account['number']} {plan.account['name']}")
    if "Read_as" in plan.account:
        sh.filled("account", f"{plan.account['number']} {plan.account['name']}", "read_as",
                  plan.account["Read_as"])
    sh.line("File", plan.file_name)
    sh.line("Format", plan.format.upper())
    if plan.date_format is not None:
        sh.filled("date_format", plan.date_format, plan.date_format_why, plan.date_format_text)
    first = min(line.day for line in plan.imported).isoformat()
    last = max(line.day for line in plan.imported).isoformat()
    sh.line("Lines", f"{_lines_word(len(plan.imported))}, {first} to {last}")
    sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    for line in plan.imported[:CARD_LINE_CAP]:
        value = f"{line.day.isoformat()} {sh.amount(line.amount)}"
        if line.description:
            value += f" {line.description}"
        sh.line(f"Line {line.position}", value)
    if len(plan.imported) > CARD_LINE_CAP:
        sh.line("More", f"…and {len(plan.imported) - CARD_LINE_CAP} more")
    sh.line("Skipped", f"{plan.skipped} already imported")
    if plan.start is not None and plan.end is not None:
        sh.line("Start balance", f"{sh.amount(plan.start)}")
        sh.line("End balance", f"{sh.amount(plan.end)}")
        running = sum((line.amount for line in plan.imported), Decimal(0))
        sh.line("Balance check",
                f"{sh.amount(plan.start)} + {sh.amount(running)} = {sh.amount(plan.start + running)}, matches")
    sh.book(BOOKS_LINE)
    sh.title("Import a statement")
    return Preview(sh.card(), _token(
        plan.account["id"], plan.file_name, plan.format, plan.sha, plan.statement_date.isoformat(),
        plan.total, len(plan.imported), plan.start_text, plan.end_text, plan.skipped,
        plan.date_format, plan.date_format_why,
        [(line.position, line.day.isoformat(), line.amount, line.description,
          line.number, line.reference, line.info_text) for line in plan.imported]))


def read_set_import_statement(ctx: Ctx, inp: ImportStatement) -> list[tuple[str, str]]:
    account = paying_account(ctx, inp.account, field="account")
    statement_ids = list(ctx.conn.execute(select(t.statement.c.id).where(
        t.statement.c.company_id == ctx.company_id,
        t.statement.c.account_id == account["id"])).scalars())
    line_ids = list(ctx.conn.execute(
        select(t.statement_line.c.id)
        .join(t.statement, t.statement.c.id == t.statement_line.c.statement_id)
        .where(t.statement.c.company_id == ctx.company_id,
               t.statement.c.account_id == account["id"])).scalars())
    return ([("company", ctx.company_id), ("account", account["id"])]
            + [("bank_statement", sid) for sid in statement_ids]
            + [("bank_statement_line", lid) for lid in line_ids])


def commit_import_statement(ctx: Ctx, inp: ImportStatement, key: str) -> Result:
    plan = _plan(ctx, inp)
    sid = new_id()
    ctx.conn.execute(t.statement.insert().values(
        id=sid, company_id=ctx.company_id, account_id=plan.account["id"], name=plan.file_name,
        format=plan.format, currency=ctx.currency, statement_date=plan.statement_date,
        start_balance=plan.start, end_balance=plan.end, total_amount=plan.total,
        line_count=len(plan.imported), file_sha256=plan.sha, status="draft",
        operation_key=key, created_at=now()))
    for line in plan.imported:
        ctx.conn.execute(t.statement_line.insert().values(
            id=new_id(), company_id=ctx.company_id, statement_id=sid, currency=ctx.currency,
            line_no=line.position, line_date=line.day, amount=line.amount,
            description=line.description, number=line.number, reference=line.reference,
            party_id=None, status="unmatched", ofx_info=line.info_text))
    audit(ctx, "import_statement", "bank_statement", sid, detail={"name": plan.file_name})
    total_text = f"{plan.total:f}"
    return Result(_posted_text(plan.file_name, len(plan.imported), total_text,
                               plan.account["number"], plan.account["name"]),
                  {"name": plan.file_name, "lines": len(plan.imported), "total": total_text})


def import_statement_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.statement).where(
        t.statement.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    acc = ctx.conn.execute(select(m.account).where(
        m.account.c.id == row["account_id"])).mappings().first()
    if acc is None:
        return None
    total_text = f"{row['total_amount']:f}"
    return Result(_posted_text(row["name"], row["line_count"], total_text,
                               acc["number"], acc["name"]),
                  {"name": row["name"], "lines": row["line_count"], "total": total_text})


IMPORT_STATEMENT_CONTRACT = WriteContract(
    "import_statement", "bank", "write",
    "Import a bank statement file (CSV, OFX or QBO) into a draft statement for one bank account. "
    "Nothing posts; matching to the books is a separate step the owner approves.",
    ImportStatement, preview=preview_import_statement, commit=commit_import_statement,
    find_by_operation_key=import_statement_by_key, read_set=read_set_import_statement,
    moves_money=False, no_date_reason={"en": "importing a statement posts nothing."}, amounts=())


def run_list_statements(ctx: Ctx, inp: ListStatements) -> Result:
    account = paying_account(ctx, inp.account, field="account") if inp.account is not None else None
    query = (select(t.statement, m.account.c.number, m.account.c.name.label("account_name"))
             .join(m.account, m.account.c.id == t.statement.c.account_id)
             .where(t.statement.c.company_id == ctx.company_id)
             .order_by(t.statement.c.statement_date.desc(), t.statement.c.id))
    if account is not None:
        query = query.where(t.statement.c.account_id == account["id"])
    rows = list(ctx.conn.execute(query).mappings())
    pages = (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE
    page_rows = rows[(inp.page - 1) * PAGE_SIZE:inp.page * PAGE_SIZE]
    sh = Shown(ctx.currency)
    text = f"{len(rows)} statement{'s' if len(rows) != 1 else ''}."
    if not page_rows and rows:
        text += f" No statements on page {inp.page}."
    figures: list[str] = []
    for row in page_rows:
        shown = sh.amount(row["total_amount"], "value", row["name"])
        figures.append(shown)
        text += (f"\n{row['name']} on {row['number']} {row['account_name']}: "
                 f"{_lines_word(row['line_count'])}, total {shown} {ctx.currency}, {row['status']}.")
    data = {"statements": [
        {"name": row["name"], "account": f"{row['number']} {row['account_name']}",
         "format": row["format"], "statement_date": row["statement_date"].isoformat(),
         "lines": row["line_count"], "total": f"{row['total_amount']:f}", "status": row["status"]}
        for row in page_rows], "page": inp.page, "pages": pages}
    return Result(text, data, figures, sh.amounts)


LIST_STATEMENTS_CONTRACT = Contract(
    "list_statements", "bank", "read",
    "List imported bank statements with their line counts, totals and reconcile status. "
    "Request a page to see more.",
    ListStatements, run=run_list_statements, amounts=("value",))
