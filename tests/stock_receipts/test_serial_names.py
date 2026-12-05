"""Serial range names from the first: one added to its last run of digits, keeping
its width. No books; the rule alone."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import goods_received as g


@pytest.mark.parametrize("first,count,want", [
    ("P-101", 3, ("P-101", "P-102", "P-103")),
    ("P-101", 1, ("P-101",)),
    ("A-0099", 3, ("A-0099", "A-0100", "A-0101")),
    ("A-9999", 2, ("A-9999", "A-10000")),
    ("SN7", 2, ("SN7", "SN8")),
    ("BAV023B00001S00001", 2, ("BAV023B00001S00001", "BAV023B00001S00002")),
    ("7", 3, ("7", "8", "9")),
])
def test_names_keep_the_last_run_width(first, count, want):
    assert g._serial_names(first, count, "lines.0.first_serial") == want


def test_first_without_digits_is_refused():
    with pytest.raises(Refusal) as exc:
        g._serial_names("PUMP", 3, "lines.0.first_serial")
    assert exc.value.code == "serial_range_bad"
    assert exc.value.data["field"] == "lines.0.first_serial"


def test_value_shares_add_to_the_value():
    from decimal import Decimal
    assert g._value_shares(Decimal("540.00"), 3, "USD") == [Decimal("180.00")] * 3
    shares = g._value_shares(Decimal("100.00"), 3, "USD")
    assert sum(shares, Decimal(0)) == Decimal("100.00")
    assert shares == [Decimal("33.33"), Decimal("33.34"), Decimal("33.33")]


def test_grouped_quantity_reads_with_separators():
    from decimal import Decimal
    assert g._grouped(Decimal("10000")) == "10,000"
    assert g._grouped(Decimal("10")) == "10"
    assert g._grouped(Decimal("10.5")) == "10.5"
