"""The shared daily due-work run.

At the hour the owner sets (company time zone, ``ERPCLAW_BOOKS_DUE_HOUR``),
the books server runs every declared poll, then calls every declared
due-work read service -- today ``sales.due_work`` (recurring runs and
payment reminders, under the one service name they share) -- and, when
there is due work, puts one line on the owner's waiting page and hands
one line to the owner's chat. The run makes no card and writes nothing to
the books: due work is computed, never stored, so a skipped day loses
nothing. Each plugin declares its due-work kinds and their batch cards in
its manifest; a connector's poll stages its findings in its own state
tables first, so the line counts what the poll staged.

An unexpected error in one app's poll or read stops that app only: its
transaction is rolled back, the other apps run, and the line names the app
whose daily check failed. So does a statement the database refuses or
cancels, a deadlock, a serialization failure or a lock timeout; the app is
tried again the next day. The log gets the app and the kind of error, never
the error's words. A failure of the database itself leaves the run.

The waiting page's line and the outside apps' daily polls go through this
same run. There is no daily due-work mail: the shipped sender writes the
chat line to the server log, so no mail sender needs the same rule.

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
import sqlite3
import threading
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.exc import DatabaseError, DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from erpclaw_core import approval_scope, credentials, db, door, outside, outside_runs, plugins
from erpclaw_core.common import Refusal, company_ctx, company_now, company_today
from erpclaw_core.plugins import REGISTRY

log = logging.getLogger(__name__)

#: The code of a Prepare answer for a kind whose app failed unexpectedly.
APP_FAILED = "app_failed"

#: PostgreSQL error classes that are states of the whole server: connection
#: (08), out of resources (53), system error (58) and operator intervention
#: such as a shutdown (57P; a cancelled statement, 57014, is not one).
SERVER_STATES = ("08", "53", "58", "57P")

#: File books' result codes of one statement: it waited too long for a lock,
#: or it was cancelled.
STATEMENT_CODES = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_INTERRUPT)

#: The chat line ends where the page line ends, plus one sentence.
CHAT_SUFFIX = " Open them to prepare the card."

#: Namespace for the stable conversation of one Prepare press: one UUID per
#: (person, day, batch action), so pressing Prepare again remakes that
#: kind's card instead of piling up identical cards.
CONVERSATION_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "erpclaw:daily-due-work")


def due_work_services() -> list[tuple[str, object]]:
    """Every declared due-work read service, in name order.

    ``[(full name, service)]`` for each service the loaded plugins declare
    in their manifests. A declared service that is not registered as a read
    is not the timer's read and is left out.
    """
    found = []
    for plugin_name in sorted(REGISTRY.plugins):
        for decl in REGISTRY.plugins[plugin_name].manifest.due_work:
            full = f"{plugin_name}.{decl.service}"
            svc = REGISTRY.services.get(full)
            if svc is not None and svc.effect == "read":
                found.append((full, svc))
    return sorted(found, key=lambda item: item[0])


def _database_failure(exc: Exception, *, reading: bool) -> bool:
    """Whether the database itself failed, so it cannot be reached or used: the connection is gone, no
    connection is to be had, or the server is in a failed state. A statement the database refuses or cancels on
    a live connection (a missing table, a wrong value, a write in a read, a limit, a time or lock limit, a
    deadlock) is that app's error."""
    if isinstance(exc, PoolTimeout):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    if exc.connection_invalidated:
        return True
    state = getattr(exc.orig, "sqlstate", None)
    if state:
        return state.startswith(SERVER_STATES)
    failed_use = isinstance(exc, (OperationalError, InterfaceError)) or type(exc) is DatabaseError
    # File books raise one class for both kinds; the result code tells them apart.
    code = getattr(exc.orig, "sqlite_errorcode", None)
    if code is None:
        # The server gave no state: without a statement the failure is of the connection itself (it could not be
        # made, or ended at commit); with one, the driver refused that statement.
        return failed_use and exc.statement is None
    if code == sqlite3.SQLITE_ERROR or (reading and code == sqlite3.SQLITE_READONLY):
        return False
    return failed_use and code & 0xFF not in STATEMENT_CODES


def _log_app_error(what: str, app: str, exc: Exception) -> None:
    """One log line for an app's unexpected error: the app, the kind of error and the place in the code. The
    error's own words and values can come from the books, so they are not logged."""
    place = traceback.extract_tb(exc.__traceback__)[-1]
    log.error("%s of %s failed (%s at %s:%d)", what, app, type(exc).__name__, Path(place.filename).name,
              place.lineno)


def _the_app(name: str) -> str:
    """The app as the owner knows it: its title, followed by "app" unless the title ends in it."""
    plugin = REGISTRY.plugins.get(name)
    title = (plugin.title if plugin is not None else None) or name.replace("_", " ").capitalize()
    return title if title.casefold().split()[-1] == "app" else f"{title} app"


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
    """Call every declared due-work read service for a date.

    ``{"total": <int>, "services": [{"service", "count", "summary"}]}`` in
    name order. Each service runs on a read-only connection of its own with
    the company's context, through its own registered input and output
    models, so the server never imports a plugin, and with outside calls
    closed: a read that calls out is refused and left out of the line. A
    service whose plugin is off in these books is skipped. A read service
    writes nothing and makes no card; only the approval-free read runs here.
    One service that fails is left out, so the others' line stays. After an
    unexpected error the answer also names the app under ``"failed"``. A
    missing company or a failure of the database ends the run.
    """
    with credentials.checked_logs():
        with db.read_only(engine) as conn:
            ctx = company_ctx(conn)
            day = as_of or ctx.today
        parts, failed = [], []
        for full, svc in due_work_services():
            owner = full.partition(".")[0]
            with db.read_only(engine) as conn:
                try:
                    plugins.ensure_enabled(conn, owner)
                except Refusal:
                    continue
                ctx = company_ctx(conn)
                try:
                    with approval_scope._running_as(owner, company_id=ctx.company_id), outside_runs.closed():
                        inp = svc.input_model.model_validate({"date": day})
                        out = svc.output_model.model_validate(svc.fn(ctx, inp))
                        parts.append({"service": full, "count": out.count, "summary": out.summary})
                except Refusal as exc:
                    if exc.code == "no_company":
                        raise
                    log.warning("due-work read %s failed (%s)", full, exc.code)
                except Exception as exc:
                    if _database_failure(exc, reading=True):
                        raise
                    _log_app_error("due-work read", full, exc)
                    failed.append(owner)
    collected = {"total": sum(part["count"] for part in parts), "services": parts}
    return door.serialize_reply(_with_failed(collected, failed))


def _with_failed(collected: dict, apps) -> dict:
    """``collected`` with these apps added to its failed ones, each named once, in name order."""
    failed = sorted({*collected.get("failed", ()), *apps})
    return {**collected, "failed": failed} if failed else collected


def today_sentence(summary: str) -> str:
    """A service summary reworded for today: "... are due." today."""
    text = (summary or "").strip()
    if text.endswith("."):
        text = text[:-1]
    return f"{text} today."


def page_line(collected: dict) -> str | None:
    """The one line for the owner's page: what is due, then each app whose daily check failed, or None when
    there is neither."""
    parts = [today_sentence(item["summary"]) for item in collected["services"]
             if item["count"] > 0 and (item["summary"] or "").strip()]
    parts += [f"The daily check of the {_the_app(name)} failed and will be tried again the next day."
              for name in collected.get("failed", ())]
    if not parts:
        return None
    return door.serialize_reply(" ".join(parts))


def _something_due(collected: dict) -> bool:
    return any(item["count"] > 0 and (item["summary"] or "").strip() for item in collected["services"])


def chat_line(collected: dict) -> str | None:
    """The one line for the owner's chat, or None when there is no page line."""
    line = page_line(collected)
    if line is None:
        return None
    return door.serialize_reply(f"{line}{CHAT_SUFFIX}" if _something_due(collected) else line)


def waiting_url(settings) -> str:
    """The waiting page address behind the Prepare button's chat line."""
    return f"{settings.public_url}/waiting"


def current_notice(engine, settings, state: DueWorkState | None = None) -> tuple[str | None, bool]:
    """The due-work line for the waiting page right now, and whether anything is due to prepare.

    Past the set hour the line is computed live from the due-work services,
    with the apps whose poll failed in today's tick, as ``state`` holds
    them; before the hour, or on any failure to compute it, there is no
    line. Due work is computed, never stored, so a skipped day and a
    restarted server lose nothing, and the page never breaks on due work.
    """
    try:
        if not past_hour(engine, settings):
            return None, False
        collected = collect(engine)
        if state is not None:
            day = company_day(engine)
            with state.lock:
                polls = state.polls_failed if state.ran_on == day else ()
            collected = _with_failed(collected, polls)
        return page_line(collected), _something_due(collected)
    except Exception:
        log.exception("the due-work line could not be computed")
        return None, False


def current_page_line(engine, settings, state: DueWorkState | None = None) -> str | None:
    """The line of :func:`current_notice` alone."""
    return current_notice(engine, settings, state)[0]


def conversation_for(base: str, action: str) -> str:
    """The stable conversation id for one Prepare press and batch action."""
    return str(uuid.uuid5(CONVERSATION_NAMESPACE, f"{base}:{action}"))


def prepare_base(engine, person: dict) -> str:
    """The conversation base for this person's Prepare today."""
    return f"due-work:{person['id']}:{company_day(engine).isoformat()}"


def _declared_batches(full: str) -> list:
    """The batch cards one declared due-work service offers, in the order of its declaration."""
    plugin_name, _, service = full.partition(".")
    plugin = REGISTRY.plugins.get(plugin_name)
    if plugin is None:
        return []
    for decl in plugin.manifest.due_work:
        if decl.service == service:
            return list(decl.batches)
    return []


def prepare(engine, person: dict, *, conversation_id: str | None = None) -> dict:
    """Make the batch cards for today's due work, through the door.

    One door card for each declared batch action with due work, as the
    model would make it: first the gate read, then the batch write with the
    fields the owner gave (none here), each kind in its own conversation
    so the cards wait side by side. ``{action: door result}`` in service
    order, then in the order of each declaration: a card when the kind is
    due, the door's refusal when the kind went away (or needs setup)
    between the read and the card. A kind with nothing due, and a read-only
    kind with no batch, are left out silently. An unexpected error of one
    kind gives that kind a refusal that names its app, and the other kinds
    are still prepared; a failure of the database ends the call.
    """
    results: dict = {}
    for full, _svc in due_work_services():
        for batch in _declared_batches(full):
            try:
                result = _prepare_batch(engine, person, batch, conversation_id)
            except door.StartRefused:  # the books' own refusal to run, not one app's error
                raise
            except Exception as exc:
                if _database_failure(exc, reading=False):
                    raise
                app = full.partition(".")[0]
                _log_app_error("due-work card", f"{app}.{batch.action}", exc)
                result = {"kind": "refusal", "action": batch.action, "code": APP_FAILED,
                          "text": f"The card of the {_the_app(app)} could not be prepared. Try again later."}
            if result is not None:
                results[batch.action] = result
    return door.serialize_reply(results)


def _prepare_batch(engine, person: dict, batch, conversation_id: str | None) -> dict | None:
    """One batch kind through the door: the gate read, then the card. None when nothing is due."""
    read = door.act(engine, batch.gate, {}, person)
    if read.get("kind") != "read":
        return read
    try:
        due = int((read.get("data") or {}).get("count") or 0)
    except (TypeError, ValueError):
        due = 0
    if due <= 0:
        return None
    conv = conversation_for(conversation_id, batch.action) if conversation_id else None
    return door.act(engine, batch.action, {}, person, conv)


@dataclass
class DueWorkState:
    """What the daily timer remembers: the last chat line it sent, per day, the company day of the last
    tick and the apps whose poll failed in it.

    The page computes what is due live and takes only the failed polls from here; the timer uses the rest to
    send the chat line once a day, to keep the last sent line where a later surface can read it, and to run
    the tick at once when the loop starts past the set hour on a day without a tick yet.
    """

    lock: threading.Lock = field(default_factory=threading.Lock)
    notified_date: date | None = None
    last_chat: dict | None = None
    ran_on: date | None = None
    polls_failed: tuple[str, ...] = ()


async def log_chat_sender(message: str, url: str) -> None:
    """The shipped chat sender: the chat line to the server log.

    A surface that can reach the owner's live chat can send ``last_chat``.
    """
    with credentials.checked_logs():
        log.info("due work for the owner's chat: %s (%s)", message, url)


def _run_poll(engine, plugin_name: str, poll) -> None:
    """Run one declared poll in the tick: one writable transaction with the run's budget, the read's run, then
    the proof that only its state tables changed, then the commit. With no person, as `collect` runs."""
    contract = REGISTRY.contracts[poll.read]
    with engine.begin() as conn:
        baseline = outside_runs.poll_baseline(conn)
        ctx = company_ctx(conn)
        with approval_scope._running_as(plugin_name, company_id=ctx.company_id):
            inp = contract.input_model.model_validate({})
            with outside_runs.budget(plugin_name, "tick", poll.calls, poll.seconds), outside.for_books(conn):
                contract.run(ctx, inp)
        outside_runs.state_only(conn, plugin_name, baseline)


def _run_polls(engine) -> list[str]:
    """Run every declared poll, in plugin-name order. A failed poll is logged, and the tick goes on with the
    next poll and the reads, so the line counts what the polls staged. Returns the apps whose poll ended in an
    unexpected error; nothing of that poll is saved. A missing company or a failure of the database ends the
    run."""
    failed = []
    for plugin_name, poll in plugins.polls():
        try:
            with db.read_only(engine) as conn:
                plugins.ensure_enabled(conn, plugin_name)
        except Refusal as exc:
            if exc.code == "no_company":
                raise
            continue
        try:
            _run_poll(engine, plugin_name, poll)
        except Refusal as exc:
            if exc.code == "no_company":
                raise
            log.warning("due-work poll %s failed (%s)", plugin_name, exc.code)
        except Exception as exc:
            if _database_failure(exc, reading=False):
                raise
            _log_app_error("due-work poll", plugin_name, exc)
            failed.append(plugin_name)
    return failed


async def run_tick(engine, settings, state: DueWorkState, *,
                   notify=None, today: date | None = None) -> dict | None:
    """Run the daily tick: run the polls, compute due work, record and send the chat line.

    ``{"date", "line", "chat", "total", "url"}`` when work is due today or an
    app's daily check failed, else None. The chat line goes to ``notify`` (an async
    ``(message, url)`` callable) at most once a day; whatever the sender
    is, the tick makes no card and writes nothing to the books (a poll
    writes only its own state tables). The database work runs in a worker
    thread, never on the event loop. Each tick records its company day,
    with or without due work, and the apps whose poll failed.
    """
    if today is not None:
        day = today
    else:
        day = await asyncio.to_thread(company_day, engine)
    try:
        with credentials.checked_logs():
            polls_failed = await asyncio.to_thread(_run_polls, engine)
            collected = _with_failed(await asyncio.to_thread(collect, engine, day), polls_failed)
    except Refusal as exc:
        if exc.code == "no_company":
            return None
        raise
    with state.lock:
        state.ran_on = day
        state.polls_failed = tuple(polls_failed)
    line, chat = page_line(collected), chat_line(collected)
    if line is None or chat is None:
        return None
    notice = door.serialize_reply({"date": day.isoformat(), "line": line, "chat": chat,
                                   "total": collected["total"], "url": waiting_url(settings)})
    if notify is not None:
        with state.lock:
            already = state.notified_date == day
        if not already:
            await notify(notice["chat"], notice["url"])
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

    When the loop starts past the set hour on a company day without a tick
    yet, it runs the tick at once, then sleeps until the next set hour. A
    failed tick is logged and the loop goes on with the next day; the
    waiting page computes its own line live, so it never depends on this
    loop. ``sleep``, ``now_fn`` and ``once`` are the tests' seams.
    """
    do_sleep = sleep if sleep is not None else asyncio.sleep
    moment = now_fn if now_fn is not None else lambda: company_moment(engine)
    started = moment()
    if started.hour >= settings.due_hour:
        with state.lock:
            ran = state.ran_on
        if ran != started.date():
            try:
                await run_tick(engine, settings, state, notify=notify)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("the daily due-work tick failed")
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
