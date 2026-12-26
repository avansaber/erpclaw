"""Lead records and their conversion through the shared customer plan."""
from typing import Literal

from pydantic import field_validator

from erpclaw_core import masters
from erpclaw_core.common import Refusal, audit
from erpclaw_core.contracts import Preview, Result, Shown, state_token
from erpclaw_core.numbering import next_number
from erpclaw_core.party_contracts import AddCustomer, party_plan
from erpclaw_core.textkey import text_key

from ..tables import lead
from . import (
    Name, Note, Number, PersonDetails, RecordInput, choice, company_read_set, company_rows, find_number, list_rows,
    name_matches, newest, party_name, public_row, read, read_links, store, write,
)


class AddLead(PersonDetails):
    company: Name | None = None

    @field_validator("name", "company")
    @classmethod
    def _unquote(cls, value):
        return AddCustomer._unquote(value)


class ListLeads(RecordInput):
    status: Literal["open", "converted", "lost", "all"] = "all"
    name: Name | None = None


class LeadNumber(RecordInput):
    lead: Number


class CloseLead(LeadNumber):
    note: Note | None = None


def find_lead(ctx, number):
    """The lead a number, its five-digit tail or a name means. A number is tried first; the name is matched
    against the names of the leads: the one lead whose name is the same, else the one whose name holds it, and
    when more than one fits, the numbers come back as choices."""
    try:
        return find_number(ctx, lead, number, "lead", f"There is no lead {number}.", tail=True)
    except Refusal as unknown:
        if unknown.code != "crm_unknown_lead":
            raise
        key = text_key(number)
        if not key:
            raise
        found = ctx.conn.execute(company_rows(ctx, lead).where(lead.c.name_key == key)
                                 .order_by(*newest(lead)).limit(10)).mappings().all()
        if not found:
            found = ctx.conn.execute(name_matches(company_rows(ctx, lead), lead, number)
                                     .order_by(*newest(lead)).limit(10)).mappings().all()
        if len(found) == 1:
            return found[0]
        if found:
            choice("lead", found, f"More than one lead fits {number}:", "crm_number_ambiguous")
        raise


def _open_lead(ctx, number):
    row = find_lead(ctx, number)
    if row["status"] == "converted":
        customer = party_name(ctx, row["customer_id"])
        raise Refusal(f"Lead {row['number']} is already converted to {customer}.", "crm_already_converted")
    if row["status"] == "lost":
        raise Refusal(f"Lead {row['number']} is lost; it is closed.", "crm_lead_lost")
    return row


def _lead_read_set(ctx, inp):
    return read_links(ctx, (lead, find_lead(ctx, inp.lead)))


def _preview_add(ctx, inp):
    shown = Shown(ctx.currency)
    shown.title("Add a lead")
    for label in ("name", "company", "email", "phone", "city", "note"):
        if (value := getattr(inp, label)) is not None:
            shown.line(label.capitalize(), value)
    return Preview(shown.card(), state_token(ctx.today))


def _add(ctx, inp, key):
    number = next_number(ctx, "LD", ctx.today)
    record_id = store(ctx, lead, number, **inp.model_dump(), name_key=text_key(inp.name), status="open",
                      created_on=ctx.today)
    return Result(f"Added lead {number} for {inp.name}.", {"id": record_id, "number": number, "status": "open"})


def _lead_data(ctx, row, *extra):
    data = public_row(row, "number", "name", "company", "status", "customer_id", *extra)
    return {**data, "customer": party_name(ctx, row["customer_id"])}


def _lead_line(data):
    company = f" at {data['company']}" if data["company"] else ""
    customer = f", customer {data['customer']}" if data["customer"] else ""
    return f"{data['number']} {data['name']}{company} ({data['status']}{customer})"


def _list(ctx, inp):
    query = name_matches(company_rows(ctx, lead), lead, inp.name)
    if inp.status != "all":
        query = query.where(lead.c.status == inp.status)
    rows = [_lead_data(ctx, row) for row in list_rows(ctx, query, lead)]
    return Result("\n".join(map(_lead_line, rows)) or "No leads found.", {"rows": rows})


def _get(ctx, inp):
    row = find_lead(ctx, inp.lead)
    data = _lead_data(ctx, row, "id", "email", "phone", "city", "note", "created_on", "closed_on")
    details = [f"{key.replace('_', ' ').capitalize()}: {data[key]}"
               for key in ("email", "phone", "city", "note", "created_on", "closed_on") if data[key] is not None]
    return Result("\n".join([_lead_line(data), *details]), data)


def _preview_close(ctx, inp):
    row = _open_lead(ctx, inp.lead)
    shown = Shown(ctx.currency)
    shown.title("Close a lead")
    shown.line("Lead", f"{row['number']} {row['name']}")
    shown.line("Status", "Lost")
    if inp.note is not None:
        shown.line("Note", inp.note)
    return Preview(shown.card(), state_token(ctx.today))


def _close(ctx, inp, key):
    row = _open_lead(ctx, inp.lead)
    note = inp.note if inp.note is not None else row["note"]
    ctx.conn.execute(lead.update().where(lead.c.company_id == ctx.company_id, lead.c.id == row["id"])
                     .values(status="lost", closed_on=ctx.today, note=note))
    number = row["number"]
    return Result(f"Closed lead {number} as lost.",
                  {"number": number, "status": "lost", "closed_on": ctx.today.isoformat()})


def _conversion_plan(ctx, inp):
    row = _open_lead(ctx, inp.lead)
    customer = AddCustomer(name=row["company"] or row["name"], email=row["email"], city=row["city"])
    near = party_plan(ctx, customer, caller="convert_lead")
    return row, customer, near


def _preview_convert(ctx, inp):
    row, customer, near = _conversion_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Convert a lead to a customer")
    shown.line("Lead", f"{row['number']} {row['name']}")
    shown.line("Customer", customer.name)
    shown.line("Email", customer.email or "none given")
    shown.line("City", customer.city or "none given")
    if near is not None:
        shown.warning(f"{near['name']} is already a customer; this adds {customer.name} as another one.")
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(ctx.today, customer.name, customer.email, customer.city,
                                             near and near["id"]))


def _convert(ctx, inp, key):
    row, customer, _ = _conversion_plan(ctx, inp)
    customer_id = masters.create_party(ctx, "customer", customer.name, customer.email, customer.city,
                                       payment_days=customer.payment_days)
    number = row["number"]
    audit(ctx, "add_customer", "party", customer_id,
          detail={"name": customer.name, "email": customer.email, "city": customer.city,
                  "payment_days": customer.payment_days, "lead": number})
    ctx.conn.execute(lead.update().where(lead.c.company_id == ctx.company_id, lead.c.id == row["id"])
                     .values(customer_id=customer_id, status="converted", closed_on=ctx.today))
    return Result(f"Converted lead {number} to {customer.name}.",
                  {"number": number, "customer": customer.name, "customer_id": customer_id,
                   "status": "converted", "closed_on": ctx.today.isoformat()})


CONTRACTS = [
    write("add_lead", "Add a lead.", AddLead, _preview_add, _add, company_read_set),
    read("list_leads", "List recent leads, optionally filtered by name and status.", ListLeads, _list),
    read("get_lead", "Read a lead by its number, its five-digit tail or its name.", LeadNumber, _get),
    write("close_lead", "Close an open lead as lost.", CloseLead, _preview_close, _close, _lead_read_set),
    write("convert_lead", "Convert an open lead into a customer.", LeadNumber, _preview_convert, _convert,
          _lead_read_set),
]
