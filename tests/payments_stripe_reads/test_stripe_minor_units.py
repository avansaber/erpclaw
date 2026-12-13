"""Stripe's minor units by Stripe's own rules, both ways: the conversion the pay link sends with and the one the reads
take Stripe's amounts with. Neither rounds; what one side cannot carry is refused with words."""

from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal
from erpclaw_payments import stripe_links, stripe_reads

TO_STRIPE = stripe_links.minor_from_amount
FROM_STRIPE = stripe_reads.amount_from_minor


@pytest.mark.parametrize("amount, currency, minor, books", [
    (Decimal("1200"), "TWD", 120000, "1200"),  # two-decimal charges; the books keep TWD in whole units
    (Decimal("5"), "ISK", 500, "5"),  # written as a two-decimal value whose decimal part is always 00
    (Decimal("5"), "UGX", 500, "5"),  # the same, though the page's zero-decimal list names UGX too
    (Decimal("500"), "JPY", 500, "500"),  # zero-decimal
    (Decimal("10"), "MGA", 10, "10.00"),  # zero-decimal at Stripe; the books keep two places
    (Decimal("1200"), "KES", 120000, "1200.00"),  # the page's default, though the page does not name KES
    (Decimal("88.50"), "CNY", 8850, "88.50"),  # the same
    (Decimal("10.45"), "HUF", 1045, "10.45"),  # two-decimal charges
    (Decimal("200.00"), "usd", 20000, "200.00"),
    (200, "USD", 20000, "200.00"),
])
def test_an_amount_goes_to_stripe_and_comes_back_the_same(amount, currency, minor, books):
    assert TO_STRIPE(amount, currency) == minor
    back = FROM_STRIPE(minor, currency.lower(), allow_negative=False, require_positive=True)
    assert str(back) == books


@pytest.mark.parametrize("amount, currency, words", [
    (Decimal("101.500"), "KWD", "Stripe's page of currencies gives no rule for KWD amounts (these books keep it to "
                                "3 decimal places), so Stripe cannot be asked for an amount in KWD."),
    (Decimal("10.000"), "BHD", "Stripe's page of currencies gives no rule for BHD amounts (these books keep it to "
                               "3 decimal places), so Stripe cannot be asked for an amount in BHD."),
    (Decimal("1.0000"), "CLF", "Stripe's page of currencies gives no rule for CLF amounts (these books keep it to "
                               "4 decimal places), so Stripe cannot be asked for an amount in CLF."),
    (Decimal("10"), "BYR", "Stripe's page of currencies gives no rule for BYR amounts (these books keep it in whole "
                           "units), so Stripe cannot be asked for an amount in BYR."),
    (Decimal("10.00"), "XXN", "Stripe's page of currencies gives no rule for XXN amounts (these books do not keep "
                              "it), so Stripe cannot be asked for an amount in XXN."),
    (Decimal("5.5"), "ISK", "Stripe takes ISK in whole units only, so it cannot take 5.5 ISK."),
    (Decimal("10.50"), "MGA", "Stripe takes MGA in whole units only, so it cannot take 10.50 MGA."),
    (Decimal("5.50"), "UGX", "Stripe takes UGX in whole units only, so it cannot take 5.50 UGX."),
    (Decimal("1.5"), "JPY", "Stripe takes JPY in whole units only, so it cannot take 1.5 JPY."),
    (Decimal("10.001"), "USD", "Stripe takes USD to 2 decimal places, so it cannot take 10.001 USD."),
])
def test_stripe_is_never_asked_for_what_it_cannot_carry(amount, currency, words):
    with pytest.raises(Refusal) as got:
        TO_STRIPE(amount, currency)
    assert (got.value.code, got.value.message) == ("provider_cannot_take", words)


def test_no_amount_to_charge_is_a_mistake_of_the_caller():
    for amount, currency in ((Decimal("-1.00"), "USD"), ("ten", "USD"), (Decimal("1.00"), None)):
        with pytest.raises(ValueError):
            TO_STRIPE(amount, currency)


@pytest.mark.parametrize("minor, currency, words", [
    (101500, "kwd", "Stripe gave an amount in KWD, but Stripe's page of currencies gives no rule for KWD amounts "
                    "(these books keep it to 3 decimal places); nothing was changed."),
    (100, "uyi", "Stripe gave an amount in UYI, but Stripe's page of currencies gives no rule for UYI amounts "
                 "(these books keep it to 4 decimal places); nothing was changed."),
    (550, "isk", "Stripe gave 5.50 ISK, but Stripe carries ISK in whole units only; nothing was changed."),
    (50050, "ugx", "Stripe gave 500.50 UGX, but Stripe carries UGX in whole units only; nothing was changed."),
    (5080, "twd", "Stripe gave 50.80 TWD, but these books keep TWD in whole units; nothing was changed."),
])
def test_a_stripe_amount_is_never_guessed(minor, currency, words):
    with pytest.raises(Refusal) as got:
        FROM_STRIPE(minor, currency, allow_negative=False, require_positive=False)
    assert (got.value.code, got.value.message) == ("provider_answer_bad", words)


def test_signs_zero_and_values_that_are_no_amount():
    assert FROM_STRIPE(-120000, "twd", allow_negative=True, require_positive=False) == Decimal("-1200")
    assert str(FROM_STRIPE(0, "usd", allow_negative=False, require_positive=False)) == "0.00"
    bad = [
        (20.5, "usd", {"allow_negative": False, "require_positive": True}),
        (Decimal("20.5"), "usd", {"allow_negative": False, "require_positive": True}),
        (True, "usd", {"allow_negative": False, "require_positive": True}),
        (-5, "usd", {"allow_negative": False, "require_positive": False}),
        (0, "usd", {"allow_negative": False, "require_positive": True}),
        (500, None, {"allow_negative": False, "require_positive": True}),
    ]
    for minor, currency, kw in bad:
        with pytest.raises(Refusal) as got:
            FROM_STRIPE(minor, currency, **kw)
        assert got.value.code == "provider_answer_bad"
