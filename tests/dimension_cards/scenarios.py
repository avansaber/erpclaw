"""Dimension writes approved over real books with an existing ledger."""
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now


def add_dimension_kind(request, engine):
    return {"name": "Department"}, "Name a tag kind Department."


def add_dimension_value(request, engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(m.dimension_type.insert().values(
            id=new_id(), company_id=ctx.company_id, name="Department", created_at=now()))
    return ({"kind": "Department", "name": "Sales"}, "Name the Department tag Sales.")


def freeze_dimension_value(request, engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        tid = new_id()
        conn.execute(m.dimension_type.insert().values(
            id=tid, company_id=ctx.company_id, name="Department", created_at=now()))
        conn.execute(m.dimension_value.insert().values(
            id=new_id(), company_id=ctx.company_id, type_id=tid, name="Sales",
            frozen=False, created_at=now()))
    return ({"kind": "Department", "value": "Sales"}, "Freeze the Department tag Sales.")


NO_MONEY_SCENARIOS = {"add_dimension_kind": add_dimension_kind, "add_dimension_value": add_dimension_value,
                      "freeze_dimension_value": freeze_dimension_value}
