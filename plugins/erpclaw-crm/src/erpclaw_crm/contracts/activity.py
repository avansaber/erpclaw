"""Calls, meetings, emails and tasks recorded against CRM records."""
from datetime import date
from typing import Literal

from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Preview, Result, Shown, state_token
from erpclaw_core.numbering import next_number

from ..tables import activity, contact, lead, opportunity
from . import (
    Name, Note, Number, RecordInput, by_id, company_rows, find_number, newest, public_row, read, read_links, store,
    write,
)
from .contact import find_activity_contact
from .lead import find_lead
from .opportunity import find_opportunity, require_open

LINKS = {"lead": (lead, find_lead), "opportunity": (opportunity, find_opportunity),
         "contact": (contact, find_activity_contact)}


class ActivityLinks(RecordInput):
    lead: Number | None = None
    opportunity: Number | None = None
    contact: Name | None = None


class RecordActivity(ActivityLinks):
    subject: Name
    kind: Literal["call", "meeting", "email", "task"]
    due_date: date | None = None
    note: Note | None = None


class ListActivities(ActivityLinks):
    status: Literal["open", "done", "all"] = "all"
    due_on_or_before: date | None = None


class ActivityNumber(RecordInput):
    activity: Number


def _selected(inp):
    return [(field, getattr(inp, field)) for field in LINKS if getattr(inp, field) is not None]


def _link(ctx, inp):
    selected = _selected(inp)
    if len(selected) != 1:
        raise Refusal("Name exactly one of a lead, an opportunity or a contact.", "crm_bad_link")
    (field, value), = selected
    table, find = LINKS[field]
    row = find(ctx, value)
    if field == "opportunity":
        require_open(row)
    return field, table, row


def _preview_record(ctx, inp):
    field, _, row = _link(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Record an activity")
    shown.line("Subject", inp.subject)
    shown.line("Kind", inp.kind)
    shown.line(field.capitalize(), f"{row['number']} {row['title' if field == 'opportunity' else 'name']}")
    if inp.due_date is not None:
        shown.line("Due date", inp.due_date.isoformat())
    if inp.note is not None:
        shown.line("Note", inp.note)
    return Preview(shown.card(), state_token(ctx.today, row["id"]))


def _record_read_set(ctx, inp):
    _, table, row = _link(ctx, inp)
    return read_links(ctx, (table, row))


def _record(ctx, inp, key):
    field, _, row = _link(ctx, inp)
    number = next_number(ctx, "ACT", ctx.today)
    record_id = store(ctx, activity, number, subject=inp.subject, kind=inp.kind, due_date=inp.due_date,
                      note=inp.note, status="open", recorded_on=ctx.today, **{f"{field}_id": row["id"]})
    return Result(f"Recorded {inp.kind} {number} for {inp.subject}.",
                  {"number": number, "id": record_id, "status": "open"})


def _list(ctx, inp):
    query = company_rows(ctx, activity)
    for field, value in _selected(inp):
        _, find = LINKS[field]
        query = query.where(activity.c[f"{field}_id"] == find(ctx, value)["id"])
    if inp.status != "all":
        query = query.where(activity.c.status == inp.status)
    if inp.due_on_or_before is not None:
        query = query.where(activity.c.due_date <= inp.due_on_or_before)
    found = ctx.conn.execute(query.order_by(activity.c.due_date.asc().nulls_last(), *newest(activity))
                             .limit(50)).mappings()
    rows, lines = [], []
    for row in found:
        data = public_row(row, "number", "subject", "kind", "status", "due_date", "note", "recorded_on", "done_on")
        field = next(field for field in LINKS if row[f"{field}_id"] is not None)
        table, _ = LINKS[field]
        linked = by_id(ctx, table, row[f"{field}_id"])
        data[field] = linked["number"]
        rows.append(data)
        due = f", due {data['due_date']}" if data["due_date"] is not None else ""
        done = f", done {data['done_on']}" if data["done_on"] is not None else ""
        lines.append(f"{data['number']} {data['kind']} {data['subject']} ({data['status']}{due}{done})")
    return Result("\n".join(lines) or "No activities found.", {"rows": rows})


def _find(ctx, number):
    return find_number(ctx, activity, number, "activity", "There is no such activity.")


def _open(ctx, number):
    row = _find(ctx, number)
    if row["status"] == "done":
        raise Refusal("That activity is already done.", "crm_activity_done")
    return row


def _preview_complete(ctx, inp):
    row = _open(ctx, inp.activity)
    shown = Shown(ctx.currency)
    shown.title("Complete an activity")
    shown.line("Activity", f"{row['number']} {row['subject']}")
    return Preview(shown.card(), state_token(ctx.today))


def _complete_read_set(ctx, inp):
    return read_links(ctx, (activity, _find(ctx, inp.activity)))


def _complete(ctx, inp, key):
    row = _open(ctx, inp.activity)
    ctx.conn.execute(activity.update().where(activity.c.company_id == ctx.company_id, activity.c.id == row["id"])
                     .values(status="done", done_on=ctx.today))
    return Result(f"Completed activity {row['number']}.",
                  {"number": row["number"], "status": "done", "done_on": ctx.today.isoformat()})


CONTRACTS = [
    write("record_activity", "Record a call, meeting, email or task on one lead, opportunity or contact.",
          RecordActivity, _preview_record, _record, _record_read_set),
    read("list_activities", "List activities by link, status and due date.", ListActivities, _list),
    write("complete_activity", "Mark an activity as done by its ACT number.", ActivityNumber,
          _preview_complete, _complete, _complete_read_set),
]
