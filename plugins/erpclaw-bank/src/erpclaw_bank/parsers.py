"""Pure parsers for bank statement files (CSV, OFX, QBO).

CSV and OFX/QBO both return one identical shape, :class:`ParsedStatement`.
No database, no card, no registration: the statement import reads these
functions. QBO is Intuit's OFX variant and goes through the OFX parser.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from io import BytesIO, StringIO

import ofxparse

__all__ = [
    "ParsedLine",
    "ParsedStatement",
    "StatementParseError",
    "parse_csv",
    "parse_ofx",
]


@dataclass(frozen=True)
class ParsedLine:
    number: str | None      # CSV number column, or the OFX FITID
    date: str               # YYYY-MM-DD
    amount: str             # signed exact decimal text, never rounded
    description: str
    reference: str | None   # CSV reference column, or the OFX check number
    info: dict              # OFX ofx_* entries; {} for CSV


@dataclass(frozen=True)
class ParsedStatement:
    format: str             # "csv", "ofx" or "qbo"
    lines: tuple[ParsedLine, ...]
    total: str              # exact sum of the lines
    count: int
    first_date: str
    last_date: str
    end_date: str | None    # OFX/QBO statement end date; None for CSV
    start_balance: str | None
    end_balance: str | None


class StatementParseError(ValueError):
    """A statement file that cannot be read.

    ``reason`` is exactly one of ``missing column: {name}``, ``bad date``,
    ``bad amount``, ``no amount``, ``no lines`` or ``more than one account``.
    ``row_no`` is the physical CSV line with the header as row 1, or None
    when no row applies.
    """

    def __init__(self, reason: str, row_no: int | None = None) -> None:
        super().__init__(reason if row_no is None else f"row {row_no}: {reason}")
        self.reason = reason
        self.row_no = row_no


_CSV_COLUMNS = {
    "date": ("date", "posting date", "transaction date", "value date", "booking date"),
    "amount": ("amount", "value", "total"),
    "deposit": ("deposit", "credit", "paid in", "money in"),
    "withdrawal": ("withdrawal", "debit", "paid out", "money out"),
    "number": ("number", "transaction id", "id"),
    "description": ("description", "memo", "narrative", "details", "payee"),
    "reference": ("reference", "ref", "transaction reference", "end to end ref"),
}
_HEADER_TO_COLUMN = {
    header: column for column, headers in _CSV_COLUMNS.items() for header in headers
}

_SIGNED_AMOUNT_RE = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_UNSIGNED_AMOUNT_RE = re.compile(r"[0-9]+(\.[0-9]+)?")


def _cell(row: list[str], index: int) -> str:
    return row[index] if index < len(row) else ""


def _optional(row: list[str], index: int | None) -> str | None:
    if index is None:
        return None
    return _cell(row, index).strip() or None


def _clean_amount_text(text: str, decimal_point: str) -> str:
    text = text.strip()
    if decimal_point == ",":
        return text.replace(".", "").replace(",", ".")
    return text.replace(",", "")


def _parse_decimal(text: str, decimal_point: str, row_no: int, signed: bool) -> Decimal:
    cleaned = _clean_amount_text(text, decimal_point)
    pattern = _SIGNED_AMOUNT_RE if signed else _UNSIGNED_AMOUNT_RE
    if pattern.fullmatch(cleaned) is None:
        raise StatementParseError("bad amount", row_no)
    return Decimal(cleaned)


def parse_csv(content: str, *, date_format: str, delimiter: str = ",",
              decimal_point: str = ".") -> ParsedStatement:
    """Parse CSV statement content into the fixed statement shape."""
    reader = csv.reader(StringIO(content), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        header = []
    columns: dict[str, int] = {}
    for index, cell in enumerate(header):
        column = _HEADER_TO_COLUMN.get(cell.strip().casefold())
        if column is not None and column not in columns:
            columns[column] = index
    if "date" not in columns:
        raise StatementParseError("missing column: date")
    use_amount = "amount" in columns
    if not use_amount and ("deposit" not in columns or "withdrawal" not in columns):
        raise StatementParseError("missing column: amount")
    lines: list[ParsedLine] = []
    amounts: list[Decimal] = []
    for row in reader:
        row_no = reader.line_num
        if all(not cell.strip() for cell in row):
            continue
        try:
            day = datetime.strptime(_cell(row, columns["date"]).strip(), date_format).date()
        except ValueError:
            raise StatementParseError("bad date", row_no) from None
        if use_amount:
            raw = _cell(row, columns["amount"])
            if not raw.strip():
                raise StatementParseError("no amount", row_no)
            amount = _parse_decimal(raw, decimal_point, row_no, signed=True)
        else:
            deposit_raw = _cell(row, columns["deposit"])
            withdrawal_raw = _cell(row, columns["withdrawal"])
            if not deposit_raw.strip() and not withdrawal_raw.strip():
                raise StatementParseError("no amount", row_no)
            deposit = (_parse_decimal(deposit_raw, decimal_point, row_no, signed=False)
                       if deposit_raw.strip() else Decimal(0))
            withdrawal = (_parse_decimal(withdrawal_raw, decimal_point, row_no, signed=False)
                          if withdrawal_raw.strip() else Decimal(0))
            amount = deposit - withdrawal
        description_index = columns.get("description")
        description = _cell(row, description_index).strip() if description_index is not None else ""
        lines.append(ParsedLine(
            number=_optional(row, columns.get("number")),
            date=day.isoformat(),
            amount=f"{amount:f}",
            description=description,
            reference=_optional(row, columns.get("reference")),
            info={},
        ))
        amounts.append(amount)
    if not lines:
        raise StatementParseError("no lines")
    dates = [line.date for line in lines]
    return ParsedStatement(
        format="csv",
        lines=tuple(lines),
        total=f"{sum(amounts, Decimal(0)):f}",
        count=len(lines),
        first_date=min(dates),
        last_date=max(dates),
        end_date=None,
        start_balance=None,
        end_balance=None,
    )


def parse_ofx(content: str, *, format: str = "ofx") -> ParsedStatement:
    """Parse OFX (or QBO) statement content into the fixed statement shape."""
    try:
        ofx = ofxparse.OfxParser.parse(BytesIO(content.encode("utf-8")))
    except Exception:
        raise StatementParseError("no lines") from None
    accounts = ofx.accounts
    if len(accounts) > 1:
        raise StatementParseError("more than one account")
    if not accounts:
        raise StatementParseError("no lines")
    statement = accounts[0].statement
    if not isinstance(statement, ofxparse.Statement):
        raise StatementParseError("no lines")
    if not statement.transactions:
        raise StatementParseError("no lines")
    lines: list[ParsedLine] = []
    amounts: list[Decimal] = []
    for transaction in statement.transactions:
        if transaction.date is None:
            raise StatementParseError("bad date")
        if transaction.amount is None:
            raise StatementParseError("no amount")
        amount = (transaction.amount if isinstance(transaction.amount, Decimal)
                  else Decimal(transaction.amount))
        info: dict = {}
        for name in ("checknum", "mcc", "sic", "type"):
            value = getattr(transaction, name, None)
            if value:
                info["ofx_" + name] = value
        lines.append(ParsedLine(
            number=transaction.id or None,
            date=transaction.date.date().isoformat(),
            amount=f"{amount:f}",
            description="|".join(
                part for part in (transaction.payee, transaction.memo) if part),
            reference=transaction.checknum or None,
            info=info,
        ))
        amounts.append(amount)
    try:
        total = sum(amounts, Decimal(0))
    except ArithmeticError:  # an sNaN, or a figure past the decimal context (1E+9999999)
        raise StatementParseError("bad amount") from None
    end_date = statement.end_date
    end_date_text = (end_date.date().isoformat()
                     if isinstance(end_date, datetime) else None)
    balance = getattr(statement, "balance", None)
    if balance is not None and not isinstance(balance, Decimal):
        balance = Decimal(balance)
    if (isinstance(end_date, datetime) and balance is not None
            and getattr(statement, "balance_date", None) == end_date):
        try:
            start_balance: str | None = f"{balance - total:f}"
        except ArithmeticError:
            raise StatementParseError("bad amount") from None
        end_balance: str | None = f"{balance:f}"
    else:
        start_balance = end_balance = None
    dates = [line.date for line in lines]
    return ParsedStatement(
        format=format,
        lines=tuple(lines),
        total=f"{total:f}",
        count=len(lines),
        first_date=min(dates),
        last_date=max(dates),
        end_date=end_date_text,
        start_balance=start_balance,
        end_balance=end_balance,
    )
