"""Sales quotes tools and services for making and converting estimates."""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import approvals, dialect, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, ServiceModel, Shown, WriteContract, state_token
from erpclaw_core.items import item_allows
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, to_decimal
from erpclaw_core.plugins import call_service
from erpclaw_core.units import LineUnits, books_units, line_in_stock_units, with_unit_words

from . import service as s
from . import tables as t


def _no_float(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


def _storage_scale(value: Decimal) -> Decimal:
    # The field already checks the significant places. Drop excess trailing zeros for storage.
    return value.quantize(Decimal("0.0001")) if value.as_tuple().exponent < -4 else value


# A quantity as the owner said it: exact, at most four places. Above zero is the service's rule
# (bad_quantity), not the model's shape, so the refusal carries the item it is about.
Quantity = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=18, decimal_places=4),
                     AfterValidator(_storage_scale), WithJsonSchema({"type": "number"})]

# A stated unit rate, as create_invoice lines take it: above zero, at most four places.
Rate = Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                 AfterValidator(_storage_scale), WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _item_line(sh: Shown, qty: Decimal, name: str, rate: Decimal, amount: Decimal, *, ctx: Ctx | None = None,
               item: dict | None = None, said: LineUnits | None = None, units: list[dict] | None = None) -> None:
    """The row of a line. A line said in a unit ends with the count and the price as said: "(10 case 12 at 33.00)"."""
    value = f"{fmt_qty(qty)} x {name} @ {sh.unit_price(rate)} = {sh.amount(amount)}"
    if said is not None and said.unit != item["unit"]:  # the stock unit itself says nothing more
        value = with_unit_words(ctx, sh, value, item, qty, units, said, rate, None, amount)
    sh.line("Item", value)


def not_named(value: object) -> bool:
    """A field the line did not set: no text, or an empty one. A line leaves such a field out of its dump, so a call
    that names no unit stores the same input as before."""
    return not value


# The words of the unit field of a line, and of the count and the price beside it. They never ask the model to work a
# count or a price out: the engine does that from the unit.
UNIT_FIELD = ("The unit that the quantity and the price are in, as the owner said it, e.g. case. "
              "Leave it out only when the owner named no unit.")
QUANTITY_FIELD = "How many, exactly as the owner said, in the unit of the line."
RATE_FIELD = ("Only when the owner said a price: that price for one of the line's unit, as decimal text, "
              "e.g. 120.00. Else leave it out; the item's own price is used.")


def _in_stock_units(ctx: Ctx, n: int, line, item: dict) -> tuple:
    """A line said in a unit as every later step reads it, once, here: its count in the item's stock unit and its price
    for one stock unit, with no unit; and beside it what the line said, for the card only (None for a line with no
    unit). The count and the price are the ones that the books keep, so the amount is the count times the price."""
    found = line_in_stock_units(ctx, item, line.quantity, line.unit, line.rate, ctx.currency, path=f"items.{n}")
    if found is None:
        return line, None
    update = {"quantity": found.quantity, "unit": None}
    if line.rate is not None:
        update["rate"] = found.rate
    return line.model_copy(update=update), found


def _doubts(ctx: Ctx, customer_id: str, priced: list, lines: list, said: list) -> dict | None:
    """The warnings of the lines that name no unit and look like cases, asked of the sales app, which holds the
    sales they are read from (none without it). What it reads is no part of the card's read set: another sale after
    the card never makes it stale."""
    ask = []
    for p, line, found in zip(priced, lines, said, strict=True):
        one = {"item_id": p.item["id"], "quantity": format(p.quantity, "f"),
               "rate": None if line.rate is None else format(line.rate, "f")}
        if found is not None:
            one.update(unit=found.unit, said_quantity=format(found.said_quantity, "f"),
                       said_rate=None if found.said_rate is None else format(found.said_rate, "f"))
        ask.append(one)
    try:
        got = call_service(ctx, "sales_quotes", "sales.unit_doubts",
                           {"customer_id": customer_id, "lines": ask, "currency": ctx.currency})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return None
    return got if got["ask"] else None


def _show_doubts(sh: Shown, got: dict | None) -> None:
    """The row that names the lines in doubt, then one warning for each sentence, each with its figures."""
    if got is None:
        return
    sh.line("Units", got["row"])
    for sentence in got["sentences"]:
        for figure in sentence["figures"]:
            (sh.unit_price if figure["kind"] == "unit_price" else sh.quantity)(figure["value"])
        sh.warning(sentence["text"])


# ---------- create_estimate ----------

class EstimateItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Quantity = Field(description=QUANTITY_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=not_named, description=UNIT_FIELD)
    rate: Rate | None = Field(default=None, description=RATE_FIELD)


class CreateEstimate(Input):
    customer: str = Field(description="Customer name exactly as the owner said it.", max_length=200)
    items: list[EstimateItem] = Field(min_length=1, max_length=20)
    valid_days: int | None = Field(
        default=None, ge=1, le=365, description="How many days the quote stays valid.")
    valid_till: dt.date | None = Field(
        default=None, description="The last valid date, only if the owner said one.")
    notes: str | None = Field(
        default=None, max_length=500, description="Notes to print on the quote, if the owner said any.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Quotes are priced and dated today, so the card carries no books date."""
        return True


@dataclass
class CreatePlan:
    customer: dict
    priced: list
    total: Decimal
    valid_till: dt.date
    lines: list | None = None  # the lines as the plan priced them, in stock units
    said: list | None = None   # what each line said when it named a unit (None for one that named none)


def _resolve_create(ctx: Ctx, inp: CreateEstimate) -> CreatePlan:
    """Everything the quote will store, worked out from the books: the card shows it, the read set names
    its rows and the commit writes it again under its locks (so a change refuses or supersedes the card)."""
    cust = find_customer(ctx, inp.customer)
    items, lines, said = [], [], []
    for n, line in enumerate(inp.items):
        item = find_item(ctx, line.item)
        item_allows(ctx, item, "sell", field=f"items.{n}.item")
        items.append(item)
        stock_line, found = _in_stock_units(ctx, n, line, item)
        lines.append(stock_line)
        said.append(found)
    plan = _estimate_plan(ctx, cust, items, lines, inp.valid_days, inp.valid_till)
    plan.lines, plan.said = lines, said
    return plan


def _estimate_plan(ctx, customer, items, inputs, valid_days, valid_till) -> CreatePlan:
    lines = [(item, line.quantity) for item, line in zip(items, inputs, strict=True)]
    priced, total = _price_estimate_lines(ctx, lines, [line.rate for line in inputs], customer["id"])
    until = s.resolve_validity(ctx.today, ctx.today, valid_days, valid_till,
                               ctx.today + timedelta(days=s.DEFAULT_VALID_DAYS))
    return CreatePlan(customer, priced, total, until)


def _price_estimate_lines(ctx, lines, rates, customer_id):
    priced, total = s.price_lines(ctx, lines, rates=rates, customer_id=customer_id)
    for index, line in enumerate(priced):
        if line.amount <= 0:
            raise Refusal(f"The amount for {line.item['name']} must be more than zero in {ctx.currency}.",
                          "bad_amount", field=f"items.{index}.quantity")
    return priced, total


def _list_filled(sh: Shown, k: int, line, customer_name: str) -> None:
    """The entry that names the customer's list on a line it priced: the same field, value and reason as the
    order card gives. A line at the item's own rate or at a said rate names no list."""
    if line.price_list is not None:
        sh.filled(f"items.{k}.price_list", line.price_list, "customer_price_list",
                  f"{line.price_list}: {customer_name} is on the {line.price_list} price list.")


def _price_rows(ctx: Ctx, customer_id: str, priced: list) -> list[tuple[str, str]]:
    """The price rows a card that took the customer's list rates depends on: a new rate makes it old."""
    return s.list_prices(ctx, customer_id, [p.item for p in priced])[1]


def preview_create(ctx: Ctx, inp: CreateEstimate) -> Preview:
    plan = _resolve_create(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, plan.customer))
    units = books_units(ctx, [p.item for p in plan.priced], plan.said)
    for k, p in enumerate(plan.priced):
        _item_line(sh, p.quantity, p.item["name"], p.rate, p.amount, ctx=ctx, item=p.item, said=plan.said[k],
                   units=units)
        _list_filled(sh, k, p, plan.customer["name"])
    doubts = _doubts(ctx, plan.customer["id"], plan.priced, plan.lines, plan.said)
    _show_doubts(sh, doubts)
    sh.line("Total", _money(sh, plan.total))
    sh.line("Date", f"{ctx.today:%d %b %Y}")
    sh.line("Valid till", f"{plan.valid_till:%d %b %Y}")
    if inp.notes:
        sh.line("Notes", inp.notes)
    if inp.valid_days is None and inp.valid_till is None:
        iso = plan.valid_till.isoformat()
        sh.filled("valid_till", iso, "standard",
                  f"{iso}: you did not send valid_days or valid_till, so {s.DEFAULT_VALID_DAYS} days is used.")
    words = s.priced_words(ctx, plan.customer["id"], plan.priced)[0]
    for word in words:
        sh.line("Tax note", word)
    sh.book("Nothing is posted.")
    sh.title("Create an estimate")
    token = state_token(plan.customer["id"], ctx.today, plan.valid_till, *words,
                   *[(p.item["id"], p.rate, p.quantity) for p in plan.priced])
    return Preview(sh.card(), token, policy_class="ask" if doubts else None)


def read_set_create(ctx: Ctx, inp: CreateEstimate) -> list[tuple[str, str]]:
    plan = _resolve_create(ctx, inp)
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
            ("fiscal_period", ledger.find_period(ctx, ctx.today)["id"]),
            *[("item", p.item["id"]) for p in plan.priced], *_price_rows(ctx, plan.customer["id"], plan.priced),
            *s.priced_words(ctx, plan.customer["id"], plan.priced)[1]]


def _created_result(ctx: Ctx, number: str, customer: str, total: Decimal, valid_till: dt.date) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, total, "total", number)
    return Result(f"Saved quote {number} for {customer}: {shown}, valid till {valid_till:%d %b %Y}.",
                  {"number": number, "total": str(total)}, [shown], sh.amounts)


def commit_create(ctx: Ctx, inp: CreateEstimate, key: str) -> Result:
    plan = _resolve_create(ctx, inp)
    r = s.create_estimate(ctx, plan.customer, plan.priced, plan.total, ctx.today, plan.valid_till, key)
    return _created_result(ctx, r["number"], plan.customer["name"], r["total"], plan.valid_till)


def create_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.estimate).where(t.estimate.c.operation_key == key)).mappings().first()
    if r is None:
        return None
    return _created_result(ctx, r["number"], s.customer_name(ctx, r["customer_id"]), r["total"], r["valid_till"])


# ---------- change_estimate ----------

class ChangeEstimate(Input):
    estimate: str = Field(description="The quote number, e.g. EST-2026-00001.", max_length=30)
    items: list[EstimateItem] | None = Field(
        default=None, min_length=1, max_length=20, description=(
            "The full list of lines after the change: each line the quote keeps, plus the new ones. "
            "Left out means unchanged."))
    valid_days: int | None = Field(
        default=None, ge=1, le=365, description="New validity in days.")
    valid_till: dt.date | None = Field(
        default=None, description="New last valid date.")
    notes: str | None = Field(
        default=None, max_length=500, description="New notes.")
    status: Literal["open", "lost"] | None = Field(
        default=None, description="Set lost when the quote is lost.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Quotes are priced and dated today, so the card carries no books date."""
        return True


@dataclass
class ChangePlan:
    est: dict
    customer: dict
    priced: list | None  # the new lines, priced; none keeps the stored lines
    total: Decimal
    valid_till: dt.date
    status: str
    lines: list | None = None  # the new lines as the plan priced them, in stock units
    said: list | None = None   # what each new line said when it named a unit (None for one that named none)


def _resolve_change(ctx: Ctx, inp: ChangeEstimate) -> ChangePlan:
    """The quote as it will stand after the change: new lines repriced at today's list, everything else
    kept unless said. Recomputed under the commit's locks, so a change refuses or supersedes the card."""
    est = s.find_estimate(ctx, inp.estimate)
    s.check_open(ctx, est)
    cust = dict(ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                      m.party.c.id == est["customer_id"])).mappings().one())
    priced, stock_lines, said = None, None, None
    if inp.items is not None:
        lines, stock_lines, said = [], [], []
        for n, li in enumerate(inp.items):
            item = find_item(ctx, li.item)
            item_allows(ctx, item, "sell", field=f"items.{n}.item")
            stock_line, found = _in_stock_units(ctx, n, li, item)
            lines.append((item, stock_line.quantity))
            stock_lines.append(stock_line)
            said.append(found)
        priced, total = _price_estimate_lines(ctx, lines, [li.rate for li in stock_lines], cust["id"])
    else:
        total = est["total"]
    till = s.resolve_validity(ctx.today, ctx.today, inp.valid_days, inp.valid_till, est["valid_till"])
    return ChangePlan(est, cust, priced, total, till, inp.status or "open", stock_lines, said)


def _change_words(ctx: Ctx, plan: ChangePlan) -> tuple[list[str], list[tuple[str, str]]]:
    """The words of the tax for the quote as it will stand: the new lines, else the stored ones."""
    if plan.priced is not None:
        return s.priced_words(ctx, plan.customer["id"], plan.priced)
    return s.stored_words(ctx, plan.customer["id"], s.estimate_lines(ctx, plan.est["id"]))


def preview_change(ctx: Ctx, inp: ChangeEstimate) -> Preview:
    plan = _resolve_change(ctx, inp)
    est, sh = plan.est, Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, plan.customer))
    doubts = None
    if plan.priced is not None:
        units = books_units(ctx, [p.item for p in plan.priced], plan.said)
        for k, p in enumerate(plan.priced):
            _item_line(sh, p.quantity, p.item["name"], p.rate, p.amount, ctx=ctx, item=p.item, said=plan.said[k],
                       units=units)
            _list_filled(sh, k, p, plan.customer["name"])
        doubts = _doubts(ctx, plan.customer["id"], plan.priced, plan.lines, plan.said)
        _show_doubts(sh, doubts)
        covered = [(p.item["id"], p.rate, p.quantity) for p in plan.priced]
    else:
        stored = s.estimate_lines(ctx, est["id"])
        names = s.item_names(ctx, [ln["item_id"] for ln in stored])
        for ln in stored:
            _item_line(sh, ln["quantity"], names[ln["item_id"]], ln["rate"], ln["amount"])
        covered = [(ln["item_id"], ln["rate"], ln["quantity"]) for ln in stored]
    sh.line("Total", _money(sh, plan.total))
    sh.line("Date", f"{est['posting_date']:%d %b %Y}")
    sh.line("Valid till", f"{plan.valid_till:%d %b %Y}")
    if inp.notes:
        sh.line("Notes", inp.notes)
    words = _change_words(ctx, plan)[0]
    for word in words:
        sh.line("Tax note", word)
    sh.book("Nothing is posted.")
    sh.title(f"Change estimate {est['number']}")
    token = state_token(est["id"], est["status"], est["total"], est["valid_till"], plan.customer["id"],
                   plan.valid_till, plan.status, *words, *covered)
    return Preview(sh.card(), token, policy_class="ask" if doubts else None)


def read_set_change(ctx: Ctx, inp: ChangeEstimate) -> list[tuple[str, str]]:
    plan = _resolve_change(ctx, inp)
    stored = s.estimate_lines(ctx, plan.est["id"])
    items = [p.item["id"] for p in plan.priced] if plan.priced is not None else [ln["item_id"] for ln in stored]
    prices = _price_rows(ctx, plan.customer["id"], plan.priced) if plan.priced is not None else []
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
            ("sales_estimate", plan.est["id"]),
            *[("sales_estimate_line", ln["id"]) for ln in stored],
            *[("item", item_id) for item_id in items], *prices, *_change_words(ctx, plan)[1]]


def _changed_result(ctx: Ctx, est: dict) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, to_decimal(est["total"]), "total", est["number"])
    name = s.customer_name(ctx, est["customer_id"])
    if est["status"] == "lost":
        return Result(f"Marked quote {est['number']} for {name} as lost: {shown}.",
                      {"number": est["number"], "total": str(est["total"]), "status": "lost"}, [shown], sh.amounts)
    return Result(f"Changed quote {est['number']} for {name}: {shown}, valid till {est['valid_till']:%d %b %Y}.",
                  {"number": est["number"], "total": str(est["total"])}, [shown], sh.amounts)


def commit_change(ctx: Ctx, inp: ChangeEstimate, key: str) -> Result:
    plan = _resolve_change(ctx, inp)
    s.apply_change(ctx, plan.est, total=plan.total, valid_till=plan.valid_till, status=plan.status,
                   operation_key=key, priced=plan.priced)
    est = dict(ctx.conn.execute(select(t.estimate).where(
        t.estimate.c.id == plan.est["id"])).mappings().one())
    return _changed_result(ctx, est)


def change_by_key(ctx: Ctx, key: str) -> Result | None:
    """The changed quote by the change's key. A change stamps the quote's key, so a create read back after
    a change finds nothing: the quote moved on."""
    r = ctx.conn.execute(select(t.estimate).where(t.estimate.c.operation_key == key)).mappings().first()
    return None if r is None else _changed_result(ctx, dict(r))


# ---------- list_estimates ----------

class ListEstimates(Input):
    status: Literal["open", "ordered", "lost", "expired", "all"] = Field(
        default="open", description="Which quotes to list.")
    customer: str | None = Field(default=None, max_length=200,
                                 description="Customer name, if the owner named one.")


LIST_LABEL = {"open": "Open quotes", "ordered": "Ordered quotes", "lost": "Lost quotes",
              "expired": "Expired quotes", "all": "All quotes"}


def _derived(est: dict, today: dt.date) -> str:
    """The status the owner sees: expiry is derived at read time, never stored."""
    if est["status"] == "open" and est["valid_till"] < today:
        return "expired"
    return est["status"]


def list_estimates(ctx: Ctx, inp: ListEstimates) -> Result:
    q = select(t.estimate, m.party.c.name.label("customer")).join(
        m.party, m.party.c.id == t.estimate.c.customer_id).where(
        t.estimate.c.company_id == ctx.company_id).order_by(t.estimate.c.posting_date, t.estimate.c.number)
    who = ""
    if inp.customer is not None:
        cust = find_customer(ctx, inp.customer)
        q = q.where(t.estimate.c.customer_id == cust["id"])
        who = f" for {cust['name']}"
    wanted = ("open", "ordered", "lost", "expired") if inp.status == "all" else (inp.status,)
    rows = [row for row in (dict(r) for r in ctx.conn.execute(q).mappings().all())
            if _derived(row, ctx.today) in wanted]
    label = LIST_LABEL[inp.status]
    if not rows:
        return Result(f"{label}{who}: none.", {"rows": []})
    shown = rows[:50]
    sh, figures = Shown(ctx.currency), []
    parts = []
    for r in shown:
        total = _money(sh, to_decimal(r["total"]), "total", r["number"])
        figures.append(total)
        part = (f"{r['number']} for {r['customer']}, {total}, valid till {r['valid_till']:%d %b %Y}")
        if inp.status == "all":
            part += f" ({_derived(r, ctx.today)})"
        parts.append(part)
    text = f"{label}{who}: " + "; ".join(parts) + "."
    if len(rows) > 50:
        text += " (first 50 shown; ask for one customer to narrow it)"
    data = []
    for r in shown:
        stored = s.estimate_lines(ctx, r["id"])
        names = s.item_names(ctx, [ln["item_id"] for ln in stored])
        data.append({"number": r["number"], "customer": r["customer"], "total": str(r["total"]),
                     "valid_till": r["valid_till"].isoformat(),
                     "lines": [{"item": names[ln["item_id"]], "quantity": str(ln["quantity"]),
                                "rate": str(ln["rate"]), "amount": str(ln["amount"])}
                               for ln in stored]})
    return Result(text, {"rows": data}, figures, sh.amounts)


# ---------- contracts ----------

CREATE_ESTIMATE = WriteContract(
    "create_estimate", "sales_quotes", "write",
    "Quote a customer for items, valid for a time. "
    "Do not ask for confirmation yourself.", CreateEstimate,
    preview=preview_create, commit=commit_create, find_by_operation_key=create_by_key,
    read_set=read_set_create, amounts=("total",), moves_money=False, policy_class="routine",
    no_date_reason={"en": "Quotes are priced and dated today."})
CHANGE_ESTIMATE = WriteContract(
    "change_estimate", "sales_quotes", "write",
    "Change an open quote by its number.", ChangeEstimate,
    preview=preview_change, commit=commit_change, find_by_operation_key=change_by_key,
    read_set=read_set_change, amounts=("total",), moves_money=False, policy_class="routine",
    no_date_reason={"en": "Quotes are priced and dated today."})
LIST_ESTIMATES = Contract(
    "list_estimates", "sales_quotes", "read",
    "List quotes with their numbers, totals and validity.", ListEstimates,
    run=list_estimates, amounts=("total",))


# ---------- get_estimate ----------

class GetEstimate(Input):
    estimate: str = Field(description="The quote number, e.g. EST-2026-00001.", max_length=30)


def read_estimate(ctx: Ctx, inp: GetEstimate) -> Result:
    """One quote with its lines, as get_invoice_document is for invoices: the number tail finds it,
    an unknown number comes back with the numbers as choices (rule 8). A read: nothing is written."""
    est = s.find_estimate(ctx, inp.estimate)
    customer = s.customer_name(ctx, est["customer_id"])
    stored = s.estimate_lines(ctx, est["id"])
    names = s.item_names(ctx, [ln["item_id"] for ln in stored])
    status = _derived(est, ctx.today)
    sh = Shown(ctx.currency)
    total = _money(sh, to_decimal(est["total"]), "total", est["number"])
    header = (f"Quote {est['number']} for {customer}, dated {est['posting_date']:%d %b %Y}, "
              f"valid till {est['valid_till']:%d %b %Y}, status {status}.")
    # an ordered quote names its invoice; a cancel of that invoice gives the quote back open, unlinked
    invoice = s.invoice_number(ctx, est["converted_invoice_id"]) if est["status"] == "ordered" else None
    parts = [header] + ([f"Converted to invoice {invoice}."] if invoice else [])
    for ln in stored:
        qty = fmt_qty(to_decimal(ln["quantity"]))
        rate = fmt_rate(to_decimal(ln["rate"]), ctx.currency)
        amount = fmt(to_decimal(ln["amount"]), ctx.currency)
        parts.append(f"{qty} x {names[ln['item_id']]} @ {rate} = {amount}.")
    parts.append(f"Total {total}.")
    data = {"number": est["number"], "customer": customer,
            "posting_date": est["posting_date"].isoformat(), "valid_till": est["valid_till"].isoformat(),
            "status": status, "invoice": invoice, "total": str(est["total"]),
            "lines": [{"item": names[ln["item_id"]], "quantity": str(ln["quantity"]),
                       "rate": str(ln["rate"]), "amount": str(ln["amount"])} for ln in stored]}
    return Result(" ".join(parts), data, [total], sh.amounts)


GET_ESTIMATE_READ = Contract(
    "get_estimate", "sales_quotes", "read",
    "Show one quote with its lines, total, status and validity.", GetEstimate,
    run=read_estimate, amounts=("total",))

CONTRACTS = [CREATE_ESTIMATE, CHANGE_ESTIMATE, LIST_ESTIMATES, GET_ESTIMATE_READ]


# ---------- services ----------

class EstimateItemById(ServiceModel):
    item_id: str = Field(min_length=1, max_length=36)
    quantity: Quantity
    rate: Rate | None = None


class PreviewMakeEstimateIn(ServiceModel):
    customer_id: str = Field(min_length=1, max_length=36)
    items: list[EstimateItemById] = Field(min_length=1, max_length=20)
    valid_days: int | None = Field(default=None, ge=1, le=365)
    valid_till: dt.date | None = None


class MakeEstimateIn(PreviewMakeEstimateIn):
    operation_key: str = Field(min_length=1, max_length=36)


class PricedEstimateLine(ServiceModel):
    item_id: str
    item: str
    quantity: str
    rate: str
    amount: str


class PreviewMakeEstimateOut(ServiceModel):
    customer_id: str
    customer: str
    lines: list[PricedEstimateLine]
    total: str
    posting_date: str
    valid_till: str


class MakeEstimateOut(ServiceModel):
    id: str
    number: str
    total: str
    valid_till: str


def _plan_by_id(ctx: Ctx, inp: PreviewMakeEstimateIn) -> CreatePlan:
    customer = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == inp.customer_id, m.party.c.kind == "customer"
    )).mappings().first()
    if customer is None:
        raise Refusal("That customer is no longer in these books.", "customer_unknown")
    found = {row["id"]: dict(row) for row in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_([line.item_id for line in inp.items])
    )).mappings()}
    items = []
    for line in inp.items:
        item = found.get(line.item_id)
        if item is None:
            raise Refusal("That item is no longer in these books.", "item_unknown")
        item_allows(ctx, item, "sell")
        items.append(item)
    return _estimate_plan(ctx, dict(customer), items, inp.items, inp.valid_days, inp.valid_till)


def preview_make_estimate(ctx: Ctx, inp: PreviewMakeEstimateIn) -> dict:
    """Price and date an estimate from books IDs without saving it."""
    plan = _plan_by_id(ctx, inp)
    return {"customer_id": plan.customer["id"], "customer": plan.customer["name"],
            "lines": [{"item_id": line.item["id"], "item": line.item["name"], "quantity": format(line.quantity, "f"),
                       "rate": format(line.rate, "f"), "amount": format(line.amount, "f")}
                      for line in plan.priced],
            "total": str(plan.total), "posting_date": ctx.today.isoformat(), "valid_till": plan.valid_till.isoformat()}


def make_estimate(ctx: Ctx, inp: MakeEstimateIn) -> dict:
    """Save an open estimate under the approved caller's key."""
    approval_id = approvals.committing(ctx)
    approved_key = ctx.conn.scalar(select(m.approval.c.operation_key).where(
        m.approval.c.id == approval_id, m.approval.c.company_id == ctx.company_id)) if approval_id else None
    if approved_key != inp.operation_key:
        raise Refusal("Making an estimate needs the operation key of the approved card.", "not_approved")
    previous = ctx.conn.execute(select(t.estimate).where(
        t.estimate.c.company_id == ctx.company_id, t.estimate.c.operation_key == inp.operation_key
    )).mappings().first()
    if previous is not None:
        return {"id": previous["id"], "number": previous["number"], "total": str(previous["total"]),
                "valid_till": previous["valid_till"].isoformat()}
    # Editing an open quote replaces its row's last writer key. The service's creation result
    # remains in the audit log so a repeat cannot make a second quote after that edit.
    log = m.audit_log
    stored = ctx.conn.scalar(select(log.c.detail).where(
        log.c.company_id == ctx.company_id, log.c.action == "make_estimate",
        dialect.json_text_is(ctx, log.c.detail, "operation_key", inp.operation_key)))
    if stored is not None:
        return json.loads(stored)["result"]
    plan = _plan_by_id(ctx, inp)
    quote = s.create_estimate(ctx, plan.customer, plan.priced, plan.total, ctx.today, plan.valid_till, inp.operation_key)
    result = {"id": quote["id"], "number": quote["number"], "total": str(quote["total"]),
              "valid_till": plan.valid_till.isoformat()}
    audit(ctx, "make_estimate", "sales_estimate", quote["id"],
          detail={"operation_key": inp.operation_key, "result": result})
    return result


class GetEstimateIn(ServiceModel):
    estimate_id: str = Field(description="The quote number (e.g. EST-2026-00001).")
    by_row_id: bool = Field(default=False, description="True only for code that holds the quote's internal row id "
                                                       "and sends it in `estimate_id`, never for the owner's words.")


class EstimateLineOut(ServiceModel):
    id: str
    line_no: int
    item_id: str
    item: str
    quantity: str
    rate: str
    amount: str
    listed: str | None = None  # "yes" or "no": whether the customer's price list gave the rate; none on an old line


class GetEstimateOut(ServiceModel):
    id: str
    number: str
    customer_id: str
    customer: str
    posting_date: str
    valid_till: str
    currency: str
    total: str
    status: str
    converted_invoice_id: str | None
    lines: list[EstimateLineOut]


class MarkOrderedIn(ServiceModel):
    estimate_id: str = Field(description="The estimate id.")
    invoice_id: str = Field(description="The invoice it converts to, kept exactly as given.")
    deposit_held: bool = Field(default=False, description=(
        "True when the invoice takes off a deposit that stands on the quote: the quote then converts after "
        "its validity date, so the deposit never strands."))


class MarkOrderedOut(ServiceModel):
    id: str
    number: str
    status: str
    converted_invoice_id: str | None


def get_estimate(ctx: Ctx, inp: GetEstimateIn) -> dict:
    """The quote plus its lines as plain data, for conversion. The words resolve by number only; an internal
    id resolves only for a caller that says it sends one (`by_row_id`: a stored deposit or file row holds it)."""
    est = s.find_estimate_by_id(ctx, inp.estimate_id) if inp.by_row_id else None
    if est is None:
        est = s.find_estimate(ctx, inp.estimate_id)
    return s.get_estimate_data(ctx, est)


def mark_ordered(ctx: Ctx, inp: MarkOrderedIn) -> dict:
    """Flip the open, still valid quote to ordered and link the invoice. A write service: it runs only in
    the caller's commit. The conversion passes the quote's internal row id, which resolves through the
    lookup by id that only code uses; a number resolves through the words lookup, as before."""
    if not inp.invoice_id.strip():
        raise Refusal("mark_ordered needs the invoice it links.", "invoice_unknown")
    est = s.find_estimate_by_id(ctx, inp.estimate_id)
    if est is None:
        est = s.find_estimate(ctx, inp.estimate_id)
    if est["status"] == "ordered":
        raise Refusal(f"Already converted to {s.invoice_number(ctx, est['converted_invoice_id'])}.",
                      "estimate_ordered")
    if est["status"] != "open":
        raise Refusal(f"{est['number']} is lost, so it can't be ordered.", "estimate_not_open")
    if est["valid_till"] < ctx.today and not inp.deposit_held:
        raise Refusal(s.EXPIRED_TEXT, "estimate_expired")
    out = s.mark_ordered_flip(ctx, est, inp.invoice_id)
    return {"id": out["id"], "number": out["number"], "status": out["status"],
            "converted_invoice_id": out["converted_invoice_id"]}


GET_ESTIMATE = Service("get_estimate", "read", GetEstimateIn, GetEstimateOut, get_estimate)
MARK_ORDERED = Service("mark_ordered", "write", MarkOrderedIn, MarkOrderedOut, mark_ordered)

PREVIEW_MAKE_ESTIMATE = Service("preview_make_estimate", "read", PreviewMakeEstimateIn, PreviewMakeEstimateOut,
                                preview_make_estimate)
MAKE_ESTIMATE = Service("make_estimate", "write", MakeEstimateIn, MakeEstimateOut, make_estimate)

SERVICES = [GET_ESTIMATE, MARK_ORDERED, PREVIEW_MAKE_ESTIMATE, MAKE_ESTIMATE]
