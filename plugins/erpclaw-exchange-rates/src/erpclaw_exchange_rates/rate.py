"""Reference exchange rates from Frankfurter, read-only."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field

from erpclaw_core import outside
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result


def _upper(value):
    return value.upper() if isinstance(value, str) else value


Code = Annotated[str, BeforeValidator(_upper)]


class RateInput(Input):
    base: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$",
                       description="The base currency code, three letters, such as EUR.")
    quote: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$",
                        description="The quote currency code, three letters, such as USD.")
    date: dt.date | None = Field(default=None,
                                 description="The rate date as YYYY-MM-DD; defaults to the latest published.")


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display(iso: str) -> str:
    day = dt.date.fromisoformat(iso)
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def run_rate(ctx: Ctx, inp: RateInput) -> Result:
    if inp.base == inp.quote:
        raise Refusal("Base and quote are the same currency, so there is no rate to fetch.", "same_currency")
    if inp.date is not None and inp.date > ctx.today:
        raise Refusal("That date is in the future, so there is no rate for it.", "future_date")
    if inp.date is None:
        url = "https://api.frankfurter.dev/v1/latest"
        key = f"{inp.base}-{inp.quote}-latest"
    else:
        url = f"https://api.frankfurter.dev/v1/{inp.date.isoformat()}"
        key = f"{inp.base}-{inp.quote}-{inp.date.isoformat()}"
    with outside.for_books(ctx.conn):
        fetched = outside.get_json("exchange_rates", url, {"base": inp.base, "symbols": inp.quote},
                                   replay_key=key)
    reply = fetched.data if isinstance(fetched.data, dict) else {}
    rates = reply.get("rates")
    value = rates.get(inp.quote) if isinstance(rates, dict) else None
    as_of = reply.get("date")
    if not isinstance(value, Decimal) or not value.is_finite() or not isinstance(as_of, str):
        raise Refusal(f"Frankfurter published no rate for {inp.quote}.", "rate_not_published")
    try:
        shown = _display(as_of)
    except ValueError:
        raise Refusal(f"Frankfurter published no rate for {inp.quote}.", "rate_not_published") from None
    rate = format(value, "f")
    if inp.date is None:
        text = (f"1 {inp.base} is {rate} {inp.quote}. Reference rate of {shown}, "
                "the latest published, from Frankfurter. It is not from your books.")
    else:
        text = (f"1 {inp.base} is {rate} {inp.quote}. Reference rate of {shown}, "
                "from Frankfurter. It is not from your books.")
    return Result(text, {"base": inp.base, "quote": inp.quote, "rate": rate, "date": as_of},
                  source={"name": "Frankfurter", "host": fetched.host, "as_of": as_of})


CONTRACT = Contract("get_exchange_rate", "exchange_rates", "read",
                    "Fetch the reference exchange rate for two currency codes from Frankfurter. "
                    "It is not from your books and is never posted.",
                    RateInput, run=run_rate, amounts=())
