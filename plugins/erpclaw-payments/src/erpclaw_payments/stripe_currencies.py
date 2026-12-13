"""Stripe's minor units: Stripe's own rule for each currency, never the books' places.

Stripe takes and gives every amount as a whole number of the currency's minor unit, by its own rule, which differs
from the books' places for some currencies: Stripe charges TWD in two decimals, and ISK and UGX are written as
two-decimal values, where the books keep all three in whole units; Stripe takes MGA in whole units, where the books
keep two places. Both conversions below go through the one rule table here, and neither ever rounds: an amount the
other side cannot carry is refused with words.
"""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import money
from erpclaw_core.common import Refusal

from .findings import answer_bad

# The rule table. Its source is Stripe's page of currencies, https://docs.stripe.com/currencies, as saved on
# 12 Dec 2026: its zero-decimal list and its special cases; "Currencies are two-decimal currencies unless otherwise
# specified." `rule` below applies it in this order, and the first step that names a currency decides:
#
# 1. ZERO_DECIMAL, the page's zero-decimal list: "the charge and the amount are the same, without requiring
#    multiplication" (500 JPY is 500); whole units only. The page's list names UGX too; its special case (step 2)
#    wins, so UGX is left out here. The books keep MGA at two places, Stripe in whole units.
ZERO_DECIMAL = frozenset("BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF VND VUV XAF XOF XPF".split())
# 2. WHOLE_IN_TWO_DECIMALS, the special cases ISK and UGX: zero-decimal currencies written as two-decimal values
#    "where the decimal amount is always 00" (5 ISK is 500); "You can't charge fractions" of either.
WHOLE_IN_TWO_DECIMALS = frozenset(("ISK", "UGX"))
# 3. TWO_DECIMAL_CHARGES, the special cases HUF and TWD: "you can charge two-decimal amounts" (1200 TWD is
#    120000). Stripe treats both as zero-decimal for payouts (a payout one creates must be a multiple of 100 in
#    minor units); that matters only if a payout is ever created, which no path of ERPClaw does (the reads only read
#    Stripe's payouts), so that rule is not here.
TWO_DECIMAL_CHARGES = frozenset(("HUF", "TWD"))
# 4. Every other currency the books keep at two places: two decimals, the page's default, whether or not the page
#    names it.
DEFAULT_PLACES = 2
# 5. Any other currency: the books keep it at three places (BHD, IQD, JOD, KWD, LYD, OMR, TND), or at none or four
#    without a step above (BYR, CLF, UYI, UYW), or not at all. The page gives no rule for it, so it is refused both
#    ways with words, never guessed.

CANNOT_TAKE = "provider_cannot_take"


def rule(currency: str) -> tuple[int, bool] | None:
    """Stripe's rule for a currency code by the table above: (its decimal places at Stripe, whether it takes whole
    units only), or None when the page gives no rule for it."""
    code = currency.upper()
    if code in ZERO_DECIMAL:
        return 0, True
    if code in WHOLE_IN_TWO_DECIMALS:
        return 2, True
    if code in TWO_DECIMAL_CHARGES:
        return 2, False
    if money.MINOR_UNITS.get(code) == DEFAULT_PLACES:
        return DEFAULT_PLACES, False
    return None


def _places_words(places: int) -> str:
    return "in whole units" if places == 0 else f"to {places} decimal places"


def _no_rule(code: str) -> str:
    """Why the page gives no rule for a currency, in the owner's words."""
    books = money.MINOR_UNITS.get(code)
    kept = "these books do not keep it" if books is None else f"these books keep it {_places_words(books)}"
    return f"Stripe's page of currencies gives no rule for {code} amounts ({kept})"


def minor_from_amount(amount, currency: str) -> int:
    """A books amount in Stripe's minor units of its currency: 56.00 USD is 5600, 1200 TWD is 120000, 5 ISK is 500,
    500 JPY is 500, 10 MGA is 10. Refuses with words a currency the page gives no rule for (KWD), and an amount Stripe
    cannot carry (10.50 MGA, a fraction of a zero-decimal currency); never rounds."""
    if not isinstance(currency, str):
        raise ValueError(f"unknown currency {currency!r}")
    code = currency.upper()
    found = rule(code)
    if found is None:
        raise Refusal(f"{_no_rule(code)}, so Stripe cannot be asked for an amount in {code}.", CANNOT_TAKE)
    places, whole_only = found
    try:
        value = money.to_decimal(amount)
    except money.MoneyError as exc:
        raise ValueError(str(exc)) from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"not an amount to charge: {value}")
    step = Decimal(1) if whole_only else Decimal(1).scaleb(-places)
    if value % step != 0:
        words = "in whole units only" if whole_only else _places_words(places)
        raise Refusal(f"Stripe takes {code} {words}, so it cannot take {value:,f} {code}.", CANNOT_TAKE)
    return int(value.scaleb(places))


def gave(text: str) -> Refusal:
    """The refusal of a Stripe answer whose amount cannot be taken as it is: nothing of the read is kept. Its `why`
    is the reason alone, for the words of the object the check holds."""
    return Refusal(f"{text}; nothing was changed.", "provider_answer_bad", why=text)


def amount_from_minor(minor, currency: str, *, allow_negative: bool, require_positive: bool) -> Decimal:
    """Stripe's minor units as an amount at the books' places of its currency, never from a float: 5600 USD is
    56.00, 120000 TWD is 1200, 500 ISK is 5, 500 JPY is 500, 10 MGA is 10.00. Refuses with words a currency the page
    gives no rule for (KWD), a value Stripe's own rule does not allow (550 ISK), and an amount the books cannot hold
    at their places (5080 TWD is 50.80, while the books keep TWD in whole units); never rounds."""
    if not isinstance(currency, str):
        raise answer_bad()
    code = currency.upper()
    found = rule(code)
    if found is None:
        raise gave(f"Stripe gave an amount in {code}, but {_no_rule(code)}")
    places, whole_only = found
    if isinstance(minor, (bool, float)):
        raise answer_bad()
    try:
        whole = money.to_decimal(minor)
    except money.MoneyError:
        raise answer_bad() from None
    if not whole.is_finite() or whole != whole.to_integral_value():
        raise answer_bad()
    if whole < 0 and not allow_negative:
        raise answer_bad()
    major = whole.scaleb(-places)
    shown = format(major, "f")
    if whole_only and major != major.to_integral_value():
        raise gave(f"Stripe gave {shown} {code}, but Stripe carries {code} in whole units only")
    books = money.MINOR_UNITS[code]
    if major.scaleb(books) != major.scaleb(books).to_integral_value():
        raise gave(f"Stripe gave {shown} {code}, but these books keep {code} {_places_words(books)}")
    try:
        out = money.to_amount(major, code, allow_negative=allow_negative)
    except money.MoneyError:
        raise answer_bad() from None
    if require_positive and out <= 0:
        raise answer_bad()
    return out
