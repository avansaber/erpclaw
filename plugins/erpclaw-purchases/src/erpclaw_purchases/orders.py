"""Purchase orders: one card to order goods or services from a supplier.

The public boundary resolves owner names to company records. The commit runs
inside its own approved card, and core owns the transaction and outcome.
An order posts nothing: it is a promise, not a debt. Code fills in a missing
line rate from the item's standard rate and a missing expected date from the
delivery date, and computes every figure.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import datetime as dt
from datetime import date
from decimal import Decimal
import hashlib
import json
from typing import Annotated, Any

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import accounts, dimensions, ledger, masters
from erpclaw_core import models as m
from erpclaw_core.accounts import SPECIAL_LEAVES
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input as ContractInput, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.items import item_allows
from erpclaw_core.money import fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service, is_enabled

from . import order_tables as ot
from .bills import NO_TAX_NOTICE, refuse_blank_line_taxes
from .order_taxes import encoded, held_taxes, held_words
from .suppliers import is_supplier_blocked as is_held, refuse_if_blocked

NAME = "create_purchase_order"
BOOK_LINE = "Nothing posts to the books: an order is a promise, not a debt."
PLANNED_STOCK = "Buying into stock isn't available yet."


def _no_float(value):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(value, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return value


Number = Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                   WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]

# A percent as the model sends it: a JSON number or exact text, never a float. The schema documents 0-100;
# the plan refuses out-of-range values with bad_discount, never invalid_field.
Discount = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=18, decimal_places=4),
                     WithJsonSchema({"type": "number", "minimum": 0, "maximum": 100})]


class PurchaseOrderLineInput(ContractInput):
    item: str = Field(max_length=200, description="Item name exactly as the owner said it.")
    quantity: Number = Field(description="How many, exactly as the owner said.")
    rate: Number | None = Field(
        default=None,
        description=("The unit rate in books currency as decimal text, for example 30.00; "
                     "leave out to use the item's standard rate."))
    discount_percent: Discount | None = Field(default=None, description="Percent off this line, e.g. 10.")
    account: str | None = Field(
        default=None, max_length=200,
        description=("The expense account for a service line, as the owner named it: its name in the owner's words "
                     "(e.g. rent), or its number if the owner said one. Never send the number and the name together. "
                     "You may choose the expense account that fits the owner's words; the card shows it."))
    expected_date: dt.date | None = Field(
        default=None, description="When this line should arrive (ISO); leave out for the delivery date.")
    description: str | None = Field(default=None, max_length=500,
                                    description="What the line is for, in the owner's words.")
    dimensions: dict[str, str] | None = Field(
        default=None, description="The tags for this line, kind name to value name, at most 5.")
    taxes: list[str] | None = Field(
        default=None, max_length=5,
        description=("The taxes on this line, each exactly as the owner said it. "
                     "Leave out when the owner named no tax."))
    warehouse: str | None = Field(
        default=None, max_length=140,
        description=("The warehouse the goods go to, as the owner named it; "
                     "leave out for the item's own warehouse."))


class CreatePurchaseOrder(ContractInput):
    supplier: str = Field(max_length=200, description="Supplier name exactly as the owner said it.")
    delivery_date: dt.date = Field(description="When the supplier should deliver (ISO).")
    lines: list[PurchaseOrderLineInput] = Field(min_length=1, max_length=20)
    terms_note: str | None = Field(default=None, max_length=500, description=(
        "Payment terms in the owner's words, only if said."))
    delivery_note: str | None = Field(default=None, max_length=500, description=(
        "Delivery instructions in the owner's words, only if said."))
    requester: str | None = Field(default=None, max_length=120, description=(
        "Who asked for this order, only if said."))
    supplier_ref: str | None = Field(default=None, max_length=60, description=(
        "The supplier's own reference, only if said."))


@dataclass(frozen=True)
class ResolvedLine:
    item_id: str
    quantity: Decimal
    rate: Decimal
    discount: Decimal | None = None
    discount_spelling: str | None = None
    account_id: str | None = None
    expected_date: date | None = None
    description: str | None = None
    dimensions: dict[str, str] | None = None
    taxes: tuple[str, ...] = ()
    filled_rate: bool = False
    filled_expected: bool = False
    warehouse_id: str | None = None
    warehouse_name: str | None = None
    warn_no_warehouse: bool = False
    tax_row_id: str | None = None  # set when the line took the taxes its item holds for purchases


@dataclass(frozen=True)
class OrderRequest:
    supplier_id: str
    delivery_date: date
    lines: tuple[ResolvedLine, ...]
    terms_note: str | None = None
    delivery_note: str | None = None
    requester: str | None = None
    supplier_ref: str | None = None


@dataclass
class PlannedLine:
    item: dict
    quantity: Decimal
    rate: Decimal
    discount: Decimal | None
    discount_spelling: str | None
    gross: Decimal
    amount: Decimal
    account: dict | None
    expected_date: date
    description: str | None
    tags: dict
    taxes: tuple[str, ...]
    filled_rate: bool
    filled_expected: bool
    warehouse_id: str | None = None
    warehouse_name: str | None = None
    warn_no_warehouse: bool = False
    tax_row_id: str | None = None


@dataclass
class OrderPlan:
    request: OrderRequest
    supplier: dict
    order_date: date
    lines: list[PlannedLine]
    untaxed: Decimal
    tax_total: Decimal
    total: Decimal
    by_tax: tuple
    read_set: list[tuple[str, str]]
    line_tax_ids: tuple = ()
    line_bases: tuple = ()


def _check_expense(account: dict) -> None:
    if account["is_group"] or account["frozen"] or account["root_type"] != "expense" \
            or account["number"] in SPECIAL_LEAVES:
        raise Refusal(f"{account['number']} {account['name']} is not a usable expense account.",
                      "account_not_expense")


def check_line_account(ctx: Ctx, item: dict, said: str | None, field_path: str) -> dict | None:
    """A service line's expense account, resolved; a stock line names none."""
    if item.get("kind") == "stock":
        if said is not None and said.strip():
            raise Refusal(f"{item['name']} is a stock item, so its line names no account.",
                          "account_on_stock_line", field=field_path)
        return None
    if said is None or not said.strip():
        raise Refusal(f"{item['name']} is a service item, so its line names an expense account.",
                      "account_missing", field=field_path)
    try:
        account = accounts.find_account(ctx, said)
    except Refusal as exc:
        exc.data["field"] = field_path
        raise
    _check_expense(account)
    return account


def match_warehouse(ctx: Ctx, said: str, field_path: str) -> dict:
    """The warehouse the owner named, through stock's warehouse list, with the receipt's match
    and words: the name folded, else the name as typed; unknown names ask with every warehouse."""
    rows = call_service(ctx, "purchases", "stock.list_warehouses", {}).get("warehouses", [])
    want = masters.normalise_name(said)
    hits = [w for w in rows if masters.normalise_name(w.get("name", "")) == want]
    if len(hits) == 1:
        return hits[0]
    exact = [w for w in rows if w.get("name") == said]
    if len(exact) == 1:
        return exact[0]
    labels = [w.get("name", "") for w in rows]
    asked = "; ".join(labels) if labels else "no warehouses"
    raise Refusal(f"There is no warehouse called '{said}'. Which one: {asked}?", "warehouse_unknown",
                  options=labels, field=field_path,
                  choices=[{"label": name, "ref": name} for name in labels])


def resolve_line_warehouse(ctx: Ctx, item: dict, said: str | None, field_path: str
                           ) -> tuple[str | None, str | None, bool]:
    """A stock line's warehouse as (id, name, warn): the named one resolved, else the item's
    receipt warehouse. A service line names none. Warn when neither names one and the books
    hold two or more warehouses, so the card says the line counts in no proposal."""
    if item.get("kind") != "stock":
        if said is not None and said.strip():
            raise Refusal(f"{item['name']} is a service item, so its line names no warehouse.",
                          "warehouse_on_service_line", field=field_path)
        return None, None, False
    if said is not None and said.strip():
        found = match_warehouse(ctx, said.strip(), field_path)
        return found.get("warehouse") or found.get("id"), found.get("name"), False
    out = call_service(ctx, "purchases", "stock.receipt_warehouse", {"item": item["id"]})
    if out.get("warehouse") is not None:
        return out["warehouse"], out.get("name"), False
    return None, None, len(out.get("warehouses", [])) >= 2


def _discount_spelling(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _check_discount(raw: Decimal, field_path: str) -> tuple[Decimal, str]:
    """A discount from 0 to below 100 with at most 2 places, with its stored spelling."""
    value = to_decimal(raw)
    places = -value.as_tuple().exponent if isinstance(value.as_tuple().exponent, int) \
        and value.as_tuple().exponent < 0 else 0
    if not value.is_finite() or value < 0 or value >= 100 or places > 2:
        raise Refusal("A discount is 0 to below 100 percent, with at most 2 decimal places.", "bad_discount",
                      field=field_path)
    return value, _discount_spelling(value)


def _kept(value: str | None) -> str | None:
    """Free text as typed, or None when nothing was sent."""
    return value.strip() if value and value.strip() else None


@dataclass(frozen=True)
class CheckedLine:
    """One order line after the order checks: its item, its expense account (a service line's) and its
    warehouse (a stock line's), with the warning flag of a stock line that has none."""

    item: dict
    account: dict | None
    warehouse_id: str | None
    warehouse_name: str | None
    warn_no_warehouse: bool


def supplier_by_id(ctx: Ctx, supplier_id: str) -> dict:
    """The order's supplier, read by id."""
    found = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id)).mappings().first()
    if found is None:
        raise Refusal("That supplier does not exist in this company.", "supplier_unknown")
    return dict(found)


def item_by_id(ctx: Ctx, item_id: str) -> dict:
    """An order line's item, read by id."""
    hit = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).mappings().first()
    if hit is None:
        raise Refusal("That item does not exist in this company.", "item_unknown")
    return dict(hit)


def check_order(ctx: Ctx, supplier: dict, lines: Sequence, find_item: Callable[[int, Any], dict],
                item_key: str = "item", line_check: Callable[[int, Any, dict], None] | None = None
                ) -> list[CheckedLine]:
    """The checks every new order runs, in this order: the supplier not on hold and in the books currency;
    each line's item (`find_item(n, line)`) one that may be bought, then `line_check` when given; stock
    switched on for a stock item; each line's account rule; each stock line's warehouse. A line carries
    `account` and, where the owner may name one, `warehouse`."""
    if is_held(supplier, ctx.today):
        refuse_if_blocked(supplier, ctx.today, "no order can be made")
    currency = supplier.get("currency") or ctx.currency
    if currency != ctx.currency:
        raise Refusal(f"Orders in {currency} are not in ERPClaw yet.", "order_currency_unsupported")
    found = []
    for n, line in enumerate(lines):
        item = find_item(n, line)
        item_allows(ctx, item, "buy", field=f"lines.{n}.{item_key}")
        if line_check is not None:
            line_check(n, line, item)
        found.append(item)
    if any(item.get("kind") == "stock" for item in found) and not is_enabled(ctx.conn, "stock"):
        raise Refusal(PLANNED_STOCK, "planned", capability="planned.stock")
    checked = []
    for n, (line, item) in enumerate(zip(lines, found)):
        account = check_line_account(ctx, item, line.account, f"lines.{n}.account")
        warehouse_id, warehouse_name, warn = resolve_line_warehouse(
            ctx, item, getattr(line, "warehouse", None), f"lines.{n}.warehouse")
        checked.append(CheckedLine(item, account, warehouse_id, warehouse_name, warn))
    return checked


def _named_item(ctx: Ctx, n: int, line: PurchaseOrderLineInput) -> dict:
    """A card line's item by the owner's name, refused on the line's item field."""
    try:
        return masters.find_item(ctx, line.item)
    except Refusal as exc:
        exc.data["field"] = f"lines.{n}.item"
        raise


def _request(ctx: Ctx, inp: CreatePurchaseOrder) -> OrderRequest:
    supplier = masters.find_supplier(ctx, inp.supplier)
    checked = check_order(ctx, supplier, inp.lines, lambda n, line: _named_item(ctx, n, line))
    resolved = []
    held = held_taxes(ctx, [found.item["id"] for line, found in zip(inp.lines, checked) if line.taxes is None],
                      ctx.today)
    for n, (line, found) in enumerate(zip(inp.lines, checked)):
        item = found.item
        discount = spelling = None
        if line.discount_percent is not None:
            discount, spelling = _check_discount(line.discount_percent, f"lines.{n}.discount_percent")
        if line.rate is not None:
            rate, filled_rate = to_decimal(line.rate), False
        else:
            rate, filled_rate = to_decimal(item["standard_rate"]), True
        taxes = tuple(name.strip() for name in (line.taxes or []) if name.strip())
        tax_row_id = None
        if line.taxes is None and item["id"] in held:  # nothing said: the item's own tax for purchases
            taxes, tax_row_id = tuple(held[item["id"]].names), held[item["id"]].row_id
        resolved.append(ResolvedLine(
            item["id"], to_decimal(line.quantity), rate, discount, spelling,
            found.account["id"] if found.account is not None else None,
            line.expected_date or inp.delivery_date,
            line.description.strip() if line.description else None,
            dict(line.dimensions) if line.dimensions else None, taxes, filled_rate,
            line.expected_date is None, found.warehouse_id, found.warehouse_name, found.warn_no_warehouse,
            tax_row_id))
    return OrderRequest(supplier["id"], inp.delivery_date, tuple(resolved),
                        _kept(inp.terms_note), _kept(inp.delivery_note), _kept(inp.requester),
                        _kept(inp.supplier_ref))


def line_amount(quantity: Decimal, rate: Decimal, discount: Decimal | None, currency: str) -> tuple[Decimal, Decimal]:
    """A line's gross and net: round(quantity x rate), less round(gross x discount / 100)."""
    gross = quantize(to_decimal(quantity) * to_decimal(rate), currency)
    if not discount:
        return gross, gross
    return gross, gross - quantize(gross * to_decimal(discount) / 100, currency)


@dataclass(frozen=True)
class OrderTaxLine:
    """One order line's tax inputs: its net amount, its quantity and the taxes named on it."""

    net: Decimal
    quantity: Decimal
    taxes: tuple[str, ...] = ()


@dataclass(frozen=True)
class OrderTax:
    """An order's tax figures: untaxed, the tax total and one row per tax
    (tax_id, name, base, amount), by tax name; and for each line the ids of
    its taxes and its amount less the taxes included in its price."""

    untaxed: Decimal
    tax_total: Decimal
    by_tax: tuple = ()
    line_ids: tuple = ()
    line_bases: tuple = ()


def compute_order_tax(ctx: Ctx, lines: list[OrderTaxLine], order_date: date, currency: str) -> OrderTax:
    """An order's tax figures through the tax service: untaxed, the tax total
    and one row per tax. A purchase order is a purchase document, as a bill
    is. With no tax on any line the untaxed is the lines' net and the tax
    total is zero; a named tax with the tax plugin off is the planned reply."""
    try:
        tax_out = call_service(ctx, "purchases", "tax.compute", {
            "customer_id": None, "document": "bill", "date": order_date.isoformat(), "currency": currency,
            "keep_zero": True, "lines": [{"line": n, "net": format(line.net, "f"),
                       "quantity": format(line.quantity, "f"), "taxes": list(line.taxes)}
                      for n, line in enumerate(lines, 1)]})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        if any(line.taxes for line in lines):
            raise Refusal("Tax on purchase orders is not switched on in these books.", "planned",
                          capability="planned.tax") from None
        return _untaxed_order(lines, currency)
    if not any(out["taxes"] for out in tax_out["lines"]):
        return _untaxed_order(lines, currency)
    line_ids = tuple(tuple(entry["tax_id"] for entry in out["taxes"]) for out in tax_out["lines"])
    line_bases = tuple(quantize(to_decimal(out["base"]), currency) for out in tax_out["lines"])
    agg: dict[str, dict] = {}
    for out in tax_out["lines"]:
        for entry in out["taxes"]:
            if to_decimal(entry["amount"]) == 0:  # a 0% tax adds nothing to show
                continue
            row = agg.setdefault(entry["tax_id"], {"tax_id": entry["tax_id"], "name": entry["tax"],
                                                   "base": Decimal(0), "amount": Decimal(0)})
            row["base"] += quantize(to_decimal(entry["base"]), currency)
            row["amount"] += quantize(to_decimal(entry["amount"]), currency)
    by_tax = tuple(agg[key] for key in sorted(agg, key=lambda key: agg[key]["name"]))
    untaxed = quantize(sum(line_bases, Decimal(0)), currency)
    tax_total = quantize(sum((entry["amount"] for entry in by_tax), Decimal(0)), currency)
    return OrderTax(untaxed, tax_total, by_tax, line_ids, line_bases)


def _untaxed_order(lines: list[OrderTaxLine], currency: str) -> OrderTax:
    bases = tuple(quantize(line.net, currency) for line in lines)
    untaxed = quantize(sum((line.net for line in lines), Decimal(0)), currency)
    return OrderTax(untaxed, quantize(Decimal(0), currency), (), tuple(() for _ in lines), bases)


def plan_order(ctx: Ctx, request: OrderRequest) -> OrderPlan:
    supplier = supplier_by_id(ctx, request.supplier_id)
    order_date = ctx.today
    currency = ctx.currency
    planned = []
    rows = {("company", ctx.company_id), ("party", supplier["id"]),
            ("fiscal_period", ledger.find_period(ctx, order_date)["id"])}
    for n, line in enumerate(request.lines):
        item = item_by_id(ctx, line.item_id)
        rows.add(("item", item["id"]))
        try:
            tags = dimensions.validate(ctx, line.dimensions)
        except Refusal as exc:
            exc.data["field"] = f"lines.{n}.dimensions"
            raise
        for value in tags.values():
            rows.add(("dimension_value", value["id"]))
        account = None
        if line.account_id is not None:
            row = ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id,
                m.account.c.id == line.account_id)).mappings().first()
            if row is None:
                raise Refusal(f"I can't find an account called '{line.account_id}'.", "account_unknown")
            account = dict(row)
            _check_expense(account)
            rows.add(("account", account["id"]))
        gross, amount = line_amount(line.quantity, line.rate, line.discount, currency)
        planned.append(PlannedLine(item, to_decimal(line.quantity), to_decimal(line.rate), line.discount,
                                   line.discount_spelling, gross, amount, account, line.expected_date,
                                   line.description, tags, line.taxes, line.filled_rate, line.filled_expected,
                                   line.warehouse_id, line.warehouse_name, line.warn_no_warehouse, line.tax_row_id))
        if line.warehouse_id is not None:
            rows.add(("stock_warehouse", line.warehouse_id))
        if line.tax_row_id is not None:
            rows.add(("tax_item", line.tax_row_id))
    taxed = compute_order_tax(
        ctx, [OrderTaxLine(line.amount, line.quantity, line.taxes) for line in planned],
        order_date, currency)
    for entry in taxed.by_tax:
        rows.add(("tax_rate", entry["tax_id"]))
    total = quantize(taxed.untaxed + taxed.tax_total, currency)
    return OrderPlan(request, supplier, order_date, planned, taxed.untaxed, taxed.tax_total, total,
                     taxed.by_tax, sorted(rows), taxed.line_ids, taxed.line_bases)


def warehouse_warnings(plan: OrderPlan) -> list[str]:
    """One warning for each stock line with no warehouse, in line order."""
    return [f"No warehouse is named for {line.item['name']}, and these books have no default "
            "warehouse, so reorder proposals do not count this line."
            for line in plan.lines if line.warn_no_warehouse]


def preview_order(ctx: Ctx, request: OrderRequest) -> Preview:
    plan = plan_order(ctx, request)
    sh = Shown(ctx.currency)
    sh.title("Create a purchase order")
    sh.line("Supplier", plan.supplier["name"])
    sh.line("Delivery date", f"{request.delivery_date:%d %b %Y}")
    houses = sorted({line.warehouse_name for line in plan.lines if line.warehouse_name})
    if houses:
        sh.line("Warehouse", ", ".join(houses))
    for line in plan.lines:
        rate = sh.unit_price(line.rate)
        amount = sh.amount(line.amount)
        if line.discount:
            value = (f"{fmt_qty(line.quantity)} x {rate} less {line.discount_spelling}% = {amount}")
        else:
            value = f"{fmt_qty(line.quantity)} x {rate} = {amount}"
        if line.description:
            value += f", {line.description}"
        if line.tags:
            value += f"; tags {dimensions.card_tags({k: v['name'] for k, v in line.tags.items()})}"
        sh.line(line.item["name"], value)
    if plan.by_tax:
        sh.line("Untaxed", f"{sh.amount(plan.untaxed)} {ctx.currency}")
        for entry in plan.by_tax:
            sh.line("Tax", f"{entry['name']} on {sh.amount(entry['base'])} = {sh.amount(entry['amount'])}")
    else:
        sh.line("Tax", NO_TAX_NOTICE)
    sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    if plan.supplier.get("payment_days") is not None:
        sh.line("Payment terms", f"{plan.supplier['payment_days']} days")
    sh.book(BOOK_LINE)
    for text in warehouse_warnings(plan):
        sh.warning(text)
    for n, line in enumerate(plan.lines):
        if line.filled_rate:
            shown = fmt_rate(line.rate, ctx.currency).replace(",", "")
            sh.filled(f"lines.{n}.rate", shown, "standard_rate",
                      f"{shown}: you did not send lines.{n}.rate, so the item's standard rate is used.")
        if line.filled_expected:
            iso = line.expected_date.isoformat()
            sh.filled(f"lines.{n}.expected_date", iso, "delivery_date",
                      f"{iso}: you did not send lines.{n}.expected_date, so the delivery date is used.")
        if line.tax_row_id is not None:
            shown = held_words(list(line.taxes))
            sh.filled(f"lines.{n}.taxes", shown, "item_tax",
                      f"{shown}: you did not send lines.{n}.taxes, so the tax that {line.item['name']} holds "
                      "for purchases is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()
                           ).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def order_read_set(ctx: Ctx, request: OrderRequest) -> list[tuple[str, str]]:
    return plan_order(ctx, request).read_set


def _order_result(ctx: Ctx, number: str, supplier_name: str, total: Decimal, delivery_date: date) -> Result:
    sh = Shown(ctx.currency)
    shown = sh.amount(total, "total", number)
    return Result(f"Saved purchase order {number} for {supplier_name}: {shown}, "
                  f"for delivery by {delivery_date:%d %b %Y}.",
                  {"number": number, "total": str(total)}, [shown], sh.amounts)


def insert_order(ctx: Ctx, plan: OrderPlan, operation_key: str | None, import_ref: str | None = None) -> dict:
    """Write a planned order as `submitted`, numbered from the PO series, with its lines. An order brought from
    the old system keeps that system's number (`import_ref`) and is audited as an import."""
    request = plan.request
    number = next_number(ctx, "PO", plan.order_date)
    oid = new_id()
    ctx.conn.execute(ot.purchase_order.insert().values(
        id=oid, company_id=ctx.company_id, number=number, supplier_id=request.supplier_id,
        order_date=plan.order_date, delivery_date=request.delivery_date, currency=ctx.currency,
        untaxed=plan.untaxed, tax=plan.tax_total, total=plan.total,
        payment_days=plan.supplier.get("payment_days"), terms_note=request.terms_note,
        delivery_note=request.delivery_note, requester=request.requester, supplier_ref=request.supplier_ref,
        status="submitted", revision=1, operation_key=operation_key, created_at=now(), import_ref=import_ref))
    for n, (line, resolved) in enumerate(zip(plan.lines, request.lines), 1):
        ctx.conn.execute(ot.purchase_order_line.insert().values(
            id=new_id(), company_id=ctx.company_id, order_id=oid, currency=ctx.currency, line_no=n,
            item_id=line.item["id"], description=line.description, quantity=line.quantity, rate=line.rate,
            discount_percent=line.discount_spelling, amount=line.amount,
            account_id=line.account["id"] if line.account is not None else None,
            warehouse_id=resolved.warehouse_id, expected_date=line.expected_date,
            dimension_set_id=dimensions.set_for(ctx, resolved.dimensions),
            taxes=encoded(plan.line_tax_ids[n - 1]), untaxed=plan.line_bases[n - 1]))
    if import_ref is None:
        audit(ctx, "create_purchase_order", "purchase_order", oid,
              detail={"number": number, "total": str(plan.total)})
    else:
        audit(ctx, "import_purchase_order", "purchase_order", oid,
              detail={"number": number, "total": str(plan.total), "import_ref": import_ref})
    return {"id": oid, "number": number}


def commit_order(ctx: Ctx, request: OrderRequest, operation_key: str) -> Result:
    plan = plan_order(ctx, request)
    made = insert_order(ctx, plan, operation_key)
    return _order_result(ctx, made["number"], plan.supplier["name"], plan.total, request.delivery_date)


def order_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    name = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == row["supplier_id"])).scalar_one_or_none()
    return _order_result(ctx, row["number"], name or row["supplier_id"], row["total"], row["delivery_date"])


def preview(ctx: Ctx, inp: CreatePurchaseOrder) -> Preview:
    refuse_blank_line_taxes(inp.lines)
    return preview_order(ctx, _request(ctx, inp))


def read_set(ctx: Ctx, inp: CreatePurchaseOrder) -> list[tuple[str, str]]:
    return order_read_set(ctx, _request(ctx, inp))


def commit(ctx: Ctx, inp: CreatePurchaseOrder, key: str) -> Result:
    return commit_order(ctx, _request(ctx, inp), key)


CREATE_PURCHASE_ORDER = WriteContract(
    NAME, "purchases", "write",
    "Order goods or services from a supplier, for delivery later.",
    CreatePurchaseOrder, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=order_by_key,
    moves_money=False, policy_class="routine", amounts=("total",), planned=None)

CONTRACTS = [CREATE_PURCHASE_ORDER]

# The tax call above runs under the plugin's own optional use of the tax
# service, named once there; naming it again here is refused at import.
DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="purchase_orders", place=10)},
    "approval_amounts": [NAME],
    "uses": ["stock.receipt_warehouse?"],
}
