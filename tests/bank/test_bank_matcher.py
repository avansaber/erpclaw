"""Pure matcher tests. No books needed, exact strings."""

from __future__ import annotations

import pytest

from erpclaw_bank.matcher import (
    BooksLine,
    ExplicitMatchError,
    MatchResult,
    OverAllocatedError,
    Proposal,
    StatementLine,
    books_total,
    difference,
    propose_matches,
    statement_total,
)


def _stmt(line_no: int, dt: str, amount: str, desc: str = "x") -> StatementLine:
    return StatementLine(
        line_no=line_no, date=dt, amount=amount, reference=None, description=desc
    )


def _books(
    ref: str, dt: str, amount: str, allocated: str = "0.00", line_no: int = 1
) -> BooksLine:
    return BooksLine(
        ref=ref,
        date=dt,
        amount=amount,
        posting_id=f"p-{ref}",
        line_no=line_no,
        allocated=allocated,
    )


def test_worked_example() -> None:
    stmts = [
        _stmt(1, "2026-01-05", "270.00", "Bright Dental payment"),
        _stmt(2, "2026-01-12", "-250.00", "City Power"),
        _stmt(3, "2026-01-31", "-12.00", "Monthly fee"),
    ]
    books = [
        _books("9.1", "2026-01-05", "270.00"),
        _books("11.2", "2026-01-12", "-250.00", line_no=2),
    ]
    result = propose_matches(stmts, books)
    assert result.proposals == (
        Proposal(line_no=1, ref="9.1", allocate="270.00", cleared=True),
        Proposal(line_no=2, ref="11.2", allocate="-250.00", cleared=True),
    )
    assert result.remainders == {1: "0.00", 2: "0.00", 3: "-12.00"}
    assert books_total(books) == "20.00"
    assert statement_total(stmts) == "8.00"
    assert difference("5000.00", "20.00", "5008.00") == "-12.00"


def test_window_three_matches_four_does_not() -> None:
    stmts = [_stmt(1, "2026-01-10", "100.00")]
    within = propose_matches(stmts, [_books("1.1", "2026-01-07", "100.00")])
    assert within.proposals == (
        Proposal(line_no=1, ref="1.1", allocate="100.00", cleared=True),
    )
    assert within.remainders == {1: "0.00"}

    outside = propose_matches(stmts, [_books("2.1", "2026-01-06", "100.00")])
    assert outside.proposals == ()
    assert outside.remainders == {1: "100.00"}


def test_oldest_first() -> None:
    stmts = [_stmt(1, "2026-01-10", "100.00")]
    books = [
        _books("10.1", "2026-01-09", "100.00"),
        _books("9.1", "2026-01-08", "100.00"),
    ]
    result = propose_matches(stmts, books)
    assert len(result.proposals) == 1
    assert result.proposals[0].ref == "9.1"
    assert result.proposals[0].allocate == "100.00"
    assert result.proposals[0].cleared is True
    assert result.remainders == {1: "0.00"}


def test_partial_one_books_two_statements() -> None:
    stmts = [
        _stmt(1, "2026-01-10", "400.00"),
        _stmt(2, "2026-01-10", "600.00"),
    ]
    books = [_books("5.1", "2026-01-10", "1000.00")]
    result = propose_matches(stmts, books)
    assert result.proposals == (
        Proposal(line_no=1, ref="5.1", allocate="400.00", cleared=False),
        Proposal(line_no=2, ref="5.1", allocate="600.00", cleared=True),
    )
    assert result.remainders == {1: "0.00", 2: "0.00"}


def test_split_one_statement_two_books() -> None:
    stmts = [_stmt(1, "2026-01-10", "1000.00")]
    books = [
        _books("5.1", "2026-01-10", "400.00"),
        _books("6.1", "2026-01-10", "600.00"),
    ]
    result = propose_matches(stmts, books)
    assert len(result.proposals) == 2
    assert result.proposals[0] == Proposal(
        line_no=1, ref="5.1", allocate="400.00", cleared=True
    )
    assert result.proposals[1] == Proposal(
        line_no=1, ref="6.1", allocate="600.00", cleared=True
    )
    assert result.remainders == {1: "0.00"}


def test_equal_amounts_clear_in_either_scale() -> None:
    first = propose_matches(
        [_stmt(1, "2026-01-10", "3460.52")],
        [_books("7.1", "2026-01-10", "3460.52")],
    )
    assert first.proposals == (
        Proposal(line_no=1, ref="7.1", allocate="3460.52", cleared=True),
    )
    assert first.remainders == {1: "0.00"}

    second = propose_matches(
        [_stmt(1, "2026-01-10", "1250")],
        [_books("8.1", "2026-01-10", "1250")],
    )
    assert second.proposals == (
        Proposal(line_no=1, ref="8.1", allocate="1250", cleared=True),
    )
    assert second.remainders == {1: "0"}

    mixed = propose_matches(
        [_stmt(1, "2026-01-10", "1250")],
        [_books("8.2", "2026-01-10", "1250.00")],
    )
    assert len(mixed.proposals) == 1
    assert mixed.proposals[0].cleared is True


def test_explicit_bypasses_window_but_checks_amount() -> None:
    stmts = [_stmt(1, "2026-01-01", "100.00")]
    books = [_books("1.1", "2026-01-11", "100.00")]

    auto = propose_matches(stmts, books)
    assert auto.proposals == ()
    assert auto.remainders == {1: "100.00"}

    forced = propose_matches(stmts, books, explicit=((1, "1.1"),))
    assert forced.proposals == (
        Proposal(line_no=1, ref="1.1", allocate="100.00", cleared=True),
    )
    assert forced.remainders == {1: "0.00"}

    with pytest.raises(ExplicitMatchError):
        propose_matches(
            [_stmt(1, "2026-01-01", "100.00")],
            [_books("1.1", "2026-01-01", "200.00")],
            explicit=((1, "1.1"),),
        )

    with pytest.raises(ExplicitMatchError):
        propose_matches(
            [_stmt(1, "2026-01-01", "100.00")],
            [_books("1.1", "2026-01-01", "100.00")],
            explicit=((2, "1.1"),),
        )


def test_over_allocated_input_raises() -> None:
    with pytest.raises(OverAllocatedError):
        propose_matches(
            [_stmt(1, "2026-01-10", "1000.00")],
            [_books("5.1", "2026-01-10", "1000.00", allocated="1200.00")],
        )


def test_result_shape() -> None:
    result = propose_matches(
        [_stmt(2, "2026-01-10", "50.00"), _stmt(1, "2026-01-09", "50.00")],
        [_books("1.1", "2026-01-09", "50.00")],
    )
    assert isinstance(result, MatchResult)
    assert isinstance(result.proposals, tuple)
    # statement lines run in line_no order: line 1 takes the only candidate
    assert [p.line_no for p in result.proposals] == [1]
    assert set(result.remainders) == {1, 2}
