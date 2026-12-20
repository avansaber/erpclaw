"""Staged shop rows and the counts shown on the daily work page."""
import datetime as dt

from sqlalchemy import func, literal, select, union_all

from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel

from . import tables as t


def list_rows(ctx, inp):
    columns = ["shop_id", "day", "currency", "shop_total", "books_total", "state", "reason", "message", "fetched_at"]
    staged = union_all(*(select(literal(kind).label("kind"), *(table.c[name] for name in columns)).where(
        table.c.company_id == ctx.company_id) for kind, table in t.ROWS.items())).subquery()
    found = ctx.conn.execute(select(staged).order_by(staged.c.day.desc(), staged.c.fetched_at.desc(),
                                                     staged.c.kind, staged.c.shop_id).limit(50)).mappings()
    rows, lines = [], []
    for row in found:
        data = dict(row)
        data.pop("fetched_at")
        data["day"] = data["day"].isoformat()
        data["shop_total"] = format(data["shop_total"], "f")
        if data["books_total"] is not None:
            data["books_total"] = format(data["books_total"], "f")
        rows.append(data)
        lines.append(f"{data['day']} {data['kind']} {data['shop_id']} ({data['state']}). " + (data["message"] or ""))
    return Result("\n".join(lines) or "No shop rows.", {"rows": rows})


class DueIn(ServiceModel):
    date: dt.date | None = None


class DueOut(ServiceModel):
    count: int
    summary: str


def due(ctx, inp):
    counts = dict(ctx.conn.execute(select(t.order.c.state, func.count()).where(
        t.order.c.company_id == ctx.company_id, t.order.c.state.in_(("staged", "held"))
    ).group_by(t.order.c.state)).all())
    waiting, held = counts.get("staged", 0), counts.get("held", 0)
    parts = []
    if waiting:
        parts.append("1 shop order waits to be posted." if waiting == 1 else f"{waiting} shop orders wait to be posted.")
    if held:
        parts.append("1 shop order is held." if held == 1 else f"{held} shop orders are held.")
    return {"count": waiting + held, "summary": " ".join(parts) or "No shop orders wait to be posted."}


LIST = Contract("list_shop_orders", "shop_link", "read", "List the latest shop orders and refunds.",
                Input, run=list_rows)
SERVICE = Service("due_work", "read", DueIn, DueOut, due)
