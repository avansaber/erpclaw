"""Tax rates: the rate store and its four actions.

Each tax gets its own liability account under Liabilities (2000),
numbered 2210-2299, taken at commit. A tax keeps dated versions of its
rate: `change_tax_rate` closes the latest version and inserts a new one,
so posted lines keep their meaning. Nothing here posts to the books.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, model_validator
from sqlalchemy import select

from erpclaw_core import accounts
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customer_label, find_customer, match_noted

from . import tables_lines as lt
from . import tables_rates as t

ACCOUNT_PREFIX = "Tax payable \u2014 "
ACCOUNT_LOW, ACCOUNT_HIGH = 2210, 2299


def _no_float(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


Exact = Annotated[Decimal, BeforeValidator(_no_float)]


def _rate_text(v: Decimal) -> str:
    """Percent text with trailing zeros stripped ("6.50" -> "6.5")."""
    s = format(v, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _check_percent(v: Decimal) -> str:
    """A percent rate, 0 to 100 with up to 3 places, as stored text."""
    if not v.is_finite() or v < 0 or v > 100:
        raise Refusal("A percent rate is between 0 and 100.", "tax_rate_bad")
    text = _rate_text(v)
    if len(text.partition(".")[2]) > 3:
        raise Refusal("A percent rate is between 0 and 100.", "tax_rate_bad")
    return text


def _check_fixed(v: Decimal) -> str:
    """A fixed amount per unit, zero or more, as stored text."""
    if not v.is_finite() or v < 0:  # the schema refuses these first; this is the backstop
        raise Refusal("A fixed amount is zero or more.", "tax_fixed_bad")
    return "0" if v == 0 else format(v, "f")


def _company_rates(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.tax_rate).where(
        t.tax_rate.c.company_id == ctx.company_id)).mappings()]


def _start_key(row: dict) -> tuple[bool, date]:
    """Versions oldest first; an undated version is the oldest (only the first can be undated)."""
    return (row["start_date"] is not None, row["start_date"] or date.min)


def _latest_versions(rows: list[dict]) -> list[dict]:
    """The latest-start version of each company tax name (names are unique case-insensitively)."""
    by_name: dict[str, dict] = {}
    for row in sorted(rows, key=_start_key):
        by_name[row["name"].casefold()] = row
    return list(by_name.values())


def _shown_rate(kind: str, rate: str | None, fixed: str | None) -> str:
    return f"{rate}%" if kind == "percent" else f"{fixed} per unit"


def _validity(start: date | None, end: date | None) -> str:
    if start is not None and end is not None:
        return f"{start:%d %b %Y} to {end:%d %b %Y}"
    if start is not None:
        return f"from {start:%d %b %Y}"
    if end is not None:
        return f"until {end:%d %b %Y}"
    return "undated"


def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed write by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


def _tax_in_use(ctx: Ctx, version_ids: list[str]) -> bool:
    """Whether any version has unposted usage: a tax_line row whose voucher has no core posting."""
    table = lt.tax_line
    lines = ctx.conn.execute(select(table.c.voucher_type, table.c.voucher_id).where(
        table.c.company_id == ctx.company_id, table.c.tax_rate_id.in_(version_ids))).all()
    for voucher_type, voucher_id in lines:
        posted = ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == voucher_type,
            m.posting.c.voucher_id == voucher_id)).first()
        if posted is None:
            return True
    return False


# ---------- add_tax_rate ----------

class AddTaxRate(Input):
    name: str = Field(min_length=1, max_length=60, description="The tax name exactly as the owner said it.")
    kind: Literal["sale", "purchase", "both"] = Field(
        default="sale", description="sale goes on invoices, purchase on bills, both on either.")
    rate: Exact | None = Field(
        default=None, allow_inf_nan=False, description="The percent rate, e.g. 6 for 6 percent.")
    fixed: Exact | None = Field(
        default=None, ge=0, allow_inf_nan=False, description="A fixed amount per unit instead of a percent.")
    price_included: bool = Field(default=False, description="true only if prices already include this tax.")
    start: date | None = Field(default=None, description="First date the rate applies (ISO).")
    end: date | None = Field(default=None, description="Last date the rate applies (ISO).")

    @model_validator(mode="after")
    def _one_of_rate_fixed(self):
        if self.rate is None and self.fixed is None:
            raise ValueError("a tax needs a percent rate or a fixed amount")
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Storing a rate posts nothing, so it takes no business date (start/end are its validity window)."""
        return True


def _plan_add(ctx: Ctx, inp: AddTaxRate) -> dict:
    """Everything the add was checked against: the checks run again at commit under its locks."""
    if any(r["name"].casefold() == inp.name.casefold() for r in _company_rates(ctx)):
        raise Refusal(f"A tax called {inp.name} already exists.", "tax_name_taken")
    if inp.rate is not None and inp.fixed is not None:
        raise Refusal("A tax is a percent or a fixed amount, not both.", "tax_both_given")
    if inp.rate is not None:
        kind, rate, fixed = "percent", _check_percent(inp.rate), None
    else:
        kind, rate, fixed = "fixed", None, _check_fixed(inp.fixed)
    if inp.start is not None and inp.end is not None and inp.end < inp.start:
        raise Refusal("The end date is before the start date.", "tax_dates_bad")
    return {"type": kind, "rate": rate, "fixed": fixed}


def preview_add_tax_rate(ctx: Ctx, inp: AddTaxRate) -> Preview:
    plan = _plan_add(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Name", inp.name)
    sh.line("Kind", inp.kind)
    sh.line("Rate", _shown_rate(plan["type"], plan["rate"], plan["fixed"]))
    sh.line("Prices", "include tax" if inp.price_included else "exclude tax")
    if inp.start is not None or inp.end is not None:
        sh.line("Valid", _validity(inp.start, inp.end))
    sh.line("Account", f"Creates {ACCOUNT_PREFIX}{inp.name} under 2000")
    sh.book("Nothing posts to the books. The rate is stored for future lines.")
    sh.title("Add a tax rate")
    return Preview(sh.card(), state_token("add", inp.name, inp.kind, plan["type"], plan["rate"], plan["fixed"],
                                     inp.price_included, inp.start, inp.end))


def commit_add_tax_rate(ctx: Ctx, inp: AddTaxRate, key: str) -> Result:
    plan = _plan_add(ctx, inp)
    number = accounts.next_account_number(ctx, ACCOUNT_LOW, ACCOUNT_HIGH, step=1)
    acct = accounts.create_account(ctx, number=number, name=f"{ACCOUNT_PREFIX}{inp.name}", root="liability",
                                   parent="2000", account_type=None)
    rid = new_id()
    ctx.conn.execute(t.tax_rate.insert().values(
        id=rid, company_id=ctx.company_id, name=inp.name, kind=inp.kind, type=plan["type"], rate=plan["rate"],
        fixed_amount=plan["fixed"], price_included=inp.price_included, start_date=inp.start, end_date=inp.end,
        active=True, liability_account_id=acct["id"], source=None, checked_on=None))
    audit(ctx, "add_tax_rate", "tax_rate", rid, detail={"name": inp.name, "account": number})
    on = {"sale": "sales", "purchase": "purchases", "both": "sales and purchases"}[inp.kind]
    shown = _shown_rate(plan["type"], plan["rate"], plan["fixed"])
    from . import item_tax
    hint = item_tax.hint_words(ctx) if item_tax.sale_taxes_live(ctx) >= 2 else ""
    return Result(f"Added tax {inp.name}: {shown} on {on}. Account {number} {ACCOUNT_PREFIX}{inp.name}."
                  + (f" {hint}" if hint else ""), {"name": inp.name, "account": number})


def read_set_add_tax_rate(ctx: Ctx, inp: AddTaxRate) -> list[tuple[str, str]]:
    rows = _company_rates(ctx)
    held = ctx.conn.execute(select(m.account.c.id, m.account.c.number).where(
        m.account.c.company_id == ctx.company_id)).all()
    in_range = [a.id for a in held if a.number.isdigit() and ACCOUNT_LOW <= int(a.number) <= ACCOUNT_HIGH]
    return [("company", ctx.company_id), *((("tax_rate", r["id"]) for r in rows)),
            *(("account", aid) for aid in in_range)]


# ---------- change_tax_rate ----------

class ChangeTaxRate(Input):
    tax: str = Field(min_length=1, max_length=60, description="The tax name as the owner said it.")
    name: str | None = Field(default=None, min_length=1, max_length=60, description="New name.")
    rate: Exact | None = Field(
        default=None, allow_inf_nan=False, description="New percent rate (needs start).")
    fixed: Exact | None = Field(
        default=None, ge=0, allow_inf_nan=False, description="New fixed amount per unit (needs start).")
    start: date | None = Field(default=None, description="First date the new rate applies (ISO).")
    end: date | None = Field(default=None, description="New last date (ISO).")
    active: bool | None = Field(default=None, description="false only to switch the tax off.")
    only_this_one: bool = Field(
        default=False, description="true only when a new rate is for this form alone. By default a new rate "
                                    "changes both forms of a tax that has two (in the price, on top).")

    @model_validator(mode="after")
    def _start_needs_a_new_rate(self):
        if self.start is not None and self.rate is None and self.fixed is None:
            raise ValueError("a start date needs a new rate or fixed amount")
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Changing a rate posts nothing, so it takes no business date."""
        return True


@dataclass
class ChangePlan:
    versions: list[dict]  # every version of the name, oldest first
    new_name: str | None
    new_type: str | None  # "percent"/"fixed" with a new rate, else None
    new_rate: str | None
    new_fixed: str | None
    other: list[dict] | None = None  # every version of the other form, when a new rate changes both forms
    kept: dict | None = None  # the latest version of the other form that keeps its rate (only_this_one)
    holding: int = 0  # items that hold the tax for sales, when it is switched off
    holding_purchase: int = 0  # items that hold the tax for purchases, when it is switched off
    normal: bool = False  # the tax is the normal tax of the books, when it is switched off

    @property
    def current(self) -> dict:
        return self.versions[-1]


def _plan_change(ctx: Ctx, inp: ChangeTaxRate) -> ChangePlan:
    rows = _company_rates(ctx)
    matched = match_noted(ctx, _latest_versions(rows), inp.tax, "tax")
    versions = sorted([r for r in rows if r["name"].casefold() == matched["name"].casefold()], key=_start_key)
    current = versions[-1]
    if inp.rate is not None and inp.fixed is not None:
        raise Refusal("A tax is a percent or a fixed amount, not both.", "tax_both_given")
    new_type = new_rate = new_fixed = None
    if inp.rate is not None:
        new_type, new_rate = "percent", _check_percent(inp.rate)
    elif inp.fixed is not None:
        new_type, new_fixed = "fixed", _check_fixed(inp.fixed)
    if new_type is not None:
        if inp.start is None or inp.start <= ctx.today:
            raise Refusal("A new rate cannot start on or before today. Nothing was changed.",
                          "tax_rate_past")
        if inp.end is not None and inp.end < inp.start:
            raise Refusal("The end date is before the start date.", "tax_dates_bad")
    elif inp.end is not None and current["start_date"] is not None and inp.end < current["start_date"]:
        raise Refusal("The end date is before the start date.", "tax_dates_bad")
    new_name = None
    if inp.name is not None and inp.name != current["name"]:
        if any(r["name"].casefold() == inp.name.casefold()
               for r in _latest_versions(rows) if r["name"].casefold() != current["name"].casefold()):
            raise Refusal(f"A tax called {inp.name} already exists.", "tax_name_taken")
        new_name = inp.name
    if inp.name is None and new_type is None and inp.end is None and inp.active is None:
        raise Refusal(f"Say what should change about {current['name']}: its name, rate, end date or active.",
                      "change_missing")
    if inp.active is False and _tax_in_use(ctx, [v["id"] for v in versions]):
        raise Refusal("That tax is on a draft invoice or bill; finish or cancel the draft first.", "tax_in_use")
    plan = ChangePlan(versions, new_name, new_type, new_rate, new_fixed)
    from . import item_tax
    if new_type is not None:
        partner = item_tax.known_partners(ctx).get(current["name"].casefold())
        if partner is not None:
            theirs = sorted([r for r in rows if r["name"].casefold() == partner], key=_start_key)
            if new_type == "fixed" or inp.only_this_one:
                plan.kept = theirs[-1]
            elif theirs[-1]["type"] == "percent" and theirs[-1]["active"]:
                if theirs[-1]["start_date"] is not None and theirs[-1]["start_date"] >= inp.start:
                    raise Refusal(f"{theirs[-1]['name']} has a rate from {theirs[-1]['start_date']:%d %b %Y} "
                                  "already, so both forms cannot start on that day. Choose another start, or "
                                  "send only_this_one.", "tax_rate_other_form")
                plan.other = theirs
            else:
                plan.kept = theirs[-1]
    if inp.active is False:
        name = current["name"].casefold()
        held = item_tax.holders(ctx, (item_tax.SIDE,)).get(name, set())
        plan.holding = len({i for i in held if i is not None})
        plan.normal = None in held
        plan.holding_purchase = len(item_tax.holders(ctx, (item_tax.PURCHASE,)).get(name, set()) - {None})
    return plan


def _both_words(plan: ChangePlan, start: date) -> str:
    """The sentence of a new rate that reaches both forms of a tax."""
    one, two = plan.current, plan.other[-1]
    new = f"{plan.new_rate}%"
    if one["rate"] == two["rate"]:
        change = f"from {one['rate']}% to {new}"
    else:
        change = f"{one['name']} from {one['rate']}% and {two['name']} from {two['rate']}%, both to {new}"
    return f"Both forms change on {start:%d %b %Y}: {one['name']} and {two['name']}, {change}."


def _kept_words(plan: ChangePlan) -> str:
    kept = plan.kept
    return f"{kept['name']} keeps {_shown_rate(kept['type'], kept['rate'], kept['fixed_amount'])}."


def _holding_words(n: int) -> str:
    if n == 1:
        return "1 item holds this tax. Its sales stop until it gets another one."
    return f"{n} items hold this tax. Their sales stop until they get another one."


def _holding_purchase_words(n: int) -> str:
    if n == 1:
        return "1 item holds this tax for purchases. Its purchase orders stop until it gets another one."
    return f"{n} items hold this tax for purchases. Their purchase orders stop until they get another one."


NORMAL_WORDS = "It is the normal tax of these books."


def _end_text(end: date | None) -> str:
    return f"{end:%d %b %Y}" if end is not None else "no end"


def preview_change_tax_rate(ctx: Ctx, inp: ChangeTaxRate) -> Preview:
    plan = _plan_change(ctx, inp)
    current = plan.current
    sh = Shown(ctx.currency)
    name = plan.new_name or current["name"]
    sh.line("Tax", current["name"] if name == current["name"] else f"{current['name']} \u2192 {name}")
    rate_now = _shown_rate(current["type"], current["rate"], current["fixed_amount"])
    if plan.new_type is not None:
        sh.line("Rate", f"{rate_now} \u2192 {_shown_rate(plan.new_type, plan.new_rate, plan.new_fixed)}")
    else:
        sh.line("Rate", rate_now)
    valid_now = _validity(current["start_date"], current["end_date"])
    if plan.new_type is not None:
        sh.line("Valid", f"{valid_now} \u2192 {_validity(inp.start, inp.end)}")
    elif inp.end is not None:
        sh.line("Valid", f"{valid_now} \u2192 {_validity(current['start_date'], inp.end)}")
    else:
        sh.line("Valid", valid_now)
    status_now = "active" if current["active"] else "switched off"
    if inp.active is not None:
        sh.line("Status", f"{status_now} \u2192 {'active' if inp.active else 'switched off'}")
    else:
        sh.line("Status", status_now)
    if plan.other is not None:
        sh.line("Both forms", _both_words(plan, inp.start))
    if plan.kept is not None:
        sh.warning(_kept_words(plan))
    if plan.holding:
        sh.warning(_holding_words(plan.holding))
    if plan.holding_purchase:
        sh.warning(_holding_purchase_words(plan.holding_purchase))
    if plan.normal:
        sh.warning(NORMAL_WORDS)
    sh.book("Nothing posts to the books.")
    sh.title("Change a tax rate")
    return Preview(sh.card(), state_token("change", current["id"], current["name"], current["type"], current["rate"],
                                     current["fixed_amount"], current["start_date"], current["end_date"],
                                     current["active"], inp.name, plan.new_type, plan.new_rate, plan.new_fixed,
                                     inp.start, inp.end, inp.active,
                                     plan.other[-1]["id"] if plan.other else None,
                                     plan.kept["id"] if plan.kept else None, plan.holding, plan.normal,
                                     plan.holding_purchase))


def commit_change_tax_rate(ctx: Ctx, inp: ChangeTaxRate, key: str) -> Result:
    plan = _plan_change(ctx, inp)
    current = plan.current
    name = plan.new_name or current["name"]
    version_ids = [v["id"] for v in plan.versions]
    if plan.new_name is not None:
        ctx.conn.execute(t.tax_rate.update().where(
            t.tax_rate.c.company_id == ctx.company_id,
            t.tax_rate.c.id.in_(version_ids)).values(name=name))
    doc_id = current["id"]
    if plan.new_type is not None:
        close = inp.start - timedelta(days=1)
        if current["end_date"] is not None and current["end_date"] < close:
            close = current["end_date"]
        ctx.conn.execute(t.tax_rate.update().where(
            t.tax_rate.c.company_id == ctx.company_id, t.tax_rate.c.id == current["id"]).values(end_date=close))
        doc_id = new_id()
        ctx.conn.execute(t.tax_rate.insert().values(
            id=doc_id, company_id=ctx.company_id, name=name, kind=current["kind"], type=plan.new_type,
            rate=plan.new_rate, fixed_amount=plan.new_fixed, price_included=current["price_included"],
            start_date=inp.start, end_date=inp.end, active=True,
            liability_account_id=current["liability_account_id"], source=None, checked_on=None))
        if plan.other is not None:
            theirs = plan.other[-1]
            close = inp.start - timedelta(days=1)
            if theirs["end_date"] is not None and theirs["end_date"] < close:
                close = theirs["end_date"]
            ctx.conn.execute(t.tax_rate.update().where(
                t.tax_rate.c.company_id == ctx.company_id, t.tax_rate.c.id == theirs["id"]).values(end_date=close))
            ctx.conn.execute(t.tax_rate.insert().values(
                id=new_id(), company_id=ctx.company_id, name=theirs["name"], kind=theirs["kind"], type="percent",
                rate=plan.new_rate, fixed_amount=None, price_included=theirs["price_included"],
                start_date=inp.start, end_date=inp.end, active=True,
                liability_account_id=theirs["liability_account_id"], source=None, checked_on=None))
    elif inp.end is not None:
        ctx.conn.execute(t.tax_rate.update().where(
            t.tax_rate.c.company_id == ctx.company_id, t.tax_rate.c.id == current["id"]).values(end_date=inp.end))
    if inp.active is not None:
        ctx.conn.execute(t.tax_rate.update().where(
            t.tax_rate.c.company_id == ctx.company_id,
            t.tax_rate.c.id.in_(version_ids)).values(active=inp.active))
    audit(ctx, "change_tax_rate", "tax_rate", doc_id,
          detail={"name": name, "new_rate": plan.new_rate or plan.new_fixed, "start": inp.start,
                  "end": inp.end, "active": inp.active})
    parts = []
    if plan.new_name is not None:
        parts.append(f"name {current['name']} \u2192 {name}")
    if plan.new_type is not None:
        new = _shown_rate(plan.new_type, plan.new_rate, plan.new_fixed)
        old = _shown_rate(current["type"], current["rate"], current["fixed_amount"])
        parts.append(f"rate {old} \u2192 {new} from {inp.start:%d %b %Y}")
    elif inp.end is not None:
        parts.append(f"ends {_end_text(current['end_date'])} \u2192 {_end_text(inp.end)}")
    if inp.active is not None:
        parts.append("switched on" if inp.active else "switched off")
    text = f"Changed tax {name}: " + "; ".join(parts) + "."
    if plan.other is not None:
        text += " " + _both_words(plan, inp.start)
    if plan.kept is not None:
        text += " " + _kept_words(plan)
    if plan.holding:
        text += " " + _holding_words(plan.holding)
    if plan.holding_purchase:
        text += " " + _holding_purchase_words(plan.holding_purchase)
    if plan.normal:
        text += " " + NORMAL_WORDS
    return Result(text, {"name": name})


def read_set_change_tax_rate(ctx: Ctx, inp: ChangeTaxRate) -> list[tuple[str, str]]:
    plan = _plan_change(ctx, inp)
    out = [("company", ctx.company_id), *(("tax_rate", v["id"]) for v in plan.versions),
           *(("tax_rate", v["id"]) for v in (plan.other or ([plan.kept] if plan.kept else [])))]
    table = lt.tax_line
    ids = ctx.conn.execute(select(table.c.id).where(
        table.c.company_id == ctx.company_id,
        table.c.tax_rate_id.in_([v["id"] for v in plan.versions]))).scalars()
    out += [("tax_line", i) for i in ids]
    return out


# ---------- list_tax_rates ----------

class ListTaxRates(Input):
    active: bool = Field(default=True, description="false lists switched-off taxes too.")


def run_list_tax_rates(ctx: Ctx, inp: ListTaxRates) -> Result:
    latest = _latest_versions(_company_rates(ctx))
    if inp.active:
        latest = [r for r in latest if r["active"]]
    latest.sort(key=lambda r: r["name"])
    if not latest:
        return Result("Tax rates: none.", {"rows": []})
    numbers = dict(ctx.conn.execute(select(m.account.c.id, m.account.c.number).where(
        m.account.c.company_id == ctx.company_id)).all())
    from . import item_tax
    held = item_tax.holders(ctx)
    rows, bits = [], []
    for r in latest:
        number = numbers[r["liability_account_id"]]
        holding = len({i for i in held.get(r["name"].casefold(), set()) if i is not None})
        normal = None in held.get(r["name"].casefold(), set())
        rows.append({"name": r["name"], "rate": r["rate"] if r["type"] == "percent" else r["fixed_amount"],
                     "kind": r["kind"], "account": number, "active": r["active"],
                     "checked": r["source"] or "not checked", "items": holding, "normal": normal})
        more = ""
        if holding:
            more += f", held by {holding} {'item' if holding == 1 else 'items'}"
        if normal:
            more += ", the normal tax of the books"
        bits.append(f"{r['name']} {_shown_rate(r['type'], r['rate'], r['fixed_amount'])} "
                    f"({r['kind']}, {number}{more})")
    return Result("Tax rates: " + "; ".join(bits) + ".", {"rows": rows})


# ---------- set_customer_tax_exempt ----------

EXEMPT_WORDS = ("All later invoices to this customer have no tax, until you clear it. "
                "For one job, send no_tax on that invoice.")

class SetCustomerTaxExempt(Input):
    customer: str = Field(min_length=1, max_length=200, description="The customer name as the owner said it.")
    exempt: bool = Field(description="true marks the customer exempt, false clears it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Marking a customer exempt posts nothing, so it takes no business date."""
        return True


def preview_set_customer_tax_exempt(ctx: Ctx, inp: SetCustomerTaxExempt) -> Preview:
    cust = find_customer(ctx, inp.customer)
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    sh.line("Exempt", "exempt" if inp.exempt else "not exempt")
    if inp.exempt:
        sh.warning(EXEMPT_WORDS)
    sh.book("Nothing posts to the books.")
    sh.title("Set a customer's tax exemption")
    return Preview(sh.card(), state_token("exempt", cust["id"], inp.exempt))


def commit_set_customer_tax_exempt(ctx: Ctx, inp: SetCustomerTaxExempt, key: str) -> Result:
    cust = find_customer(ctx, inp.customer)
    row = ctx.conn.execute(select(t.tax_exempt_party).where(
        t.tax_exempt_party.c.company_id == ctx.company_id,
        t.tax_exempt_party.c.customer_id == cust["id"])).mappings().first()
    if row is None:
        rid = new_id()
        ctx.conn.execute(t.tax_exempt_party.insert().values(
            id=rid, company_id=ctx.company_id, customer_id=cust["id"], exempt=inp.exempt))
    else:
        rid = row["id"]
        ctx.conn.execute(t.tax_exempt_party.update().where(
            t.tax_exempt_party.c.company_id == ctx.company_id,
            t.tax_exempt_party.c.id == rid).values(exempt=inp.exempt))
    audit(ctx, "set_customer_tax_exempt", "tax_exempt_party", rid,
          detail={"customer": cust["name"], "exempt": inp.exempt})
    if inp.exempt:
        return Result(f"{cust['name']} is now marked exempt from tax.",
                      {"customer": cust["name"], "exempt": True})
    return Result(f"{cust['name']} is no longer marked exempt from tax.",
                  {"customer": cust["name"], "exempt": False})


def read_set_set_customer_tax_exempt(ctx: Ctx, inp: SetCustomerTaxExempt) -> list[tuple[str, str]]:
    cust = find_customer(ctx, inp.customer)
    out = [("company", ctx.company_id), ("party", cust["id"])]
    row = ctx.conn.execute(select(t.tax_exempt_party.c.id).where(
        t.tax_exempt_party.c.company_id == ctx.company_id,
        t.tax_exempt_party.c.customer_id == cust["id"])).first()
    if row is not None:
        out.append(("tax_exempt_party", row[0]))
    return out


# ---------- contracts ----------

CONTRACTS = [
    WriteContract(
        "add_tax_rate", "tax", "write",
        "Add a tax rate with its name, kind, percent or fixed amount, and validity dates.", AddTaxRate,
        preview=preview_add_tax_rate, commit=commit_add_tax_rate, find_by_operation_key=_committed,
        read_set=read_set_add_tax_rate, moves_money=False, policy_class="ask",
        no_date_reason={"en": "storing a tax rate posts nothing."}),
    WriteContract(
        "change_tax_rate", "tax", "write",
        "Change a tax rate: rename it, set a new rate from a future date, change its end date, "
        "or switch it off.", ChangeTaxRate,
        preview=preview_change_tax_rate, commit=commit_change_tax_rate, find_by_operation_key=_committed,
        read_set=read_set_change_tax_rate, moves_money=False, policy_class="ask",
        no_date_reason={"en": "changing a tax rate posts nothing."}),
    Contract("list_tax_rates", "tax", "read",
             "List the tax rates with their kind, account and checked state.", ListTaxRates,
             run=run_list_tax_rates),
    WriteContract(
        "set_customer_tax_exempt", "tax", "write",
        "Mark a customer exempt from tax, or clear the exemption.",
        SetCustomerTaxExempt, preview=preview_set_customer_tax_exempt, commit=commit_set_customer_tax_exempt,
        find_by_operation_key=_committed, read_set=read_set_set_customer_tax_exempt, moves_money=False,
        policy_class="ask", no_date_reason={"en": "marking a customer exempt posts nothing."}),
]
