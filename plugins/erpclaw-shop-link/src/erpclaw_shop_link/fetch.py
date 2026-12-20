"""Spend a fetch before the request and stage each shop order only once."""
import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from erpclaw_core import dialect, ledger, models as m, outside_runs
from erpclaw_core.common import Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Result

from . import tables as t, woocommerce


def stage(ctx, table, row):
    details = row["details"]
    fields = row | {"details": t.encoded(details)}
    saved = ctx.conn.scalar(dialect.insert_on_conflict_do_nothing(ctx, table, index_elements=["company_id", "shop_id"])
                            .values(id=new_id(), company_id=ctx.company_id, **fields).returning(table.c.id))
    if saved is not None:
        return 1
    prior = ctx.conn.execute(select(table.c.id, table.c.details, table.c.state, table.c.day, table.c.currency,
                                    table.c.shop_total).where(
        table.c.company_id == ctx.company_id, table.c.shop_id == row["shop_id"])).one()
    original = json.loads(prior.details)
    if original["host"] != details["host"]:
        raise Refusal("This shop ID already belongs to a different shop in these books.")
    changed = (original, prior.day, prior.currency, prior.shop_total) != (
        details, row["day"], row["currency"], row["shop_total"])
    if table is t.order and prior.state in ("held", "staged") and changed:
        # A shop can confirm payment, edit or cancel an order after it was fetched. Keep its
        # identity and any decision to close it, and bind the new figures to its next card.
        ctx.conn.execute(t.order.update().where(t.order.c.id == prior.id, t.order.c.state.in_(("held", "staged")),
                                               t.order.c.details == prior.details).values(
            day=row["day"], currency=row["currency"], shop_total=row["shop_total"], details=fields["details"],
            books_total=None, state="staged", reason=None, message=None))
    return 0


def run(ctx, inp):
    settings = ctx.conn.execute(select(t.setting).where(t.setting.c.company_id == ctx.company_id)).mappings().first()
    if settings is None:
        return Result("Set up the shop to fetch orders.", {"staged": 0})
    host = ctx.conn.scalar(select(m.plugin_install.c.person_host).where(
        m.plugin_install.c.name == "shop_link", m.plugin_install.c.status == "installed"))
    if not host or host != settings["host"]:
        return Result("Set up the shop for the host on its switch-on card.", {"staged": 0})
    day = ctx.today
    tick = outside_runs.current() is not None and outside_runs.current().kind == "tick"
    day_row = (t.fetch_day.c.company_id == ctx.company_id) & (t.fetch_day.c.day == day)
    with dialect.independent_transaction(ctx.conn) as conn:
        # The daily row serializes the allowance, including failed requests.
        fresh = conn.execute(dialect.insert_on_conflict_do_nothing(
            ctx, t.fetch_day, index_elements=["company_id", "day"]
        ).values(id=new_id(), company_id=ctx.company_id, day=day, requests=1).returning(t.fetch_day.c.id)).scalar()
        if fresh is None:
            if tick:
                return Result("The shop was already fetched today.", {"staged": 0})
            spent = conn.execute(t.fetch_day.update().where(day_row, t.fetch_day.c.requests < 4)
                                 .values(requests=t.fetch_day.c.requests + 1)).rowcount
            if not spent:
                raise Refusal(f"The shop can be fetched again at 00:00 on {day + timedelta(days=1)}.",
                              "shop_fetch_budget_exceeded")
    # Lock the cursor on the staging transaction. A concurrent fetch starts where the last one finished.
    ctx.conn.execute(ledger.for_update(ctx, select(t.fetch_day.c.id).where(day_row))).one()
    stored = ctx.conn.scalar(select(t.fetch_day.c.position).where(
        t.fetch_day.c.company_id == ctx.company_id, t.fetch_day.c.position.is_not(None)
    ).order_by(t.fetch_day.c.day.desc()).limit(1))
    position = json.loads(stored) if stored else {}
    first = settings["first_order_date"].isoformat()
    if position.get("host") != host:
        position = {"host": host, "first": first}
    elif position.get("first") != first:
        # A new first date starts the orders again. Refunds already listed are not listed a second time.
        position = {"host": host, "first": first, "refunds": position.get("refunds", [])}
    pending = position.get("refunds", [])
    gone = ""
    if pending:
        row = woocommerce.refund(ctx, host, pending[0])
        if row is None:
            staged = 0
            gone = f" Refund {pending[0]['id']} of order {pending[0]['order_id']} is no longer at the shop."
        else:
            staged = stage(ctx, t.refund, row)
        position["refunds"] = pending[1:]
    else:
        staged = fetch_page(ctx, settings, host, position)
    ctx.conn.execute(t.fetch_day.update().where(day_row).values(position=t.encoded(position)))
    return Result(f"Fetched {staged} new shop rows.{gone}", {"staged": staged})


def fetch_page(ctx, settings, host, position):
    # The first order date is a day in the books' time zone; the shop is asked in GMT.
    zone = woocommerce.books_zone(ctx)
    first = datetime.combine(settings["first_order_date"], time.min,
                             tzinfo=ZoneInfo(zone) if zone else timezone.utc)
    before_first = first.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    start = position.get("since", before_first.isoformat())
    finish = position.get("until") or now().astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    params = {"modified_after": start, "modified_before": finish, "after": before_first.isoformat(),
              "dates_are_gmt": "true", "orderby": "modified", "order": "asc", "per_page": 100,
              "_fields": "id,status,currency,date_created_gmt,date_modified_gmt,date_paid_gmt,total,discount_total,line_items,"
                         "shipping_lines,tax_lines,coupon_lines,refunds"}
    excluded = position.get("seen", {})
    if excluded:
        params["exclude"] = ",".join(excluded)
    rows, refunds, modified = woocommerce.orders(ctx, host, params)
    staged = sum(stage(ctx, t.order, row) for row in rows)
    existing = ctx.conn.execute(select(t.refund.c.shop_id, t.refund.c.details).where(
        t.refund.c.company_id == ctx.company_id, t.refund.c.shop_id.in_([refund["id"] for refund in refunds])))
    have = {row.shop_id for row in existing if json.loads(row.details).get("host") == host}
    # Read the first page of the remaining window. An earlier order edited between
    # requests cannot shift an unread order to a previous page. Keep the boundary
    # second and its IDs because the shop timestamps are only precise to seconds.
    if len(modified) == 100:
        lower = max(stamp for stamp, _ in modified) - timedelta(seconds=1)
        since = lower.isoformat()
        seen = {key: stamp for key, stamp in excluded.items() if stamp >= since}
        seen.update({key: stamp.isoformat() for stamp, key in modified if stamp >= lower})
        position.update(since=since, until=finish, seen=seen)
    else:
        position.update(since=(datetime.fromisoformat(finish) - timedelta(seconds=1)).isoformat(), until=None, seen={})
    position["refunds"] = [r for r in refunds if r["id"] not in have]
    return staged


FETCH = Contract("fetch_shop_orders", "shop_link", "read", "Fetch orders from the shop for review.", Input, run=run)
