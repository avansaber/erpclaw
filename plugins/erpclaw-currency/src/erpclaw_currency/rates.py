"""Dated exchange rates the books keep, and the two read services documents use."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core import outside
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.plugins import enabled_plugins
from erpclaw_core.contracts import (Amount, Input, Preview, Result, Service, ServiceModel, Shown, WriteContract,
                                    Money as ServiceMoney)
from erpclaw_core.money import MAX_INTEGER_DIGITS, quantize

from . import tables as t


def _upper(value):
    return value.upper() if isinstance(value, str) else value


Code = Annotated[str, BeforeValidator(_upper)]

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display(iso: str) -> str:
    day = dt.date.fromisoformat(iso)
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


_RATE_SHAPE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]{1,8})?$")
RATE_TOO_LARGE = f"A rate has at most {MAX_INTEGER_DIGITS} digits before the decimal point."


def _too_large(number: Decimal) -> bool:
    """A whole part of more digits than the money rule allows (`core/money.py`, `MAX_INTEGER_DIGITS`)."""
    return number != 0 and number.adjusted() >= MAX_INTEGER_DIGITS


class SetExchangeRate(Input):
    currency: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$",
                           description="The currency code the rate is for, e.g. EUR.")
    rate: str | None = Field(default=None, min_length=1, max_length=40,
                             description="Units of books currency for one unit of the currency, e.g. 1.085.")
    date: dt.date | None = Field(default=None,
                                 description="The first date the rate applies to, YYYY-MM-DD.")


def _normalize_rate(raw: object) -> str:
    """The stored spelling: Decimal-normalized (no trailing zeros), positive, at most 8 places, and a whole part
    of at most `MAX_INTEGER_DIGITS` digits (rate_too_large): a larger rate overflows the column at the commit and
    the rounding of `convert`. The size is checked before the spelling is built."""
    if isinstance(raw, (float, bool)):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    try:
        text = raw.strip() if isinstance(raw, str) else raw
        number = text if isinstance(text, Decimal) else Decimal(text)
    except (InvalidOperation, ValueError, AttributeError, TypeError):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate") from None
    if not number.is_finite():
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    if number > 0 and _too_large(number):
        raise Refusal(RATE_TOO_LARGE, "rate_too_large", field="rate")
    spelling = format(number.normalize(), "f")
    if not _RATE_SHAPE.match(spelling) or not re.search(r"[1-9]", spelling):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    return spelling


def _reference(ctx: Ctx, base: str) -> tuple[str, str, str] | None:
    """The Frankfurter reference as (raw, suggested, as_of), or None; cached per transaction."""
    quote = ctx.currency
    cache_key = "currency_reference"
    cached = ctx.extra.get(cache_key)
    if not isinstance(cached, dict):
        cached = {}
        ctx.extra[cache_key] = cached
    map_key = f"{base}-{quote}"
    if map_key in cached:
        return cached[map_key]
    url = "https://api.frankfurter.dev/v1/latest"
    key = f"{base}-{quote}-latest"
    try:
        with outside.for_books(ctx.conn):
            fetched = outside.get_json("currency", url, {"base": base, "symbols": quote}, replay_key=key)
    except Refusal:
        cached[map_key] = None
        return None
    reply = fetched.data if isinstance(fetched.data, dict) else {}
    rates = reply.get("rates")
    value = rates.get(quote) if isinstance(rates, dict) else None
    as_of = reply.get("date")
    if not isinstance(value, Decimal) or not value.is_finite() or not isinstance(as_of, str):
        cached[map_key] = None
        return None
    try:
        _display(as_of)
    except ValueError:
        cached[map_key] = None
        return None
    result = (format(value, "f"), format(value.normalize(), "f"), as_of)
    cached[map_key] = result
    return result


def _resolve(ctx: Ctx, inp: SetExchangeRate) -> tuple[str, str, dt.date]:
    """The three fields in order: a known code, not the books currency, a good rate, no future date."""
    code = inp.currency.upper() if isinstance(inp.currency, str) else inp.currency
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == code)).first()
    if known is None:
        raise Refusal(f"ERPClaw knows no currency {code}.", "unknown_currency", field="currency")
    books = ctx.currency
    if code == (books.upper() if isinstance(books, str) else books):
        raise Refusal(f"The books already keep {books}; no rate is needed.", "same_currency", field="currency")
    if inp.rate is None:
        if "exchange_rates" not in enabled_plugins(ctx.conn):
            raise Refusal(
                "No rate was sent and the exchange rates plugin is off. "
                "Ask the owner for the rate, or switch on the exchange rates plugin for its reference rate.",
                "no_reference_rate", field="rate",
                next_action="switch_on_plugin", next_fields={"plugin": "exchange_rates"})
        ref = _reference(ctx, code)
        if ref is None:
            raise Refusal(
                f"No rate was sent and Frankfurter published no reference rate for {code}. "
                "Ask the owner for the rate.",
                "no_reference_rate", field="rate")
        try:
            spelling = _normalize_rate(ref[1])
        except Refusal:
            raise Refusal(
                f"No rate was sent and Frankfurter published no reference rate for {code}. "
                "Ask the owner for the rate.",
                "no_reference_rate", field="rate") from None
    else:
        spelling = _normalize_rate(inp.rate)
    day = inp.date or ctx.today
    if day > ctx.today:
        raise Refusal("That date is in the future.", "future_date", field="date")
    return code, spelling, day


def _existing(ctx: Ctx, code: str, day: dt.date) -> dict | None:
    row = ctx.conn.execute(select(t.currency_rate).where(
        t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == code,
        t.currency_rate.c.rate_date == day)).mappings().first()
    return None if row is None else dict(row)


def _reference_line(ctx: Ctx, base: str) -> str:
    """The Frankfurter reference for display only; any failure is the fallback line, never a refusal.

    With the exchange_rates plugin off no fetch is attempted: the card says so in one line."""
    if "exchange_rates" not in enabled_plugins(ctx.conn):
        return "No reference rate is fetched while the exchange rates plugin is off."
    ref = _reference(ctx, base)
    if ref is None:
        return "No reference rate today."
    raw, suggested, as_of = ref
    quote = ctx.currency
    shown = _display(as_of)
    return f"Reference: 1 {base} = {raw} {quote} on {shown} (Frankfurter). Suggested rate: {suggested}."


def preview_set_rate(ctx: Ctx, inp: SetExchangeRate) -> Preview:
    code, spelling, day = _resolve(ctx, inp)
    row = _existing(ctx, code, day)
    sh = Shown(ctx.currency)
    sh.line("Currency", code)
    sh.line("Rate", f"1 {code} = {spelling} {ctx.currency}")
    sh.line("From date", _display(day.isoformat()))
    sh.line("Reference", _reference_line(ctx, code))
    if inp.rate is None:
        ref = _reference(ctx, code)
        as_of = ref[2] if ref is not None else day.isoformat()
        try:
            shown = _display(as_of)
        except ValueError:
            shown = as_of
        sh.filled("rate", spelling, "reference",
                  f"{spelling}: you did not send rate, so the Frankfurter reference of {shown} is used.")
    if inp.date is None:
        iso = day.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    sh.book("Nothing is posted. New documents use this rate.")
    sh.title("Set an exchange rate")
    return Preview(sh.card(), _token(code, spelling, day.isoformat(), ctx.currency, row["rate"] if row else ""))


def read_set_rate(ctx: Ctx, inp: SetExchangeRate) -> list[tuple[str, str]]:
    code, _, day = _resolve(ctx, inp)
    row = _existing(ctx, code, day)
    return [("currency_rate", row["id"])] if row else []


def commit_set_rate(ctx: Ctx, inp: SetExchangeRate, key: str) -> Result:
    code, spelling, day = _resolve(ctx, inp)
    row = _existing(ctx, code, day)
    if row is None:
        row_id = new_id()
        ctx.conn.execute(t.currency_rate.insert().values(id=row_id, company_id=ctx.company_id, currency=code,
                                                         rate_date=day, rate=Decimal(spelling)))
    else:
        row_id = row["id"]
        ctx.conn.execute(t.currency_rate.update().where(t.currency_rate.c.id == row_id).values(rate=Decimal(spelling)))
    audit(ctx, "set_exchange_rate", "currency_rate", row_id,
          detail={"currency": code, "rate": spelling, "date": day.isoformat()})
    text = f"Stored 1 {code} = {spelling} {ctx.currency} from {_display(day.isoformat())}."
    return Result(text, {"currency": code, "rate": spelling, "date": day.isoformat()})


def find_set_rate(ctx: Ctx, key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(
        approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == "set_exchange_rate")).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(
    "set_exchange_rate", "currency", "write",
    "Set the exchange rate for a currency from a date.",
    SetExchangeRate, preview=preview_set_rate, commit=commit_set_rate,
    find_by_operation_key=find_set_rate, read_set=read_set_rate, moves_money=False)


# ---------------------------------------------------------------- services


class LookupRateIn(ServiceModel):
    currency: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    date: dt.date


class LookupRateOut(ServiceModel):
    rate: str = Field(min_length=1, max_length=40)
    rate_date: dt.date


class ConvertIn(ServiceModel):
    amount: ServiceMoney
    rate: str = Field(min_length=1, max_length=40)
    currency: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")


class ConvertOut(ServiceModel):
    value: ServiceMoney


def lookup_rate_fn(ctx: Ctx, inp: LookupRateIn) -> dict:
    code = inp.currency.upper() if isinstance(inp.currency, str) else inp.currency
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == code)).first()
    if known is None:
        raise Refusal(f"ERPClaw knows no currency {code}.", "unknown_currency", field="currency")
    row = ctx.conn.execute(select(t.currency_rate.c.rate, t.currency_rate.c.rate_date).where(
        t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == code,
        t.currency_rate.c.rate_date <= inp.date).order_by(t.currency_rate.c.rate_date.desc()).limit(1)).mappings().first()
    if row is None:
        raise Refusal(f"No rate for {code} on {_display(inp.date.isoformat())}.", "no_rate")
    rate = Decimal(str(row["rate"]))
    if _too_large(rate):  # stored before the bound: refused here, never handed on to a document
        raise Refusal(f"The rate stored for {code} from {_display(row['rate_date'].isoformat())} has more than "
                      f"{MAX_INTEGER_DIGITS} digits before the decimal point. Set a new rate.", "rate_too_large")
    return {"rate": format(rate, "f"), "rate_date": row["rate_date"].isoformat()}


def convert_fn(ctx: Ctx, inp: ConvertIn) -> dict:
    target = inp.currency.upper() if isinstance(inp.currency, str) else inp.currency
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == target)).first()
    if known is None:
        raise Refusal(f"ERPClaw knows no currency {target}.", "unknown_currency", field="currency")
    spelling = _normalize_rate(inp.rate)
    product = inp.amount.value * Decimal(spelling)
    # Size first, as `to_amount` does: past the bound the rounding raises InvalidOperation, not a refusal.
    # Below it the product is exact (15 whole digits and at most 12 places fit the context's 28).
    if _too_large(product):
        raise Refusal("An amount is not valid: amount too large.", "bad_amount")
    total = quantize(product, target)
    return {"value": {"value": format(total, "f"), "currency": target}}


SERVICES = [
    Service("lookup_rate", "read", LookupRateIn, LookupRateOut, lookup_rate_fn),
    Service("convert", "read", ConvertIn, ConvertOut, convert_fn),
]
