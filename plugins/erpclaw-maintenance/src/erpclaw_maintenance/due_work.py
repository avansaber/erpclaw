"""Daily preventive work, unfinished records and the open service work report."""
from datetime import date
from typing import Annotated, ClassVar

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Result, Service, ServiceModel
from erpclaw_core.declarations import Report

from .contracts.request import request_line, request_rows
from .contracts.schedule import schedule_line, schedule_query, schedule_rows
from .tables import request, schedule, visit

REPORT_NAME = "maintenance_open_work"


class DueWorkIn(ServiceModel):
    date: date


class DueWorkOut(ServiceModel):
    count: int
    summary: str


class OpenWorkIn(ServiceModel):
    pass


class OpenWorkOut(ServiceModel):
    open_counts: dict[str, Annotated[int, Field(ge=0, strict=True)]]
    closed_by_kind: ClassVar[dict[str, tuple[str, ...]]] = {
        "open_service_requests": ("close_maintenance_request",),
        "unbilled_service_visits": ("bill_service_visit", "cancel_service_visit"),
        "warranty_issues": ("bill_service_visit", "cancel_service_visit"),
        "active_preventive_schedules": ("change_preventive_schedule",),
    }


def open_maintenance_work(ctx: Ctx, inp: OpenWorkIn) -> dict:
    """Count unfinished records for the switch-off card, regardless of their due dates."""
    r, s, v = request.c, schedule.c, visit.c
    requests = select(func.count()).where(r.company_id == ctx.company_id, r.status == "open").scalar_subquery()
    schedules = select(func.count()).where(s.company_id == ctx.company_id, s.active.is_(True)).scalar_subquery()
    open_requests, unbilled, issued, active_schedules = ctx.conn.execute(select(
        requests, func.count().filter(v.status == "recorded"), func.count().filter(v.status == "issued"), schedules,
    ).where(v.company_id == ctx.company_id, v.status.in_(("recorded", "issued")))).one()
    return {"open_counts": {
        "open_service_requests": open_requests,
        "unbilled_service_visits": unbilled,
        "warranty_issues": issued,
        "active_preventive_schedules": active_schedules,
    }}


def due_work(ctx: Ctx, inp: DueWorkIn) -> dict:
    """Count active preventive schedules due by the given date for active equipment and return a one-line summary."""
    due = schedule_query(ctx, due_by=inp.date).subquery()
    count = ctx.conn.execute(select(func.count()).select_from(due)).scalar_one()
    if count == 0:
        summary = "No preventive service visits due."
    elif count == 1:
        summary = "1 preventive service visit due."
    else:
        summary = f"{count} preventive service visits due."
    return {"count": count, "summary": summary}


def build_open_work(ctx: Ctx, inp) -> Result:
    day = inp.as_of or ctx.today
    requests = request_rows(ctx, status="open")
    schedules = schedule_rows(ctx, due_by=day)
    lines = ["Open service requests", *(map(request_line, requests) if requests else ["None."]),
             f"Preventive schedules due by {day.isoformat()}",
             *(map(schedule_line, schedules) if schedules else ["None."])]
    return Result("\n".join(lines),
                  {"report": REPORT_NAME, "as_of": day.isoformat(), "count": len(requests) + len(schedules),
                   "open_requests": requests, "due_schedules": schedules})


SERVICE = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work)
OPEN_WORK = Service("open_maintenance_work", "read", OpenWorkIn, OpenWorkOut, open_maintenance_work)
REPORT = Report(REPORT_NAME, "Open service requests and due preventive schedules", build_open_work)
