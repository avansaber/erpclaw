"""Contacts and their optional links to a lead or a customer."""
import re

from erpclaw_core import models
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Preview, Result, Shown, state_token
from erpclaw_core.masters import find_customer
from erpclaw_core.numbering import next_number
from erpclaw_core.textkey import text_key

from ..tables import contact, lead
from . import (
    Name, Number, PersonDetails, RecordInput, by_id, choice, company_rows, find_number, list_rows, name_matches,
    newest, party_name, public_row, read, read_links, store, write,
)
from .lead import find_lead


class AddContact(PersonDetails):
    lead: Number | None = None
    customer: Name | None = None


class ListContacts(RecordInput):
    lead: Number | None = None
    customer: Name | None = None
    name: Name | None = None


class ContactNumber(RecordInput):
    contact: Number


def find_contact(ctx, number):
    return find_number(ctx, contact, number, "contact", f"There is no contact {number}.")


def find_activity_contact(ctx, name):
    if re.fullmatch(r"CTC-[0-9]{4}-[0-9]{5,}", name.upper()):
        return find_contact(ctx, name)
    rows = ctx.conn.execute(company_rows(ctx, contact).where(contact.c.name_key == text_key(name))
                            .order_by(*newest(contact)).limit(10)).mappings().all()
    if not rows:
        raise Refusal(f"There is no contact {name}.", "crm_unknown_contact")
    if len(rows) > 1:
        choice("contact", rows, f"More than one contact is named {name}:", "crm_contact_ambiguous")
    return rows[0]


def _links(ctx, inp):
    return (find_lead(ctx, inp.lead) if inp.lead else None,
            find_customer(ctx, inp.customer) if inp.customer else None)


def _add_links(ctx, inp):
    if inp.lead and inp.customer:
        raise Refusal("Name at most one of a lead or a customer.", "crm_bad_link")
    return _links(ctx, inp)


def _preview_add(ctx, inp):
    linked_lead, customer = _add_links(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Add a contact")
    for label in ("name", "email", "phone", "city", "note"):
        if (value := getattr(inp, label)) is not None:
            shown.line(label.capitalize(), value)
    if linked_lead:
        shown.line("Lead", f"{linked_lead['number']} {linked_lead['name']}")
    if customer:
        shown.line("Customer", customer["name"])
    return Preview(shown.card(), state_token(ctx.today, linked_lead and linked_lead["id"], customer and customer["id"]))


def _read_set(ctx, inp):
    linked_lead, customer = _add_links(ctx, inp)
    return read_links(ctx, (lead, linked_lead), (models.party, customer))


def _add(ctx, inp, key):
    linked_lead, customer = _add_links(ctx, inp)
    number = next_number(ctx, "CTC", ctx.today)
    record_id = store(ctx, contact, number, **inp.model_dump(exclude={"lead", "customer"}),
                      name_key=text_key(inp.name), lead_id=linked_lead and linked_lead["id"],
                      customer_id=customer and customer["id"])
    return Result(f"Added contact {number} for {inp.name}.", {"number": number, "id": record_id})


def _data(ctx, row, *extra):
    linked_lead = by_id(ctx, lead, row["lead_id"])
    return {**public_row(row, "number", "name", "lead_id", "customer_id", *extra),
            "lead": linked_lead["number"] if linked_lead else None,
            "lead_name": linked_lead["name"] if linked_lead else None,
            "customer": party_name(ctx, row["customer_id"])}


def _line(data):
    if data["lead"]:
        link = f", lead {data['lead']} {data['lead_name']}"
    elif data["customer"]:
        link = f", customer {data['customer']}"
    else:
        link = ""
    return f"{data['number']} {data['name']}{link}"


def _list(ctx, inp):
    linked_lead, customer = _links(ctx, inp)
    query = name_matches(company_rows(ctx, contact), contact, inp.name)
    if linked_lead:
        query = query.where(contact.c.lead_id == linked_lead["id"])
    if customer:
        query = query.where(contact.c.customer_id == customer["id"])
    rows = [_data(ctx, row) for row in list_rows(ctx, query, contact)]
    return Result("\n".join(map(_line, rows)) or "No contacts found.", {"rows": rows})


def _get(ctx, inp):
    row = find_contact(ctx, inp.contact)
    data = _data(ctx, row, "id", "email", "phone", "city", "note")
    details = [f"{key.capitalize()}: {data[key]}" for key in ("email", "phone", "city", "note")
               if data[key] is not None]
    return Result("\n".join([_line(data), *details]), data)


CONTRACTS = [
    write("add_contact", "Add a contact, optionally linked to a lead or customer.", AddContact,
          _preview_add, _add, _read_set),
    read("list_contacts", "List recent contacts by lead, customer or name.", ListContacts, _list),
    read("get_contact", "Read a contact by its CTC number.", ContactNumber, _get),
]
