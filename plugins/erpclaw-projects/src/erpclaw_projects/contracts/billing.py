"""Invoice selected project time through the Sales app."""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from decimal import Decimal, localcontext

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, new_id
from erpclaw_core.contracts import ApprovalNeeds, Contract, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.dimensions import card_tags
from erpclaw_core.money import quantize
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import answer_tax_words, show_tax_words

from .. import tables as t
from .project import ProjectInput, _tag, find_project, hours_text
from .task import find_task
from .time import TIME_PRECISION, billed_invoice, invoice_status, require_sales, time_query


class BillProjectTime(ProjectInput):
    up_to: dt.date | None = Field(default=None, description="Last work date to bill, inclusive. Defaults to today.")
    task: str | None = Field(default=None, min_length=1, max_length=100, description="Task name to limit the billing.")
    date: dt.date | None = Field(default=None, description="Posting date of the invoice. Defaults to today.")
    taxes: list[str] | None = Field(default=None, max_length=5, description="Tax names to apply to every invoice line.")
    no_tax: bool = Field(default=False, description="true only when the owner said this time has no tax. "
                                                    "An empty taxes list says nothing.")
    income_account: str | None = Field(default=None, description="Income account number or name. Defaults to the project's.")


@dataclass
class TimeBilling:
    project: dict
    entries: list
    hours: str
    up_to: dt.date
    invoice: dict
    sales: dict


def _invoice_lines(ctx: Ctx, project: dict, account_id: str, entries: list, taxes: list[str] | None,
                   no_tax: bool = False) -> list[dict]:
    # Entries arrive in work-date order. Each group's insertion order is its first work date.
    groups = {}
    for entry in entries:
        groups.setdefault((entry["task_id"], entry["bill_rate"]), []).append(entry)
    if len(groups) > 20:
        raise Refusal(f"This billing needs {len(groups)} invoice lines; an invoice holds 20. Bill up to an earlier date.",
                      "proj_too_many_lines")
    tag = _tag(ctx, project)
    dimensions = {tag["kind"]: tag["name"]}
    lines = []
    for (_, rate), group in groups.items():
        first, last = group[0], group[-1]
        name = first["task_name"] or tag["name"]
        with localcontext(prec=TIME_PRECISION):
            hours = sum(Decimal(entry["hours"]) for entry in group)
            amount = quantize(hours * Decimal(rate), ctx.currency)
        lines.append({"account_id": account_id, "amount": format(amount, "f"), "taxes": taxes,
                      "no_tax": no_tax, "label": f"Time: {name}", "dimensions": dimensions,
                      "note": f"Time: {name}, {hours_text(hours)} h at {rate}, {first['date']} to {last['date']}"})
    return lines


def _plan(ctx: Ctx, inp: BillProjectTime) -> TimeBilling:
    require_sales(ctx)
    project = find_project(ctx, inp.project)
    if project["customer_id"] is None:
        raise Refusal(f"Project {project['name']} has no customer; name one with change_project first.", "proj_no_customer")
    account_id = (find_account(ctx, inp.income_account)["id"] if inp.income_account is not None
                  else project["income_account_id"])
    if account_id is None:
        raise Refusal(f"Name an income account for project {project['name']}.", "proj_no_income_account")
    up_to = inp.up_to or ctx.today
    entry = t.time_entry
    query = time_query(ctx).where(entry.c.project_id == project["id"], entry.c.state == "recorded",
                                  entry.c.billable, entry.c.date <= up_to)
    if inp.task is not None:
        query = query.where(entry.c.task_id == find_task(ctx, project, inp.task)["id"])
    statuses = {}
    entries = [row for row in ctx.conn.execute(query.order_by(entry.c.date, entry.c.number)).mappings()
               if billed_invoice(ctx, row, statuses) is None]
    if not entries:
        raise Refusal(f"Project {project['name']} has no unbilled time up to {up_to}.", "proj_nothing_to_bill")
    lines = _invoice_lines(ctx, project, account_id, entries, inp.taxes, inp.no_tax)
    with localcontext(prec=TIME_PRECISION):
        hours = hours_text(sum(Decimal(row["hours"]) for row in entries))
    invoice = {"customer_id": project["customer_id"], "posting_date": (inp.date or ctx.today).isoformat(), "lines": lines}
    preview = call_service(ctx, "projects", "sales.preview_make_invoice", invoice)
    return TimeBilling(project, entries, hours, up_to, invoice, preview)


def refuse_blank_tax(names: list[str] | None) -> None:
    """A blank tax name is refused, never dropped, so that it is not read as no tax. A waiting card that holds one
    ends with this refusal when it is approved."""
    if any(not name.strip() for name in names or []):
        raise Refusal("A tax name is blank. Name the tax, or leave it out.", "invalid_field", field="taxes")


def preview_bill(ctx: Ctx, inp: BillProjectTime) -> Preview:
    refuse_blank_tax(inp.taxes)
    plan = _plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Bill project time")
    dimensions = plan.invoice["lines"][0]["dimensions"]
    project_name, = dimensions.values()
    shown.line("Project", project_name)
    shown.line("Through", plan.up_to.isoformat())
    shown.line("Tag", card_tags(dimensions))
    for row in plan.sales["card_rows"]:
        if row["label"] != "Total":
            shown.line(row["label"], row["value"])
    show_tax_words(shown, plan.sales["ask"], plan.sales["tell"])
    for number, line in enumerate(plan.invoice["lines"], 1):
        shown.line(f"Line {number}", f"{line['note']} · {shown.amount(line['amount'])} {ctx.currency}")
    shown.line("Time entries", f"{len(plan.entries)}, {shown.quantity(plan.hours)} h")
    shown.line("Total", f"{shown.amount(plan.sales['total'])} {ctx.currency}")
    for leg in plan.sales["lines"]:
        side = "debit" if Decimal(leg["debit"]) else "credit"
        party = f" ({leg['party']})" if leg["party"] else ""
        shown.book(f"{leg['account_number']} {leg['account_name']}: {side} "
                   f"{shown.amount(leg[side])} {ctx.currency}{party}")
    return Preview(shown.card(), state_token(plan.project["id"], plan.sales["ask"], plan.sales["tell"]),
                   needs=ApprovalNeeds(amount=Decimal(plan.sales["total"])),
                   policy_class="ask" if plan.sales["ask"] else None)


def read_set_bill(ctx: Ctx, inp: BillProjectTime) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("proj_project", plan.project["id"]),
            *(("proj_time", row["id"]) for row in plan.entries),
            *(("proj_task", row["task_id"]) for row in plan.entries if row["task_id"] is not None),
            *(("proj_billing", row["billing_id"]) for row in plan.entries if row["billing_id"] is not None),
            *(tuple(row) for row in plan.sales["read_set"])]


def commit_bill(ctx: Ctx, inp: BillProjectTime, key: str) -> Result:
    plan = _plan(ctx, inp)
    posting_date = dt.date.fromisoformat(plan.invoice["posting_date"])
    number = next_number(ctx, "PB", posting_date)
    invoice = call_service(ctx, "projects", "sales.make_invoice", {**plan.invoice, "outside_order_id": number})
    identifier = new_id()
    ctx.conn.execute(t.billing.insert().values(id=identifier, company_id=ctx.company_id, number=number,
                                              project_id=plan.project["id"], invoice_id=invoice["invoice_id"],
                                              invoice_number=invoice["number"], posting_date=posting_date,
                                              total=invoice["total"], hours=plan.hours, operation_key=key))
    entry = t.time_entry
    ctx.conn.execute(entry.update().where(entry.c.company_id == ctx.company_id,
                                          entry.c.project_id == plan.project["id"],
                                          entry.c.id.in_([row["id"] for row in plan.entries]))
                     .values(billing_id=identifier))
    shown = Shown(ctx.currency)
    total = shown.amount(invoice["total"], "total", number)
    data = {"number": number, "project": plan.project["number"], "invoice": invoice["number"],
            "invoice_id": invoice["invoice_id"], "posting_date": plan.invoice["posting_date"],
            "total": invoice["total"], "hours": plan.hours}
    text = f"Billed project time on invoice {invoice['number']} for {total} {ctx.currency} ({number})."
    words, figures = answer_tax_words(shown, invoice["tell"], number)
    if words:  # what the books chose for the tax of a line
        text += f" {words}"
        data["tax_notes"] = [word["text"] for word in invoice["tell"]]
    return Result(text, data, figures, amounts=shown.amounts)


def list_billings(ctx: Ctx, inp: ProjectInput) -> Result:
    project = find_project(ctx, inp.project)
    billing = t.billing
    query = select(billing).where(billing.c.company_id == ctx.company_id, billing.c.project_id == project["id"])
    shown, statuses, data = Shown(ctx.currency), {}, []
    lines = [f"Billings for project {project['name']}."]
    for row in ctx.conn.execute(query.order_by(billing.c.posting_date.desc(), billing.c.number.desc())).mappings():
        status = invoice_status(ctx, row["invoice_id"], statuses)
        day = row["posting_date"].isoformat()
        number = row["number"]
        total = shown.amount(row["total"], "total", number)
        hours = shown.quantity(row["hours"], "hours", number)
        lines.append(f"{number} {day} · Invoice {row['invoice_number']} ({status}) · {total} {ctx.currency} · {hours} h")
        data.append({"number": number, "posting_date": day, "invoice": row["invoice_number"],
                     "status": status, "total": row["total"], "hours": row["hours"]})
    return Result("\n".join(lines), {"billings": data}, amounts=shown.amounts)


CONTRACTS = [
    WriteContract("bill_project_time", "projects", "write", "Bill a project's unbilled time on a sales invoice.",
                  BillProjectTime, preview=preview_bill, commit=commit_bill, read_set=read_set_bill,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="bill_project_time"),
                  moves_money=True, policy_class="routine", amounts=("total", "tax_note")),
    Contract("list_project_billings", "projects", "read", "List a project's billings with the current invoice status.",
             ProjectInput, run=list_billings, amounts=("total", "hours")),
]
