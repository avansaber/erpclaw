"""Fixed-stage opportunities and the open pipeline total."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

from pydantic import TypeAdapter

from erpclaw_core import dialect, models
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Preview, Result, Shown, state_token
from erpclaw_core.masters import find_customer
from erpclaw_core.money import MoneyError, quantize, to_amount
from erpclaw_core.numbering import next_number

from ..tables import contact, lead, opportunity
from . import (
    Exact, Name, Number, RecordInput, by_id, company_rows, find_number, list_rows, party_name, public_row, read,
    read_links, store, write,
)
from .contact import find_contact
from .lead import find_lead

OPEN_STAGES = ("new", "qualified", "proposal", "negotiation")
CLOSED_STAGES = ("won", "lost")


class AddOpportunity(RecordInput):
    title: Name
    expected_amount: Exact
    expected_closing_date: date | None = None
    lead: Number | None = None
    customer: Name | None = None
    contact: Number | None = None


class ListOpportunities(RecordInput):
    stage: Name | None = None
    lead: Number | None = None
    customer: Name | None = None


class OpportunityNumber(RecordInput):
    opportunity: Number


class ChangeStage(OpportunityNumber):
    stage: Name
    expected_amount: Exact | None = None
    expected_closing_date: date | None = None


def find_opportunity(ctx, number):
    return find_number(ctx, opportunity, number, "opportunity", f"There is no opportunity {number}.", tail=True)


def require_open(row):
    if row["stage"] in CLOSED_STAGES:
        raise Refusal(f"Opportunity {row['number']} is {row['stage']}; it is closed.", "crm_opportunity_closed")


def _stage(value):
    if value not in (*OPEN_STAGES, *CLOSED_STAGES):
        raise Refusal("Stage must be new, qualified, proposal, negotiation, won or lost.", "crm_bad_stage")
    return value


def _expected(ctx, value):
    if value < 0:
        raise Refusal("The expected amount cannot be less than zero.", "crm_bad_expected")
    try:
        return to_amount(value, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"The expected amount must be a plain amount in {ctx.currency}: {e}.", "bad_amount",
                      field="expected_amount") from None


def _links(ctx, inp):
    return (find_lead(ctx, inp.lead) if inp.lead else None,
            find_customer(ctx, inp.customer) if inp.customer else None)


def _add_plan(ctx, inp):
    if not (inp.lead or inp.customer):
        raise Refusal("Name a lead or a customer for the opportunity.", "crm_no_party")
    linked_lead, customer = _links(ctx, inp)
    linked_contact = find_contact(ctx, inp.contact) if inp.contact else None
    return linked_lead, customer, linked_contact, _expected(ctx, inp.expected_amount)


def _preview_add(ctx, inp):
    linked_lead, customer, linked_contact, amount = _add_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Add an opportunity")
    shown.line("Title", inp.title)
    shown.line("Stage", "new")
    shown.line("Expected amount", f"{shown.amount(amount)} {ctx.currency}")
    if inp.expected_closing_date is not None:
        shown.line("Expected closing date", inp.expected_closing_date.isoformat())
    if linked_lead:
        shown.line("Lead", f"{linked_lead['number']} {linked_lead['name']}")
    if customer:
        shown.line("Customer", customer["name"])
    if linked_contact:
        shown.line("Contact", f"{linked_contact['number']} {linked_contact['name']}")
    return Preview(shown.card(), state_token(ctx.today))


def _add_read_set(ctx, inp):
    linked_lead, customer, linked_contact, _ = _add_plan(ctx, inp)
    return read_links(ctx, (lead, linked_lead), (models.party, customer), (contact, linked_contact))


def _add(ctx, inp, key):
    linked_lead, customer, linked_contact, amount = _add_plan(ctx, inp)
    number = next_number(ctx, "OPP", ctx.today)
    record_id = store(ctx, opportunity, number, title=inp.title, stage="new", currency=ctx.currency,
                      expected_amount=amount, expected_closing_date=inp.expected_closing_date, created_on=ctx.today,
                      lead_id=linked_lead and linked_lead["id"], customer_id=customer and customer["id"],
                      contact_id=linked_contact and linked_contact["id"])
    return Result(f"Added opportunity {number} for {inp.title}.",
                  {"number": number, "id": record_id, "stage": "new"})


def _data(ctx, row, *extra):
    linked_lead = by_id(ctx, lead, row["lead_id"])
    return {**public_row(row, "number", "title", "stage", "currency", "lead_id", "customer_id", *extra),
            "expected_amount": str(row["expected_amount"]), "customer": party_name(ctx, row["customer_id"]),
            "lead": linked_lead["number"] if linked_lead else None,
            "lead_name": linked_lead["name"] if linked_lead else None}


def _line(shown, data):
    amount = shown.amount(Decimal(data["expected_amount"]), "expected_amount", data["number"])
    link = data["customer"] or data["lead_name"]
    return f"{data['number']} {data['title']} ({data['stage']}), {amount} {data['currency']} for {link}"


def _list(ctx, inp):
    query = company_rows(ctx, opportunity)
    linked_lead, customer = _links(ctx, inp)
    if inp.stage and inp.stage != "all":
        query = query.where(opportunity.c.stage == _stage(inp.stage))
    if linked_lead:
        query = query.where(opportunity.c.lead_id == linked_lead["id"])
    if customer:
        query = query.where(opportunity.c.customer_id == customer["id"])
    total_query = query.where(opportunity.c.stage.in_(OPEN_STAGES))
    total = quantize(dialect.decimal_total(ctx, total_query, opportunity.c.expected_amount) or Decimal(0), ctx.currency)
    rows = [_data(ctx, row) for row in list_rows(ctx, query, opportunity)]
    shown = Shown(ctx.currency)
    head = f"Expected from open opportunities: {shown.amount(total, 'open_total')} {ctx.currency}."
    return Result("\n".join([head, *(_line(shown, row) for row in rows)]),
                  {"rows": rows, "open_total": str(total), "currency": ctx.currency}, amounts=shown.amounts)


def _get(ctx, inp):
    row = find_opportunity(ctx, inp.opportunity)
    linked_contact = by_id(ctx, contact, row["contact_id"])
    data = _data(ctx, row, "id", "contact_id", "expected_closing_date", "created_on",
                 "latest_estimate_id", "latest_estimate_number")
    data.update(contact=linked_contact["number"] if linked_contact else None,
                contact_name=linked_contact["name"] if linked_contact else None)
    shown = Shown(ctx.currency)
    details = [_line(shown, data)]
    if data["lead"] and data["customer"]:
        details.append(f"Lead: {data['lead']} {data['lead_name']}")
    if linked_contact:
        details.append(f"Contact: {data['contact']} {data['contact_name']}")
    if data["expected_closing_date"]:
        details.append(f"Expected closing date: {data['expected_closing_date']}")
    if data["latest_estimate_number"]:
        details.append(f"Latest estimate: {data['latest_estimate_number']}")
    return Result("\n".join(details), data, amounts=shown.amounts)


def _change_plan(ctx, inp):
    row = find_opportunity(ctx, inp.opportunity)
    require_open(row)
    amount = row["expected_amount"] if inp.expected_amount is None else _expected(ctx, inp.expected_amount)
    closing = inp.expected_closing_date or row["expected_closing_date"]
    return row, _stage(inp.stage), amount, closing


def _preview_change(ctx, inp):
    row, stage, amount, closing = _change_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Change an opportunity stage")
    shown.line("Opportunity", f"{row['number']} {row['title']}")
    shown.line("Stage", f"{row['stage']} to {stage}")
    shown.line("Expected amount",
               f"{shown.amount(row['expected_amount'])} to {shown.amount(amount)} {ctx.currency}")
    if closing is not None:
        shown.line("Expected closing date", f"{row['expected_closing_date'] or 'none given'} to {closing}")
    return Preview(shown.card(), state_token(row["id"]))


def _change_read_set(ctx, inp):
    return read_links(ctx, (opportunity, find_opportunity(ctx, inp.opportunity)))


def _change(ctx, inp, key):
    row, stage, amount, closing = _change_plan(ctx, inp)
    ctx.conn.execute(opportunity.update().where(opportunity.c.company_id == ctx.company_id,
                                                opportunity.c.id == row["id"])
                     .values(stage=stage, expected_amount=amount, expected_closing_date=closing))
    number = row["number"]
    return Result(f"Moved opportunity {number} from {row['stage']} to {stage}.",
                  {"number": number, "stage": stage, "expected_amount": str(amount),
                   "expected_closing_date": closing.isoformat() if closing else None})


def _offer_title(schema):
    # The shared formatter drops every key named "title", and so the field of that name too.
    schema["properties"] = {"title": TypeAdapter(Name).json_schema(), **schema["properties"]}
    return schema


CONTRACTS = [
    replace(write("add_opportunity", "Add an opportunity for a lead or customer.", AddOpportunity,
                  _preview_add, _add, _add_read_set), schema_hook=_offer_title),
    read("list_opportunities", "List recent opportunities with the total for all matching open opportunities.",
         ListOpportunities, _list, amounts=("open_total", "expected_amount")),
    read("get_opportunity", "Read an opportunity by number or its five-digit tail.",
         OpportunityNumber, _get, amounts=("expected_amount",)),
    write("change_opportunity_stage", "Change an open opportunity's stage and optionally its expected amount "
          "and closing date.", ChangeStage, _preview_change, _change, _change_read_set),
]
