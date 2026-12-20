"""Service request cards and list."""
from datetime import date
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customer_label, find_customer
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result

from ..tables import equipment, request
from . import Name, Note, Number, RecordInput
from .equipment import active_equipment

RECORD = "record_maintenance_request"
CLOSE = "close_maintenance_request"
NO_DATE = {"en": "saving a service request posts nothing."}


class RecordRequest(RecordInput):
    subject: Name
    customer: Name = Field(description="The customer's name.")
    equipment: Number | None = Field(default=None, description="The equipment's EQ number, if known.")
    due_date: date | None = None
    note: Note | None = None


class CloseRequest(RecordInput):
    request: Number = Field(description="The service request's MRQ number.")
    status: Literal["closed", "cancelled"]
    note: Note | None = Field(default=None, description="An optional note on this approval.")


class ListRequests(Input):
    status: Literal["open", "closed", "cancelled"] | None = None
    customer: Name | None = Field(default=None, description="The customer name to list.")


def _plan_record(ctx: Ctx, inp: RecordRequest) -> tuple[dict, dict | None]:
    customer = find_customer(ctx, inp.customer)
    machine = active_equipment(ctx, inp.equipment) if inp.equipment is not None else None
    if machine and machine["customer_id"] != customer["id"]:
        raise Refusal("That equipment belongs to another customer.", "maint_equipment_customer", field="equipment")
    return customer, machine


def _preview_record(ctx: Ctx, inp: RecordRequest) -> Preview:
    customer, machine = _plan_record(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record a service request")
    sh.line("Subject", inp.subject)
    sh.line("Customer", customer_label(ctx, customer))
    if machine:
        sh.line("Equipment", f"{machine['number']} {machine['name']}")
    if inp.due_date is not None:
        sh.line("Due date", inp.due_date.isoformat())
    if inp.note:
        sh.line("Note", inp.note)
    sh.book("Nothing is posted.")
    return Preview(sh.card(), state_token(customer, machine, inp))


def _read_set_record(ctx: Ctx, inp: RecordRequest) -> list[tuple[str, str]]:
    customer, machine = _plan_record(ctx, inp)
    rows = [("party", customer["id"])]
    if machine:
        rows.append((equipment.name, machine["id"]))
    return rows


def _commit_record(ctx: Ctx, inp: RecordRequest, key: str) -> Result:
    customer, machine = _plan_record(ctx, inp)
    number = next_number(ctx, "MRQ", ctx.today)
    row = {"number": number, "subject": inp.subject, "equipment": machine["number"] if machine else None,
           "due_date": inp.due_date, "status": "open"}
    ctx.conn.execute(request.insert().values(
        id=new_id(), company_id=ctx.company_id, customer_id=customer["id"], note=inp.note or None,
        created_at=now(), **row))
    return Result(f"Recorded service request {number}.", _view({**row, "customer": customer["name"]}))


def find_request(ctx: Ctx, number: str) -> dict:
    row = ctx.conn.execute(select(request).where(
        request.c.company_id == ctx.company_id, request.c.number == number.upper())).mappings().one_or_none()
    if row is None:
        raise Refusal(f"No service request numbered {number}.", "maint_unknown_request", field="request")
    return dict(row)


def open_request(ctx: Ctx, number: str) -> dict:
    row = find_request(ctx, number)
    if row["status"] != "open":
        raise Refusal(f"Request {row['number']} is {row['status']}; it cannot be changed again.",
                      "maint_request_closed", field="request")
    return row


def _preview_close(ctx: Ctx, inp: CloseRequest) -> Preview:
    row = open_request(ctx, inp.request)
    sh = Shown(ctx.currency)
    sh.title("Close a service request" if inp.status == "closed" else "Cancel a service request")
    sh.line("Request", row["number"])
    sh.line("Subject", row["subject"])
    sh.line("Status", inp.status)
    if inp.note:
        sh.line("Approval note", inp.note)
    sh.book("Nothing is posted.")
    return Preview(sh.card(), state_token(row, inp.status, inp.note))


def _read_set_close(ctx: Ctx, inp: CloseRequest) -> list[tuple[str, str]]:
    return [(request.name, open_request(ctx, inp.request)["id"])]


def _commit_close(ctx: Ctx, inp: CloseRequest, key: str) -> Result:
    row = open_request(ctx, inp.request)
    ctx.conn.execute(request.update().where(
        request.c.company_id == ctx.company_id, request.c.id == row["id"]).values(status=inp.status))
    return Result(f"Request {row['number']} is {inp.status}.", {"number": row["number"], "status": inp.status})


def _view(row: dict) -> dict:
    due = row["due_date"]
    return {**row, "due_date": due.isoformat() if due is not None else None}


def request_rows(ctx: Ctx, *, status: str | None = None, customer: str | None = None) -> list[dict]:
    r, e, p = request.c, equipment.c, m.party.c
    query = select(r.number, r.subject, p.name.label("customer"), e.number.label("equipment"),
                   r.due_date, r.status).join(
        m.party, (p.company_id == r.company_id) & (p.id == r.customer_id)).outerjoin(
        equipment, (e.company_id == r.company_id) & (e.number == r.equipment)).where(
        r.company_id == ctx.company_id).order_by(p.name, r.number)
    if status is not None:
        query = query.where(r.status == status)
    if customer is not None:
        query = query.where(r.customer_id == find_customer(ctx, customer)["id"])
    return [_view(dict(row)) for row in ctx.conn.execute(query).mappings()]


def request_line(row: dict) -> str:
    details = [row["customer"], row["equipment"], f"due {row['due_date']}" if row["due_date"] else None, row["status"]]
    return f"{row['number']} {row['subject']} ({', '.join(detail for detail in details if detail)})"


def _run_list(ctx: Ctx, inp: ListRequests) -> Result:
    rows = request_rows(ctx, status=inp.status, customer=inp.customer)
    return Result("\n".join(map(request_line, rows)) or "No service requests match.", {"count": len(rows), "rows": rows})


CONTRACTS = [
    WriteContract(RECORD, "maintenance", "write", "Record a customer's service request, with optional equipment and "
                  "due date.", RecordRequest, preview=_preview_record, commit=_commit_record, read_set=_read_set_record,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=RECORD),
                  policy_class="ask", moves_money=False, no_date_reason=NO_DATE),
    Contract("list_maintenance_requests", "maintenance", "read", "List service requests by customer and status.",
             ListRequests, run=_run_list),
    WriteContract(CLOSE, "maintenance", "write", "Close or cancel an open service request by MRQ number.",
                  CloseRequest, preview=_preview_close, commit=_commit_close, read_set=_read_set_close,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CLOSE),
                  policy_class="ask", moves_money=False, no_date_reason=NO_DATE),
]
