"""The matcher sees a statement line at what is left of it.

A statement line may already carry links (`allocated`, same sign as the amount). The
matcher starts from amount minus allocated, never allocates past that rest, and the
explicit-pair check compares that rest with the books amount. Pure, exact strings.
"""
from __future__ import annotations

import pytest

from erpclaw_bank.matcher import (
    BooksLine,
    ExplicitMatchError,
    OverAllocatedError,
    Proposal,
    StatementLine,
    propose_matches,
)


def _stmt(line_no: int, dt: str, amount: str, allocated: str = "0.00") -> StatementLine:
    return StatementLine(line_no=line_no, date=dt, amount=amount, reference=None,
                         description="x", allocated=allocated)


def _books(ref: str, dt: str, amount: str, allocated: str = "0.00") -> BooksLine:
    return BooksLine(ref=ref, date=dt, amount=amount, posting_id=f"p-{ref}", line_no=1,
                     allocated=allocated)


def test_partly_linked_line_takes_only_its_rest():
    result = propose_matches(
        [_stmt(1, "2026-01-31", "-60.00", allocated="-40.00")],
        [_books("5.1", "2026-01-30", "-40.00", allocated="-40.00"),
         _books("6.1", "2026-01-31", "-60.00")])
    assert result.proposals == (
        Proposal(line_no=1, ref="6.1", allocate="-20.00", cleared=False),)
    assert result.remainders == {1: "0.00"}


def test_fully_linked_line_takes_nothing():
    result = propose_matches(
        [_stmt(1, "2026-01-31", "-60.00", allocated="-60.00")],
        [_books("6.1", "2026-01-31", "-60.00")])
    assert result.proposals == ()
    assert result.remainders == {1: "0.00"}


def test_explicit_pair_compares_the_rest():
    stmts = [_stmt(1, "2026-01-31", "-60.00", allocated="-40.00")]
    books = [_books("6.1", "2026-01-31", "-60.00"), _books("7.1", "2026-01-31", "-20.00")]
    with pytest.raises(ExplicitMatchError):
        propose_matches(stmts, books, explicit=((1, "6.1"),))
    result = propose_matches(stmts, books, explicit=((1, "7.1"),))
    assert result.proposals == (
        Proposal(line_no=1, ref="7.1", allocate="-20.00", cleared=True),)
    assert result.remainders == {1: "0.00"}


def test_two_explicit_pairs_on_one_line_compare_the_same_rest():
    result = propose_matches(
        [_stmt(1, "2026-01-31", "-60.00", allocated="-40.00")],
        [_books("7.1", "2026-01-31", "-20.00"), _books("8.1", "2026-01-31", "-20.00")],
        explicit=((1, "7.1"), (1, "8.1")))
    assert result.proposals == (
        Proposal(line_no=1, ref="7.1", allocate="-20.00", cleared=True),)
    assert result.remainders == {1: "0.00"}


def test_statement_line_linked_past_its_amount_raises():
    with pytest.raises(OverAllocatedError):
        propose_matches([_stmt(1, "2026-01-31", "-60.00", allocated="-100.00")],
                        [_books("6.1", "2026-01-31", "-60.00")])
