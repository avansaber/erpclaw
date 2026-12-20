"""Plan actions and complete their resolutions on an open non-conformance."""
from datetime import date
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.numbering import next_number

from .. import tables as t
from . import APP, RECORDS_ONLY, committed, token
from .inspection import _mismatch
from .non_conformance import (
    NonConformanceNumber, action_data, action_groups, find_nc, grouped_read_set, require_open, show_action,
)

PLAN = "plan_action"
COMPLETE = "complete_resolution"
ActionKind = Literal["corrective", "preventive"]
ActionStatus = Literal["open", "completed"]


class ResolutionInput(Input):
    problem: str = Field(min_length=1, max_length=2000)
    who: str = Field(min_length=1, max_length=200, description="Who is responsible, as the owner named them.")
    due_date: date


class PlanAction(NonConformanceNumber):
    kind: ActionKind
    resolutions: list[ResolutionInput]


class ActionNumber(Input):
    action_number: str = Field(min_length=1, max_length=40, description="The action's issued QA number.")


class CompleteResolution(ActionNumber):
    position: int = Field(ge=1, description="The resolution's position in the action.")
    resolution: str = Field(min_length=1, max_length=4000, description="What was done.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ListActions(Input):
    non_conformance: str | None = Field(default=None, min_length=1, max_length=40)
    kind: ActionKind | None = None
    status: ActionStatus | None = None


def _plan(ctx: Ctx, inp: PlanAction) -> dict:
    parent = find_nc(ctx, inp.non_conformance)
    require_open(parent)
    if not inp.resolutions:
        raise Refusal("An action needs at least one resolution.", "quality_no_resolution")
    return parent


def preview_plan(ctx: Ctx, inp: PlanAction) -> Preview:
    parent = _plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Plan an action")
    shown.line("Non-conformance", f"{parent['number']} · {parent['subject']} · {parent['status']}")
    shown.line("Kind", inp.kind)
    for position, row in enumerate(inp.resolutions, 1):
        shown.line(f"Resolution {position}", f"{row.problem} · {row.who} · due {row.due_date.isoformat()}")
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(parent, inp.kind, [r.model_dump() for r in inp.resolutions]))


def plan_read_set(ctx: Ctx, inp: PlanAction) -> list[tuple[str, str]]:
    return [(t.non_conformance.name, _plan(ctx, inp)["id"])]


def commit_plan(ctx: Ctx, inp: PlanAction, key: str) -> Result:
    parent = _plan(ctx, inp)
    number, action = next_number(ctx, "QA", ctx.today), new_id()
    ctx.conn.execute(t.action.insert().values(id=action, company_id=ctx.company_id, number=number, kind=inp.kind,
                                              non_conformance_id=parent["id"], created_at=now()))
    ctx.conn.execute(t.resolution.insert(), [
        {"id": new_id(), "company_id": ctx.company_id, "action_id": action, "position": position,
         "status": "open", **row.model_dump()}
        for position, row in enumerate(inp.resolutions, 1)
    ])
    return Result(f"Planned {inp.kind} action {number} for {parent['number']}. {RECORDS_ONLY}",
                  {"number": number, "non_conformance": parent["number"], "kind": inp.kind, "status": "open"})


def _find_action(ctx: Ctx, number: str) -> tuple[dict, dict, list[dict]]:
    action, parent = t.action, t.non_conformance
    number = number.upper()
    match = ctx.conn.execute(select(action.c.id, parent.c.number.label("parent_number")).join(
        parent, (parent.c.company_id == action.c.company_id) & (parent.c.id == action.c.non_conformance_id)).where(
        action.c.company_id == ctx.company_id, action.c.number == number)).mappings().first()
    if match is None:
        raise Refusal(f"There is no action {number}.", "quality_unknown_action")
    nc = find_nc(ctx, match["parent_number"])
    groups = action_groups(ctx, [nc["id"]])[nc["id"]]
    row, resolutions = next((row, resolutions) for row, resolutions in groups if row["id"] == match["id"])
    return nc, row, resolutions


def _completion(ctx: Ctx, inp: CompleteResolution):
    parent, action, rows = _find_action(ctx, inp.action_number)
    require_open(parent)
    row = next((row for row in rows if row["position"] == inp.position), None)
    if row is None:
        raise _mismatch("resolution", action["number"])
    if row["status"] == "complete":
        raise Refusal("That resolution is already complete.", "quality_resolution_done")
    return parent, action, rows, row


def preview_complete(ctx: Ctx, inp: CompleteResolution) -> Preview:
    parent, action, rows, row = _completion(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Complete an action resolution")
    shown.line("Non-conformance", f"{parent['number']} · {parent['subject']} · {parent['status']}")
    show_action(shown, action_data(action, rows, parent["number"]))
    shown.line("Complete", f"Resolution {row['position']} · {inp.resolution}")
    shown.line("Completion day", ctx.today.isoformat())
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(parent, action, rows, ctx.today))


def complete_read_set(ctx: Ctx, inp: CompleteResolution) -> list[tuple[str, str]]:
    parent, action, rows, _ = _completion(ctx, inp)
    return [(t.non_conformance.name, parent["id"]), *grouped_read_set([(action, rows)])]


def commit_complete(ctx: Ctx, inp: CompleteResolution, key: str) -> Result:
    parent, action, rows, row = _completion(ctx, inp)
    table = t.resolution
    ctx.conn.execute(table.update().where(table.c.company_id == ctx.company_id, table.c.id == row["id"])
                     .values(status="complete", resolution=inp.resolution, completed_date=ctx.today))
    row.update(status="complete", resolution=inp.resolution, completed_date=ctx.today)
    return Result(f"Completed resolution {row['position']} on {action['number']}. {RECORDS_ONLY}",
                  action_data(action, rows, parent["number"]))


def _output(ctx: Ctx, data: dict) -> str:
    shown = Shown(ctx.currency)
    shown.line("Non-conformance", data["non_conformance"])
    show_action(shown, data)
    return "\n".join(f"{label} · {value}" for label, value in shown.card().lines)


def get_action(ctx: Ctx, inp: ActionNumber) -> Result:
    parent, row, resolutions = _find_action(ctx, inp.action_number)
    data = action_data(row, resolutions, parent["number"])
    return Result(_output(ctx, data), data)


def list_actions(ctx: Ctx, inp: ListActions) -> Result:
    table = t.non_conformance
    if inp.non_conformance:
        parent = find_nc(ctx, inp.non_conformance)
        parents = [(parent["id"], parent["number"])]
    else:
        parents = ctx.conn.execute(select(table.c.id, table.c.number).where(
            table.c.company_id == ctx.company_id)).all()
    numbers = dict(parents)
    groups = action_groups(ctx, list(numbers))
    entries = sorted((pair for group in groups.values() for pair in group),
                     key=lambda pair: (pair[0]["created_at"], pair[0]["number"]), reverse=True)
    data = [action_data(row, resolutions, numbers[row["non_conformance_id"]])
            for row, resolutions in entries if not inp.kind or row["kind"] == inp.kind]
    if inp.status:
        data = [row for row in data if row["status"] == inp.status]
    return Result("\n\n".join(_output(ctx, row) for row in data) or "No actions match.", {"actions": data})


CONTRACTS = [
    WriteContract(PLAN, APP, "write", "Plan a corrective or preventive action with at least one resolution.",
                  PlanAction, preview=preview_plan, commit=commit_plan, read_set=plan_read_set,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, PLAN), moves_money=False, amounts=(),
                  policy_class="ask", no_date_reason={"en": "Planning an action posts nothing."}),
    WriteContract(COMPLETE, APP, "write", "Complete one resolution on an action and record what was done.",
                  CompleteResolution, preview=preview_complete, commit=commit_complete, read_set=complete_read_set,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, COMPLETE), moves_money=False, amounts=(),
                  policy_class="ask", no_date_reason={"en": "A resolution is dated today and posts nothing."}),
    Contract("list_actions", APP, "read", "List actions by non-conformance, kind or current status.",
             ListActions, run=list_actions),
    Contract("get_action", APP, "read", "Read an action and its ordered resolutions.", ActionNumber, run=get_action),
]
