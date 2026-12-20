"""Add a task to an open project."""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.outcomes import committed_result
from erpclaw_core.textkey import text_key

from .. import tables as t
from .project import ProjectInput, open_project


class AddTask(ProjectInput):
    name: str = Field(min_length=1, max_length=100, description="Name of the task in this project.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _task_query(ctx: Ctx, project_id: str):
    return select(t.task).where(t.task.c.company_id == ctx.company_id, t.task.c.project_id == project_id)


def find_task(ctx: Ctx, project: dict, said: str) -> dict:
    row = ctx.conn.execute(_task_query(ctx, project["id"]).where(
        t.task.c.name_key == text_key(said))).mappings().one_or_none()
    if row is None:
        raise Refusal(f"Project {project['name']} has no task {said}.", "proj_task_unknown", field="task")
    return dict(row)


def _plan(ctx: Ctx, inp: AddTask) -> tuple[dict, list[str]]:
    project = open_project(ctx, inp.project)
    tasks = ctx.conn.execute(_task_query(ctx, project["id"])).mappings().all()
    name = text_key(inp.name)
    if any(task["name_key"] == name for task in tasks):
        raise Refusal(f"Project {project['name']} already has a task {inp.name}.", "proj_task_taken", field="name")
    return project, [task["id"] for task in tasks]


def preview_add(ctx: Ctx, inp: AddTask) -> Preview:
    project, _ = _plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Add a task")
    shown.line("Project", f"{project['number']} {project['name']}")
    shown.line("Task", inp.name)
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(project["id"]))


def read_set_add(ctx: Ctx, inp: AddTask) -> list[tuple[str, str]]:
    project, task_ids = _plan(ctx, inp)
    return [("proj_project", project["id"]), *(("proj_task", key) for key in task_ids)]


def commit_add(ctx: Ctx, inp: AddTask, key: str) -> Result:
    project, _ = _plan(ctx, inp)
    identifier = new_id()
    ctx.conn.execute(t.task.insert().values(id=identifier, company_id=ctx.company_id, project_id=project["id"],
                                            name=inp.name, name_key=text_key(inp.name)))
    audit(ctx, "add_task", "project_task", identifier, detail={"project": project["number"], "name": inp.name})
    return Result(f"Added task {inp.name} to project {project['name']}.",
                  {"id": identifier, "project": project["number"], "name": inp.name})


ADD_TASK = WriteContract(
    "add_task", "projects", "write", "Add a task to an open project.", AddTask,
    preview=preview_add, commit=commit_add, read_set=read_set_add,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="add_task"),
    moves_money=False, policy_class="ask",
    no_date_reason={"en": "a task name takes effect as soon as it is saved."},
)
