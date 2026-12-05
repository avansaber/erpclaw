"""Serial ranges and value splits, without books: the last run of digits counts on with its width kept, a
first serial with no digits is refused, and one value splits over the units adding up exactly."""
import pytest

from erpclaw_core.common import Refusal

from erpclaw_stock import serials as s


def test_range_counts_from_the_last_run_of_digits():
    assert s.series("P-101", 3) == ["P-101", "P-102", "P-103"]


def test_range_keeps_the_width_across_tens_and_hundreds():
    assert s.series("A-0099", 3) == ["A-0099", "A-0100", "A-0101"]
    assert s.series("S-9", 3) == ["S-9", "S-10", "S-11"]


def test_range_keeps_a_suffix_after_the_digits():
    assert s.series("BAV023B00001S00001", 2) == ["BAV023B00001S00001", "BAV023B00001S00002"]


def test_range_grows_past_a_full_run():
    assert s.series("P-9999", 2) == ["P-9999", "P-10000"]


def test_first_serial_with_no_digits_is_refused():
    with pytest.raises(Refusal) as caught:
        s.series("PUMP", 2)
    assert caught.value.code == "serial_range_bad"
    assert caught.value.data["serial"] == "PUMP"


def test_numbers_compare_trimmed_without_case():
    assert s.normalize("  p-101 ") == s.normalize("P-101")


def test_value_split_adds_up_exactly():
    from decimal import Decimal

    assert s.shares(Decimal("540.00"), 3, "USD") == [Decimal("180.00")] * 3
    assert sum(s.shares(Decimal("10.00"), 3, "USD"), Decimal(0)) == Decimal("10.00")
    assert sum(s.shares(Decimal("100"), 3, "JPY"), Decimal(0)) == Decimal(100)
    assert sum(s.shares(Decimal("1.000"), 3, "KWD"), Decimal(0)) == Decimal("1.000")


def test_card_rows_carry_the_numbers():
    assert s.issue_row("P-102", "each") == {"label": "Serial P-102", "value": "1 each, serial P-102",
                                           "figures": [{"text": "1", "kind": "quantity"}]}
    assert s.range_row(["P-101", "P-102", "P-103"], "each") == {
        "label": "Serials", "value": "3 each: P-101 to P-103", "figures": [{"text": "3", "kind": "quantity"}]}
    assert s.range_row(["P-101"], "each") == {"label": "Serials", "value": "1 each, serial P-101",
                                             "figures": [{"text": "1", "kind": "quantity"}]}
