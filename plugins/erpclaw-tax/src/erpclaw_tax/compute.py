"""The tax compute core: ``tax.compute`` works out the tax on each line, ``tax.store``
stores the link and report rows. Sales and later bills call these services;
this module holds them once.

``compute`` is a read: pure math over the dated rate versions, run in preview
and commit. ``store`` is a write: commit only, storing what ``compute``
returned. Money crosses both ways as canonical decimal text, never floats.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, new_id
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.masters import _match
from erpclaw_core.money import MINOR_UNITS, canonical, quantize, to_amount, to_decimal

from . import tables_lines as lt
from . import tables_rates as rt
from .rates import _company_rates, _latest_versions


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
    taxes: list[str] = Field(default_factory=list)


class ComputeIn(ServiceModel):
    customer_id: str | None = None
    document: Literal["invoice", "bill", "credit_note"]
    date: dt.date
    lines: list[ComputeLineIn] = Field(default_factory=list)
    currency: str | None = None


class ComputeTaxOut(ServiceModel):
    tax: str
    tax_id: str
    base: AmountText
    amount: AmountText


class ComputeLineOut(ServiceModel):
    line: int
    base: AmountText
    taxes: list[ComputeTaxOut]


class ByTaxOut(ServiceModel):
    tax: str
    base: AmountText
    amount: AmountText


class ComputeOut(ServiceModel):
    lines: list[ComputeLineOut]
    untaxed: AmountText
    by_tax: list[ByTaxOut]
    total: AmountText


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


DOCUMENT_KINDS = {"invoice": ("sale", "both"), "credit_note": ("sale", "both"), "bill": ("purchase", "both")}


def _kind_choices(versions: list[dict], document: str, day: dt.date) -> list[str]:
    """The active taxes valid on the document's day that its kind takes, sorted, each name once: the choices an
    unmatched tax name comes back with. A tax of the other kind is never offered; named exactly, it keeps its own
    refusal."""
    kinds = DOCUMENT_KINDS[document]
    return sorted({v["name"] for v in versions if v["active"] and v["kind"] in kinds
                   and (v["start_date"] is None or v["start_date"] <= day)
                   and (v["end_date"] is None or day <= v["end_date"])})


def compute_fn(ctx: Ctx, inp: ComputeIn) -> dict:
    """Work out the tax on each line: match each named tax to the version
    valid on the document date, gate it by date and kind, then do the math.
    Bases and amounts round at the document currency's scale, so a foreign
    document keeps its tax in its own money."""
    currency, day = _document_currency(ctx, inp.currency), inp.date
    if inp.customer_id is not None and _is_exempt(ctx, inp.customer_id):
        return _untaxed(ctx, inp, currency)
    versions = _company_rates(ctx)
    latest = _latest_versions([v for v in versions if v["active"]])
    matched: dict[str, dict] = {}

    def version_for(said: str) -> dict:
        if said not in matched:
            try:
                found = _match(latest, said, "tax")
            except Refusal as refused:
                if refused.code != "tax_unknown":
                    raise
                names = _kind_choices(versions, inp.document, day)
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

    out_lines: list[dict] = []
    by_name: dict[str, list] = {}
    untaxed = total = Decimal(0)
    for ln in inp.lines:
        seen: set[str] = set()
        taxes = []
        for said in ln.taxes:  # one entry per tax: naming it twice counts once
            version = version_for(said)
            if version["id"] not in seen:
                seen.add(version["id"])
                taxes.append(version)
        taxes.sort(key=lambda v: v["name"])
        for version in taxes:
            if version["type"] == "fixed" and currency != ctx.currency:
                raise Refusal("A fixed-amount tax on a foreign document is not in ERPClaw yet.",
                              "foreign_fixed_tax_unsupported")
        net = quantize(ln.net, currency)
        line_base, amounts = _included(net, ln.quantity, [v for v in taxes if v["price_included"]], currency)
        rows = []
        for version in taxes:
            if version["id"] in amounts:
                base, amount = line_base, amounts[version["id"]]
            else:
                base, amount = line_base, _excluded(line_base, ln.quantity, version, currency)
                amounts[version["id"]] = amount
            if amount == 0 and inp.document == "bill":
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
        untaxed += line_base
        total += line_base + sum(amounts.values(), Decimal(0))
    by_tax = [{"tax": name, "base": _text(sums[0], currency), "amount": _text(sums[1], currency)}
              for name, sums in sorted(by_name.items())]
    return {"lines": out_lines, "untaxed": _text(untaxed, currency), "by_tax": by_tax,
            "total": _text(total, currency)}


def _untaxed(ctx: Ctx, inp: ComputeIn, currency: str) -> dict:
    """An exempt customer: no taxes on any line, whatever was named."""
    out_lines = [{"line": ln.line, "base": _text(quantize(ln.net, currency), currency), "taxes": []}
                 for ln in inp.lines]
    untaxed = _text(sum((quantize(ln.net, currency) for ln in inp.lines), Decimal(0)), currency)
    return {"lines": out_lines, "untaxed": untaxed, "by_tax": [], "total": untaxed}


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
    owner_type: Literal["sales_invoice_line", "sales_credit_note_line", "bill_line"]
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


class RemoveUnpostedOut(ServiceModel):
    removed: int = Field(ge=0)


_VOUCHER_LINES = {
    "supplier_bill": ("purchase_bill_line", "bill_id", "bill_line"),
    "sales_invoice": ("sales_invoice_line", "invoice_id", "sales_invoice_line"),
    "sales_credit_note": ("sales_credit_note_line", "credit_note_id", "sales_credit_note_line"),
}


def remove_unposted_fn(ctx: Ctx, inp: RemoveUnpostedIn) -> dict:
    """Remove the link and report rows of a voucher that has no posting, as a draft's child rows go with the
    draft. A voucher with a posting is refused and nothing is removed."""
    from erpclaw_core import models as m
    from erpclaw_core.db import metadata

    posted = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == inp.voucher_type,
        m.posting.c.voucher_id == inp.voucher_id)).first()
    if posted is not None:
        raise Refusal("That voucher is posted, so its tax rows stay.", "voucher_posted")
    res = ctx.conn.execute(lt.tax_line.delete().where(
        lt.tax_line.c.company_id == ctx.company_id,
        lt.tax_line.c.voucher_type == inp.voucher_type,
        lt.tax_line.c.voucher_id == inp.voucher_id))
    line_n = res.rowcount or 0
    link_n = 0
    mapped = _VOUCHER_LINES.get(inp.voucher_type)
    if mapped is not None:
        table_name, fk, owner = mapped
        parent = metadata.tables.get(table_name)
        if parent is not None and fk in parent.c:
            ids = list(ctx.conn.execute(select(parent.c.id).where(
                parent.c.company_id == ctx.company_id,
                parent.c[fk] == inp.voucher_id)).scalars())
            if ids:
                res_link = ctx.conn.execute(lt.tax_line_tax.delete().where(
                    lt.tax_line_tax.c.company_id == ctx.company_id,
                    lt.tax_line_tax.c.owner_type == owner,
                    lt.tax_line_tax.c.owner_line_id.in_(ids)))
                link_n = res_link.rowcount or 0
    return {"removed": line_n + link_n}


SERVICES = [
    Service("compute", "read", ComputeIn, ComputeOut, compute_fn),
    Service("store", "write", StoreIn, StoreOut, store_fn),
    Service("remove_unposted", "write", RemoveUnpostedIn, RemoveUnpostedOut, remove_unposted_fn),
]
