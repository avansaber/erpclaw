"""The shared daily due-work run.

At the hour the owner sets (company time zone, ``ERPCLAW_BOOKS_DUE_HOUR``),
the books server calls every registered due-work read service -- today
``sales.due_work`` (recurring runs and payment reminders,
under the one service name they share) -- and, when there is due work,
puts one line on the owner's waiting page and hands one line to the
owner's chat. The run makes no card and writes nothing to the books: due
work is computed, never stored, so a skipped day loses nothing.

``prepare`` is the books-server action behind the waiting page's fixed
"Prepare" button (and, later, a card in the chat): it makes the batch
cards through the door, as the model would, one card for each kind with
due work. The page only calls it; no due-work logic lives in the page.

Shapes: the batch action names
(``make_due_invoices``, ``send_due_reminders``). No new name for the model.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from erpclaw_core import db, door, plugins
from erpclaw_core.common import Refusal, company_ctx, company_now, company_today
from erpclaw_core.plugins import REGISTRY

log = logging.getLogger(__name__)

#: The short service name every due-work read service shares. The registry
#: holds each as "<plugin>.due_work".
SERVICE_NAME = "due_work"

#: The batch actions "Prepare" makes a card of, in line order: recurring
#: invoices first, payment reminders second.
BATCH_ACTIONS = ("make_due_invoices", "send_due_reminders")

#: The read that gates each batch action: only a kind with due work gets a
#: card. A read that answers nothing (or nothing due) skips its action
#: silently; the line did not name it either.
DUE_READS = {"make_due_invoices": "list_due_invoices",
             "send_due_reminders": "list_due_reminders"}

#: The chat line ends where the page line ends, plus one sentence.
CHAT_SUFFIX = " Open them to prepare the card."

#: Namespace for the stable conversation of one Prepare press: one UUID per
#: (person, day, batch action), so pressing Prepare again remakes that
#: kind's card instead of piling up identical cards.
CONVERSATION_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "erpclaw:daily-due-work")


def due_work_services() -> list[tuple[str, object]]:
    """Every registered due-work read service, in name order.

    ``[(full name, service)]`` for each ``<plugin>.due_work`` whose effect
    is ``read``. A service registered with another effect is not the
    timer's read and is left out.
    """
    found = [(name, REGISTRY.services[name]) for name in sorted(REGISTRY.services)
             if name.partition(".")[2] == SERVICE_NAME]
    return [(name, svc) for name, svc in found if svc.effect == "read"]


def company_zone(engine) -> str | None:
    """The company's time zone name, or None when no company is set up."""
    try:
        with db.read_only(engine) as conn:
            ctx = company_ctx(conn)
    except Refusal:
        return None
    return ctx.extra.get("time_zone")


def company_day(engine, zone: str | None = None) -> date:
    """Today in the company time zone (``ERPCLAW_TODAY`` wins in tests)."""
    if zone is None:
        zone = company_zone(engine)
    return company_today(zone)


def company_moment(engine, zone: str | None = None) -> datetime:
    """Now in the company time zone (midnight of ``ERPCLAW_TODAY`` in tests)."""
    if zone is None:
        zone = company_zone(engine)
    return company_now(zone)


def past_hour(engine, settings, *, now: datetime | None = None) -> bool:
    """Whether the set hour has come in the company time zone.

    With no company there is no hour and no line. ``now`` is for tests.
    """
    zone = company_zone(engine)
    if zone is None and now is None:
        return False
    moment = now if now is not None else company_now(zone)
    return moment.hour >= settings.due_hour


def collect(engine, as_of: date | None = None) -> dict:
    """Call every registered due-work read service for a date.

    ``{"total": <int>, "services": [{"service", "count", "summary"}]}`` in
    name order. Each service runs on a read-only connection with the
    company's context, through its own registered input and output models,
    so the server never imports a plugin. A service whose plugin is off in
    these books is skipped. A read service writes nothing and makes no
    card; only the approval-free read runs here.
    """
    with db.read_only(engine) as conn:
        ctx = company_ctx(conn)
        day = as_of or ctx.today
        parts = []
        for full, svc in due_work_services():
            try:
                plugins.ensure_enabled(conn, full.partition(".")[0])
            except Refusal:
                continue
            inp = svc.input_model.model_validate({"date": day})
            out = svc.output_model.model_validate(svc.fn(ctx, inp))
            parts.append({"service": full, "count": out.count,
                          "summary": out.summary})
    return {"total": sum(part["count"] for part in parts), "services": parts}


def today_sentence(summary: str) -> str:
    """A service summary reworded for today: "... are due." today."""
    text = (summary or "").strip()
    if text.endswith("."):
        text = text[:-1]
    return f"{text} today."


def page_line(collected: dict) -> str | None:
    """The one line for the owner's page, or None when nothing is due."""
    parts = [today_sentence(item["summary"]) for item in collected["services"]
             if item["count"] > 0 and (item["summary"] or "").strip()]
    if not parts:
        return None
    return " ".join(parts)


def chat_line(collected: dict) -> str | None:
    """The one line for the owner's chat, or None when nothing is due."""
    line = page_line(collected)
    if line is None:
        return None
    return f"{line}{CHAT_SUFFIX}"


def waiting_url(settings) -> str:
    """The waiting page address behind the Prepare button's chat line."""
    return f"{settings.public_url}/waiting"


def current_page_line(engine, settings) -> str | None:
    """The due-work line for the waiting page right now, or None.

    The page calls this one function on each load: past the set hour it
    computes the line live from the due-work services; before the hour, or
    with nothing due, or on any failure, there is no line. Due work is
    computed, never stored, so a skipped day and a restarted server lose
    nothing, and the page never breaks on due work.
    """
    try:
        if not past_hour(engine, settings):
            return None
        return page_line(collect(engine))
    except Exception:
        log.exception("the due-work line could not be computed")
        return None


def conversation_for(base: str, action: str) -> str:
    """The stable conversation id for one Prepare press and batch action."""
    return str(uuid.uuid5(CONVERSATION_NAMESPACE, f"{base}:{action}"))


def prepare_base(engine, person: dict) -> str:
    """The conversation base for this person's Prepare today."""
    return f"due-work:{person['id']}:{company_day(engine).isoformat()}"


def prepare(engine, person: dict, *, conversation_id: str | None = None) -> dict:
    """Make the batch cards for today's due work, through the door.

    One door card for each batch action with due work, as the model would
    make it: first the ``list_due_*`` read, then the batch write with the
    fields the owner gave (none here), each kind in its own conversation
    so the two cards wait side by side. ``{action: door result}`` in
    ``BATCH_ACTIONS`` order: a card when the kind is due, the door's
    refusal when the kind went away (or needs setup) between the read and
    the card. A kind with nothing due is left out silently.
    """
    results: dict = {}
    for action in BATCH_ACTIONS:
        read = door.act(engine, DUE_READS[action], {}, person)
        if read.get("kind") != "read":
            results[action] = read
            continue
        try:
            due = int((read.get("data") or {}).get("count") or 0)
        except (TypeError, ValueError):
            due = 0
        if due <= 0:
            continue
        conv = conversation_for(conversation_id, action) if conversation_id else None
        results[action] = door.act(engine, action, {}, person, conv)
    return results


@dataclass
class DueWorkState:
    """What the daily timer remembers: the last chat line it sent, per day.

    The page needs none of it (it computes its line live); the timer uses
    it to send the chat line once a day and to keep the last sent line
    where a later surface can read it.
    """

    lock: threading.Lock = field(default_factory=threading.Lock)
    notified_date: date | None = None
    last_chat: dict | None = None


async def log_chat_sender(message: str, url: str) -> None:
    """The shipped chat sender: the chat line to the server log.

    The line carries counts only, never names or amounts, so it is safe
    to log. A surface that can reach the owner's live chat (a session tap
    in the tool server, or the browser chat) sends ``last_chat`` instead.
    """
    log.info("due work for the owner's chat: %s (%s)", message, url)


async def run_tick(engine, settings, state: DueWorkState, *,
                   notify=None, today: date | None = None) -> dict | None:
    """Run the daily tick: compute due work, record and send the chat line.

    ``{"date", "line", "chat", "total", "url"}`` when work is due today,
    else None. The chat line goes to ``notify`` (an async
    ``(message, url)`` callable) at most once a day; whatever the sender
    is, the tick makes no card and writes nothing to the books. The
    database reads run in a worker thread, never on the event loop.
    """
    if today is not None:
        day = today
    else:
        day = await asyncio.to_thread(company_day, engine)
    try:
        collected = await asyncio.to_thread(collect, engine, day)
    except Refusal as exc:
        if exc.code == "no_company":
            return None
        raise
    line, chat = page_line(collected), chat_line(collected)
    if line is None or chat is None:
        return None
    notice = {"date": day.isoformat(), "line": line, "chat": chat,
              "total": collected["total"], "url": waiting_url(settings)}
    if notify is not None:
        with state.lock:
            already = state.notified_date == day
        if not already:
            await notify(chat, notice["url"])
            with state.lock:
                state.notified_date = day
                state.last_chat = dict(notice)
    return notice


def seconds_until_due(now: datetime, due_hour: int) -> float:
    """Seconds from ``now`` to the next run at ``due_hour`` (company time)."""
    run_at = now.replace(hour=due_hour, minute=0, second=0, microsecond=0)
    if run_at < now:
        run_at += timedelta(days=1)
    return max(0.0, (run_at - now).total_seconds())


async def run_daily_loop(engine, settings, state: DueWorkState, *,
                         notify=None, sleep=None, now_fn=None,
                         once: bool = False) -> None:
    """Sleep until each set hour, then run the tick. One loop per server.

    A failed tick is logged and the loop goes on with the next day; the
    waiting page computes its own line live, so it never depends on this
    loop. ``sleep``, ``now_fn`` and ``once`` are the tests' seams.
    """
    do_sleep = sleep if sleep is not None else asyncio.sleep
    moment = now_fn if now_fn is not None else lambda: company_moment(engine)
    while True:
        await do_sleep(seconds_until_due(moment(), settings.due_hour))
        try:
            await run_tick(engine, settings, state, notify=notify)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the daily due-work tick failed")
        if once:
            return
