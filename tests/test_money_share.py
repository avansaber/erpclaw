"""The cumulative share of an amount split over rows in order."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core.money import MoneyError, share_of


def test_share_of():
    assert share_of("10.00", 1, 3, "0.00", "USD") == Decimal("3.33")
    assert share_of("10.00", 2, 3, "3.33", "USD") == Decimal("3.34")
    assert share_of("10.00", 3, 3, "6.67", "USD") == Decimal("3.33")
    assert Decimal("3.33") + Decimal("3.34") + Decimal("3.33") == Decimal("10.00")
    assert share_of("10", 1, 3, "0", "JPY") == Decimal("3")
    assert share_of(Decimal("60.00"), Decimal(2), Decimal(10), Decimal("0.00"), "USD") == Decimal("12.00")
    with pytest.raises(MoneyError):
        share_of("10.00", 1, 0, "0.00", "USD")
    with pytest.raises(MoneyError):
        share_of(10.0, 1, 3, "0.00", "USD")
