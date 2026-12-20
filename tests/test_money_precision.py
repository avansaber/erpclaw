"""Exact money helpers at extreme sizes. Pure checks, no books."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, localcontext

import pytest
from pydantic import ValidationError

from erpclaw_core.contracts import Money
from erpclaw_core.money import books_amount, canonical, quantize

HUGE = "1" + "0" * 40


def test_quantize_holds_a_huge_value_exactly():
    assert quantize(Decimal(HUGE), "USD") == Decimal(HUGE + ".00")
    assert canonical(Decimal(HUGE), "USD") == HUGE + ".00"


def test_books_amount_is_exact_for_large_operands():
    amount, rate = Decimal("999999999999999.99"), Decimal("9999.99999999")
    with localcontext() as ctx:
        ctx.prec = 80
        expected = (amount * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    assert books_amount(str(amount), str(rate), "USD") == expected


def test_money_model_refuses_extra_places_at_any_size():
    with pytest.raises(ValidationError):
        Money.model_validate({"value": HUGE + ".005", "currency": "USD"})


def test_money_model_holds_a_huge_amount_at_scale():
    money = Money.model_validate({"value": HUGE + ".00", "currency": "USD"})
    assert money.model_dump(mode="json")["value"] == HUGE + ".00"
