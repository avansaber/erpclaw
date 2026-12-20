"""Sales order facts for other apps."""
from __future__ import annotations

import re

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.text import same_text

from .tables import order


class OrderByNumberIn(ServiceModel):
    number: str


class OrderByNumberOut(ServiceModel):
    id: str


def order_by_number(ctx: Ctx, inp: OrderByNumberIn) -> dict:
    """Finds a sales order id by its issued number."""
    said = inp.number.strip()
    if re.search(r"[\x00\ud800-\udfff]", said):
        raise Refusal("I can't find that sales order.", "order_unknown")
    found = ctx.conn.execute(select(order.c.id).where(
        order.c.company_id == ctx.company_id, order.c.number == said.upper())).scalar_one_or_none()
    if found is None:
        raise Refusal(f"I can't find sales order '{said}'.", "order_unknown")
    return {"id": found}


class OrderStatesIn(ServiceModel):
    numbers: list[str]


class OrderState(ServiceModel):
    said: str
    number: str
    status: str


class OrderStatesOut(ServiceModel):
    rows: list[OrderState]


def order_states(ctx: Ctx, inp: OrderStatesIn) -> dict:
    """Reads the stored numbers and states of the named sales orders."""
    if not inp.numbers:
        return {"rows": []}
    orders = dict(ctx.conn.execute(select(order.c.number, order.c.status).where(
        order.c.company_id == ctx.company_id).order_by(order.c.number)).all())
    rows = []
    for said in dict.fromkeys(inp.numbers):
        number = said if said in orders else next((n for n in orders if same_text(n, said)), None)
        if number is not None:
            rows.append({"said": said, "number": number, "status": orders[number]})
    return {"rows": rows}


SERVICES = [
    Service("order_by_number", "read", OrderByNumberIn, OrderByNumberOut, order_by_number),
    Service("order_states", "read", OrderStatesIn, OrderStatesOut, order_states),
]
