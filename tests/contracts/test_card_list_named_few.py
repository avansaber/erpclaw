"""A card line or warning that lists records of the books names five, then says how many more."""
from __future__ import annotations

from erpclaw_core.contracts import Shown


def test_up_to_five_records_are_all_named():
    sh = Shown("USD")
    assert sh.listed([]) == ""
    assert sh.listed(["A"]) == "A"
    assert sh.listed(["A", "B", "C", "D", "E"]) == "A, B, C, D, E"


def test_more_than_five_name_five_then_count_the_rest():
    sh = Shown("USD")
    assert sh.listed([f"R{n}" for n in range(6)]) == "R0, R1, R2, R3, R4 and 1 more"
    assert sh.listed([f"R{n}" for n in range(17)]) == "R0, R1, R2, R3, R4 and 12 more"


def test_the_words_of_a_record_are_made_for_the_named_ones_only():
    sh = Shown("USD")
    seen: list[int] = []

    def words(n: int) -> str:
        seen.append(n)
        return f"No. {n} ({sh.amount(n)} USD)"

    said = sh.listed(range(1, 9), words)
    assert seen == [1, 2, 3, 4, 5]
    assert said == "No. 1 (1.00 USD), No. 2 (2.00 USD), No. 3 (3.00 USD), No. 4 (4.00 USD), No. 5 (5.00 USD) and 3 more"
    assert len(sh._pending) == 5  # the figures not yet attached to a string


def test_a_card_that_lists_a_thousand_records_stays_inside_the_bounds():
    from erpclaw_core.contracts import check_card_bounds

    sh = Shown("USD")
    sh.title("A card")
    sh.warning("The books hold " + sh.listed(f"Receipt {n:05d} (1,000.00 USD)" for n in range(1000)) + ".")
    check_card_bounds(sh.card().as_dict())
