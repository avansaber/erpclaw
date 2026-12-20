"""Shared CRM record lookups and tool declarations."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, field_validator
from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, Contract, Input, Result, WriteContract
from erpclaw_core.money import PLAIN, to_decimal
from erpclaw_core.party_contracts import AddCustomer
from erpclaw_core.textkey import text_key

Name = Annotated[str, Field(min_length=1, max_length=200)]
Number = Annotated[str, Field(min_length=1, max_length=30)]
Note = Annotated[str, Field(max_length=500)]


def _exact_decimal(value):
    if isinstance(value, str) and not PLAIN.fullmatch(value.strip()):
        raise ValueError("Use plain decimal text, such as 1.50.")
    return to_decimal(value)


Exact = Annotated[Decimal, BeforeValidator(_exact_decimal), Field(max_digits=18)]


class RecordInput(Input):
    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class PersonDetails(RecordInput):
    name: Name
    email: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=80)
    city: str | None = Field(default=None, max_length=100)
    note: Note | None = None

    @field_validator("email")
    @classmethod
    def _address(cls, value):
        return AddCustomer._address(value)


def company_rows(ctx, table):
    return select(table).where(table.c.company_id == ctx.company_id)


def by_id(ctx, table, record_id):
    if record_id is None:
        return None
    return ctx.conn.execute(company_rows(ctx, table).where(table.c.id == record_id)).mappings().one()


def party_name(ctx, customer_id):
    row = by_id(ctx, models.party, customer_id)
    return row["name"] if row is not None else None


def newest(table):
    return table.c.created_at.desc(), table.c.number.desc()


def list_rows(ctx, query, table):
    return ctx.conn.execute(query.order_by(*newest(table)).limit(50)).mappings()


def choice(field, rows, text, code):
    numbers = [row["number"] for row in rows]
    raise Refusal(f"{text} {', '.join(numbers)}. Which one?", code, options=numbers, field=field,
                  choices=[{"label": number, "ref": {field: number}} for number in numbers])


def find_number(ctx, table, said, field, unknown, *, tail=False):
    query = company_rows(ctx, table)
    row = ctx.conn.execute(query.where(table.c.number == said.strip().upper())).mappings().first()
    if row is not None:
        return row
    if tail and len(said) == 5 and said.isascii() and said.isdigit():
        matches = ctx.conn.execute(query.where(table.c.number.endswith(f"-{said}"))
                                   .order_by(*newest(table)).limit(10)).mappings().all()
        if len(matches) == 1:
            return matches[0]
        if matches:
            choice(field, matches, f"More than one {field} ends in {said}:",
                   "crm_number_ambiguous")
    raise Refusal(unknown, f"crm_unknown_{field}")


def name_matches(query, table, name):
    if name is not None:
        query = query.where(table.c.name_key.contains(text_key(name), autoescape=True))
    return query


def store(ctx, table, number, **values):
    record_id = new_id()
    ctx.conn.execute(table.insert().values(id=record_id, company_id=ctx.company_id, number=number,
                                           created_at=now(), **values))
    return record_id


def public_row(row, *fields):
    data = {}
    for field in fields:
        value = row[field]
        data[field] = value.isoformat() if isinstance(value, date) else value
    return data


def company_read_set(ctx, inp):
    return [("company", ctx.company_id)]


def read_links(ctx, *links):
    return [("company", ctx.company_id), *((table.name, row["id"]) for table, row in links if row is not None)]


def committed_result(ctx, key):
    outcomes = models.operation_outcome
    stored = ctx.conn.scalar(select(outcomes.c.result_json).where(
        outcomes.c.company_id == ctx.company_id, outcomes.c.key == key, outcomes.c.status == "committed"))
    if stored is None:
        return None
    result = json.loads(stored)
    return Result(result["text"], result["data"], result["figures"], [Amount(**a) for a in result["amounts"]])


def write(name, description, model, preview, commit, read_set, *, amounts=()):
    return WriteContract(name, "crm", "write", description, model, preview=preview, commit=commit,
                         find_by_operation_key=committed_result, read_set=read_set, policy_class="routine",
                         moves_money=False, no_date_reason={"en": "this change posts nothing to the books."},
                         amounts=amounts)


def read(name, description, model, run, *, amounts=()):
    return Contract(name, "crm", "read", description, model, run=run, amounts=amounts)


from . import lead, contact, opportunity, activity, estimate

CONTRACTS = [*lead.CONTRACTS, *contact.CONTRACTS, *opportunity.CONTRACTS, *activity.CONTRACTS, *estimate.CONTRACTS]
