"""The open jobs of a customer, for a document of another app that can name them."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from .tables import project


class JobsIn(ServiceModel):
    customer_id: str


class JobOut(ServiceModel):
    number: str
    name: str
    tag_value_id: str


class JobsOut(ServiceModel):
    jobs: list[JobOut]


def open_jobs(ctx: Ctx, inp: JobsIn) -> dict:
    """The customer's projects that are open, oldest first: their number, name and the tag value that marks a
    line of a document as belonging to the job."""
    rows = ctx.conn.execute(select(project.c.number, project.c.name, project.c.tag_value_id).where(
        project.c.company_id == ctx.company_id, project.c.customer_id == inp.customer_id,
        project.c.status == "open").order_by(project.c.created_at, project.c.number)).all()
    return {"jobs": [{"number": r.number, "name": r.name, "tag_value_id": r.tag_value_id} for r in rows]}


SERVICE = Service("open_jobs", "read", JobsIn, JobsOut, open_jobs)
