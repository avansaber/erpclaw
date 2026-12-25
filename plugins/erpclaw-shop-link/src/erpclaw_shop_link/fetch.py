"""Spend a fetch before the request and stage each shop order only once."""
import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from erpclaw_core import dialect, ledger, models as m, outside_runs
from erpclaw_core.common import Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.money import quantize

from . import tables as t, woocommerce

log = logging.getLogger(__name__)

DAILY_FETCHES = 4  # the fetches a person may start in one day
# The reason kept on a refund the owner closed before it was read. Its amount is not known.
CLOSED_UNREAD = "shop_refund_unread"
# The reason kept on an order held because a refund of it was not read.
HELD_FOR_REFUND = "shop_refund_unread"
# The reason kept on an order held because it was not read.
ORDER_UNREAD = "shop_order_unread"
# Said on a retry, where the run goes on and so must not say that the shop took the sign-in.
SIGN_IN_REFUSED = "The shop refused the sign-in. Check the shop's key in the ERPClaw app's settings."
RIGHTS_REFUSED = ("The shop did not allow the key to read it. Check in the shop that the key's user has the right to "
                  "read orders and refunds.")
# What the owner is told about something unread whose last retry the shop refused to the key.
REFUSED_AT_RETRY = {
    401: "At the last try the shop refused the sign-in. Check the shop's key in the ERPClaw app's settings.",
    403: "At the last try the shop did not allow the key to read it. Check the key's rights in the shop.",
}
# The refusals that the daily run counts and tells: the shop's, and a key that is not set.
SHOP_REFUSALS = ("no_key", "key_refused", "rate_limited", "provider_refused", "provider_answer_bad",
                 "outside_unavailable")
# What the owner is told when the shop refuses the daily read: what the shop does, and what to do.
FAILURES = {
    "no_key": ("has had no key to be asked with", "Add the shop's key in the ERPClaw app's settings"),
    "sign_in": ("has refused the sign-in", "Check the shop's key in the ERPClaw app's settings"),
    "forbidden": ("has not allowed the key to read", "Check the key's rights in the shop"),
    "limited": ("has limited the calls", "Ask the shop's host about its limit on calls"),
    "unreachable": ("has not answered", "Check that the shop is up"),
    "unusable": ("has given no usable answer", "Check the shop and its address"),
}
# A failure of the key is told at once. Anything else is told after this many daily runs in a row.
AT_ONCE, TOLD_AFTER = ("no_key", "sign_in", "forbidden"), 3
# The daily run leaves an unread refund a week, and some days between any two retries.
RETRY_AFTER, RETRY_GAP = timedelta(days=7), timedelta(days=3)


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
    was_unread = table is t.order and "unread" in original
    if was_unread and prior.state not in ("held", "staged"):
        # What was posted or closed stays as it was kept; the order is only no longer unread.
        drop_unread(ctx, prior.id, original)
        return 0
    changed = (original, prior.day, prior.currency, prior.shop_total) != (
        details, row["day"], row["currency"], row["shop_total"])
    if table is t.order and prior.state in ("held", "staged") and changed:
        # A shop can confirm payment, edit or cancel an order after it was fetched. Keep its
        # identity and any decision to close it, and bind the new figures to its next card.
        ctx.conn.execute(t.order.update().where(t.order.c.id == prior.id, t.order.c.state.in_(("held", "staged")),
                                               t.order.c.details == prior.details).values(
            day=row["day"], currency=row["currency"], shop_total=row["shop_total"], details=fields["details"],
            books_total=None, state="staged", reason=None, message=None))
    # An order that had no figures yet is new to the owner now.
    return int(was_unread and "items" not in original)


def drop_unread(ctx, row_id, details):
    kept = {key: value for key, value in details.items() if key != "unread"}
    ctx.conn.execute(t.order.update().where(t.order.c.id == row_id).values(details=t.encoded(kept)))


def lock_orders(ctx, ids=()):
    """Lock every order row that a fetch, or the closing of an unread refund, may change: those still open and
    those of these shop numbers. Take it before any of them is judged, so that what an approval posted or closed
    meanwhile is read as it is now. The rows are locked by id, as an approval locks the rows its card read, so
    the two cannot each hold a row that the other waits for."""
    ctx.conn.execute(ledger.for_update(ctx, select(t.order.c.id).where(
        t.order.c.company_id == ctx.company_id,
        t.order.c.state.in_(("staged", "held")) | t.order.c.shop_id.in_(ids)
    ).order_by(t.order.c.id))).all()


def order_row(ctx, order_id):
    return ctx.conn.execute(select(t.order.c.id, t.order.c.details, t.order.c.state).where(
        t.order.c.company_id == ctx.company_id, t.order.c.shop_id == order_id)).first()


def order_hold(order_id, why):
    """Why an order that was not read does not post."""
    if why == "gone":
        return (f"The shop no longer has order {order_id}, so it is not posted. If its money came in, record it and "
                "any refunds of it by hand, then close this row.")
    return (f"Order {order_id} could not be read from the shop, so it is not posted. Fetch from the shop again, or "
            "record it and any refunds of it by hand and close it by its number (close_shop_row, kind order).")


def set_aside_order(ctx, host, order_id, why):
    """Keep on the order's row that it was not read, so it does not post. An order never read gets a row with no
    figures. False when the owner has closed it: there is nothing more to tell."""
    prior = order_row(ctx, order_id)
    held = {"state": "held", "reason": ORDER_UNREAD, "message": order_hold(order_id, why)}
    if prior is None:
        ctx.conn.execute(t.order.insert().values(
            id=new_id(), company_id=ctx.company_id, shop_id=order_id, day=ctx.today, currency=ctx.currency,
            shop_total=quantize(Decimal(0), ctx.currency), details=t.encoded({"host": host, "unread": why}), **held))
        return True
    details = json.loads(prior.details)
    if details["host"] != host:
        raise Refusal("This shop ID already belongs to a different shop in these books.")
    if prior.state == "closed":
        return False
    noted = t.encoded(details | {"unread": why})
    if prior.state == "posted":
        ctx.conn.execute(t.order.update().where(t.order.c.id == prior.id).values(details=noted))
    else:
        # The books total was worked out from figures that the shop may have changed since.
        ctx.conn.execute(t.order.update().where(t.order.c.id == prior.id).values(
            details=noted, books_total=None, state=held["state"], reason=held["reason"], message=held["message"]))
    return True


def gone_order(ctx, host, order_id):
    """The shop no longer has an unread order. One not posted stays held, so that its money is not forgotten."""
    prior = order_row(ctx, order_id)
    if prior is not None and prior.state == "posted":
        drop_unread(ctx, prior.id, json.loads(prior.details))
    else:
        set_aside_order(ctx, host, order_id, "gone")


def latest_position(ctx):
    """Where the last fetch got to, with the refunds still to read."""
    stored = ctx.conn.scalar(select(t.fetch_day.c.position).where(
        t.fetch_day.c.company_id == ctx.company_id, t.fetch_day.c.position.is_not(None)
    ).order_by(t.fetch_day.c.day.desc()).limit(1))
    return json.loads(stored) if stored else {}


def rows_held(ctx, host, ids):
    """Which of these refunds of the shop have a row: read, or closed by the owner before that."""
    found = ctx.conn.execute(select(t.refund.c.shop_id, t.refund.c.details).where(
        t.refund.c.company_id == ctx.company_id, t.refund.c.shop_id.in_(ids)))
    return {row.shop_id for row in found if json.loads(row.details).get("host") == host}


def unread_marks(ctx, host, ids):
    """The state of each of these orders of the shop whose row says that it was not read."""
    found = ctx.conn.execute(select(t.order.c.shop_id, t.order.c.state, t.order.c.details).where(
        t.order.c.company_id == ctx.company_id, t.order.c.shop_id.in_(ids)))
    marks = {}
    for row in found:
        details = json.loads(row.details)
        if details.get("host") == host and "unread" in details:
            marks[row.shop_id] = row.state
    return marks


def still_waiting(ctx, host, listed):
    """What of the list is still to read: refunds with no row, and orders whose row still says unread."""
    have = rows_held(ctx, host, [entry["id"] for entry in listed if not entry.get("order")])
    marked = unread_marks(ctx, host, [entry["id"] for entry in listed if entry.get("order")])
    return [entry for entry in listed
            if (entry["id"] in marked if entry.get("order") else entry["id"] not in have)]


def waiting_reads(ctx):
    """The listed refunds and unread orders of the set up shop, those tried in the order of their last try."""
    host = ctx.conn.scalar(select(t.setting.c.host).where(t.setting.c.company_id == ctx.company_id))
    position = latest_position(ctx)
    if position.get("host") != host:
        return []
    return still_waiting(ctx, host, position.get("refunds", []))


def waiting_refunds(ctx):
    return [entry for entry in waiting_reads(ctx) if not entry.get("order")]


def unread_refunds(ctx):
    """The refunds that a fetch could not read, the last one tried at the end."""
    return [refund for refund in waiting_refunds(ctx) if "failed" in refund]


def unread_orders(ctx):
    return [entry for entry in waiting_reads(ctx) if entry.get("order")]


def close_unread(ctx, refund):
    """Keep a closed row for a refund the owner recorded by hand before it was read, so it is never asked for
    or staged, and say again what holds the orders held for a refund."""
    host = ctx.conn.scalar(select(t.setting.c.host).where(t.setting.c.company_id == ctx.company_id))
    day = date.fromisoformat(refund["failed"]) if "failed" in refund else ctx.today
    saved = ctx.conn.scalar(dialect.insert_on_conflict_do_nothing(
        ctx, t.refund, index_elements=["company_id", "shop_id"]
    ).values(id=new_id(), company_id=ctx.company_id, shop_id=refund["id"], day=day,
             currency=refund["currency"], shop_total=quantize(Decimal(0), refund["currency"]),
             details=t.encoded({"host": host, "order_id": refund["order_id"]}), state="closed",
             reason=CLOSED_UNREAD, message="Closed by hand before it was read from the shop."
             ).returning(t.refund.c.id))
    if saved is None:
        return False
    lock_orders(ctx)
    review_held_orders(ctx, host)
    return True


def closed_unread(ctx, host, order_id):
    """The ID of a refund of this order that was closed before it was read, or None."""
    found = ctx.conn.execute(select(t.refund.c.shop_id, t.refund.c.details).where(
        t.refund.c.company_id == ctx.company_id, t.refund.c.reason == CLOSED_UNREAD))
    for row in found:
        details = json.loads(row.details)
        if (details["host"], details["order_id"]) == (host, order_id):
            return row.shop_id
    return None


def refund_hold(ctx, host, order_id):
    """Why this order must not post for want of a refund, or None."""
    waiting = [refund for refund in waiting_refunds(ctx) if refund["order_id"] == order_id]
    untried = next((refund for refund in waiting if "failed" not in refund), None)
    if untried:
        number = untried["id"]
        return (f"Refund {number} of this order is not read yet. Fetch from the shop again first. If the shop does "
                "not answer for it, record the order and the refund by hand, close this row and close refund "
                f"{number} by its number (close_shop_row, kind refund).")
    if waiting:
        number = waiting[0]["id"]
        return (f"Refund {number} of this order has not been read, so the order is not posted. Fetch from "
                f"the shop again, or record both by hand, close this row and close refund {number} by its "
                "number (close_shop_row, kind refund).")
    number = closed_unread(ctx, host, order_id)
    if number:
        return (f"Refund {number} of this order was closed by hand before it was read, so the order is not "
                "posted. Record this order by hand and close this row.")
    return None


def review_held_orders(ctx, host):
    """Put an order held for a refund back to waiting once no refund holds it, or keep what holds it now."""
    held = ctx.conn.execute(select(t.order.c.id, t.order.c.shop_id, t.order.c.details, t.order.c.message).where(
        t.order.c.company_id == ctx.company_id, t.order.c.state == "held",
        t.order.c.reason == HELD_FOR_REFUND)).all()
    for row in held:
        if json.loads(row.details).get("host") != host:
            continue
        message = refund_hold(ctx, host, row.shop_id)
        if message == row.message:
            continue
        still_held = t.order.update().where(t.order.c.id == row.id, t.order.c.state == "held")
        ctx.conn.execute(still_held.values(message=message) if message else
                         still_held.values(state="staged", reason=None, message=None))


def unread_line(refund):
    return (f"On {refund['failed']} {woocommerce.UNREAD[refund['why']]} for refund {refund['id']} "
            f"of order {refund['order_id']}, which is still unread.")


def unread_notice(unread):
    """What the owner is told: the last refusal, how many other refunds are unread, and what to do."""
    if not unread:
        return ""
    last, others = unread[-1], len(unread) - 1
    more = "" if not others else (" 1 more refund is unread." if others == 1 else f" {others} more refunds are unread.")
    step = REFUSED_AT_RETRY.get(last.get("denied")) or (
        f"If you record refund {last['id']} by hand, close it with close_shop_row, kind refund.")
    return f"{unread_line(last)}{more} {step}"


def unread_orders_notice(ctx, unread):
    """As `unread_notice`, for orders. One already posted is not to be recorded again, and the words say so."""
    if not unread:
        return ""
    last, others = unread[-1], len(unread) - 1
    more = "" if not others else (" 1 more order is unread." if others == 1 else f" {others} more orders are unread.")
    host = ctx.conn.scalar(select(t.setting.c.host).where(t.setting.c.company_id == ctx.company_id))
    if unread_marks(ctx, host, [last["id"]]).get(last["id"]) == "posted":
        about = " It is already posted in these books; only its last change was not read."
        step = "Closing it with close_shop_row, kind order, stops the asking. What was posted stays."
    else:
        about = ""
        step = (f"If you record order {last['id']} and any refunds of it by hand, close it with close_shop_row, "
                "kind order.")
    step = REFUSED_AT_RETRY.get(last.get("denied")) or step
    return (f"On {last['failed']} {woocommerce.UNREAD[last['why']]} for order {last['id']}, which is still unread."
            f"{about}{more} {step}")


def counted_failure(failure, exc, day):
    """The record of the daily runs in a row that the shop refused, with this one."""
    status = getattr(exc, "http_status", 0)
    if exc.code == "no_key":
        kind = "no_key"
    elif status == 401 or exc.code == "key_refused":
        kind = "sign_in"
    elif status == 403:
        kind = "forbidden"
    elif exc.code == "rate_limited":
        kind = "limited"
    elif exc.code == "outside_unavailable" and not 200 <= status <= 299:
        kind = "unreachable"
    else:
        kind = "unusable"
    # With a key set after there was none, the count starts again.
    if failure is None or (failure["kind"] == "no_key" and kind != "no_key"):
        return {"since": day, "runs": 1, "kind": kind}
    runs = failure["runs"] + 1
    if kind in AT_ONCE:
        return {"since": failure["since"] if failure["kind"] == kind else day, "runs": runs, "kind": kind}
    # A shop that refused the key and then does not answer has still refused it.
    return failure | {"runs": runs, "kind": failure["kind"] if failure["kind"] in AT_ONCE else kind}


def failure_notice(ctx):
    """What the owner is told while the shop refuses the daily read: which shop, since when and what to do."""
    host = ctx.conn.scalar(select(t.setting.c.host).where(t.setting.c.company_id == ctx.company_id))
    position = latest_position(ctx)
    failure = position.get("failure")
    if position.get("host") != host or not failure:
        return ""
    if failure["kind"] not in AT_ONCE and failure["runs"] < TOLD_AFTER:
        return ""
    said, step = FAILURES[failure["kind"]]
    return f"The shop {host} {said} since {failure['since']}, so nothing is read from it. {step}, then run fetch_shop_orders."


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
            spent = conn.execute(t.fetch_day.update().where(day_row, t.fetch_day.c.requests < DAILY_FETCHES)
                                 .values(requests=t.fetch_day.c.requests + 1)).rowcount
            if not spent:
                raise Refusal(f"The shop can be fetched again at 00:00 on {day + timedelta(days=1)}.",
                              "shop_fetch_budget_exceeded")
    # Lock the cursor on the staging transaction. A concurrent fetch starts where the last one finished.
    ctx.conn.execute(ledger.for_update(ctx, select(t.fetch_day.c.id).where(day_row))).one()
    position = latest_position(ctx)
    first = settings["first_order_date"].isoformat()
    if position.get("host") != host:
        position = {"host": host, "first": first}
    elif position.get("first") != first:
        # A new first date starts the orders again. Refunds already listed are not listed a second time.
        kept = {key: position[key] for key in ("refunds", "retried", "failure") if key in position}
        position = {"host": host, "first": first, **kept}
    pending = position["refunds"] = still_waiting(ctx, host, position.get("refunds", []))
    # Refunds not tried yet are read first. An unread one waits until no page of orders is left over.
    source = next((entry for entry in pending if "failed" not in entry), None)
    if source is None and position.get("until") is None and retry_due(position, pending, day, tick):
        source = pending[0]
    try:
        if source is None:
            staged, note = fetch_page(ctx, settings, host, position)
            answered = True
            # An order that this page gave readably is no longer on the list.
            position["refunds"] = still_waiting(ctx, host, position["refunds"])
            position["retry"] = any("failed" in entry for entry in position["refunds"])
        else:
            staged, note, answered = read_listed(ctx, host, position, source, tick)
    except Refusal as exc:
        if not tick or exc.code not in SHOP_REFUSALS:
            raise
        return refused_daily_read(ctx, day_row, host, first, exc)
    if answered:
        position.pop("failure", None)
    ctx.conn.execute(t.fetch_day.update().where(day_row).values(position=t.encoded(position)))
    lock_orders(ctx)
    review_held_orders(ctx, host)
    return Result(f"Fetched {staged} new shop rows.{note}{waiting_words(ctx, day_row, position)}",
                  {"staged": staged})


def waiting_words(ctx, day_row, position):
    """What this fetch left: the refunds listed and not tried yet, and a page of orders that may be left (the shop
    says only that this page was full, never how many orders are behind it), then how many fetches are left today.
    Nothing when nothing waits."""
    refunds = sum(1 for entry in position["refunds"] if not entry.get("order") and "failed" not in entry)
    more = position.get("until") is not None
    if not refunds and not more:
        return ""
    parts = [f"{refunds} refund{'s' if refunds != 1 else ''} {'wait' if refunds != 1 else 'waits'} to be read"] \
        if refunds else []
    if more:
        parts.append("more orders may wait")
    said = ", and ".join(parts)
    left = max(0, DAILY_FETCHES - (ctx.conn.scalar(select(t.fetch_day.c.requests).where(day_row)) or 0))
    if left == 0:
        return (f" {said[0].upper() + said[1:]}. "
                f"The shop can be fetched again at 00:00 on {ctx.today + timedelta(days=1)}.")
    fetches = "1 fetch is" if left == 1 else f"{left} fetches are"
    return f" {said[0].upper() + said[1:]}. Fetch again to read; {fetches} left today."


def count_refusal(ctx, position, exc):
    """Nobody sees the daily run refuse, so the refusal is counted on the position, for the daily line to tell."""
    log.warning("due-work poll shop_link failed (%s)", exc.code)
    position["failure"] = counted_failure(position.get("failure"), exc, ctx.today.isoformat())


def refused_daily_read(ctx, day_row, host, first, exc):
    """End a daily read that was refused: it is counted on the position, which otherwise stays as it was."""
    position = latest_position(ctx)
    if position.get("host") != host:
        position = {"host": host, "first": first}
    count_refusal(ctx, position, exc)
    ctx.conn.execute(t.fetch_day.update().where(day_row).values(position=t.encoded(position)))
    return Result(f"The shop was not read. {exc.message}", {"staged": 0})


def retry_due(position, unread, day, tick):
    """Whether this read asks again for the unread refund tried longest ago."""
    if not unread:
        return False
    if tick:
        return (unread[0]["failed"] <= (day - RETRY_AFTER).isoformat()
                and position.get("retried", "") <= (day - RETRY_GAP).isoformat())
    # The owner asked: unread refunds take turns with the pages of orders.
    return position.get("retry", False)


def add_refunds(ctx, host, position, refunds):
    """List the refunds that have no row and are not listed yet."""
    waiting = position.get("refunds", [])
    listed = {entry["id"] for entry in waiting if not entry.get("order")}
    have = rows_held(ctx, host, [refund["id"] for refund in refunds])
    position["refunds"] = waiting + [r for r in refunds if r["id"] not in have and r["id"] not in listed]


def read_listed(ctx, host, position, source, tick):
    """Read one listed refund or unread order, or set it aside at the end of the list with the reason. Returns
    the new rows, what to say and whether the shop gave an answer for it."""
    if "failed" in source:
        position.update(retry=False, retried=ctx.today.isoformat())
    is_order = bool(source.get("order"))
    others = [entry for entry in position["refunds"]
              if (entry["id"], bool(entry.get("order"))) != (source["id"], is_order)]
    position["refunds"] = others
    name = f"Order {source['id']}" if is_order else f"Refund {source['id']} of order {source['order_id']}"
    try:
        found = woocommerce.order(ctx, host, source["id"]) if is_order else woocommerce.refund(ctx, host, source)
    except woocommerce.Unread as exc:
        unread = {key: value for key, value in source.items() if key != "denied"}
        unread |= {"failed": ctx.today.isoformat(), "why": exc.why}
        others.append(unread)
        if exc.answered and position.get("failure", {}).get("kind") in AT_ONCE:
            del position["failure"]  # the shop took the key
        said = unread_orders_notice(ctx, [unread]) if is_order else unread_notice([unread])
        return 0, f" {said}", False
    except Refusal as exc:
        # A refused run saves nothing, so the same retry would stay due and no read would ask for orders.
        # A retry therefore ends the run, and says why it was not read.
        if "failed" not in source:
            raise
        if tick and exc.code in SHOP_REFUSALS:
            count_refusal(ctx, position, exc)
        status = getattr(exc, "http_status", 0)
        kept = {key: value for key, value in source.items() if key != "denied"}
        others.append(kept | {"denied": status} if status in woocommerce.SIGN_IN else kept)
        why = {401: SIGN_IN_REFUSED, 403: RIGHTS_REFUSED}.get(status, exc.message)
        return 0, f" {name} was not read. {why}", False
    if is_order:
        lock_orders(ctx, [source["id"]])
    if found is None:
        if is_order:
            gone_order(ctx, host, source["id"])
        return 0, f" {name} is no longer at the shop.", True
    if not is_order:
        return stage(ctx, t.refund, found), "", True
    row, refunds = found
    staged = stage(ctx, t.order, row)
    add_refunds(ctx, host, position, refunds)
    return staged, "", True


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
              "_fields": woocommerce.ORDER_FIELDS}
    excluded = position.get("seen", {})
    if excluded:
        params["exclude"] = ",".join(excluded)
    rows, refunds, modified, unread = woocommerce.orders(ctx, host, params)
    lock_orders(ctx, [row["shop_id"] for row in rows] + unread)
    staged = sum(stage(ctx, t.order, row) for row in rows)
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
    add_refunds(ctx, host, position, refunds)
    queued = {entry["id"] for entry in position["refunds"] if entry.get("order")}
    aside = [{"order": True, "id": key, "failed": ctx.today.isoformat(), "why": "unreadable"}
             for key in dict.fromkeys(unread) if set_aside_order(ctx, host, key, "unreadable")]
    position["refunds"] += [entry for entry in aside if entry["id"] not in queued]
    return staged, f" {unread_orders_notice(ctx, aside)}" if aside else ""


FETCH = Contract("fetch_shop_orders", "shop_link", "read", "Fetch orders from the shop for review.", Input, run=run)
