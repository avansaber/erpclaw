"""Staged shop rows and the counts shown on the daily work page."""
import datetime as dt
import json

from sqlalchemy import func, literal, select, union_all

from decimal import Decimal

from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel, Shown

from . import fetch, tables as t


def list_rows(ctx, inp):
    columns = ["shop_id", "day", "currency", "shop_total", "books_total", "state", "reason", "message", "details",
               "fetched_at"]
    staged = union_all(*(select(literal(kind).label("kind"), *(table.c[name] for name in columns)).where(
        table.c.company_id == ctx.company_id) for kind, table in t.ROWS.items())).subquery()
    found = ctx.conn.execute(select(staged).order_by(staged.c.day.desc(), staged.c.fetched_at.desc(),
                                                     staged.c.kind, staged.c.shop_id).limit(50)).mappings()
    rows, lines = [], []
    shown = Shown(ctx.currency)
    for row in found:
        data = dict(row)
        data.pop("fetched_at")
        data["day"] = data["day"].isoformat()
        data["shop_total"] = format(data["shop_total"], "f")
        details = json.loads(data.pop("details"))
        if (data["reason"] == fetch.CLOSED_UNREAD if data["kind"] == "refund" else "items" not in details):
            data["shop_total"] = None  # it was never read
        if data["books_total"] is not None:
            data["books_total"] = format(data["books_total"], "f")
        goods = ""
        if data["kind"] == "order" and "items" in details:
            # What the buyer ordered and the postage, so a held order can be told about without a second read.
            data["goods"] = [{"sku": line["sku"], "quantity": line["quantity"]} for line in details["items"]]
            postage = sum((Decimal(line["amount"]) for line in details.get("shipping") or []), Decimal(0))
            data["postage"] = format(postage, "f")
            goods = ", ".join(f"{line['quantity']} x {line['sku']}" for line in data["goods"])
            row_shown = Shown(data["currency"])  # the postage is in the currency of the order, not of the books
            goods = f" Goods: {goods or 'none'}. Postage {row_shown.amount(postage, 'postage', data['shop_id'])}."
            shown.amounts.extend(row_shown.amounts)
        rows.append(data)
        lines.append(f"{data['day']} {data['kind']} {data['shop_id']} ({data['state']})." + goods
                     + (f" {data['message']}" if data["message"] else ""))
    notices = [fetch.unread_notice(fetch.unread_refunds(ctx)),
               fetch.unread_orders_notice(ctx, fetch.unread_orders(ctx))]
    lines = [notice for notice in notices if notice] + lines
    return Result("\n".join(lines) or "No shop rows.", {"rows": rows}, amounts=shown.amounts)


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
    reads = fetch.waiting_reads(ctx)
    refunds = [entry for entry in reads if not entry.get("order")]
    orders = [entry for entry in reads if entry.get("order")]
    host = ctx.conn.scalar(select(t.setting.c.host).where(t.setting.c.company_id == ctx.company_id))
    # An unread order has its own sentence and is not counted as held a second time.
    marks = fetch.unread_marks(ctx, host, [entry["id"] for entry in orders])
    held -= sum(1 for state in marks.values() if state == "held")
    unread = [refund for refund in refunds if "failed" in refund]
    untried = next((refund for refund in refunds if "failed" not in refund), None)
    failure = fetch.failure_notice(ctx)
    told = (failure, fetch.unread_orders_notice(ctx, orders), fetch.unread_notice(unread))
    parts = [notice for notice in told if notice]
    if untried and not failure:
        parts.append(f"Run fetch_shop_orders. If the shop does not answer for refund {untried['id']}, record it "
                     "by hand and close it with close_shop_row, kind refund.")
    if waiting:
        parts.append("1 shop order waits to be posted." if waiting == 1 else f"{waiting} shop orders wait to be posted.")
    if held:
        parts.append("1 shop order is held." if held == 1 else f"{held} shop orders are held.")
    # The daily line adds "today" to the last sentence, so a count comes last, after the steps.
    if orders:
        parts.append("1 shop order waits to be read." if len(orders) == 1
                     else f"{len(orders)} shop orders wait to be read.")
    if refunds:
        parts.append("1 shop refund waits to be read." if len(refunds) == 1
                     else f"{len(refunds)} shop refunds wait to be read.")
    if failure:
        parts.append("1 shop cannot be read.")
    return {"count": waiting + held + len(orders) + len(refunds) + bool(failure),
            "summary": " ".join(parts) or "No shop orders wait to be posted."}


LIST = Contract("list_shop_orders", "shop_link", "read", "List the latest shop orders and refunds.",
                Input, run=list_rows, amounts=("postage",))
SERVICE = Service("due_work", "read", DueIn, DueOut, due)
