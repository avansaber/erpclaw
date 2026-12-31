"""Dated exchange rates the books keep, and the two read services documents use."""
from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core import principals
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.plugins import call_service, is_enabled
from erpclaw_core.contracts import (Amount, ApprovalNeeds, Input, Preview, Result, Service, ServiceModel, Shown, WriteContract, state_token,
                                    Money as ServiceMoney)
from erpclaw_core.dates import display_day
from erpclaw_core.money import MAX_INTEGER_DIGITS, quantize, upper_code

from . import tables as t


Code = Annotated[str, BeforeValidator(upper_code)]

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


def _reference(ctx: Ctx, base: str, day: dt.date | None = None) -> tuple[str, str, str] | None:
    """The Frankfurter reference as (raw, suggested, as_of), or None; cached per transaction and per day asked. With
    a day, the rate published for that day (a day with none gives the last one before it), never a later one; with
    none, the latest published. The exchange rates plugin's service fetches it; callers ask only while that plugin
    is on."""
    quote = ctx.currency
    cache_key = "currency_reference"
    cached = ctx.extra.get(cache_key)
    if not isinstance(cached, dict):
        cached = {}
        ctx.extra[cache_key] = cached
    map_key = f"{base}-{quote}-{day.isoformat() if day else 'latest'}"
    if map_key in cached:
        return cached[map_key]
    asked = {"base": base, "quote": quote}
    if day is not None:
        asked["date"] = day.isoformat()
    try:
        found = call_service(ctx, "currency", "exchange_rates.reference_rate", asked)
        value = Decimal(found["rate"])
        as_of = found["date"]
        display_day(as_of)
        later = day is not None and dt.date.fromisoformat(str(as_of)) > day
    except (Refusal, InvalidOperation, ValueError, KeyError, TypeError):
        cached[map_key] = None
        return None
    if not value.is_finite() or later:
        cached[map_key] = None
        return None
    result = (format(value, "f"), format(value.normalize(), "f"), as_of)
    cached[map_key] = result
    return result


def _resolve(ctx: Ctx, inp: SetExchangeRate) -> tuple[str, str, dt.date]:
    """The three fields in order: a known code, not the books currency, a good rate, no future date."""
    code = inp.currency
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == code)).first()
    if known is None:
        raise Refusal(f"ERPClaw knows no currency {code}.", "unknown_currency", field="currency")
    books = ctx.currency
    if code == upper_code(books):
        raise Refusal(f"The books already keep {books}; no rate is needed.", "same_currency", field="currency")
    if inp.rate is None:
        if not is_enabled(ctx.conn, "exchange_rates"):
            raise Refusal(
                "No rate was sent and the exchange rates app is off. "
                "Ask the owner for the rate, or switch on the exchange rates app for its reference rate.",
                "no_reference_rate", field="rate",
                next_action="switch_on_plugin", next_fields={"plugin": "exchange_rates"})
        if inp.date is not None and inp.date > ctx.today:
            raise Refusal("That date is in the future.", "future_date", field="date")
        ref = _reference(ctx, code, inp.date)
        none = (f"No rate was sent and Frankfurter published no reference rate for {code}"
                f"{'' if inp.date is None else ' on ' + display_day(inp.date)}. Ask the owner for the rate.")
        if ref is None:
            raise Refusal(none, "no_reference_rate", field="rate")
        try:
            spelling = _normalize_rate(ref[1])
        except Refusal:
            raise Refusal(none, "no_reference_rate", field="rate") from None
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


_REFERENCE_LABEL = "Reference"


def _shown_reference(ctx: Ctx) -> str | None:
    """At the approval's recheck, the Reference line the card showed (approvals hands over the shown lines), or None
    outside the recheck or when the card showed none."""
    if not ctx.extra.get("approval_recheck"):
        return None
    for line in ctx.extra.get("shown_lines") or []:
        if len(line) == 2 and line[0] == _REFERENCE_LABEL and isinstance(line[1], str):
            return line[1]
    return None


def _reference_line(ctx: Ctx, base: str, day: dt.date | None = None) -> str:
    """The Frankfurter reference for display only; any failure is the fallback line, never a refusal.

    The line is advice, not part of what posts: at the approval's recheck it is the line the card showed, never
    fetched again, so a slow, failed or new outside answer between the card and the Yes never brings a card back.
    With the exchange_rates plugin off no fetch is attempted: the card says so in one line."""
    shown = _shown_reference(ctx)
    if shown is not None:
        return shown
    if not is_enabled(ctx.conn, "exchange_rates"):
        return "No reference rate is fetched while the exchange rates app is off."
    ref = _reference(ctx, base, day)
    if ref is None:
        return "No reference rate today."
    raw, suggested, as_of = ref
    quote = ctx.currency
    shown = display_day(as_of)
    return f"Reference: 1 {base} = {raw} {quote} on {shown} (Frankfurter). Suggested rate: {suggested}."


OWNER_NEEDS = ApprovalNeeds(rights=("administer_users",))  # only the owner holds this right
NEAR = Decimal("0.05")  # a typed rate further than this share from its base waits for the owner
_REFERENCE_SHAPE = re.compile(
    r"^Reference: 1 [A-Z]{3} = (?P<rate>[0-9]+(\.[0-9]+)?) [A-Z]{3} on (?P<day>[0-9]{1,2} [A-Za-z]+ [0-9]{4}) "
    r"\(Frankfurter\)\.")
_MONTH = {display_day(dt.date(2000, month, 1)).split()[1]: month for month in range(1, 13)}


def _reference_base(line: str, day: dt.date) -> tuple[Decimal, dt.date] | None:
    """The reference rate the card's Reference line names, with its day, when it is the reference of the card's
    day: the latest published on or before it. Read from the line itself, so at the Yes it is the line the card
    showed, never a new fetch."""
    found = _REFERENCE_SHAPE.match(line)
    if found is None:
        return None
    number, month, year = found["day"].split()
    if month not in _MONTH:
        return None
    try:
        as_of = dt.date(int(year), _MONTH[month], int(number))
        rate = Decimal(found["rate"])
    except (ValueError, InvalidOperation):
        return None
    if as_of > day or rate <= 0:
        return None
    return rate, as_of


def _stored_base(ctx: Ctx, code: str, day: dt.date) -> tuple[Decimal, dt.date] | None:
    """The last rate stored for the currency on the day or before it (the rate of the same day when the card
    replaces it), or None."""
    row = ctx.conn.execute(select(t.currency_rate.c.rate, t.currency_rate.c.rate_date).where(
        t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == code,
        t.currency_rate.c.rate_date <= day).order_by(t.currency_rate.c.rate_date.desc()).limit(1)).first()
    if row is None:
        return None
    rate_date = row.rate_date if isinstance(row.rate_date, dt.date) else dt.date.fromisoformat(str(row.rate_date))
    return Decimal(row.rate), rate_date


def _percent(part: Decimal) -> str:
    return format((part * 100).quantize(Decimal("0.1")).normalize(), "f")


def _far_from_base(ctx: Ctx, code: str, spelling: str, day: dt.date, reference: str) -> str | None:
    """Why a typed rate waits for the owner, in one line, or None when it does not: it is more than 5% away from
    its base, or it has none. The base is the reference rate of that day, else the last stored rate."""
    typed, quote = Decimal(spelling), ctx.currency
    base = _reference_base(reference, day)
    words = "the reference rate of {day}"
    if base is None:
        base = _stored_base(ctx, code, day)
        words = "the rate stored from {day}"
    if base is None:
        return (f"No rate is stored for {code} on or before {display_day(day)} and there is no reference rate to "
                "compare with, so this card waits for the owner.")
    rate, since = base
    difference = abs(typed - rate) / rate
    if difference <= NEAR:
        return None
    side = "above" if typed > rate else "below"
    return (f"The rate is {_percent(difference)}% {side} {words.format(day=display_day(since))}, 1 {code} = "
            f"{format(rate.normalize(), 'f')} {quote}, so this card waits for the owner.")


def preview_set_rate(ctx: Ctx, inp: SetExchangeRate) -> Preview:
    code, spelling, day = _resolve(ctx, inp)
    row = _existing(ctx, code, day)
    sh = Shown(ctx.currency)
    sh.line("Currency", code)
    sh.line("Rate", f"1 {code} = {spelling} {ctx.currency}")
    sh.line("From date", display_day(day))
    # with no rate sent, the rate and its reference are those of the day asked
    asked = inp.date if inp.rate is None else None
    reference = _reference_line(ctx, code, asked)
    sh.line(_REFERENCE_LABEL, reference)
    # a typed rate: its base is that reference when it is of the card's day (on or before it), else the stored rate
    why = None if inp.rate is None else _far_from_base(ctx, code, spelling, day, reference)
    if why is not None and ctx.extra.get("preparer_id") != principals.owner(ctx.conn)["id"]:
        sh.warning(why)  # the owner's own card needs no word: the owner approves it
    if inp.rate is None:
        ref = _reference(ctx, code, asked)
        as_of = ref[2] if ref is not None else day.isoformat()
        try:
            shown = display_day(as_of)
        except ValueError:
            shown = as_of
        sh.filled("rate", spelling, "reference",
                  f"{spelling}: you did not send rate, so the Frankfurter reference of {shown} is used.")
    if inp.date is None:
        iso = day.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    sh.book("Nothing is posted. New documents use this rate.")
    sh.title("Set an exchange rate")
    return Preview(sh.card(), state_token(code, spelling, day.isoformat(), ctx.currency, row["rate"] if row else ""),
                   needs=None if why is None else OWNER_NEEDS)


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
    text = f"Stored 1 {code} = {spelling} {ctx.currency} from {display_day(day)}."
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
    find_by_operation_key=find_set_rate, read_set=read_set_rate, moves_money=False, policy_class="ask")


# ---------------------------------------------------------------- services


class LookupRateIn(ServiceModel):
    currency: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    date: dt.date


class LookupRateOut(ServiceModel):
    id: str
    rate: str = Field(min_length=1, max_length=40)
    rate_date: dt.date


class ConvertIn(ServiceModel):
    amount: ServiceMoney
    rate: str = Field(min_length=1, max_length=40)
    currency: Code = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")


class ConvertOut(ServiceModel):
    value: ServiceMoney


def lookup_rate_fn(ctx: Ctx, inp: LookupRateIn) -> dict:
    code = inp.currency
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == code)).first()
    if known is None:
        raise Refusal(f"ERPClaw knows no currency {code}.", "unknown_currency", field="currency")
    row = ctx.conn.execute(select(t.currency_rate.c.id, t.currency_rate.c.rate, t.currency_rate.c.rate_date).where(
        t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == code,
        t.currency_rate.c.rate_date <= inp.date).order_by(t.currency_rate.c.rate_date.desc()).limit(1)).mappings().first()
    if row is None:
        raise Refusal(f"No rate for {code} on {display_day(inp.date)}.", "no_rate")
    rate = Decimal(str(row["rate"]))
    if _too_large(rate):  # stored before the bound: refused here, never handed on to a document
        raise Refusal(f"The rate stored for {code} from {display_day(row['rate_date'])} has more than "
                      f"{MAX_INTEGER_DIGITS} digits before the decimal point. Set a new rate.", "rate_too_large")
    return {"id": row["id"], "rate": format(rate, "f"), "rate_date": row["rate_date"].isoformat()}


def convert_fn(ctx: Ctx, inp: ConvertIn) -> dict:
    target = inp.currency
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
