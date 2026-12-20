"""What a work order's completions consume and what their finished goods cost, summed exactly.

A completion consumes each component for its good and its scrapped units, at the book cost stock's consume service
gives each line, and its good units take the whole consumed cost: the finished value is the sum of those costs, to
the cent, never a quantity times a rate. Scrapped units carry no value of their own. An order's figures so far (good
and scrapped units, the finished cost, what each component consumed) are read from the stored completions only.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from sqlalchemy import select

from erpclaw_core.common import Ctx

from . import tables as t

ZERO = Decimal(0)


def component_need(per_unit: str, units: Decimal) -> Decimal:
    """What a component line consumes for `units` finished units (good and scrapped together): its quantity for
    one unit times the units, exactly."""
    with localcontext() as context:
        context.prec = 60
        return Decimal(per_unit) * units


def consumed_cost(lines: list[dict]) -> Decimal:
    """The book cost of one consume: the sum of the costs stock gives its lines, exact."""
    return sum((Decimal(line["cost"]) for line in lines), ZERO)


def finished_value(costs: list[Decimal]) -> Decimal:
    """The value the good units are received at: every component's consumed cost, summed, nothing else."""
    return sum(costs, ZERO)


@dataclass
class Progress:
    """An order's completions so far, newest last: good and scrapped units, the finished cost and what each
    component consumed, by item id."""
    completions: list[dict] = field(default_factory=list)
    good: Decimal = ZERO
    scrapped: Decimal = ZERO
    value: Decimal = ZERO
    consumed: dict[str, Decimal] = field(default_factory=dict)


def progress(ctx: Ctx, order_id: str) -> Progress:
    c = t.work_order_completion
    rows = [dict(r) for r in ctx.conn.execute(select(c).where(
        c.c.company_id == ctx.company_id, c.c.order_id == order_id).order_by(c.c.completion_no)).mappings()]
    out = Progress(completions=rows)
    for row in rows:
        out.good += Decimal(row["good"])
        out.scrapped += Decimal(row["scrapped"])
        out.value += Decimal(row["value"])
        for part in json.loads(row["components"]):
            out.consumed[part["item"]] = out.consumed.get(part["item"], ZERO) + Decimal(part["qty"])
    return out
