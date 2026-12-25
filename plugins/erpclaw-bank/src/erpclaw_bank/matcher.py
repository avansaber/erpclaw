"""The pairing of equal amounts for the rule of a bank statement.

`pair_one_amount` is the pairing that `outstanding.py` uses: the most pairs,
then the fewest days. No database, no card.
"""
from __future__ import annotations

from datetime import date
from typing import Hashable, Sequence

UNDONE_COST = 5  # a books line that was undone, or that undoes one, costs this much more than one day apart


def pair_one_amount(
    lines: Sequence[tuple[Hashable, date]],
    books: Sequence[tuple[Hashable, date, int]],
    back: int,
    on: int,
) -> list[tuple[Hashable, Hashable]]:
    """Pair bank lines and books lines that all hold one amount.

    `lines` are (bank line id, day) and `books` are (books ref, day, cost), both
    in day order; cost is 0 for a standing books line and `UNDONE_COST` for a
    line of an undone pair. A pair may hold a books line up to `back` days
    before the bank line and up to `on` days after it. The answer has the
    most pairs; among those, the fewest days apart in total (ten for each
    day, plus the cost), so on the same day a standing line goes before an
    undone one. The order of the input breaks the last ties. Pairs never
    cross: an earlier bank line takes an earlier books line.
    """
    n, m = len(lines), len(books)
    best = [[(0, 0)] * (m + 1) for _ in range(n + 1)]
    how: list[list[str | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            score, step = best[i - 1][j], "line"
            if best[i][j - 1] > score:
                score, step = best[i][j - 1], "books"
            apart = (lines[i - 1][1] - books[j - 1][1]).days  # above 0: the books line is older
            if -on <= apart <= back:
                prev = best[i - 1][j - 1]
                paired = (prev[0] + 1, prev[1] - (abs(apart) * 10 + books[j - 1][2]))
                if paired > score:
                    score, step = paired, "pair"
            best[i][j], how[i][j] = score, step
    out: list[tuple[Hashable, Hashable]] = []
    i, j = n, m
    while i and j:
        step = how[i][j]
        if step == "pair":
            out.append((lines[i - 1][0], books[j - 1][0]))
            i, j = i - 1, j - 1
        elif step == "line":
            i -= 1
        else:
            j -= 1
    return out
