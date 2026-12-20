"""Preventive schedule cards and list."""
from datetime import date
from typing import Annotated

from pydantic import BeforeValidator, Field, TypeAdapter, model_validator
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result

from ..tables import equipment, schedule
from . import Name, Note, Number, RecordInput
from .equipment import active_equipment

ADD = "add_preventive_schedule"
CHANGE = "change_preventive_schedule"
NO_DATE = {"en": "saving a preventive schedule posts nothing."}
MAX_INTERVAL = 2**63 - 1


def _interval(value) -> int:
    if isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdecimal():
            try:
                value = int(text)
            except ValueError:
                pass
    if type(value) is not int or not 1 <= value <= MAX_INTERVAL:
        raise Refusal("Interval days must be a whole number of at least 1.", "maint_bad_interval",
                      field="interval_days")
    return value


Interval = Annotated[int, BeforeValidator(_interval), Field(ge=1, le=MAX_INTERVAL)]


class AddSchedule(RecordInput):
    equipment: Number = Field(description="The equipment's EQ number.")
    title: Name
    interval_days: Interval
    next_due: date
    note: Note | None = None


class ChangeSchedule(RecordInput):
    schedule: Number = Field(description="The preventive schedule's MPS number.")
    title: Name | None = None
    interval_days: Interval | None = None
    next_due: date | None = None
    note: Note | None = Field(default=None, description="The new note, or empty to clear it.")
    active: bool | None = None

    @model_validator(mode="after")
    def change_given(self):
        if all(value is None for value in self.model_dump(exclude={"schedule"}).values()):
            raise Refusal("Say what to change on the preventive schedule.", "missing_field")
        return self


class ListSchedules(Input):
    pass


def _schedule_tool_schema(schema: dict) -> dict:
    # The shared formatter strips schema titles before the app's hook runs.
    schema["properties"]["title"] = TypeAdapter(Name).json_schema()
    return schema


def _view(row: dict) -> dict:
    return {"number": row["number"], "equipment": row["equipment"], "title": row["title"],
            "interval_days": row["interval_days"], "next_due": row["next_due"].isoformat(),
            "active": row["active"], "last_visit": row["last_visit"]}


def _show(ctx: Ctx, row: dict, *, changing: bool, note_given: bool = False) -> Shown:
    sh = Shown(ctx.currency)
    sh.title("Change a preventive schedule" if changing else "Add a preventive schedule")
    if changing:
        sh.line("Schedule", row["number"])
    sh.line("Equipment", row["equipment"])
    sh.line("Title", row["title"])
    sh.line("Interval days", str(row["interval_days"]))
    sh.line("Next due date", row["next_due"].isoformat())
    sh.line("Status", "Active" if row["active"] else "Inactive")
    if row["note"] is not None or note_given:
        sh.line("Note", row["note"] or "None")
    sh.book("Nothing is posted.")
    return sh


def _plan_add(ctx: Ctx, inp: AddSchedule) -> tuple[dict, dict]:
    machine = active_equipment(ctx, inp.equipment)
    return machine, {"equipment": machine["number"], "title": inp.title, "interval_days": inp.interval_days,
                     "next_due": inp.next_due, "note": inp.note or None, "active": True}


def _preview_add(ctx: Ctx, inp: AddSchedule) -> Preview:
    machine, row = _plan_add(ctx, inp)
    return Preview(_show(ctx, row, changing=False).card(), state_token(machine, row))


def _read_set_add(ctx: Ctx, inp: AddSchedule) -> list[tuple[str, str]]:
    machine, _ = _plan_add(ctx, inp)
    return [(equipment.name, machine["id"])]


def _commit_add(ctx: Ctx, inp: AddSchedule, key: str) -> Result:
    _, values = _plan_add(ctx, inp)
    number = next_number(ctx, "MPS", ctx.today)
    row = {**values, "number": number, "last_visit": None}
    ctx.conn.execute(schedule.insert().values(id=new_id(), company_id=ctx.company_id, created_at=now(), **row))
    return Result(f"Added preventive schedule {number}.", _view(row))


def find_schedule(ctx: Ctx, number: str) -> dict:
    row = ctx.conn.execute(select(schedule).where(
        schedule.c.company_id == ctx.company_id, schedule.c.number == number.upper())).mappings().one_or_none()
    if row is None:
        raise Refusal(f"No preventive schedule numbered {number}.", "maint_unknown_schedule", field="schedule")
    return dict(row)


def _plan_change(ctx: Ctx, inp: ChangeSchedule) -> tuple[dict, dict]:
    before = find_schedule(ctx, inp.schedule)
    changes = inp.model_dump(exclude={"schedule"}, exclude_none=True)
    if "note" in changes and not changes["note"]:
        changes["note"] = None
    return before, before | changes


def _preview_change(ctx: Ctx, inp: ChangeSchedule) -> Preview:
    before, row = _plan_change(ctx, inp)
    return Preview(_show(ctx, row, changing=True, note_given=inp.note is not None).card(), state_token(before, row))


def _read_set_change(ctx: Ctx, inp: ChangeSchedule) -> list[tuple[str, str]]:
    before, _ = _plan_change(ctx, inp)
    return [(schedule.name, before["id"])]


def _commit_change(ctx: Ctx, inp: ChangeSchedule, key: str) -> Result:
    before, row = _plan_change(ctx, inp)
    ctx.conn.execute(schedule.update().where(
        schedule.c.company_id == ctx.company_id, schedule.c.id == before["id"]).values(
            title=row["title"], interval_days=row["interval_days"], next_due=row["next_due"],
            note=row["note"], active=row["active"]))
    return Result(f"Changed preventive schedule {row['number']}.", _view(row))


def schedule_query(ctx: Ctx, *, due_by: date | None = None):
    s, e = schedule.c, equipment.c
    query = select(s.number, e.number.label("equipment"), s.title, s.interval_days,
                   s.next_due, s.active, s.last_visit).join(
        equipment, (e.company_id == s.company_id) & (e.number == s.equipment)).where(s.company_id == ctx.company_id)
    if due_by is not None:
        query = query.where(s.active.is_(True), e.active.is_(True), s.next_due <= due_by)
    return query


def schedule_rows(ctx: Ctx, *, due_by: date | None = None) -> list[dict]:
    query = schedule_query(ctx, due_by=due_by).order_by(schedule.c.next_due, schedule.c.number)
    return [_view(row) for row in ctx.conn.execute(query).mappings()]


def schedule_line(row: dict) -> str:
    active = "active" if row["active"] else "inactive"
    last = f", last visit {row['last_visit']}" if row["last_visit"] is not None else ", no visit recorded"
    return (f"{row['number']} {row['title']} ({row['equipment']}, every {row['interval_days']} days, "
            f"next due {row['next_due']}, {active}{last})")


def _run_list(ctx: Ctx, inp: ListSchedules) -> Result:
    rows = schedule_rows(ctx)
    return Result("\n".join(map(schedule_line, rows)) or "No preventive schedules.",
                  {"count": len(rows), "rows": rows})


CONTRACTS = [
    WriteContract(ADD, "maintenance", "write", "Save a preventive schedule for equipment with an interval in days "
                  "and a next due date.", AddSchedule, preview=_preview_add, commit=_commit_add, read_set=_read_set_add,
                  schema_hook=_schedule_tool_schema,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=ADD),
                  policy_class="ask", moves_money=False, no_date_reason=NO_DATE),
    Contract("list_preventive_schedules", "maintenance", "read", "List preventive schedules with dates and status.",
             ListSchedules, run=_run_list),
    WriteContract(CHANGE, "maintenance", "write", "Change a preventive schedule by MPS number, including its due "
                  "date, interval and whether it is active.", ChangeSchedule, preview=_preview_change,
                  commit=_commit_change, read_set=_read_set_change, schema_hook=_schedule_tool_schema,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CHANGE),
                  policy_class="ask", moves_money=False, no_date_reason=NO_DATE),
]
