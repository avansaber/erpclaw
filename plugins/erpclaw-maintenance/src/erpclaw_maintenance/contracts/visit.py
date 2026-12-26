"""Record and read service visits, and keep their schedule links."""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field
from sqlalchemy import func, select

from erpclaw_core import ledger, models as m
from erpclaw_core.common import Ctx, Refusal, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import find_customer, find_item
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service
from erpclaw_core.textkey import text_key

from ..numbers import ISSUE_VOUCHER
from ..tables import equipment, request, schedule, visit, visit_part
from . import Name, Number
from .equipment import active_equipment, find_equipment
from .request import open_request
from .schedule import find_schedule

RECORD = "record_service_visit"
Status = Literal["recorded", "issued", "billed", "cancelled"]
StockMark = Annotated[str, Field(min_length=1, max_length=140)]


def _minutes(value) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise Refusal("Minutes must be a whole number of at least 0.", "maint_bad_minutes", field="minutes")
    return value


def exact(value):
    if isinstance(value, (float, bool)):
        raise ValueError("Use an exact decimal number.")
    return value


class Part(Input):
    item: Name | None = None
    scanned_code: Name | None = None
    quantity: Annotated[Decimal, BeforeValidator(exact), Field(gt=0, max_digits=18, decimal_places=4,
                                                               description="Quantity in the item's stock unit.")]
    warehouse: Name
    lot: StockMark | None = None
    serial: StockMark | None = None


#: What the minutes of a visit are. The bill names them in the note of its labour line, and uses no other figure.
MINUTES_WORDS = ("Working time of all persons together, in minutes: two people for 6 hours is 720. "
                 "Not the time one person was there.")


class RecordVisit(Input):
    equipment: Number | None = Field(default=None, description="The equipment's EQ number.")
    request: Number | None = Field(default=None, description="The service request's MRQ number.")
    date: date
    minutes: Annotated[int, BeforeValidator(_minutes), Field(ge=0, description=MINUTES_WORDS)]
    work_done: Annotated[str, Field(min_length=1, max_length=500)]
    schedule: Number | None = Field(default=None, description="The preventive schedule's MPS number.")
    parts: list[Part] = Field(default_factory=list, max_length=20)


class GetVisit(Input):
    visit: Number = Field(description="The service visit's MSV number.")


class ListVisits(Input):
    equipment: Number | None = None
    customer: Name | None = None
    status: Status | None = None


def find_visit(ctx: Ctx, number: str, *, lock: bool = False) -> dict:
    query = select(visit).where(visit.c.company_id == ctx.company_id, visit.c.number == number.upper())
    row = ctx.conn.execute(ledger.for_update(ctx, query) if lock else query).mappings().one_or_none()
    if row is None:
        raise Refusal(f"No service visit numbered {number}.", "maint_unknown_visit", field="visit")
    return dict(row)


def _warehouses(ctx: Ctx) -> dict[str, str]:
    rows = call_service(ctx, "maintenance", "stock.list_warehouses", {})["warehouses"]
    return {row["warehouse"]: row["name"] for row in rows}


def parts_of(ctx: Ctx, row: dict) -> list[dict]:
    p, i = visit_part.c, m.item.c
    query = select(visit_part, i.name.label("item"), i.standard_rate).join(
        m.item, (i.company_id == p.company_id) & (i.id == p.item_id)).where(
        p.company_id == ctx.company_id, p.visit_id == row["id"]).order_by(p.line_no)
    return [dict(part, warehouse=part["warehouse_name"]) for part in ctx.conn.execute(query).mappings()]


def visit_read_set(row: dict, parts: list[dict]) -> list[tuple[str, str]]:
    return [(visit.name, row["id"]), *((visit_part.name, part["id"]) for part in parts)]


def part_read_set(parts: list[dict]) -> list[tuple[str, str]]:
    return [ref for part in parts for ref in (("item", part["item_id"]), ("stock_warehouse", part["warehouse_id"]))]


def issue_inputs(voucher: str, day: date, parts: list[dict]) -> dict:
    return {"voucher_type": ISSUE_VOUCHER, "voucher": voucher, "posting_date": day.isoformat(),
            "lines": [{"item": part["item_id"], "warehouse": part["warehouse_id"], "qty": part["quantity"],
                       "lot": part["lot"], "serial": part["serial"]} for part in parts]}


def part_card(sh: Shown, part: dict, cost: str) -> None:
    place = ", ".join(value for value in (part["warehouse"], part["lot"], part["serial"]) if value)
    sh.line(part["item"], f"{sh.quantity(part['quantity'])} from {place}, cost {sh.amount(cost)} {sh.currency}")


def _part(ctx: Ctx, inp: Part, warehouses: dict[str, str]) -> dict:
    if (inp.item is None) == (inp.scanned_code is None):
        raise Refusal("Name each part by item or scanned code.", "maint_part_item")
    if inp.scanned_code is not None:
        try:
            found = call_service(ctx, "maintenance", "stock.resolve_barcode", {"text": inp.scanned_code})
        except Refusal as error:
            if error.code != "scan_unknown":
                raise
            raise Refusal(f"There is no item or bin {inp.scanned_code}.", "maint_unknown_barcode") from None
        if found["bin"] is not None:
            raise Refusal(f"{inp.scanned_code} is a bin, not a part.", "maint_barcode_is_bin")
        item = found["item"]
    else:
        item = find_item(ctx, inp.item)
        if item is None:
            raise Refusal(f"No item named {inp.item}.", "maint_unknown_item", field="parts")
    matches = [(warehouse_id, name) for warehouse_id, name in warehouses.items()
               if text_key(name) == text_key(inp.warehouse)]
    named = next((row for row in matches if row[1] == inp.warehouse), None)
    if named is None and len(matches) == 1:
        named = matches[0]
    if named is None:
        raise Refusal(f"{ctx.company_name} has no such warehouse.", "not_company_warehouse", field="warehouse")
    warehouse_id, warehouse = named
    return {"item_id": item["id"], "item": item["name"], "warehouse_id": warehouse_id, "warehouse": warehouse,
            "quantity": format(inp.quantity, "f"), "lot": inp.lot, "serial": inp.serial}


@dataclass
class RecordPlan:
    values: dict
    customer: str
    parts: list[dict]
    costs: list[dict]
    read_set: list[tuple[str, str]]
    next_due: date | None


def _record_plan(ctx: Ctx, inp: RecordVisit) -> RecordPlan:
    if inp.date > ctx.today:
        raise Refusal("Visit date cannot be in the future.", "maint_bad_date", field="date")
    ticket = open_request(ctx, inp.request) if inp.request else None
    number = inp.equipment or (ticket["equipment"] if ticket else None)
    if number is None:
        raise Refusal("Name the equipment for this service visit.", "maint_visit_needs_equipment", field="equipment")
    machine = active_equipment(ctx, number)
    customer = machine["customer_id"]
    if ticket and (ticket["customer_id"] != customer or ticket["equipment"] != machine["number"]):
        raise Refusal("That request is for another equipment.", "maint_equipment_request", field="request")
    party = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer)).scalar_one()
    refs = [(equipment.name, machine["id"]), ("party", customer)]
    if ticket:
        refs.append((request.name, ticket["id"]))
    plan = find_schedule(ctx, inp.schedule) if inp.schedule else None
    next_due = None
    if plan:
        if plan["equipment"] != machine["number"]:
            raise Refusal("That schedule is for another equipment.", "maint_equipment_schedule", field="schedule")
        refs.append((schedule.name, plan["id"]))
        try:
            next_due = inp.date + timedelta(days=plan["interval_days"])
        except OverflowError:
            raise Refusal("The next due date is outside the calendar.", "maint_bad_interval", field="schedule") from None
    parts, costs = [], []
    if inp.parts:
        warehouses = _warehouses(ctx)
        parts = [_part(ctx, line, warehouses) for line in inp.parts]
        stock = call_service(ctx, "maintenance", "stock.preview_issue", issue_inputs("preview", inp.date, parts))
        costs = stock["lines"]
        refs.extend(part_read_set(parts))
        refs.extend(tuple(ref) for ref in stock["read_set"])
        refs.extend(("account", leg["account"]) for leg in stock["ledger_lines"])
        refs.append(("fiscal_period", ledger.find_period(ctx, inp.date)["id"]))
    values = {
        "equipment": machine["number"], "request": ticket["number"] if ticket else None,
        "schedule": plan["number"] if plan else None, "customer_id": customer, "visit_date": inp.date,
        "minutes": inp.minutes, "work_done": inp.work_done, "status": "recorded",
        "prior_next_due": plan["next_due"] if plan else None, "prior_last_visit": plan["last_visit"] if plan else None,
    }
    return RecordPlan(values, party, parts, costs, refs, next_due)


def _preview_record(ctx: Ctx, inp: RecordVisit) -> Preview:
    plan = _record_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record a service visit")
    sh.line("Equipment", plan.values["equipment"])
    sh.line("Customer", plan.customer)
    sh.line("Visit date", inp.date.isoformat())
    sh.line("Minutes", f"{sh.quantity(inp.minutes)} (working time of all persons together)")
    sh.line("Work done", inp.work_done)
    if plan.values["request"]:
        sh.line("Service request", plan.values["request"])
    if plan.next_due:
        sh.line("Schedule", plan.values["schedule"])
        sh.line("Next due date", plan.next_due.isoformat())
    for part, cost in zip(plan.parts, plan.costs, strict=True):
        part_card(sh, part, cost["cost"])
    sh.book("Records the visit without moving stock or posting to the ledger.")
    return Preview(sh.card(), state_token(plan.values, plan.parts, plan.costs))


def _commit_record(ctx: Ctx, inp: RecordVisit, key: str) -> Result:
    plan = _record_plan(ctx, inp)
    number = next_number(ctx, "MSV", inp.date)
    visit_id = new_id()
    ctx.conn.execute(visit.insert().values(id=visit_id, company_id=ctx.company_id, number=number, **plan.values))
    if plan.parts:
        ctx.conn.execute(visit_part.insert(), [
            {**{k: part[k] for k in ("item_id", "warehouse_id", "quantity", "lot", "serial")},
             "id": new_id(), "company_id": ctx.company_id, "visit_id": visit_id, "line_no": n,
             "warehouse_name": part["warehouse"]}
            for n, part in enumerate(plan.parts, 1)
        ])
    if plan.next_due:
        ctx.conn.execute(schedule.update().where(
            schedule.c.company_id == ctx.company_id, schedule.c.number == plan.values["schedule"]).values(
                next_due=plan.next_due, last_visit=number))
    return Result(f"Recorded service visit {number}.", {"number": number, "status": "recorded"})


def restore_schedule(ctx: Ctx, row: dict, plan: dict | None) -> None:
    if plan is not None and plan["last_visit"] == row["number"]:
        ctx.conn.execute(schedule.update().where(
            schedule.c.company_id == ctx.company_id, schedule.c.id == plan["id"],
            schedule.c.last_visit == row["number"]).values(
                next_due=row["prior_next_due"], last_visit=row["prior_last_visit"]))


def _read_set_record(ctx: Ctx, inp: RecordVisit) -> list[tuple[str, str]]:
    return _record_plan(ctx, inp).read_set


def _summary(row: dict, count: int) -> dict:
    return {"number": row["number"], "date": row["visit_date"].isoformat(), "equipment": row["equipment"],
            "minutes": row["minutes"], "status": row["status"], "part_count": count,
            "invoice_number": row["invoice_number"]}


def _visit_line(row: dict) -> str:
    text = (f"{row['number']} {row['date']}, {row['equipment']}, {row['minutes']} minutes, "
            f"{row['status']}, parts lines {row['part_count']}")
    return f"{text}, invoice {row['invoice_number']}" if row["invoice_number"] else text


def _list(ctx: Ctx, inp: ListVisits) -> Result:
    v, p = visit.c, visit_part.c
    count = select(func.count()).where(p.company_id == v.company_id, p.visit_id == v.id).scalar_subquery()
    query = select(visit, count.label("part_count")).where(v.company_id == ctx.company_id)
    if inp.equipment is not None:
        query = query.where(v.equipment == find_equipment(ctx, inp.equipment)["number"])
    if inp.customer is not None:
        query = query.where(v.customer_id == find_customer(ctx, inp.customer)["id"])
    if inp.status is not None:
        query = query.where(v.status == inp.status)
    rows = [_summary(row, row["part_count"]) for row in ctx.conn.execute(
        query.order_by(v.visit_date, v.number)).mappings()]
    return Result("\n".join(map(_visit_line, rows)) or "No service visits match.", {"count": len(rows), "rows": rows})


def _get(ctx: Ctx, inp: GetVisit) -> Result:
    row = find_visit(ctx, inp.visit)
    parts = parts_of(ctx, row)
    data = _summary(row, len(parts))
    data.update({k: row[k] for k in ("work_done", "request", "schedule", "issue_posting_id", "invoice_id")})
    data["parts"] = [{k: part[k] for k in ("line_no", "item", "quantity", "warehouse", "lot", "serial")}
                     for part in parts]
    lines = [_visit_line(data), row["work_done"]]
    for part in data["parts"]:
        description = f"{part['quantity']} {part['item']}"
        if part["warehouse"]:
            description += f" from {part['warehouse']}"
        marks = [part[key] for key in ("lot", "serial") if part[key]]
        lines.append(", ".join([description, *marks]))
    if row["parts_issued"]:
        lines.append(f"Parts issue for {row['number']}.")
    return Result("\n".join(lines), data)


CONTRACTS = [
    WriteContract(RECORD, "maintenance", "write", "Record work, time and parts for a service visit by equipment "
                  "or request number.", RecordVisit, preview=_preview_record, commit=_commit_record,
                  read_set=_read_set_record, find_by_operation_key=lambda ctx, key: committed_result(ctx, key,
                                                                                                  contract=RECORD),
                  policy_class="ask", moves_money=False),
    Contract("list_service_visits", "maintenance", "read", "List service visits by equipment, customer or status.",
             ListVisits, run=_list),
    Contract("get_service_visit", "maintenance", "read", "Read one service visit, its parts and its documents.",
             GetVisit, run=_get),
]
