"""Exact money and quantity handling. Floats are refused everywhere."""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

# Minor units (decimal places) per currency code, from ISO 4217 as its maintenance agency publishes it.
#
# List one (current currencies), published 2026-09-17: every entry whose minor units are a number. The 13
# entries it marks "N.A." (gold, silver, the bond-market units, SDR, the testing code XXX and the like) are not
# amounts of money and are left out. Two values here differ from list one and stay as books have always kept
# them, because changing a currency's places needs every app's scale checks rebuilt first: TWD 0 (list one: 2)
# and UYI 4 (list one: 0). Eight codes here came after the earlier seed (BOV, CHE, CHW, MXV, USN, VED, XAD, ZWG):
# books made before them keep scale checks that do not list them, so those books hold no row for them. A set of
# books can hold a currency only when it has the currency's row.
_LIST_ONE = {
    "AED": 2, "AFN": 2, "ALL": 2, "AMD": 2, "AOA": 2, "ARS": 2, "AUD": 2, "AWG": 2,
    "AZN": 2, "BAM": 2, "BBD": 2, "BDT": 2, "BHD": 3, "BIF": 0, "BMD": 2, "BND": 2,
    "BOB": 2, "BOV": 2, "BRL": 2, "BSD": 2, "BTN": 2, "BWP": 2, "BYN": 2, "BZD": 2,
    "CAD": 2, "CDF": 2, "CHE": 2, "CHF": 2, "CHW": 2, "CLF": 4, "CLP": 0, "CNY": 2,
    "COP": 2, "COU": 2, "CRC": 2, "CUP": 2, "CVE": 2, "CZK": 2, "DJF": 0, "DKK": 2,
    "DOP": 2, "DZD": 2, "EGP": 2, "ERN": 2, "ETB": 2, "EUR": 2, "FJD": 2, "FKP": 2,
    "GBP": 2, "GEL": 2, "GHS": 2, "GIP": 2, "GMD": 2, "GNF": 0, "GTQ": 2, "GYD": 2,
    "HKD": 2, "HNL": 2, "HTG": 2, "HUF": 2, "IDR": 2, "ILS": 2, "INR": 2, "IQD": 3,
    "IRR": 2, "ISK": 0, "JMD": 2, "JOD": 3, "JPY": 0, "KES": 2, "KGS": 2, "KHR": 2,
    "KMF": 0, "KPW": 2, "KRW": 0, "KWD": 3, "KYD": 2, "KZT": 2, "LAK": 2, "LBP": 2,
    "LKR": 2, "LRD": 2, "LSL": 2, "LYD": 3, "MAD": 2, "MDL": 2, "MGA": 2, "MKD": 2,
    "MMK": 2, "MNT": 2, "MOP": 2, "MRU": 2, "MUR": 2, "MVR": 2, "MWK": 2, "MXN": 2,
    "MXV": 2, "MYR": 2, "MZN": 2, "NAD": 2, "NGN": 2, "NIO": 2, "NOK": 2, "NPR": 2,
    "NZD": 2, "OMR": 3, "PAB": 2, "PEN": 2, "PGK": 2, "PHP": 2, "PKR": 2, "PLN": 2,
    "PYG": 0, "QAR": 2, "RON": 2, "RSD": 2, "RUB": 2, "RWF": 0, "SAR": 2, "SBD": 2,
    "SCR": 2, "SDG": 2, "SEK": 2, "SGD": 2, "SHP": 2, "SLE": 2, "SOS": 2, "SRD": 2,
    "SSP": 2, "STN": 2, "SVC": 2, "SYP": 2, "SZL": 2, "THB": 2, "TJS": 2, "TMT": 2,
    "TND": 3, "TOP": 2, "TRY": 2, "TTD": 2, "TWD": 0, "TZS": 2, "UAH": 2, "UGX": 0,
    "USD": 2, "USN": 2, "UYI": 4, "UYU": 2, "UYW": 4, "UZS": 2, "VED": 2, "VES": 2,
    "VND": 0, "VUV": 0, "WST": 2, "XAD": 2, "XAF": 0, "XCD": 2, "XCG": 2, "XOF": 0,
    "XPF": 0, "YER": 2, "ZAR": 2, "ZMW": 2, "ZWG": 2,
}

# List three (historic denominations), published 2026-01-01: withdrawn codes that books and their move-ins may
# still hold. List three records no minor units, so each keeps the places it had while it was current.
_LIST_THREE = {
    "ANG": 2, "BGN": 2, "BYR": 0, "CUC": 2, "HRK": 2, "LTL": 2, "LVL": 2, "MRO": 2,
    "SLL": 2, "STD": 2, "VEF": 2,
}

# Not ISO 4217 codes. Earlier books were seeded with them; new books are not. An upgrade removes each from books
# that never name it, and these places keep the books that do name it working. CNH (offshore renminbi) has the
# places of CNY; ZIG has the places of ZWG, ISO's code for Zimbabwe Gold.
_NOT_ISO = {"CNH": 2, "ZIG": 2}

MINOR_UNITS = {**_LIST_ONE, **_LIST_THREE, **_NOT_ISO}


class MoneyError(ValueError):
    pass


def to_decimal(value) -> Decimal:
    """Exact Decimal from str/int/Decimal. A float is a bug, never a value."""
    if isinstance(value, bool):
        raise MoneyError("a true/false value is not an amount")
    if isinstance(value, float):
        raise MoneyError("floating-point amounts are refused; pass the amount as text")
    if isinstance(value, Decimal):
        d = value
    elif isinstance(value, int):
        d = Decimal(value)
    elif isinstance(value, str):
        try:
            d = Decimal(value.strip().replace(",", ""))
        except InvalidOperation:
            raise MoneyError(f"'{value}' is not a number") from None
    else:
        raise MoneyError(f"unsupported amount type {type(value).__name__}")
    if not d.is_finite():
        raise MoneyError("amount must be finite")
    return d


MAX_INTEGER_DIGITS = 15  # amounts below 10^15 units
PLAIN = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$")  # plain notation only


def to_amount(value, currency: str, *, allow_negative: bool = False) -> Decimal:
    """A posted amount at the currency's scale: Decimal, int or
    plain decimal text; floats, bools, None, NaN, Infinity, exponents, separators,
    extra non-zero places and 10^15 or more refused. Negative zero becomes zero."""
    if isinstance(value, (bool, float)) or value is None:
        raise MoneyError(f"{type(value).__name__} is not an amount")
    if isinstance(value, int):
        d = Decimal(value)
    elif isinstance(value, Decimal):
        d = value
    elif isinstance(value, str):
        if not PLAIN.match(value.strip()):
            raise MoneyError(f"'{value}' is not a plain decimal amount")
        d = Decimal(value.strip())
    else:
        raise MoneyError(f"unsupported amount type {type(value).__name__}")
    if not d.is_finite():
        raise MoneyError("amount must be finite")
    if currency not in MINOR_UNITS:
        raise MoneyError(f"unknown currency {currency}")
    if d < 0 and not allow_negative:
        raise MoneyError("negative amount")
    # Size first: quantizing a value beyond the context's precision raises
    # InvalidOperation rather than a refusal.
    if d != 0 and d.adjusted() >= MAX_INTEGER_DIGITS:
        raise MoneyError("amount too large")
    exp = Decimal(1).scaleb(-MINOR_UNITS[currency])
    if d != d.quantize(exp, rounding=ROUND_HALF_UP):
        raise MoneyError(f"more than {MINOR_UNITS[currency]} decimal places for {currency}")
    q = d.quantize(exp)
    return q.copy_abs() if q == 0 else q


def _context_prec(*values: Decimal) -> int:
    """Precision that holds these values exactly: their digits and exponent span, with headroom."""
    digits = sum(len(value.as_tuple().digits) for value in values)
    span = max((abs(value.as_tuple().exponent) for value in values), default=0)
    return max(28, digits + span + 4)


def canonical(amount: Decimal, currency: str) -> str:
    """The one stored spelling: the currency's scale, plain notation, no -0."""
    held = to_decimal(amount)
    with localcontext() as ctx:
        ctx.prec = _context_prec(held)
        q = held.quantize(Decimal(1).scaleb(-MINOR_UNITS[currency]))
    s = format(q, "f")
    return s[1:] if s.startswith("-") and q == 0 else s


def quantize(amount: Decimal, currency: str) -> Decimal:
    places = MINOR_UNITS.get(currency, 2)
    exp = Decimal(1).scaleb(-places)
    held = to_decimal(amount)
    with localcontext() as ctx:
        ctx.prec = _context_prec(held)
        return held.quantize(exp, rounding=ROUND_HALF_UP)


def books_amount(amount, rate, currency: str) -> Decimal:
    """A foreign amount in books money: the amount times the rate, rounded half up once at the scale of
    `currency`, the books currency. The one conversion the postings and the reports share; a caller that
    bounds the size of a rate or an amount checks it before. A float is refused, as everywhere."""
    held_amount, held_rate = to_decimal(amount), to_decimal(rate)
    with localcontext() as ctx:
        ctx.prec = _context_prec(held_amount, held_rate)
        product = held_amount * held_rate
    return quantize(product, currency)


def upper_code(value):
    """A code as the owner sent it (a currency code), stripped of spaces and upper-cased; a value that is not
    text is left for the field's own check."""
    return value.strip().upper() if isinstance(value, str) else value


def share_of(value, done, whole, taken, currency: str) -> Decimal:
    """This row's share of a value split over rows in order: round(value x done / whole)
    half-up at the currency's scale, less what earlier rows took. The product and the
    quotient stay exact before the one rounding, so the shares of all rows add up to
    the value."""
    total, finished, full, before = (to_decimal(value), to_decimal(done), to_decimal(whole),
                                    to_decimal(taken))
    if full == 0:
        raise MoneyError("a value cannot be shared over nothing")
    with localcontext() as ctx:
        ctx.prec = 60
        cumulative = quantize(total * finished / full, currency)
    return cumulative - before


def fmt(amount: Decimal | None, currency: str = "USD") -> str:
    if amount is None:
        return "no data"
    q = quantize(amount, currency)
    places = MINOR_UNITS.get(currency, 2)
    return f"{q:,.{places}f}"


def fmt_rate(rate: Decimal, currency: str = "USD") -> str:
    """A unit rate as stored, never rounded: at least the currency's places, and every place the rate has
    (a rate holds at most four, by the contract input and the database check). An owner approving a card sees
    the rate that will be posted (displaying 0.12 for a stored 0.1234 would hide the posted rate)."""
    d = to_decimal(rate)
    places = max(MINOR_UNITS.get(currency, 2), -d.normalize().as_tuple().exponent)
    return f"{d:,.{places}f}"


def fmt_qty(qty: Decimal) -> str:
    q = to_decimal(qty).normalize()
    s = format(q, "f")
    return s
