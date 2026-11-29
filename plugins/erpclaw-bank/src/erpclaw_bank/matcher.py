"""Pure match engine for bank reconciliation.

Takes statement lines and books lines as plain rows and returns match
proposals with exact allocations. No database, no card. All arithmetic is
exact Decimal; outputs are format(d, "f"), never re-rounded.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class StatementLine:
    line_no: int
    date: str  # YYYY-MM-DD
    amount: str  # signed exact decimal text
    reference: str | None
    description: str
    allocated: str = "0.00"  # already linked by kept links, same sign as amount


@dataclass(frozen=True)
class BooksLine:
    ref: str  # "{posting_seq}.{line_no}", e.g. "12.1"
    date: str
    amount: str  # signed: debit positive, credit negative
    posting_id: str
    line_no: int
    allocated: str = "0.00"  # already allocated, same sign as amount


@dataclass(frozen=True)
class Proposal:
    line_no: int
    ref: str
    allocate: str  # signed exact decimal text
    cleared: bool  # true when this books line is now fully covered


@dataclass(frozen=True)
class MatchResult:
    proposals: tuple[Proposal, ...]
    remainders: dict[int, str]  # every statement line_no -> uncovered rest


class ExplicitMatchError(ValueError):
    pass


class OverAllocatedError(ValueError):
    pass


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def propose_matches(
    statement_lines: list[StatementLine],
    books_lines: list[BooksLine],
    *,
    window_days: int = 3,
    explicit: tuple[tuple[int, str], ...] = (),
) -> MatchResult:
    stmt_by_no: dict[int, StatementLine] = {s.line_no: s for s in statement_lines}
    books_by_ref: dict[str, BooksLine] = {b.ref: b for b in books_lines}

    def _dec_zero_clean(value: str) -> Decimal:
        parsed = Decimal(value)
        return Decimal(0) if parsed == 0 else parsed

    stmt_amount: dict[int, Decimal] = {
        no: Decimal(s.amount) for no, s in stmt_by_no.items()
    }
    stmt_allocated: dict[int, Decimal] = {
        no: _dec_zero_clean(s.allocated) for no, s in stmt_by_no.items()
    }
    for no, total in stmt_allocated.items():
        if abs(total) > abs(stmt_amount[no]):
            raise OverAllocatedError(
                f"Statement line {no} over-allocated: linked beyond the line amount"
            )
    # What is left of each line once its kept links are taken off; the explicit
    # check compares this rest, and no allocation ever goes past it.
    stmt_open: dict[int, Decimal] = {
        no: stmt_amount[no] - stmt_allocated[no] for no in stmt_by_no
    }
    stmt_remainder: dict[int, Decimal] = dict(stmt_open)
    stmt_date: dict[int, date] = {
        no: _parse_date(s.date) for no, s in stmt_by_no.items()
    }

    books_amount: dict[str, Decimal] = {
        ref: Decimal(b.amount) for ref, b in books_by_ref.items()
    }

    books_allocated: dict[str, Decimal] = {
        ref: _dec_zero_clean(b.allocated) for ref, b in books_by_ref.items()
    }
    books_date: dict[str, date] = {
        ref: _parse_date(b.date) for ref, b in books_by_ref.items()
    }

    for ref, total in books_allocated.items():
        if abs(total) > abs(books_amount[ref]):
            raise OverAllocatedError(
                f"Books line {ref} over-allocated: allocated beyond the books amount"
            )

    proposals: list[Proposal] = []

    def _allocate(line_no: int, ref: str, allocation: Decimal) -> None:
        stmt_remainder[line_no] = stmt_remainder[line_no] - allocation
        books_allocated[ref] = books_allocated[ref] + allocation
        cleared = abs(books_allocated[ref]) == abs(books_amount[ref])
        proposals.append(
            Proposal(
                line_no=line_no,
                ref=ref,
                allocate=format(allocation, "f"),
                cleared=cleared,
            )
        )

    def _smaller(allocable: Decimal, remainder: Decimal) -> Decimal:
        if abs(allocable) <= abs(remainder):
            return allocable
        return remainder

    for line_no, ref in explicit:
        stmt = stmt_by_no.get(line_no)
        books = books_by_ref.get(ref)
        if stmt is None or books is None:
            raise ExplicitMatchError(
                f"Explicit match {line_no}->{ref}: line or ref not found"
            )
        if stmt_open[line_no] != books_amount[ref]:
            raise ExplicitMatchError(
                f"Explicit match {line_no}->{ref}: amounts differ"
            )
        allocable = books_amount[ref] - books_allocated[ref]
        remainder = stmt_remainder[line_no]
        if allocable == 0 or remainder == 0:
            continue
        if (allocable > 0) != (remainder > 0):
            continue
        _allocate(line_no, ref, _smaller(allocable, remainder))

    sorted_stmts = sorted(stmt_by_no.values(), key=lambda s: s.line_no)
    sorted_books = sorted(
        books_by_ref.values(), key=lambda b: (books_date[b.ref], b.ref)
    )

    for stmt in sorted_stmts:
        line_no = stmt.line_no
        if stmt_remainder[line_no] == 0:
            continue
        for books in sorted_books:
            ref = books.ref
            allocable = books_amount[ref] - books_allocated[ref]
            if allocable == 0:
                continue
            remainder = stmt_remainder[line_no]
            if remainder == 0:
                break
            if (allocable > 0) != (remainder > 0):
                continue
            if abs((stmt_date[line_no] - books_date[ref]).days) > window_days:
                continue
            _allocate(line_no, ref, _smaller(allocable, remainder))

    remainders = {
        no: format(stmt_remainder[no], "f") for no in stmt_by_no
    }
    return MatchResult(proposals=tuple(proposals), remainders=remainders)


def books_total(lines: list[BooksLine]) -> str:
    total = sum((Decimal(line.amount) for line in lines), start=Decimal(0))
    return format(total, "f")


def statement_total(lines: list[StatementLine]) -> str:
    total = sum((Decimal(line.amount) for line in lines), start=Decimal(0))
    return format(total, "f")


def difference(start: str, books: str, closing: str) -> str:
    result = Decimal(closing) - (Decimal(start) + Decimal(books))
    return format(result, "f")
