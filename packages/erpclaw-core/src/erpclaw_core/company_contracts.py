"""The company's own record by chat: setting up the books and the company profile.

Split out of `core_contracts.py`: the company actions live here, following the
`dimension_contracts.py` pattern. `core_contracts.py` re-exports every moved name, so no import
elsewhere changes. This module imports nothing from `core_contracts` at load: the owner wording
(`say`), the posted-nothing line and the e-mail shape are read lazily inside functions, and the
`_committed` and `resolution_field` copies below are identical to core's.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import os
from typing import Annotated, Literal

from pydantic import Field, field_validator
from sqlalchemy import func, select

from . import country_zones
from . import models as m
from .common import Ctx, Refusal, audit, company_today, validate_time_zone
from .contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from .periods import fiscal_year_bounds, fiscal_year_of
from .plugin_switch import _check_can_enable
from .plugins import enable_plugin, pack_for_country, seed_country_pack
from .setup import CHART, insert_standard_leaves, open_year


def resolution_field(kind: str, **how) -> dict:
    """How the assistant resolves a field from the owner's words (kept out of the tool schema)."""
    return {"erpclaw": {"kind": kind, **how}}


# Keep existing core declarations compatible; plugins use the public name.
_mark = resolution_field



def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed setup or master by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


# --- set_up_company ------------------------------------------------------------------------------

SETUP = "set_up_company"


SET_UP_ALREADY = "These books are already set up."
READY = ("Your books are ready. You can add your first customer, like 'add a customer called Acme Corp, "
         "accounts@acme.example'. If your business already has money in the bank or customers who owe you, you can "
         "record your opening balances next.")
DATE_ORDER_CHOICES = (("03/04 is 3 April (day first)", "DMY"), ("03/04 is 4 March (month first)", "MDY"))
DATE_ORDER_LINE = {"DMY": "Day first: 03/04 is 3 April", "MDY": "Month first: 03/04 is 4 March"}


class SetUpCompany(Input):
    name: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=120, description="The business name.")
    currency: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=40, description="The 3-letter currency code for the books, e.g. EUR.")
    country: Annotated[str | None, _mark("text")] = Field(
        default=None, description="The 2-letter country code, only if the owner said it, e.g. US.")
    fiscal_year_start_month: int | None = Field(
        default=None, ge=1, le=12, description="The month the financial year starts, 1 to 12.")
    date_order: Literal["DMY", "MDY"] | None = Field(
        default=None, description="How dates are written: MDY or DMY.")
    time_zone: str | None = Field(
        default=None, max_length=64, description="The IANA time zone name for the books, e.g. UTC.")
    books_start: dt.date | None = Field(
        default=None, description="The first date the books cover, YYYY-MM-DD.")

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str | None) -> str | None:
        from .core_contracts import _unquoted

        return _unquoted(v)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting up the books posts nothing, so it takes no date."""
        return True


def _default_time_zone() -> str:
    """The computer's zone when it can be read, else UTC. No new dependency."""
    tz = (os.environ.get("TZ") or "").strip()
    if tz:
        try:
            return validate_time_zone(tz)
        except Refusal:
            pass
    try:
        target = os.readlink("/etc/localtime")
        marker = "zoneinfo/"
        if marker in target:
            try:
                return validate_time_zone(target.split(marker, 1)[1])
            except Refusal:
                pass
    except OSError:
        pass
    return "UTC"


def _setup_currencies(ctx: Ctx) -> list[str]:
    """Every supported book currency, sorted A to Z, from the currency table."""
    return sorted(ctx.conn.execute(select(m.currency.c.code)).scalars())


def _from_country(country: str | None) -> dict:
    """What a country says for the two choices that follow from it: how dates are written, and the time zone. A
    country with more than one clock gives the computer's zone when that is one of its zones, else the zone of most
    of its people (the first listed where no main zone is known), and `many` says so, so the card can tell the owner. Nothing for no country or a code with no zone listed."""
    zones = country_zones.zones_of(country)
    out = {"order": country_zones.date_order_of(country), "zone": None, "many": False}
    if len(zones) == 1:
        out["zone"] = zones[0]
    elif zones:
        own = _default_time_zone()
        out["zone"] = own if own in country_zones.ZONES[country] else country_zones.default_zone_of(country)
        out["many"] = True
    return out


def _setup_plan(ctx: Ctx, inp: SetUpCompany) -> tuple[str, str, int, str, str, dt.date, list[int], str | None]:
    """Resolve the set-up choices: missing values become defaults, then checks run. A field that was not sent
    stays None on the input; the resolved values, the years to open and the country (uppercased, or None) come
    back here for preview and commit."""
    from .core_contracts import say

    status = ctx.conn.execute(select(m.company.c.status).where(m.company.c.id == ctx.company_id)).scalar_one()
    if status != "pending":
        raise Refusal(SET_UP_ALREADY, "books_ready")
    if not inp.name:
        raise Refusal(say("setup_name_missing"), "setup_name_missing", field="name")
    if not inp.currency:
        codes = _setup_currencies(ctx)
        currency_choices = [{"label": code, "ref": code} for code in codes]
        raise Refusal(say("setup_currency_missing"), "setup_currency_missing", field="currency",
                      options=codes, choices=currency_choices)
    code = inp.currency.strip().upper()
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == code)).first()
    if known is None:
        codes = _setup_currencies(ctx)
        currency_choices = [{"label": c, "ref": c} for c in codes]
        raise Refusal(say("currency_not_supported", currency=code), "currency_not_supported",
                      field="currency", options=codes, choices=currency_choices)
    country = None
    if inp.country is not None and inp.country.strip():
        country = inp.country.strip().upper()
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            raise Refusal("Give the country as a 2-letter code, e.g. US.", "country_bad", field="country")
    month = inp.fiscal_year_start_month if inp.fiscal_year_start_month is not None else 1
    from_country = _from_country(country)
    order = inp.date_order if inp.date_order is not None else from_country["order"] or "MDY"
    zone = inp.time_zone if inp.time_zone is not None else from_country["zone"] or _default_time_zone()
    zone = validate_time_zone(zone)
    setup_dates = ctx.extra.setdefault("setup_dates", {})
    if zone not in setup_dates:
        setup_dates[zone] = company_today(zone)
    today = setup_dates[zone]
    books_start = inp.books_start if inp.books_start is not None else today
    if books_start > today:
        raise Refusal("The books cannot start in the future.", "future_date", field="books_start")
    first = fiscal_year_of(books_start, month)
    last = fiscal_year_of(today, month) + 1
    years = list(range(first, last + 1))
    return _demo_name(ctx, inp.name), code, month, order, zone, books_start, years, country


DEMO_PREFIX = "DEMO: "


def _demo_name(ctx: Ctx, name: str) -> str:
    """The company name the books will hold. Books made as demo books put DEMO: before it, always: the owner's own
    words are not looked at. Other books keep the name as it was sent."""
    from .db import demo_from_birth

    return DEMO_PREFIX + name if demo_from_birth(ctx.conn) else name


def _year_text(start_month: int) -> str:
    """"1 April to 31 March": the year's first and last day, by month (February's last day changes with the year)."""
    last = start_month - 1 or 12
    end = "the end of February" if last == 2 else f"{calendar.monthrange(2001, last)[1]} {calendar.month_name[last]}"
    return f"1 {calendar.month_name[start_month]} to {end}"


def preview_set_up(ctx: Ctx, inp: SetUpCompany) -> Preview:
    from .core_contracts import NOTHING_POSTED

    name, code, month, order, zone, books_start, years, country = _setup_plan(ctx, inp)
    pack = pack_for_country(country)
    if pack is not None:
        _check_can_enable(ctx.conn, pack)
    account_count = ctx.conn.execute(select(func.count()).select_from(m.account).where(
        m.account.c.company_id == ctx.company_id)).scalar_one()
    # the card's Company line and currency are the books being set up (approvals._preview reads them from ctx)
    ctx.company_name, ctx.currency = name, code
    opened = " and ".join(f"FY {fy} ({s.day} {s:%b %Y} to {e.day} {e:%b %Y})"
                          for fy, (s, e) in ((fy, fiscal_year_bounds(fy, month)) for fy in years))
    sh = Shown(code)
    currency_name = ctx.conn.execute(select(m.currency.c.name).where(m.currency.c.code == code)).scalar_one()
    sh.line("Currency", f"{currency_name} ({code}). This can't be changed after your first posting.")
    sh.line("Country", country or "not given")
    if pack is not None:
        sh.line("Chart", "US chart: about 60 accounts")
        sh.line("Tax", "Checked state rates are seeded; unchecked rates wait for a hand check")
    sh.line("Financial year", _year_text(month))
    sh.line("Years opened", f"{opened}, twelve monthly periods each. Earlier years open only when you add opening "
                            "balances.")
    sh.line("Dates", DATE_ORDER_LINE[order])
    sh.line("Time zone", zone)
    # the chart the commit will lay, not the 6 pending groups: every row of the standard chart, about 60 for the US one
    chart_count = "about 60" if pack is not None else str(len(CHART))
    sh.book(f"Your chart of accounts: {chart_count} accounts for a small business (bank, receivables, sales, cost of "
            "goods, and the rest); more are added when you need them.")
    sh.book(NOTHING_POSTED)
    if country is None:
        sh.warning(f"No country: the time zone is {zone} and the chart of accounts is the short one.")
    if inp.fiscal_year_start_month is None:
        sh.filled("fiscal_year_start_month", str(month), "standard",
                  f"{month}: you did not send fiscal_year_start_month, and the standard value is {month}.")
    chosen = _from_country(country)
    if inp.date_order is None and chosen["order"] is not None:
        sh.filled("date_order", order, "country",
                  f"{order}: you did not send date_order, and {country} writes dates "
                  f"{'month first' if order == 'MDY' else 'day first'}.")
    elif inp.date_order is None:
        sh.filled("date_order", order, "standard",
                  f"{order}: you did not send date_order, and the standard value is {order}.")
    if inp.time_zone is None and chosen["zone"] is not None:
        sh.filled("time_zone", zone, "country", f"{zone}: you did not send time_zone, so the time zone of {country} "
                  "is used." if not chosen["many"] else f"{zone}: you did not send time_zone, and {country} has "
                  f"more than one time zone, so {zone} is used.")
        if chosen["many"]:
            sh.warning(f"{country} has more than one time zone: the time zone is {zone}. If the books are in "
                       "another zone of the country, give it.")
    elif inp.time_zone is None:
        sh.filled("time_zone", zone, "computer",
                  f"{zone}: you did not send time_zone, so {zone} is used.")
    if inp.books_start is None:
        sh.filled("books_start", books_start.isoformat(), "today",
                  f"{books_start.isoformat()}: you did not send books_start, so today is used.")
    sh.title("Set up your books")
    return Preview(sh.card(), state_token(ctx.company_id, name, code, month, order, zone, books_start.isoformat(),
                                          *years, "account_count", account_count, "country", country or "none"))


def read_set_set_up(ctx: Ctx, inp: SetUpCompany) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_set_up(ctx: Ctx, inp: SetUpCompany, key: str) -> Result:
    """A compare-and-set on `pending`: one setup commits, a second finds the books ready and changes nothing."""
    name, code, month, order, zone, books_start, years, country = _setup_plan(ctx, inp)
    c = m.company
    done = ctx.conn.execute(c.update().where(c.c.id == ctx.company_id, c.c.status == "pending").values(
        name=name, functional_currency=code, fiscal_year_start_month=month, date_order=order, time_zone=zone, status="ready"))
    if done.rowcount != 1:
        raise Refusal(SET_UP_ALREADY, "books_ready")
    for fy in years:
        open_year(ctx.conn, ctx.company_id, fy, month)
    pack = pack_for_country(country)
    if pack is not None:
        enable_plugin(ctx.conn, pack)
        seed_country_pack(ctx, pack)
    else:
        insert_standard_leaves(ctx.conn, ctx.company_id)
    audit(ctx, SETUP, "company", ctx.company_id, detail={"name": name, "currency": code, "fiscal_year_start_month": month,
                                                          "date_order": order, "time_zone": zone, "fiscal_years": years,
                                                          "books_start": books_start.isoformat(),
                                                          "country": country})
    return Result(READY, {"name": name})


# --- set_company_profile -------------------------------------------------------------------------

class SetCompanyProfile(Input):
    """The company's own address and contact for the documents: every
    field left out keeps its stored value, so the card shows the profile the
    books will hold."""
    address_line1: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=200, description="The first line of the company's address.")
    address_line2: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=200, description="The second line of the company's address.")
    city: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=100, description="The company's city.")
    postcode: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=20, description="The company's postcode.")
    country: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1,
        description="The 2-letter country code, e.g. US. The invoice PDF is US Letter for US, A4 elsewhere.")
    email: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=200, description="The company's email address.")
    phone: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=40, description="The company's phone number.")
    tax_number: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=60, description="The company's tax number.")

    @field_validator("email")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        from .core_contracts import EMAIL

        if v is not None and not EMAIL.match(v):
            raise ValueError("an email address is like name@example.com")
        return v

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting the company profile posts nothing, so it takes no date."""
        return True


PROFILE_COLUMNS = ("address_line1", "address_line2", "city", "postcode", "country", "email", "phone",
                   "tax_number")


def _profile_plan(ctx: Ctx, inp: SetCompanyProfile) -> dict:
    """The profile the books will hold: each sent field stripped (the country
    uppercased to its 2-letter code, as at setup), each missing field kept."""
    current = dict(ctx.conn.execute(select(m.company).where(
        m.company.c.id == ctx.company_id)).mappings().one())
    resolved = {column: current[column] for column in PROFILE_COLUMNS}
    for column in PROFILE_COLUMNS:
        sent = getattr(inp, column)
        if sent is None:
            continue
        sent = sent.strip()
        if not sent:
            raise Refusal(f"The company {column.replace('_', ' ')} must not be blank.",
                          "invalid_field", field=column)
        resolved[column] = sent
    if resolved["country"] is not None:
        country = resolved["country"].strip().upper()
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            raise Refusal("Give the country as a 2-letter code, e.g. US.", "country_bad", field="country")
        resolved["country"] = country
    return resolved


def preview_company_profile(ctx: Ctx, inp: SetCompanyProfile) -> Preview:
    from .core_contracts import NOTHING_POSTED

    resolved = _profile_plan(ctx, inp)
    sh = Shown(ctx.currency)
    address = "; ".join(part for part in (resolved["address_line1"], resolved["address_line2"]) if part)
    sh.line("Address", address or "not given")
    sh.line("City", resolved["city"] or "not given")
    sh.line("Postcode", resolved["postcode"] or "not given")
    sh.line("Country", resolved["country"] or "not given")
    sh.line("Email", resolved["email"] or "not given")
    sh.line("Phone", resolved["phone"] or "not given")
    sh.line("Tax number", resolved["tax_number"] or "not given")
    sh.book(NOTHING_POSTED)
    sh.title("Set the company profile")
    return Preview(sh.card(), state_token(ctx.company_id, *(resolved[column] for column in PROFILE_COLUMNS)))


def read_set_company_profile(ctx: Ctx, inp: SetCompanyProfile) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_company_profile(ctx: Ctx, inp: SetCompanyProfile, key: str) -> Result:
    resolved = _profile_plan(ctx, inp)
    c = m.company
    ctx.conn.execute(c.update().where(c.c.id == ctx.company_id).values(
        address_line1=resolved["address_line1"], address_line2=resolved["address_line2"],
        city=resolved["city"], postcode=resolved["postcode"], country=resolved["country"],
        email=resolved["email"], phone=resolved["phone"], tax_number=resolved["tax_number"]))
    audit(ctx, "set_company_profile", "company", ctx.company_id, detail=dict(resolved))
    return Result(f"Saved the company profile of {ctx.company_name}.", {"name": ctx.company_name})


# --- get_company_profile -------------------------------------------------------------------------


class GetCompanyProfile(Input):
    pass


def run_get_company_profile(ctx: Ctx, inp: GetCompanyProfile) -> Result:
    """The company row once: name, currency and books date from the context, the profile as stored."""
    row = ctx.conn.execute(select(m.company).where(
        m.company.c.id == ctx.company_id)).mappings().one()
    data = {"name": ctx.company_name, "currency": ctx.currency, "today": ctx.today.isoformat()}
    for column in PROFILE_COLUMNS:
        data[column] = row[column]
    address = "; ".join(part for part in (row["address_line1"], row["address_line2"]) if part)
    lines = [f"Company: {ctx.company_name}",
             f"Currency: {ctx.currency}",
             f"Books date: {ctx.today.isoformat()}",
             f"Address: {address or 'not given'}",
             f"City: {row['city'] or 'not given'}",
             f"Postcode: {row['postcode'] or 'not given'}",
             f"Country: {row['country'] or 'not given'}",
             f"Email: {row['email'] or 'not given'}",
             f"Phone: {row['phone'] or 'not given'}",
             f"Tax number: {row['tax_number'] or 'not given'}"]
    return Result("\n".join(lines), data)


GET_COMPANY_PROFILE = Contract("get_company_profile", "core", "read",
              "Read which company these books are for: its name, currency, books date, and its profile "
              "(address, contact and tax number). Use it when the owner asks which company the books "
              "belong to or what currency they use.",
              GetCompanyProfile, run=run_get_company_profile,
              plain="read the company profile", planned_name="reading the company profile")


# --- contracts -----------------------------------------------------------------------------------

SET_UP_COMPANY = WriteContract(SETUP, "core", "write",
              "Set up the owner's new books: the business name and the 3-letter currency code. "
              "Ask the owner for the country before you call this: without it the chart of accounts is the short "
              "one. Missing values use standard defaults shown on the card.",
              SetUpCompany, preview=preview_set_up, commit=commit_set_up,
              find_by_operation_key=_committed, read_set=read_set_set_up,
              plain="set up your books", planned_name="setting up your books", moves_money=False,
              no_date_reason={"en": "setting up your books posts nothing."}, policy_class="ask")


SET_COMPANY_PROFILE = WriteContract("set_company_profile", "core", "write",
              "Set the company's own address, contact and tax number for the documents. "
              "A field left out keeps its stored value.",
              SetCompanyProfile, preview=preview_company_profile, commit=commit_company_profile,
              find_by_operation_key=_committed, read_set=read_set_company_profile,
              plain="set the company profile", planned_name="setting the company profile",
              moves_money=False,
              no_date_reason={"en": "setting the company profile posts nothing."}, policy_class="ask")
