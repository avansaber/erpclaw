"""The pairing of one amount: the most pairs, then the fewest days; a standing line before an undone one."""
from __future__ import annotations

from datetime import date

from erpclaw_bank.matcher import UNDONE_COST, pair_one_amount


def d(day: int) -> date:
    return date(2026, 10, day)


def test_the_most_pairs_go_before_the_nearest_day():
    # line 1 of the 5th could take the books line of the 5th; then line 2 of the 8th would find none
    lines = [("a", d(5)), ("b", d(8))]
    books = [("x", d(4), 0), ("y", d(5), 0)]
    assert sorted(pair_one_amount(lines, books, 3, 3)) == [("a", "x"), ("b", "y")]


def test_among_the_most_pairs_the_fewest_days_apart():
    lines = [("a", d(10))]
    books = [("x", d(7), 0), ("y", d(9), 0), ("z", d(12), 0)]
    assert pair_one_amount(lines, books, 3, 3) == [("a", "y")]


def test_on_the_same_day_a_standing_line_goes_before_an_undone_one():
    lines = [("a", d(10))]
    books = [("undone", d(10), UNDONE_COST), ("standing", d(10), 0)]
    assert pair_one_amount(lines, books, 3, 3) == [("a", "standing")]


def test_a_books_line_out_of_the_window_is_not_paired():
    lines = [("a", d(10))]
    assert pair_one_amount(lines, [("x", d(6), 0)], 3, 3) == []
    assert pair_one_amount(lines, [("x", d(14), 0)], 3, 3) == []
    assert pair_one_amount(lines, [("x", d(14), 0)], 60, 31) == [("a", "x")]
