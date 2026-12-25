"""Bill visits through Sales or issue and reverse their warranty parts."""
import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import dimensions, ledger, models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import quantize, to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service, is_enabled
from erpclaw_core.previews import answer_tax_words, show_tax_words

from ..numbers import ISSUE_VOUCHER, REVERSAL_VOUCHER
from ..tables import schedule, visit
from . import Name, Note
from .schedule import find_schedule
from .visit import (
    GetVisit, _warehouses, exact, find_visit, issue_inputs, part_card, part_read_set, parts_of, restore_schedule,
    visit_read_set,
)

BILL = "bill_service_visit"
ISSUE = "issue_service_visit_parts"
CANCEL = "cancel_service_visit"
ZERO = Decimal("0")
Dimensions = dict[str, str]
Taxes = Annotated[list[Name], Field(max_length=5)]


class PartPrice(Input):
    rate: Annotated[Decimal, BeforeValidator(exact), Field(ge=0)] | None = None
    taxes: Taxes | None = None
    no_tax: bool = Field(default=False, description="true only when the owner said this line has no tax. "
                                                    "An empty taxes list says nothing.")
    dimensions: Dimensions | None = None


class Labour(Input):
    account: Name
    amount: Annotated[Decimal, BeforeValidator(exact), Field(gt=0)]
    note: Note | None = None
    taxes: Taxes | None = None
    no_tax: bool = Field(default=False, description="true only when the owner said this line has no tax. "
                                                    "An empty taxes list says nothing.")
    dimensions: Dimensions | None = None


class BillVisit(GetVisit):
    posting_date: dt.date | None = None
    parts: list[PartPrice] | None = Field(
        default=None, max_length=20,
        description="Rates and taxes in saved part order. Omit for all parts at their usual rates, or use [] "
                    "for a labour-only bill.")
    labour: Labour | None = None
    dimensions: Dimensions | None = None

    @property
    def date(self) -> dt.date | None:
        return self.posting_date


class DatedVisit(GetVisit):
    date: dt.date | None = Field(default=None, description="The posting or reversal date. Defaults to today.")


class CancelVisit(DatedVisit):
    def takes_no_date(self, ctx: Ctx) -> bool:
        return not find_visit(ctx, self.visit)["parts_issued"]


def _not_cancelled(row: dict) -> None:
    if row["status"] == "cancelled":
        raise Refusal(f"Visit {row['number']} is cancelled.", "maint_visit_cancelled")


def _not_billed(row: dict) -> None:
    _not_cancelled(row)
    if row["invoice_id"] is not None:
        raise Refusal(f"Visit {row['number']} is already billed on invoice {row['invoice_number']}.",
                      "maint_visit_billed")


def _day(ctx: Ctx, said: dt.date | None) -> dt.date:
    day = said or ctx.today
    if day > ctx.today:
        raise Refusal("The posting date cannot be in the future.", "future_date", field="date")
    return day


def _result(ctx: Ctx, text: str, amount: Decimal, tell: list[dict] | None = None, **data) -> Result:
    sh = Shown(ctx.currency)
    shown = sh.amount(amount, "total", data["number"])
    text = f"{text} ({shown} {ctx.currency})."
    data = {**data, "total": format(quantize(amount, ctx.currency), "f")}
    words, figures = answer_tax_words(sh, tell or [], data["number"])
    if words:  # what the books chose for the tax of a line
        text += f" {words}"
        data["tax_notes"] = [word["text"] for word in tell]
    return Result(text, data, [shown, *figures], sh.amounts)


def _account_rows(ctx: Ctx, numbers: set[str]) -> dict:
    return {row.number: row for row in ctx.conn.execute(select(
        m.account.c.number, m.account.c.id, m.account.c.account_type).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number.in_(numbers)))}


def _books(sh: Shown, label: str, debit, credit) -> None:
    side, amount = ("debit", debit) if to_decimal(debit) else ("credit", credit)
    sh.book(f"{label}: {side} {sh.amount(amount)} {sh.currency}")


def _stock_books(ctx: Ctx, sh: Shown, legs: list[ledger.Line]) -> None:
    accounts = {row.id: row for row in ctx.conn.execute(select(
        m.account.c.id, m.account.c.number, m.account.c.name).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id.in_({line.account_id for line in legs})))}
    for line in legs:
        account = accounts[line.account_id]
        _books(sh, f"{account.number} {account.name}", line.debit, line.credit)


def _current_stock_parts(ctx: Ctx, parts: list[dict]) -> list[dict]:
    if not parts:
        return []
    names = _warehouses(ctx)
    return [part | {"warehouse": names[part["warehouse_id"]]} for part in parts]


@dataclass
class InvoicePlan:
    inputs: dict
    output: dict
    parts: list[dict]
    part_rates: list[Decimal]
    parts_cost: Decimal
    read_set: list[tuple[str, str]]


def _list_rates(ctx: Ctx, customer_id: str, parts: list[dict]) -> dict[str, Decimal]:
    """What the customer pays for each part's item when no rate is said: the answer of the sales app, which
    the invoice takes too (the customer's price list rate, else the item's own rate)."""
    if not parts:
        return {}
    got = call_service(ctx, "maintenance", "sales.list_prices",
                       {"customer_id": customer_id, "item_ids": sorted({part["item_id"] for part in parts})})
    return {row["item_id"]: to_decimal(row["rate"]) for row in got["rows"]}


def _bill_plan(ctx: Ctx, row: dict, inp: BillVisit) -> InvoicePlan:
    _not_billed(row)
    if not is_enabled(ctx.conn, "sales"):
        raise Refusal("The Sales app is off in these books.", "plugin_not_enabled", plugin="sales")
    parts = parts_of(ctx, row)
    refs = visit_read_set(row, parts)
    included = parts if inp.parts != [] else []
    if included and row["parts_issued"]:
        raise Refusal(f"Visit {row['number']} already took its parts out of stock; it cannot be billed with parts.",
                      "maint_visit_issued")
    if parts and not included and not row["parts_issued"]:
        raise Refusal(f"Issue the parts for visit {row['number']} before billing labour alone.",
                      "maint_visit_parts_pending")
    prices = [PartPrice()] * len(included) if inp.parts is None else inp.parts
    if len(prices) != len(included):
        raise Refusal("Give a rate and tax entry for each saved part being billed.", "maint_visit_bill_lines")
    lines, rates = [], []
    listed = _list_rates(ctx, row["customer_id"], included)
    for part, price in zip(included, prices, strict=True):
        refs.extend(part_read_set([part]))
        rates.append(price.rate if price.rate is not None else listed[part["item_id"]])
        lines.append({"item_id": part["item_id"], "quantity": part["quantity"],
                      "warehouse_id": part["warehouse_id"], "lot": part["lot"], "serial": part["serial"],
                      "rate": None if price.rate is None else format(price.rate, "f"), "taxes": price.taxes,
                      "no_tax": price.no_tax, "dimensions": (inp.dimensions or {}) | (price.dimensions or {})})
    if inp.labour is not None:
        labour = inp.labour
        account = find_account(ctx, labour.account)
        lines.append({"account_id": account["id"], "amount": format(labour.amount, "f"),
                      "note": labour.note or f"Labour {row['minutes']} minutes", "taxes": labour.taxes,
                      "no_tax": labour.no_tax, "label": "Labour",
                      "dimensions": (inp.dimensions or {}) | (labour.dimensions or {})})
    if not lines:
        raise Refusal("A service visit invoice needs parts or a labour line.", "maint_visit_bill_lines")
    args = {"customer_id": row["customer_id"], "posting_date": (inp.posting_date or ctx.today).isoformat(),
            "lines": lines, "outside_order_id": row["number"]}
    output = call_service(ctx, "maintenance", "sales.preview_make_invoice", args)
    accounts = _account_rows(ctx, {line["account_number"] for line in output["lines"]})
    cost = sum((to_decimal(line["debit"]) for line in output["lines"]
                if accounts[line["account_number"]].account_type == "cost_of_goods_sold"), ZERO)
    refs.extend(tuple(ref) for ref in output["read_set"])
    refs.extend(("account", account.id) for account in accounts.values())
    return InvoicePlan(args, output, _current_stock_parts(ctx, included), rates, cost, refs)


def _with_tags(ctx: Ctx, text: str, mapping: Dimensions) -> str:
    tags = {kind: row["name"] for kind, row in dimensions.validate(ctx, mapping).items()}
    return f"{text} ({dimensions.card_tags(tags)})" if tags else text


def _bill_preview(ctx: Ctx, inp: BillVisit) -> Preview:
    row = find_visit(ctx, inp.visit)
    plan = _bill_plan(ctx, row, inp)
    ctx.extra[BILL] = plan
    sh = Shown(ctx.currency)
    sh.title("Bill a service visit")
    sh.line("Visit", row["number"])
    invoice_lines = plan.inputs["lines"]
    for part, rate, line in zip(plan.parts, plan.part_rates, invoice_lines[:len(plan.parts)], strict=True):
        places = [part["warehouse"]]
        places.extend(f"{key} {part[key]}" for key in ("lot", "serial") if part[key])
        text = f"{sh.quantity(part['quantity'])} at {sh.unit_price(rate)} {ctx.currency} from {', '.join(places)}"
        sh.line(part["item"], _with_tags(ctx, text, line["dimensions"]))
    if inp.labour is not None:
        labour = invoice_lines[-1]
        text = f"{sh.amount(inp.labour.amount)} {ctx.currency}"
        sh.line(labour["note"], _with_tags(ctx, text, labour["dimensions"]))
    for card_row in plan.output["card_rows"]:
        label, value = card_row["label"], card_row["value"]
        if label == "Tax":
            # Sales formats this row as '<tax name> on <base> = <tax>'. Read from the right because the name is free text.
            name_and_base, tax = value.rsplit(" = ", 1)
            name, base = name_and_base.rsplit(" on ", 1)
            value = f"{name} on {sh.amount(base)} = {sh.amount(tax)}"
        elif label == "Total":
            value = f"{sh.amount(plan.output['total'])} {ctx.currency}"
        sh.line(label, value)
    show_tax_words(sh, plan.output["ask"], plan.output["tell"])
    if plan.parts:
        sh.line("Parts cost", f"{sh.amount(plan.parts_cost)} {ctx.currency}")
    for line in plan.output["lines"]:
        _books(sh, f"{line['account_number']} {line['account_name']}", line["debit"], line["credit"])
    return Preview(sh.card(), state_token(row, plan.inputs, plan.output), needs=ApprovalNeeds(
        amount=to_decimal(plan.output["total"])), policy_class="ask" if plan.output["ask"] else None)


def _bill_read_set(ctx: Ctx, inp: BillVisit) -> list[tuple[str, str]]:
    plan = ctx.extra.get(BILL)
    if plan is None:
        plan = _bill_plan(ctx, find_visit(ctx, inp.visit), inp)
    return plan.read_set


def _bill_commit(ctx: Ctx, inp: BillVisit, key: str) -> Result:
    ledger.lock_chain(ctx)
    row = find_visit(ctx, inp.visit, lock=True)
    _not_billed(row)
    plan = ctx.extra.get(BILL)
    if plan is None:
        plan = _bill_plan(ctx, row, inp)
    output = call_service(ctx, "maintenance", "sales.make_invoice", plan.inputs)
    ctx.conn.execute(visit.update().where(visit.c.company_id == ctx.company_id, visit.c.id == row["id"]).values(
        status="billed", invoice_id=output["invoice_id"], invoice_number=output["number"]))
    return _result(ctx, f"Billed visit {row['number']} on invoice {output['number']}", to_decimal(output["total"]),
                   output["tell"], number=row["number"], status="billed", invoice_id=output["invoice_id"],
                   invoice_number=output["number"])


def _legs(output: dict) -> list[ledger.Line]:
    return [ledger.Line(line["account"], debit=to_decimal(line["debit"]), credit=to_decimal(line["credit"]),
                        currency=line["currency"]) for line in output["ledger_lines"]]


def _posting_refs(ctx: Ctx, day: dt.date, legs: list[ledger.Line]) -> list[tuple[str, str]]:
    period = ledger.open_period(ctx, day)
    return [("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"]),
            *(("account", leg.account_id) for leg in legs)]


def _check_issue(row: dict) -> None:
    _not_billed(row)
    if row["parts_issued"]:
        raise Refusal(f"Visit {row['number']} already took its parts out of stock.", "maint_visit_already_issued")


@dataclass
class IssuePlan:
    inputs: dict
    parts: list[dict]
    costs: list[dict]
    legs: list[ledger.Line]
    amount: Decimal
    read_set: list[tuple[str, str]]


def _issue_plan(ctx: Ctx, row: dict, inp: DatedVisit) -> IssuePlan:
    _check_issue(row)
    parts = parts_of(ctx, row)
    if not parts:
        raise Refusal(f"Visit {row['number']} has no parts to issue.", "maint_visit_no_parts")
    day = _day(ctx, inp.date)
    args = issue_inputs(row["id"], day, parts)
    output = call_service(ctx, "maintenance", "stock.preview_issue", args)
    legs = _legs(output)
    if legs:
        legs = ledger.check_post(ctx, day, ISSUE_VOUCHER, row["id"], legs)
    refs = visit_read_set(row, parts) + part_read_set(parts) + _posting_refs(ctx, day, legs)
    refs.extend(tuple(ref) for ref in output["read_set"])
    return IssuePlan(args, _current_stock_parts(ctx, parts), output["lines"], legs,
                     sum((leg.debit for leg in legs), ZERO), refs)


def _issue_preview(ctx: Ctx, inp: DatedVisit) -> Preview:
    row = find_visit(ctx, inp.visit)
    plan = _issue_plan(ctx, row, inp)
    ctx.extra[ISSUE] = plan
    sh = Shown(ctx.currency)
    sh.title("Issue warranty parts")
    sh.line("Visit", row["number"])
    sh.line("Posting date", plan.inputs["posting_date"])
    for part, cost in zip(plan.parts, plan.costs, strict=True):
        part_card(sh, part, cost["cost"])
    sh.line("Parts cost", f"{sh.amount(plan.amount)} {ctx.currency}")
    _stock_books(ctx, sh, plan.legs)
    return Preview(sh.card(), state_token(row, plan.inputs, plan.costs), needs=ApprovalNeeds(amount=plan.amount))


def _issue_read_set(ctx: Ctx, inp: DatedVisit) -> list[tuple[str, str]]:
    return (ctx.extra.get(ISSUE) or _issue_plan(ctx, find_visit(ctx, inp.visit), inp)).read_set


def _issue_commit(ctx: Ctx, inp: DatedVisit, key: str) -> Result:
    ledger.lock_chain(ctx)
    row = find_visit(ctx, inp.visit, lock=True)
    _check_issue(row)
    plan = ctx.extra.get(ISSUE) or _issue_plan(ctx, row, inp)
    output = call_service(ctx, "maintenance", "stock.issue", plan.inputs)
    legs = _legs(output)
    posting_id = None
    if legs:
        posting_id = ledger.post(ctx, dt.date.fromisoformat(plan.inputs["posting_date"]), ISSUE_VOUCHER, row["id"],
                                 legs, memo=f"Parts for {row['number']}", operation_key=key).posting_id
    ctx.conn.execute(visit.update().where(visit.c.company_id == ctx.company_id, visit.c.id == row["id"]).values(
        status="issued", parts_issued=True, issue_posting_id=posting_id))
    return _result(ctx, f"Issued parts for visit {row['number']}", plan.amount, number=row["number"],
                   status="issued", issue_posting_id=posting_id)


@dataclass
class CancelPlan:
    saved_schedule: dict | None
    amount: Decimal
    read_set: list[tuple[str, str]]
    reversal: dict | None = None
    invoice: dict | None = None
    mirror: list[ledger.Line] = field(default_factory=list)


def _cancel_plan(ctx: Ctx, row: dict, inp: CancelVisit) -> CancelPlan:
    _not_cancelled(row)
    parts = parts_of(ctx, row)
    saved_schedule = find_schedule(ctx, row["schedule"]) if row["schedule"] is not None else None
    refs = visit_read_set(row, parts)
    if saved_schedule is not None:
        refs.append((schedule.name, saved_schedule["id"]))
    plan = CancelPlan(saved_schedule, ZERO, refs)
    issue_id = row["issue_posting_id"]
    if row["invoice_id"] is not None:
        plan.invoice = call_service(ctx, "maintenance", "sales.invoice_state", {"invoice_id": row["invoice_id"]})
        invoice = plan.invoice
        if invoice["status"] != "cancelled":
            message = (f"Cancel invoice {invoice['number']} in sales first, then cancel this visit."
                       if row["parts_issued"] else
                       f"Invoice {invoice['number']} is {invoice['status']}; "
                       "a visit is cancelled only after its invoice is cancelled.")
            raise Refusal(message, "maint_visit_billed")
        refs.append(("sales_invoice", row["invoice_id"]))
        plan.amount = to_decimal(invoice["total"])
    if row["parts_issued"]:
        day = _day(ctx, inp.date)
        original = {"voucher_type": ISSUE_VOUCHER, "voucher": row["id"]}
        args = {"original": original, "reversal_date": day.isoformat()}
        stock = call_service(ctx, "maintenance", "stock.preview_reverse", args)
        plan.reversal = args | {"reversal": {"voucher_type": REVERSAL_VOUCHER, "voucher": row["id"]}}
        if issue_id is not None:
            plan.mirror = ledger.check_reverse(ctx, issue_id, day)
            refs.append(("posting", issue_id))
            refs.extend(("ledger_entry", entry_id) for entry_id in ctx.conn.execute(select(m.ledger_entry.c.id).where(
                m.ledger_entry.c.company_id == ctx.company_id, m.ledger_entry.c.posting_id == issue_id)).scalars())
        plan.amount = sum((leg.debit for leg in plan.mirror), ZERO)
        refs.extend(_posting_refs(ctx, day, plan.mirror))
        refs.extend(tuple(ref) for ref in stock["read_set"])
    return plan


def _cancel_preview(ctx: Ctx, inp: CancelVisit) -> Preview:
    row = find_visit(ctx, inp.visit)
    plan = _cancel_plan(ctx, row, inp)
    ctx.extra[CANCEL] = plan
    sh = Shown(ctx.currency)
    sh.title("Cancel a service visit")
    sh.line("Visit", row["number"])
    if row["invoice_number"]:
        sh.line("Cancelled invoice", row["invoice_number"])
    if plan.reversal is not None:
        sh.line("Reversal date", plan.reversal["reversal_date"])
        sh.book("Return the issued parts to stock.")
    if plan.mirror:
        _stock_books(ctx, sh, plan.mirror)
    else:
        sh.book("Nothing is posted to the ledger.")
    if plan.saved_schedule is not None and plan.saved_schedule["last_visit"] == row["number"]:
        sh.line("Schedule", plan.saved_schedule["number"])
        sh.line("Restore next due date", row["prior_next_due"].isoformat())
    sh.line("Amount", f"{sh.amount(plan.amount)} {ctx.currency}")
    token = state_token(row, plan.saved_schedule, plan.invoice, plan.reversal, plan.mirror)
    rights = ("reverse",) if plan.reversal is not None else ()
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=plan.amount, rights=rights))


def _cancel_read_set(ctx: Ctx, inp: CancelVisit) -> list[tuple[str, str]]:
    return (ctx.extra.get(CANCEL) or _cancel_plan(ctx, find_visit(ctx, inp.visit), inp)).read_set


def _cancel_commit(ctx: Ctx, inp: CancelVisit, key: str) -> Result:
    ledger.lock_chain(ctx)
    row = find_visit(ctx, inp.visit, lock=True)
    _not_cancelled(row)
    plan = _cancel_plan(ctx, row, inp)
    if plan.reversal is not None:
        call_service(ctx, "maintenance", "stock.reverse_movements", plan.reversal)
        if row["issue_posting_id"] is not None:
            ledger.reverse(ctx, row["issue_posting_id"], dt.date.fromisoformat(plan.reversal["reversal_date"]))
    restore_schedule(ctx, row, plan.saved_schedule)
    ctx.conn.execute(visit.update().where(visit.c.company_id == ctx.company_id, visit.c.id == row["id"]).values(
        status="cancelled"))
    return _result(ctx, f"Cancelled service visit {row['number']}", plan.amount, number=row["number"],
                   status="cancelled")


CONTRACTS = [
    WriteContract(BILL, "maintenance", "write", "Bill a service visit with a sales invoice for parts or labour.",
                  BillVisit, preview=_bill_preview, commit=_bill_commit, read_set=_bill_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=BILL),
                  policy_class="routine", moves_money=True, amounts=("total", "tax_note")),
    WriteContract(ISSUE, "maintenance", "write", "Issue the recorded parts of a warranty service visit.", DatedVisit,
                  preview=_issue_preview, commit=_issue_commit, read_set=_issue_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=ISSUE),
                  policy_class="routine", moves_money=True, amounts=("total",)),
    WriteContract(CANCEL, "maintenance", "write", "Cancel a service visit and reverse any warranty parts issue.",
                  CancelVisit, preview=_cancel_preview, commit=_cancel_commit, read_set=_cancel_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CANCEL),
                  policy_class="ask", moves_money=True, amounts=("total",),
                  no_date_reason={"en": "cancelling this visit posts nothing."}),
]
