"""Project cards, tag creation and project reads."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import and_, or_, select

from erpclaw_core import dialect, models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.db import metadata
from erpclaw_core.masters import find_customer, normalise_name
from erpclaw_core.money import MoneyError, canonical, to_amount
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from .. import tables as t


def rate(ctx: Ctx, value: str, field: str) -> str:
    try:
        return canonical(to_amount(value, ctx.currency), ctx.currency)
    except MoneyError:
        raise Refusal("A rate is an amount of zero or more.", "proj_bad_rate", field=field) from None


def income_account(ctx: Ctx, said: str) -> dict:
    return _usable_income_account(find_account(ctx, said))


def _usable_income_account(account: dict) -> dict:
    if account["is_group"] or account["frozen"] or account["root_type"] != "income":
        raise Refusal(f"{account['number']} {account['name']} is not a usable income account.",
                      "proj_account_not_income", field="income_account")
    return account


def find_project(ctx: Ctx, said: str) -> dict:
    project = t.project
    rows = ctx.conn.execute(select(project).where(
        project.c.company_id == ctx.company_id,
        or_(project.c.number == said.upper(), project.c.name_key == normalise_name(said)),
    )).mappings().all()
    if not rows:
        raise Refusal(f"There is no project {said}.", "proj_unknown", field="project")
    if len(rows) > 1:
        raise Refusal(f"More than one project matches {said}. Use a different project name or number.",
                      "proj_ambiguous", field="project")
    return dict(rows[0])


def open_project(ctx: Ctx, said: str) -> dict:
    project = find_project(ctx, said)
    if project["status"] == "closed":
        raise Refusal(f"Project {project['name']} is closed; it takes no more time.", "proj_closed", field="project")
    return project


def _related(ctx: Ctx, table, identifier: str | None) -> dict | None:
    if identifier is None:
        return None
    return dict(ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.id == identifier)).mappings().one())


def _tag(ctx: Ctx, project: dict) -> dict:
    value, kind = m.dimension_value, metadata.tables["dimension_type"]
    query = (select(value.c.id, value.c.name, value.c.frozen, kind.c.name.label("kind"))
             .join(kind, and_(kind.c.company_id == value.c.company_id, kind.c.id == value.c.type_id))
             .where(value.c.company_id == ctx.company_id, value.c.id == project["tag_value_id"]))
    row = ctx.conn.execute(query).one()
    return {"kind": row.kind, "name": row.name, "value_id": row.id, "frozen": row.frozen}


def hours_text(hours: Decimal) -> str:
    text = format(hours, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _hours(ctx: Ctx, project_ids: list[str]) -> dict[str, tuple[Decimal, Decimal]]:
    from .time import TIME_PRECISION, invoice_status, time_query

    entry = t.time_entry
    invoice = t.billing.c.invoice_id
    query = dialect.summed(ctx, time_query(ctx).where(entry.c.project_id.in_(project_ids), entry.c.state == "recorded"),
                           (entry.c.project_id, invoice), (entry.c.hours,))
    totals, statuses = defaultdict(lambda: (Decimal(0), Decimal(0))), {}
    with localcontext(prec=TIME_PRECISION):
        for project_id, invoice_id, stored in ctx.conn.execute(query):
            hours = stored if isinstance(stored, Decimal) else Decimal(stored)
            recorded, unbilled = totals[project_id]
            if invoice_id is None or invoice_status(ctx, invoice_id, statuses) == "cancelled":
                unbilled += hours
            totals[project_id] = recorded + hours, unbilled
    return totals


def _account_label(account: dict | None) -> str:
    return f"{account['number']} {account['name']}" if account else "None"


def show_rates(shown: Shown, bill_rate: str, cost_rate: str) -> None:
    shown.line("Bill rate per hour", f"{shown.amount(bill_rate)} {shown.currency}")
    shown.line("Cost rate per hour (for job cost)", f"{shown.amount(cost_rate)} {shown.currency}")


def _show_project(shown: Shown, name: str, customer: dict | None, account: dict | None,
                  bill_rate: str, cost_rate: str) -> None:
    shown.line("Project", name)
    shown.line("Customer", customer["name"] if customer else "None")
    show_rates(shown, bill_rate, cost_rate)
    shown.line("Income account", _account_label(account))


def _summary(project: dict, customer: str | None, hours: tuple[Decimal, Decimal]) -> dict:
    recorded, unbilled = hours
    return {"number": project["number"], "name": project["name"], "customer": customer,
            "status": project["status"], "hours_recorded": hours_text(recorded), "hours_unbilled": hours_text(unbilled)}


def _saved_project(project: dict, customer: dict | None, account: dict | None) -> dict:
    return {"number": project["number"], "name": project["name"], "status": project["status"],
            "customer": customer["name"] if customer else None,
            "bill_rate": project["bill_rate"], "cost_rate": project["cost_rate"],
            "income_account": account["number"] if account else None, "tag_value_id": project["tag_value_id"]}


class ProjectInput(Input):
    project: str = Field(min_length=1, max_length=40, description="Project number or name.")


class AddProject(Input):
    name: str = Field(min_length=1, max_length=40, description="Project name. This is also its tag name.")
    customer: str | None = Field(default=None, min_length=1, max_length=200, description="Customer name, if named.")
    bill_rate: str = Field(description="Bill rate per hour in books currency, as exact decimal text.")
    cost_rate: str = Field(description="Cost rate per hour in books currency, as exact decimal text.")
    income_account: str | None = Field(default=None, min_length=1, max_length=200,
                                       description="Income account number or name, if named.")


def _tag_input(name: str) -> dict:
    # Numbering uses PRJ, a numeric fiscal year and a sequence of at least five digits.
    if re.fullmatch(r"prj[0-9]{6,}", normalise_name(name)):
        raise Refusal("Choose a name that is different from a project number.", "proj_name_is_number", field="name")
    return {"kind": "Project", "name": name, "make_kind": True}


def _project_terms(ctx: Ctx, inp: AddProject | ChangeProject, project: dict | None = None) -> tuple:
    current = project or {}
    customer = (find_customer(ctx, inp.customer) if inp.customer is not None
                else _related(ctx, m.party, current.get("customer_id")))
    account = (income_account(ctx, inp.income_account) if inp.income_account is not None
               else _related(ctx, m.account, current.get("income_account_id")))
    if inp.income_account is None and account is not None:
        _usable_income_account(account)
    bill = rate(ctx, inp.bill_rate, "bill_rate") if inp.bill_rate is not None else current["bill_rate"]
    cost = rate(ctx, inp.cost_rate, "cost_rate") if inp.cost_rate is not None else current["cost_rate"]
    return customer, account, bill, cost


def _term_read_set(customer: dict | None, account: dict | None) -> list[tuple[str, str]]:
    return [(table, row["id"]) for table, row in (("party", customer), ("account", account)) if row is not None]


def preview_add(ctx: Ctx, inp: AddProject) -> Preview:
    customer, account, bill, cost = _project_terms(ctx, inp)
    tag = call_service(ctx, "projects", "core.preview_dimension_value", _tag_input(inp.name))
    shown = Shown(ctx.currency)
    shown.title("Add a project")
    _show_project(shown, inp.name, customer, account, bill, cost)
    shown.line("Tag", f"{tag['kind']}: {tag['name']}")
    if tag["kind_made"]:
        shown.line("Kind", f"{tag['kind']} (new)")
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(ctx.today, tag["kind_id"]))


def read_set_add(ctx: Ctx, inp: AddProject) -> list[tuple[str, str]]:
    customer, account, _, _ = _project_terms(ctx, inp)
    tag = call_service(ctx, "projects", "core.preview_dimension_value", _tag_input(inp.name))
    return [("company", ctx.company_id), *_term_read_set(customer, account),
            *((table, key) for table, key in tag["read_set"])]


def commit_add(ctx: Ctx, inp: AddProject, key: str) -> Result:
    customer, account, bill, cost = _project_terms(ctx, inp)
    tag_input = _tag_input(inp.name)
    number = next_number(ctx, "PRJ", ctx.today)
    tag = call_service(ctx, "projects", "core.make_dimension_value", tag_input)
    project = {"id": new_id(), "company_id": ctx.company_id, "number": number, "name": tag["name"],
               "name_key": normalise_name(tag["name"]), "tag_value_id": tag["value_id"],
               "customer_id": customer["id"] if customer else None, "income_account_id": account["id"] if account else None,
               "bill_rate": bill, "cost_rate": cost, "status": "open", "created_at": now()}
    ctx.conn.execute(t.project.insert().values(**project))
    audit(ctx, "add_project", "project", project["id"], detail={"number": number, "tag_value_id": tag["value_id"]})
    return Result(f"Added project {number} {project['name']}.", _saved_project(project, customer, account))


class ChangeProject(ProjectInput):
    bill_rate: str | None = Field(default=None, description="New bill rate per hour as exact decimal text.")
    cost_rate: str | None = Field(default=None, description="New cost rate per hour as exact decimal text.")
    customer: str | None = Field(default=None, min_length=1, max_length=200, description="New customer name.")
    income_account: str | None = Field(default=None, min_length=1, max_length=200,
                                       description="New income account number or name.")

    @model_validator(mode="after")
    def require_change(self):
        if all(value is None for value in (self.bill_rate, self.cost_rate, self.customer, self.income_account)):
            raise ValueError("Name a rate, customer or income account to change.")
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def preview_change(ctx: Ctx, inp: ChangeProject) -> Preview:
    project = open_project(ctx, inp.project)
    customer, account, bill, cost = _project_terms(ctx, inp, project)
    shown = Shown(ctx.currency)
    shown.title("Change a project")
    _show_project(shown, f"{project['number']} {project['name']}", customer, account, bill, cost)
    shown.book("Recorded time keeps its rates. Nothing is posted.")
    return Preview(shown.card(), state_token(project["id"]))


def read_set_change(ctx: Ctx, inp: ChangeProject) -> list[tuple[str, str]]:
    project = open_project(ctx, inp.project)
    customer, account, _, _ = _project_terms(ctx, inp, project)
    return [("proj_project", project["id"]), *_term_read_set(customer, account)]


def commit_change(ctx: Ctx, inp: ChangeProject, key: str) -> Result:
    project = open_project(ctx, inp.project)
    customer, account, bill, cost = _project_terms(ctx, inp, project)
    statement = t.project.update().where(t.project.c.company_id == ctx.company_id, t.project.c.id == project["id"])
    saved = ctx.conn.execute(statement.values(
        bill_rate=bill, cost_rate=cost, customer_id=customer["id"] if customer else None,
        income_account_id=account["id"] if account else None).returning(t.project)).mappings().one()
    data = _saved_project(saved, customer, account)
    audit(ctx, "change_project", "project", project["id"], detail=data)
    return Result(f"Changed project {project['number']} {project['name']}.", data)


class ListProjects(Input):
    status: Literal["open", "closed", "all"] = Field(default="all", description="Which projects to show.")


def _summary_text(shown: Shown, project: dict) -> str:
    number = project["number"]
    recorded = shown.quantity(project["hours_recorded"], "hours_recorded", number)
    unbilled = shown.quantity(project["hours_unbilled"], "hours_unbilled", number)
    customer = project["customer"] or "no customer"
    return f"{number} {project['name']} ({customer}, {project['status']}), {recorded} h recorded, {unbilled} h unbilled."


def run_list(ctx: Ctx, inp: ListProjects) -> Result:
    project, party = t.project, m.party
    query = (select(project, party.c.name.label("customer"))
             .outerjoin(party, and_(party.c.company_id == project.c.company_id, party.c.id == project.c.customer_id))
             .where(project.c.company_id == ctx.company_id))
    if inp.status != "all":
        query = query.where(project.c.status == inp.status)
    rows = ctx.conn.execute(query.order_by(project.c.created_at.desc(), project.c.number.desc()).limit(50)).mappings().all()
    totals = _hours(ctx, [row["id"] for row in rows])
    projects = [_summary(row, row["customer"], totals.get(row["id"], (Decimal(0), Decimal(0)))) for row in rows]
    shown = Shown(ctx.currency)
    lines = [f"Projects shown: {len(projects)}.", *(_summary_text(shown, row) for row in projects)]
    return Result("\n".join(lines), {"projects": projects}, amounts=shown.amounts)


def run_get(ctx: Ctx, inp: ProjectInput) -> Result:
    project = find_project(ctx, inp.project)
    customer = _related(ctx, m.party, project["customer_id"])
    account = _related(ctx, m.account, project["income_account_id"])
    tag = _tag(ctx, project)
    tasks = [dict(row) for row in ctx.conn.execute(select(t.task.c.id, t.task.c.name).where(
        t.task.c.company_id == ctx.company_id, t.task.c.project_id == project["id"]).order_by(t.task.c.name)).mappings()]
    totals = _hours(ctx, [project["id"]])
    summary = _summary(project, customer["name"] if customer else None, totals.get(project["id"], (Decimal(0), Decimal(0))))
    number = project["number"]
    shown = Shown(ctx.currency)
    title = _summary_text(shown, summary)
    bill = shown.amount(project["bill_rate"], "bill_rate", number)
    cost = shown.amount(project["cost_rate"], "cost_rate", number)
    tag_label = f"{tag['kind']}: {tag['name']}"
    if tag["frozen"]:
        tag_label += " (frozen)"
    lines = [title, f"Tag: {tag_label}", f"Bill rate per hour: {bill} {ctx.currency}",
             f"Cost rate per hour: {cost} {ctx.currency}", f"Income account: {_account_label(account)}",
             "Tasks: " + (", ".join(task["name"] for task in tasks) or "None")]
    data = {**summary, "bill_rate": project["bill_rate"], "cost_rate": project["cost_rate"],
            "income_account": account["number"] if account else None, "tag": tag, "tasks": tasks}
    return Result("\n".join(lines), data, amounts=shown.amounts)


def preview_close(ctx: Ctx, inp: ProjectInput) -> Preview:
    project = open_project(ctx, inp.project)
    tag = _tag(ctx, project)
    shown = Shown(ctx.currency)
    shown.title("Close a project")
    shown.line("Project", f"{project['number']} {project['name']}")
    shown.line("Date", ctx.today.isoformat())
    label = f"The {tag['kind']} tag {tag['name']}"
    shown.line("Tag", (f"{label} is frozen." if tag["frozen"] else
                       f"{label} stays live; freeze it with freeze_dimension_value "
                       "when no line should take it any more."))
    shown.book("The project takes no new tasks or time. Nothing is posted.")
    return Preview(shown.card(), state_token(project["id"], ctx.today))


def read_set_close(ctx: Ctx, inp: ProjectInput) -> list[tuple[str, str]]:
    project = open_project(ctx, inp.project)
    return [("proj_project", project["id"]), ("dimension_value", project["tag_value_id"])]


def commit_close(ctx: Ctx, inp: ProjectInput, key: str) -> Result:
    project = open_project(ctx, inp.project)
    ctx.conn.execute(t.project.update().where(t.project.c.company_id == ctx.company_id,
                                              t.project.c.id == project["id"]).values(
        status="closed", closed_on=ctx.today, closed_by=ctx.actor))
    audit(ctx, "close_project", "project", project["id"], detail={"number": project["number"]})
    return Result(f"Closed project {project['number']} {project['name']}.",
                  {"number": project["number"], "name": project["name"], "status": "closed",
                   "closed_on": ctx.today.isoformat(), "closed_by": ctx.actor})


CONTRACTS = [
    WriteContract("add_project", "projects", "write", "Add a project and its matching Project tag.", AddProject,
                  preview=preview_add, commit=commit_add, read_set=read_set_add,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="add_project"),
                  moves_money=False, policy_class="ask"),
    WriteContract("change_project", "projects", "write", "Change an open project's rates, customer or income account.",
                  ChangeProject, preview=preview_change, commit=commit_change, read_set=read_set_change,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="change_project"),
                  moves_money=False, policy_class="ask",
                  no_date_reason={"en": "the changes apply to the project as soon as they are saved."}),
    Contract("list_projects", "projects", "read", "List up to 50 projects and their recorded and unbilled hours.",
             ListProjects, run=run_list, amounts=("hours_recorded", "hours_unbilled")),
    Contract("get_project", "projects", "read", "Show a project's tag, rates, customer, account, tasks and hours.",
             ProjectInput, run=run_get,
             amounts=("hours_recorded", "hours_unbilled", "bill_rate", "cost_rate")),
    WriteContract("close_project", "projects", "write", "Close a project to new tasks and time.", ProjectInput,
                  preview=preview_close, commit=commit_close, read_set=read_set_close,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="close_project"),
                  moves_money=False, policy_class="ask"),
]
