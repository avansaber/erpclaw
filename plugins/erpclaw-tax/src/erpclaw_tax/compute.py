"""The tax compute core: ``tax.compute`` works out the tax on each line, ``tax.store``
stores the link and report rows. Sales and later bills call these services;
this module holds them once.

``compute`` is a read: pure math over the dated rate versions, run in preview
and commit. ``store`` is a write: commit only, storing what ``compute``
returned. Money crosses both ways as canonical decimal text, never floats.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, model_serializer
from sqlalchemy import String, cast, select, tuple_

from erpclaw_core import dialect, models as m
from erpclaw_core.common import Ctx, Refusal, new_id
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.masters import match_noted
from erpclaw_core.money import MINOR_UNITS, canonical, quantize, to_amount, to_decimal
from erpclaw_core.plugins import call_service

from . import tables_lines as lt
from . import tables_rates as rt
from .rates import ACCOUNT_HIGH, ACCOUNT_LOW, ACCOUNT_PREFIX, _check_percent, _company_rates, _latest_versions


def _exact(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


Exact = Annotated[Decimal, BeforeValidator(_exact)]


def _plain(v):
    """Canonical decimal text as this service emits it: plain notation, no -0."""
    if not isinstance(v, str):
        raise ValueError("money crosses as canonical text")
    if format(to_decimal(v), "f") != v:
        raise ValueError("money crosses as canonical text")
    return v


AmountText = Annotated[str, BeforeValidator(_plain)]


def _text(value: Decimal, currency: str) -> str:
    """Half-up money at the currency's scale, in canonical spelling."""
    return canonical(quantize(value, currency), currency)


# ---------- tax.compute ----------

class ComputeLineIn(ServiceModel):
    line: int = Field(ge=1)
    net: Exact = Field(allow_inf_nan=False)
    quantity: Exact = Field(allow_inf_nan=False)
    taxes: list[str] = Field(default_factory=list)  # the words for the line; empty: nothing said
    # Read only on an invoice that names its place:
    item_id: str | None = None
    no_tax: bool = False  # the words for the line are "no tax"
    # kept: an order's or a quote's rate; kept_listed: a kept rate that the customer's price list gave
    price_from: Literal["own", "said", "listed", "kept", "kept_listed"] | None = None
    rate: Exact | None = Field(default=None, allow_inf_nan=False)  # the price of one unit, as on the line
    label: str | None = Field(default=None, max_length=200)  # the line in the words; else the item's name


class ComputeIn(ServiceModel):
    customer_id: str | None = None
    document: Literal["invoice", "bill", "credit_note"]
    date: dt.date
    lines: list[ComputeLineIn] = Field(default_factory=list)
    currency: str | None = None
    keep_zero: bool = False  # answer a bill's 0.00 taxes too, for a caller that keeps which taxes were named
    # The place of an invoice: a caller that names it gets the tax of each line's item, the till's or the normal
    # tax of the books, and the doubts. A caller that names none gets the answer of before.
    place: Literal["invoice", "till", "shop"] | None = None
    place_taxes: list[str] = Field(default_factory=list)  # the till's own taxes
    kept_from: Literal["order", "quote"] = "order"


class ComputeTaxOut(ServiceModel):
    tax: str
    tax_id: str
    base: AmountText
    amount: AmountText


class WordOut(ServiceModel):
    code: str
    text: str
    figures: list[AmountText]  # each figure of the text, in its order


CHOICE_FIELDS = ("source", "ask", "tell")


class _ChoiceOut(ServiceModel):
    """An answer whose fields of the choice are left out when the caller named no place: the answer of before."""

    @model_serializer(mode="wrap")
    def _leave_out_unsaid(self, handler):
        return {k: v for k, v in handler(self).items() if not (k in CHOICE_FIELDS and v is None)}


class ComputeLineOut(_ChoiceOut):
    line: int
    base: AmountText
    taxes: list[ComputeTaxOut]
    source: str | None = None  # exempt, said, no_tax, shop, item, till, books, missing or none
    ask: list[WordOut] | None = None  # needs the owner's Yes, also within a limit
    tell: list[WordOut] | None = None  # a sentence for the answer of the action


class ByTaxOut(ServiceModel):
    tax: str
    base: AmountText
    amount: AmountText


class ComputeOut(_ChoiceOut):
    lines: list[ComputeLineOut]
    untaxed: AmountText
    by_tax: list[ByTaxOut]
    total: AmountText
    ask: list[WordOut] | None = None  # the doubts of the whole invoice
    tell: list[WordOut] | None = None


def _is_exempt(ctx: Ctx, customer_id: str) -> bool:
    row = ctx.conn.execute(select(rt.tax_exempt_party.c.exempt).where(
        rt.tax_exempt_party.c.company_id == ctx.company_id,
        rt.tax_exempt_party.c.customer_id == customer_id)).first()
    return row is not None and row[0] is True


def _document_currency(ctx: Ctx, said: str | None) -> str:
    """The money the figures arrive in: the document's currency when the caller names one,
    else the books currency."""
    if not said:
        return ctx.currency
    code = said.strip().upper()
    if code not in MINOR_UNITS:
        raise Refusal(f"ERPClaw knows no currency {code}.", "unknown_currency")
    return code


SIDE_KINDS = {"sale": ("sale", "both"), "purchase": ("purchase", "both"), "both": ("both",)}
DOCUMENT_KINDS = {"invoice": SIDE_KINDS["sale"], "credit_note": SIDE_KINDS["sale"], "bill": SIDE_KINDS["purchase"]}


def _choices(versions: list[dict], kinds: tuple[str, ...], day: dt.date) -> list[str]:
    """The distinct names of active taxes of these kinds on the given day."""
    return sorted({v["name"] for v in versions if v["active"] and v["kind"] in kinds
                   and (v["start_date"] is None or v["start_date"] <= day)
                   and (v["end_date"] is None or day <= v["end_date"])})


def _match_fitting(ctx: Ctx, latest: list[dict], said: str, document: str, versions: list[dict],
                   day: dt.date) -> dict:
    """The tax a said name means, among all the taxes. When that is a question between near names on a bill, the
    purchase taxes that can be used on its day answer it if one of them fits alone: a sales tax is no choice
    for a bill. A name that is exact for a tax of the wrong kind still answers with the refusal that names the
    kind."""
    try:
        return match_noted(ctx, latest, said, "tax")
    except Refusal as refused:
        if document != "bill" or not refused.code.endswith("_ambiguous"):
            raise
        names = {n.casefold() for n in _choices(versions, DOCUMENT_KINDS[document], day)}
        fits = [v for v in latest if v["name"].casefold() in names]
        if not fits:
            raise
        try:
            return match_noted(ctx, fits, said, "tax")
        except Refusal:
            raise refused from None


NO_TAX_ON_INVOICE = "This invoice adds no tax. If tax is due, name it and ask for a new card."


def compute_fn(ctx: Ctx, inp: ComputeIn) -> dict:
    """Work out the tax on each line: match each named tax to the version
    valid on the document date, gate it by date and kind, then do the math.
    Bases and amounts round at the document currency's scale, so a foreign
    document keeps its tax in its own money. An invoice that names its place
    lets each line take the tax of its item, of the till or of the books, and
    answers where each line's tax came from and the doubts."""
    currency, day = _document_currency(ctx, inp.currency), inp.date
    for ln in inp.lines:
        if ln.no_tax and ln.taxes:
            raise Refusal(f"Line {ln.line} names a tax and no tax. Name one of them.", "tax_and_no_tax")
    exempt = inp.customer_id is not None and _is_exempt(ctx, inp.customer_id)
    choosing = inp.place is not None and inp.document == "invoice"
    if exempt and not choosing:
        return _untaxed(ctx, inp, currency)
    versions = _company_rates(ctx)
    latest = _latest_versions([v for v in versions if v["active"]])
    matched: dict[str, dict] = {}

    def version_for(said: str) -> dict:
        if said not in matched:
            try:
                found = _match_fitting(ctx, latest, said, inp.document, versions, day)
            except Refusal as refused:
                if refused.code != "tax_unknown":
                    raise
                names = _choices(versions, DOCUMENT_KINDS[inp.document], day)
                raise Refusal(refused.message, "tax_unknown", options=names, field="tax",
                              choices=[{"label": n, "ref": n} for n in names]) from None
            same = [v for v in versions if v["name"].casefold() == found["name"].casefold()]
            valid = [v for v in same if (v["start_date"] is None or v["start_date"] <= day)
                     and (v["end_date"] is None or day <= v["end_date"])]
            if not valid:
                raise Refusal(f"{found['name']} is not valid on {day:%d %b %Y}.", "tax_expired")
            picked = max(valid, key=lambda v: (v["start_date"] is not None, v["start_date"] or dt.date.min))
            if picked["kind"] == "sale" and inp.document == "bill":
                raise Refusal(f"{picked['name']} is a sales tax; it cannot go on a bill.",
                              "tax_not_for_purchase")
            if picked["kind"] == "purchase" and inp.document in ("invoice", "credit_note"):
                raise Refusal(f"{picked['name']} is a purchase tax; it cannot go on an invoice.",
                              "tax_not_for_sale")
            matched[said] = picked
        return matched[said]

    choice = None
    if choosing:
        from .item_tax import Choice  # that module reads the math of this one
        choice = Choice(ctx, inp, versions, version_for, currency, exempt)
    picks: list = []
    out_lines: list[dict] = []
    by_name: dict[str, list] = {}
    untaxed = total = Decimal(0)
    for ln in inp.lines:
        if choice is not None:
            pick = choice.line(ln)
            named = pick.taxes
        else:
            pick = None
            named = [version_for(said) for said in ln.taxes]
        seen: set[str] = set()
        taxes = []
        for version in named:  # one entry per tax: naming it twice counts once
            if version["id"] not in seen:
                seen.add(version["id"])
                taxes.append(version)
        taxes.sort(key=lambda v: v["name"])
        for version in taxes:
            if version["type"] == "fixed" and currency != ctx.currency:
                raise Refusal("A fixed-amount tax on a foreign document is not in ERPClaw yet.",
                              "foreign_fixed_tax_unsupported")
        net = quantize(ln.net, currency)
        line_base, amounts = _included(net, ln.quantity, in_price_order(taxes), currency)
        rows = []
        for version in taxes:
            if version["id"] in amounts:
                base, amount = line_base, amounts[version["id"]]
            else:
                base, amount = line_base, _excluded(line_base, ln.quantity, version, currency)
                amounts[version["id"]] = amount
            if amount == 0 and inp.document == "bill" and not inp.keep_zero:
                # A bill keeps no tax that comes to 0.00 (a 0% rate): it posts no ledger line (the ledger takes
                # no line without a side), no bill document shows it, and the report counts a bill's tax
                # amounts only. An invoice keeps it, so its document shows the tax at 0%.
                continue
            rows.append({"tax": version["name"], "tax_id": version["id"],
                         "base": _text(base, currency), "amount": _text(amount, currency)})
            agg = by_name.setdefault(version["name"], [Decimal(0), Decimal(0)])
            agg[0] += base
            agg[1] += amount
        out_lines.append({"line": ln.line, "base": _text(line_base, currency), "taxes": rows})
        picks.append(pick)
        untaxed += line_base
        total += line_base + sum(amounts.values(), Decimal(0))
    by_tax = [{"tax": name, "base": _text(sums[0], currency), "amount": _text(sums[1], currency)}
              for name, sums in sorted(by_name.items())]
    out = {"lines": out_lines, "untaxed": _text(untaxed, currency), "by_tax": by_tax,
           "total": _text(total, currency)}
    if choice is not None:
        _doubts(ctx, inp, choice, picks, out)
    return out


def _doubts(ctx: Ctx, inp: ComputeIn, choice, picks: list, out: dict) -> None:
    """The words of each line and of the invoice. "No tax" by a word asks only on an invoice without any tax; with
    a tax on another line it stands in the answer. A line that misses its tax asks; when no line has a tax, the one
    sentence of the invoice asks for all of them."""
    has_tax = any(pick.taxes for pick in picks)
    customer = ""
    if inp.customer_id is not None and any(code == "exempt_named" for p in picks for code, _ in p.ask):
        customer = ctx.conn.execute(select(m.party.c.name).where(
            m.party.c.company_id == ctx.company_id, m.party.c.id == inp.customer_id)).scalar_one_or_none() \
            or "The customer"
    no_tax_asked, kept = False, []
    for ln, pick, row in zip(inp.lines, picks, out["lines"]):
        row["source"] = pick.source
        if has_tax:
            pick.tell += [("no_tax_named", facts) for code, facts in pick.ask if code == "no_tax_said"]
            pick.ask = [(code, facts) for code, facts in pick.ask if code != "no_tax_said"]
        else:
            no_tax_asked = no_tax_asked or any(code in ("missing", "no_tax_said") for code, _ in pick.ask)
            pick.ask = [(code, facts) for code, facts in pick.ask if code not in ("missing", "no_tax_said")]
        if any(code == "more_than_kept" for code, _ in pick.tell):
            kept.append((ln, row, pick))
            pick.tell = [(code, facts) for code, facts in pick.tell if code != "more_than_kept"]
        row["ask"], row["tell"] = choice.words(ln, pick, row, customer)
    out["ask"] = [{"code": "no_tax_on_invoice", "text": NO_TAX_ON_INVOICE, "figures": []}] if no_tax_asked else []
    out["tell"] = [choice.more_than_kept(kept)] if kept else []


def _untaxed(ctx: Ctx, inp: ComputeIn, currency: str) -> dict:
    """An exempt customer: no taxes on any line, whatever was named."""
    out_lines = [{"line": ln.line, "base": _text(quantize(ln.net, currency), currency), "taxes": []}
                 for ln in inp.lines]
    untaxed = _text(sum((quantize(ln.net, currency) for ln in inp.lines), Decimal(0)), currency)
    return {"lines": out_lines, "untaxed": untaxed, "by_tax": [], "total": untaxed}


def in_price_order(taxes: list[dict]) -> list[dict]:
    """The taxes of a line that sit in its price, in the order the engine takes them (by name): the
    rounding rest goes to the last of them."""
    return sorted((v for v in taxes if v["price_included"]), key=lambda v: v["name"])


def _included(net: Decimal, quantity: Decimal, versions: list[dict],
              currency: str) -> tuple[Decimal, dict[str, Decimal]]:
    """The taxes included in a line's price, in the line's order, share one base: base = (net - the fixed
    amounts) / (1 + the sum of the percent rates / 100), rounded. Each percent tax is the base times its rate
    and each fixed one its amount times the quantity, rounded; the rounding rest goes to the last included tax
    whose rate is not 0 (a 0% tax stays at 0.00), so the included taxes add up to net - base. Returns the base
    and each tax's amount by version id."""
    if not versions:
        return net, {}
    rates = sum((Decimal(v["rate"]) for v in versions if v["type"] == "percent"), Decimal(0))
    fixed = sum((Decimal(v["fixed_amount"]) * quantity for v in versions if v["type"] == "fixed"), Decimal(0))
    base = quantize((net - fixed) / (1 + rates / 100), currency)
    amounts = {v["id"]: quantize(base * Decimal(v["rate"]) / 100 if v["type"] == "percent"
                                 else Decimal(v["fixed_amount"]) * quantity, currency) for v in versions}
    takers = [v for v in versions if v["type"] != "percent" or Decimal(v["rate"]) != 0]
    if takers:  # only 0% taxes: the base is the net itself and there is no rest
        amounts[takers[-1]["id"]] += net - base - sum(amounts.values(), Decimal(0))
    return base, amounts


def _excluded(base: Decimal, quantity: Decimal, version: dict, currency: str) -> Decimal:
    """A price-excluded tax on the line base: percent of the base, or fixed times quantity."""
    if version["type"] == "percent":
        return quantize(base * Decimal(version["rate"]) / 100, currency)
    return quantize(Decimal(version["fixed_amount"]) * quantity, currency)


# ---------- tax.store ----------

class StoreTaxIn(ServiceModel):
    tax_id: str
    base: Exact = Field(allow_inf_nan=False)
    amount: Exact = Field(allow_inf_nan=False)


class StoreLineIn(ServiceModel):
    line_no: int = Field(ge=1)
    line_id: str
    owner_type: Literal["sales_invoice_line", "sales_credit_note_line", "bill_line", "supplier_credit_line"]
    taxes: list[StoreTaxIn] = Field(default_factory=list)


class StoreIn(ServiceModel):
    voucher_type: str
    voucher_id: str
    posting_date: dt.date
    direction: Literal["in", "out"]
    lines: list[StoreLineIn] = Field(default_factory=list)
    currency: str | None = None


class StoreOut(ServiceModel):
    lines: int
    taxes: int


def store_fn(ctx: Ctx, inp: StoreIn) -> dict:
    """Store the link row and the base/tax report rows for what ``compute``
    returned. The commit already validated; amounts must arrive canonical.
    Rows carry the document's currency, so a foreign document's tax keeps its
    own money and scale. Not idempotent: storing a voucher twice raises the
    unique violation."""
    currency = _document_currency(ctx, inp.currency)
    pairs = 0
    for ln in inp.lines:
        for tax in ln.taxes:
            base = to_amount(tax.base, currency, allow_negative=True)
            amount = to_amount(tax.amount, currency, allow_negative=True)
            ctx.conn.execute(lt.tax_line_tax.insert().values(
                id=new_id(), company_id=ctx.company_id, owner_type=ln.owner_type,
                owner_line_id=ln.line_id, tax_rate_id=tax.tax_id))
            ctx.conn.execute(lt.tax_line.insert().values(
                id=new_id(), company_id=ctx.company_id, voucher_type=inp.voucher_type,
                voucher_id=inp.voucher_id, line_no=ln.line_no, tax_rate_id=tax.tax_id, kind="base",
                currency=currency, base=base, amount=base, direction=inp.direction,
                posting_date=inp.posting_date))
            ctx.conn.execute(lt.tax_line.insert().values(
                id=new_id(), company_id=ctx.company_id, voucher_type=inp.voucher_type,
                voucher_id=inp.voucher_id, line_no=ln.line_no, tax_rate_id=tax.tax_id, kind="tax",
                currency=currency, base=base, amount=amount, direction=inp.direction,
                posting_date=inp.posting_date))
            pairs += 1
    return {"lines": len(inp.lines), "taxes": pairs}


# ---------- tax.remove_unposted ----------

class RemoveUnpostedIn(ServiceModel):
    voucher_type: str = Field(min_length=1)
    voucher_id: str = Field(min_length=1)
    voucher_line_ids: list[str] = Field(default_factory=list)


class RemoveUnpostedOut(ServiceModel):
    removed: int = Field(ge=0)


_VOUCHER_LINES = {
    "supplier_bill": ("bill_line", "purchases.voucher_line_ids"),
    "sales_invoice": ("sales_invoice_line", "sales.voucher_line_ids"),
    "sales_credit_note": ("sales_credit_note_line", "sales.voucher_line_ids"),
}


def remove_unposted_fn(ctx: Ctx, inp: RemoveUnpostedIn) -> dict:
    """Remove the link and report rows of a voucher that has no posting, as a draft's child rows go with the
    draft. A voucher with a posting is refused and nothing is removed."""
    posted = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == inp.voucher_type,
        m.posting.c.voucher_id == inp.voucher_id)).first()
    if posted is not None:
        raise Refusal("That voucher is posted, so its tax rows stay.", "voucher_posted")
    owner, service = _VOUCHER_LINES.get(inp.voucher_type, (None, None))
    ids = []
    if service is not None:
        ids = call_service(ctx, "tax", service, {
            "voucher_type": inp.voucher_type, "voucher_id": inp.voucher_id})["line_ids"]
    if "voucher_line_ids" in inp.model_fields_set:
        if set(inp.voucher_line_ids) != set(ids):
            raise Refusal("The line IDs must match the lines of that voucher.", "voucher_lines_mismatch")
        ids = inp.voucher_line_ids
    res = ctx.conn.execute(lt.tax_line.delete().where(
        lt.tax_line.c.company_id == ctx.company_id,
        lt.tax_line.c.voucher_type == inp.voucher_type,
        lt.tax_line.c.voucher_id == inp.voucher_id))
    line_n = res.rowcount or 0
    link_n = 0
    if ids:
        res_link = ctx.conn.execute(lt.tax_line_tax.delete().where(
            lt.tax_line_tax.c.company_id == ctx.company_id,
            lt.tax_line_tax.c.owner_type == owner,
            lt.tax_line_tax.c.owner_line_id.in_(ids)))
        link_n = res_link.rowcount or 0
    return {"removed": line_n + link_n}


class SeedRateFactsIn(ServiceModel):
    pass


class SeedRateFact(ServiceModel):
    name: str
    liability_account_id: str


class SeedRateFactsOut(ServiceModel):
    rows: list[SeedRateFact]


def seed_rate_facts(ctx: Ctx, inp: SeedRateFactsIn) -> dict:
    """Names already taken and the accounts used by the company's tax rates."""
    table = rt.tax_rate
    rows = ctx.conn.execute(select(table.c.name, table.c.liability_account_id).where(
        table.c.company_id == ctx.company_id).distinct().order_by(table.c.name, table.c.liability_account_id))
    return {"rows": [{"name": name, "liability_account_id": account} for name, account in rows]}


class SeedRateIn(ServiceModel):
    name: str = Field(min_length=1, max_length=60)
    rate: str = Field(max_length=7, pattern=r"^(0|[1-9][0-9]*)(\.[0-9]{1,3})?$")
    liability_account_id: str = Field(min_length=1, max_length=36)
    source: str | None = None
    checked_on: dt.date | None = None


class AddRatesIn(ServiceModel):
    rates: list[SeedRateIn]


class AddRatesOut(ServiceModel):
    rates: list[str]


def _check_seed_account(ctx: Ctx, row: SeedRateIn) -> None:
    """Require the live, dedicated liability leaf allocated for this rate."""
    account = m.account
    liabilities = select(account.c.id).where(
        account.c.company_id == ctx.company_id, account.c.number == "2000",
        account.c.is_group.is_(True), account.c.frozen.is_(False)).scalar_subquery()
    rate = rt.tax_rate
    already_used = select(rate.c.id).where(
        rate.c.company_id == ctx.company_id, rate.c.liability_account_id == row.liability_account_id).exists()
    number = ctx.conn.execute(select(account.c.number).where(
        account.c.company_id == ctx.company_id, account.c.id == row.liability_account_id,
        account.c.parent_id == liabilities, account.c.name == f"{ACCOUNT_PREFIX}{row.name}",
        account.c.root_type == "liability", account.c.normal_side == "credit", account.c.account_type.is_(None),
        account.c.is_group.is_(False), account.c.frozen.is_(False), ~already_used)).scalar_one_or_none()
    if number is None or not re.fullmatch(r"[0-9]{4}", number) or not ACCOUNT_LOW <= int(number) <= ACCOUNT_HIGH:
        raise Refusal("The seed rate needs its own tax liability account.", "tax_account_invalid")


def add_rates(ctx: Ctx, inp: AddRatesIn) -> dict:
    """Insert new seed rates in input order inside the caller's approved commit."""
    if ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id).limit(1)).first() is not None:
        raise Refusal("Rates cannot be seeded once postings exist.", "postings_exist")
    table = rt.tax_rate
    have = {name.casefold() for name in ctx.conn.execute(select(table.c.name).where(
        table.c.company_id == ctx.company_id)).scalars()}
    added = []
    for row in inp.rates:
        name = row.name.casefold()
        if name in have:
            continue
        _check_percent(Decimal(row.rate))
        _check_seed_account(ctx, row)
        ctx.conn.execute(table.insert().values(
            id=new_id(), company_id=ctx.company_id, name=row.name, kind="sale", type="percent",
            rate=row.rate, fixed_amount=None, price_included=False, start_date=None, end_date=None,
            active=True, liability_account_id=row.liability_account_id, source=row.source, checked_on=row.checked_on))
        have.add(name)
        added.append(row.name)
    return {"rates": added}


# Neither NUL nor a surrogate code point can occur in PostgreSQL UTF-8 text.
_UNSTORABLE_TEXT = re.compile(r"[\x00\ud800-\udfff]")


class RateFacts(ServiceModel):
    name: str
    price_included: bool
    rate: str | None
    liability_account_id: str


class RatesByIdIn(ServiceModel):
    rate_ids: list[str]


class RateVersion(RateFacts):
    id: str


class RatesByIdOut(ServiceModel):
    rows: list[RateVersion]


def rates_by_id(ctx: Ctx, inp: RatesByIdIn) -> dict:
    """Reads the named tax rate versions and their liability accounts."""
    ids = list(dict.fromkeys(rate_id for rate_id in inp.rate_ids if not _UNSTORABLE_TEXT.search(rate_id)))
    if not ids:
        return {"rows": []}
    rate = rt.tax_rate.c
    filters = dialect.id_filters(ctx.conn, rate.id, ids)
    rows = []
    for among in filters:
        query = select(rate.id, rate.name, rate.price_included, rate.rate, rate.liability_account_id).where(
            rate.company_id == ctx.company_id, among).order_by(rate.id)
        rows.extend({str(key): value for key, value in row.items()} for row in ctx.conn.execute(query).mappings())
    if len(filters) > 1:  # each slice came in order; put the whole back in it
        rows.sort(key=lambda row: row["id"])
    return {"rows": rows}


class StoredLinesIn(ServiceModel):
    voucher_type: str
    voucher_id: str


class StoredTaxLine(RateFacts):
    id: str
    line_no: int
    kind: Literal["base", "tax"]
    tax_rate_id: str
    currency: str
    base: str
    amount: str


class StoredLinesOut(ServiceModel):
    rows: list[StoredTaxLine]


class StoredLinesBatchIn(ServiceModel):
    vouchers: list[StoredLinesIn]


class VoucherTaxLine(StoredTaxLine):
    voucher_type: str
    voucher_id: str


class StoredLinesBatchOut(ServiceModel):
    rows: list[VoucherTaxLine]


def _stored_lines(ctx: Ctx, vouchers: list[StoredLinesIn], *, include_voucher: bool) -> dict:
    pairs = dict.fromkeys((v.voucher_type, v.voucher_id) for v in vouchers
                          if not _UNSTORABLE_TEXT.search(v.voucher_type) and not _UNSTORABLE_TEXT.search(v.voucher_id))
    if not pairs:
        return {"rows": []}
    line, rate = lt.tax_line.c, rt.tax_rate.c
    query = select(
        line.id, line.line_no, line.kind, line.tax_rate_id, line.currency,
        cast(line.base, String).label("base"), cast(line.amount, String).label("amount"),
        rate.name, rate.price_included, rate.rate, rate.liability_account_id,
    ).select_from(lt.tax_line.join(rt.tax_rate, (line.company_id == rate.company_id) & (line.tax_rate_id == rate.id)))
    if include_voucher:
        query = query.add_columns(line.voucher_type, line.voucher_id)
    filters = dialect.pair_filters(ctx.conn, line.voucher_type, line.voucher_id, pairs)
    rows = []
    for among in filters:
        chunk_query = query.where(line.company_id == ctx.company_id, among).order_by(
            line.voucher_type, line.voucher_id, line.line_no, line.tax_rate_id, line.kind)
        rows.extend({str(key): value for key, value in row.items()}
                    for row in ctx.conn.execute(chunk_query).mappings())
    if len(filters) > 1 and include_voucher:
        rows.sort(key=lambda row: (row["voucher_type"], row["voucher_id"], row["line_no"],
                                   row["tax_rate_id"], row["kind"]))
    return {"rows": rows}


def stored_lines(ctx: Ctx, inp: StoredLinesIn) -> dict:
    """Reads all stored tax rows for one voucher and the facts of the rate versions they cite."""
    return _stored_lines(ctx, [inp], include_voucher=False)


def stored_lines_batch(ctx: Ctx, inp: StoredLinesBatchIn) -> dict:
    """Reads the stored tax rows of several vouchers in one call, including historical rows."""
    return _stored_lines(ctx, inp.vouchers, include_voucher=True)


class ExemptRowIn(ServiceModel):
    customer_id: str


class ExemptRowOut(ServiceModel):
    id: str | None


def exempt_row(ctx: Ctx, inp: ExemptRowIn) -> dict:
    """Finds the stored tax exemption row for one customer."""
    if _UNSTORABLE_TEXT.search(inp.customer_id):
        return {"id": None}
    party = rt.tax_exempt_party.c
    found = ctx.conn.execute(select(party.id).where(
        party.company_id == ctx.company_id, party.customer_id == inp.customer_id)).scalar_one_or_none()
    return {"id": found}


def _iso_day(value: object) -> dt.date:
    if isinstance(value, str):
        day = dt.date.fromisoformat(value)
        if value == day.isoformat():
            return day
    raise ValueError("Use an ISO date in YYYY-MM-DD form.")


class ChoicesOnIn(ServiceModel):
    date: Annotated[dt.date, BeforeValidator(_iso_day)]
    side: Literal["sale", "purchase", "both"]
    usable_only: bool = True  # False: every tax of the side by name, switched off or out of its dates too


class ChoicesOnOut(ServiceModel):
    names: list[str]


def choices_on(ctx: Ctx, inp: ChoicesOnIn) -> dict:
    """Lists the active tax choices for a day and side, or every tax name of the side."""
    versions, kinds = _company_rates(ctx), SIDE_KINDS[inp.side]
    if not inp.usable_only:
        return {"names": sorted({v["name"] for v in versions if v["kind"] in kinds})}
    return {"names": _choices(versions, kinds, inp.date)}


class AccountTaxesIn(ServiceModel):
    account_id: str


class AccountTaxesOut(ServiceModel):
    names: list[str]


def account_taxes(ctx: Ctx, inp: AccountTaxesIn) -> dict:
    """The names of the taxes whose liability account is this account, each once, in order."""
    if _UNSTORABLE_TEXT.search(inp.account_id):
        return {"names": []}
    rate = rt.tax_rate.c
    names = ctx.conn.execute(select(rate.name).where(
        rate.company_id == ctx.company_id, rate.liability_account_id == inp.account_id).distinct()).scalars().all()
    return {"names": sorted(names, key=lambda n: (n.casefold(), n))}


SERVICES = [
    Service("account_taxes", "read", AccountTaxesIn, AccountTaxesOut, account_taxes),
    Service("compute", "read", ComputeIn, ComputeOut, compute_fn),
    Service("store", "write", StoreIn, StoreOut, store_fn),
    Service("remove_unposted", "write", RemoveUnpostedIn, RemoveUnpostedOut, remove_unposted_fn),
    Service("seed_rate_facts", "read", SeedRateFactsIn, SeedRateFactsOut, seed_rate_facts),
    Service("add_rates", "write", AddRatesIn, AddRatesOut, add_rates),
    Service("rates_by_id", "read", RatesByIdIn, RatesByIdOut, rates_by_id, read_when_disabled=True),
    Service("stored_lines", "read", StoredLinesIn, StoredLinesOut, stored_lines, read_when_disabled=True),
    Service("exempt_row", "read", ExemptRowIn, ExemptRowOut, exempt_row),
    Service("choices_on", "read", ChoicesOnIn, ChoicesOnOut, choices_on),
    Service("stored_lines_batch", "read", StoredLinesBatchIn, StoredLinesBatchOut, stored_lines_batch,
            read_when_disabled=True),
]
