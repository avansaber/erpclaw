"""The shared daily timer: one line of due work on the page and in the chat.

At the set hour the books server calls every registered due-work read
service and, when there is due work, puts one line on the owner's waiting
page and hands one line to the owner's chat. It makes no card and writes
nothing to the books. The page's fixed "Prepare" button makes the batch
cards through ``due_work.prepare``, as the model would; the same function
called without the page makes the same cards. A skipped day loses
nothing: the work stays due.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from conftest import PG_URL

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_reminders"))
from test_reminders_due import _quiet_seed  # noqa: E402
from test_reminders_plan import _owner, _play  # noqa: E402

from erpclaw_books_server import due_work  # noqa: E402
from erpclaw_books_server.settings import StartupRefused, load as load_settings  # noqa: E402
from erpclaw_core import door, setup  # noqa: E402
from test_books_server_helpers import (asgi, build_open, changed,  # noqa: E402
                                       new_ledger_lines, picture)

DAY = "2026-12-04"
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


def _both_due(engine, monkeypatch):
    """Seed customers quiet, one customer with an overdue invoice under a
    +3/+7/+14 plan, and one monthly schedule with its Oct/Nov/Dec runs
    due: 3 recurring invoices and 1 payment reminder on DAY."""
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer",
          {"name": "Due Test", "email": "pay@test.example"}, monkeypatch, "2026-11-01")
    _play(engine, owner, "create_invoice",
          {"customer": "Due Test", "items": [{"item": "Copper Wire", "quantity": "2"}]},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Due Test", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "month", "start_date": "2026-10-01"}, monkeypatch, "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    return owner


async def _call(app, method, path, *, body=None, form=None, cookies=None, accept=None):
    """One HTTP request; returns status, headers, cookies set and payload."""
    if "?" in path:
        path_only, query = path.split("?", 1)
        query_bytes = query.encode()
    else:
        path_only, query_bytes = path, b""
    if form is not None:
        raw = urlencode(form).encode()
        kind = b"application/x-www-form-urlencoded"
    else:
        raw = b"" if body is None else json.dumps(body).encode()
        kind = b"application/json"
    headers = [(b"content-type", kind), (b"content-length", str(len(raw)).encode())]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    if accept is not None:
        headers.append((b"accept", accept.encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path_only, "raw_path": path.encode(), "query_string": query_bytes,
             "headers": headers, "client": ("testclient", 50000),
             "server": ("testserver", 80)}
    messages: list = []

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(item for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    headers_out: dict = {}
    for key, value in start.get("headers", []):
        headers_out.setdefault(key.decode().lower(), []).append(value.decode())
    return start["status"], headers_out, headers_out.get("set-cookie", []), payload


async def _sign_in(app, engine, name) -> dict:
    from erpclaw_core import administration

    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, _, set_cookies, payload = await _call(
        app, "POST", "/api/sign-in", body={"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = {}
    for line in set_cookies:
        key, value = line.split(";", 1)[0].strip().split("=", 1)
        cookies[key] = value.strip('"')
    assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies
    return cookies


def _approvals(engine):
    from sqlalchemy import select

    from erpclaw_core import models as m

    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(m.approval).order_by(m.approval.c.id)).mappings()]


def _pending(engine):
    return [row for row in _approvals(engine) if row["status"] == "pending"]


# --- the hour setting ----------------------------------------------------------

def test_due_hour_setting_default_and_refusals(monkeypatch):
    monkeypatch.delenv("ERPCLAW_BOOKS_DUE_HOUR", raising=False)
    assert load_settings().due_hour == 8
    monkeypatch.setenv("ERPCLAW_BOOKS_DUE_HOUR", "")
    assert load_settings().due_hour == 8
    monkeypatch.setenv("ERPCLAW_BOOKS_DUE_HOUR", "0")
    assert load_settings().due_hour == 0
    monkeypatch.setenv("ERPCLAW_BOOKS_DUE_HOUR", "23")
    assert load_settings().due_hour == 23
    for bad in ("24", "-1", "noon", "8.5"):
        monkeypatch.setenv("ERPCLAW_BOOKS_DUE_HOUR", bad)
        try:
            load_settings()
        except StartupRefused:
            pass
        else:
            raise AssertionError(f"hour {bad!r} started the server")


def test_seconds_until_due():
    at = datetime(2026, 12, 4, 7, 30, tzinfo=timezone.utc)
    assert due_work.seconds_until_due(at, 8) == 1800.0
    at = datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)
    assert due_work.seconds_until_due(at, 8) == 0.0
    at = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
    assert due_work.seconds_until_due(at, 8) == 23 * 3600.0
    at = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)
    assert due_work.seconds_until_due(at, 0) == 1800.0


def test_past_hour_gate(engine):
    from test_books_server_helpers import make_settings

    owner = _owner(engine)
    assert due_work.past_hour(engine, make_settings(due_hour=8),
                              now=datetime(2026, 12, 4, 7, 59, tzinfo=timezone.utc)) is False
    assert due_work.past_hour(engine, make_settings(due_hour=8),
                              now=datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)) is True
    # the pinned test clock is midnight: hour 0 has come, hour 8 has not
    moment = due_work.company_moment(engine)
    assert (moment.hour, moment.minute) == (0, 0)
    assert due_work.past_hour(engine, make_settings(due_hour=0)) is True
    assert due_work.past_hour(engine, make_settings(due_hour=8)) is False
    assert owner["name"] == "owner"


def test_past_hour_without_company():
    from conftest import drop_everything, empty_books
    from test_books_server_helpers import make_settings

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        # a pending company has no time zone, so the hour never comes
        assert due_work.past_hour(eng, make_settings(due_hour=0)) is False
        assert due_work.past_hour(eng, make_settings(due_hour=8)) is False
    finally:
        drop_everything(eng)
        eng.dispose()


# --- the services and the line ---------------------------------------------------

def test_collect_calls_registered_services_and_writes_nothing(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    assert [name for name, _ in due_work.due_work_services()] == [
        "bank_feeds.due_work", "budgets.due_work", "fixed_assets.due_work", "maintenance.due_work", "payments.due_work", "purchases.due_work",
        "purchases.reorder_due_work",
        "sales.back_ordered_lines", "sales.due_work", "shop_link.due_work"]
    before, approvals_before = picture(engine), _approvals(engine)
    collected = due_work.collect(engine, date(2026, 12, 4))
    assert collected == {
        "total": 4,
        "services": [{"service": "bank_feeds.due_work", "count": 0,
                      "summary": "No bank lines to import."},
                     {"service": "budgets.due_work", "count": 0, "summary": ""},
                     {"service": "fixed_assets.due_work", "count": 0,
                      "summary": "No depreciation is due."},
                     {"service": "maintenance.due_work", "count": 0,
                      "summary": "No preventive service visits due."},
                     {"service": "payments.due_work", "count": 0,
                      "summary": "No payment results to post."},
                     {"service": "purchases.due_work", "count": 0,
                      "summary": "No purchase work is due."},
                     {"service": "purchases.reorder_due_work", "count": 0,
                      "summary": "No items sit at or under their reorder level."},
                     {"service": "sales.back_ordered_lines", "count": 0, "summary": ""},
                     {"service": "sales.due_work", "count": 4,
                      "summary": "3 recurring invoices and 1 payment reminder are due."},
                     {"service": "shop_link.due_work", "count": 0,
                      "summary": "No shop orders wait to be posted."}]}
    assert changed(before, picture(engine)) == {}
    assert _approvals(engine) == approvals_before


def test_page_and_chat_lines(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    collected = due_work.collect(engine, date(2026, 12, 4))
    assert due_work.page_line(collected) == \
        "3 recurring invoices and 1 payment reminder are due today."
    assert due_work.chat_line(collected) == \
        ("3 recurring invoices and 1 payment reminder are due today."
         " Open them to prepare the card.")


def test_no_due_no_line(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    collected = due_work.collect(engine, date(2026, 12, 4))
    assert collected["total"] == 0
    assert due_work.page_line(collected) is None
    assert due_work.chat_line(collected) is None


# --- the tick and the chat line ----------------------------------------------------

def test_tick_sends_chat_line_once_and_makes_no_card(engine, monkeypatch):
    owner = _both_due(engine, monkeypatch)
    built = build_open(engine, owner, due_hour=0)
    state = due_work.DueWorkState()
    sent: list = []

    async def notify(message, url):
        sent.append((message, url))

    before, approvals_before = picture(engine), _approvals(engine)
    notice = asyncio.run(due_work.run_tick(
        engine, built.settings, state, notify=notify))
    assert notice == {
        "date": DAY,
        "line": "3 recurring invoices and 1 payment reminder are due today.",
        "chat": ("3 recurring invoices and 1 payment reminder are due today."
                 " Open them to prepare the card."),
        "total": 4,
        "url": "http://127.0.0.1:8001/waiting"}
    assert sent == [(notice["chat"], notice["url"])]
    assert state.notified_date == date(2026, 12, 4)
    assert state.last_chat == notice
    assert changed(before, picture(engine)) == {}
    assert _approvals(engine) == approvals_before
    # a second tick the same day sends nothing more
    again = asyncio.run(due_work.run_tick(
        engine, built.settings, state, notify=notify))
    assert again == notice
    assert len(sent) == 1


def test_tick_with_none_due_sends_nothing(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    built = build_open(engine, owner, due_hour=0)
    state = due_work.DueWorkState()
    sent: list = []

    async def notify(message, url):
        sent.append((message, url))

    assert asyncio.run(due_work.run_tick(
        engine, built.settings, state, notify=notify)) is None
    assert sent == []
    assert state.notified_date is None
    assert state.last_chat is None


def test_tick_without_company_sends_nothing():
    from conftest import drop_everything, empty_books

    from test_books_server_helpers import make_settings

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        state = due_work.DueWorkState()
        sent: list = []

        async def notify(message, url):
            sent.append((message, url))

        assert asyncio.run(due_work.run_tick(
            eng, make_settings(due_hour=0), state, notify=notify)) is None
        assert sent == []
    finally:
        drop_everything(eng)
        eng.dispose()


def test_loop_fires_at_the_set_hour(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=8)
    state = due_work.DueWorkState()
    delays: list = []
    sent: list = []

    async def sleep(delay):
        delays.append(delay)

    async def notify(message, url):
        sent.append((message, url))

    asyncio.run(due_work.run_daily_loop(
        engine, built.settings, state, notify=notify, sleep=sleep,
        now_fn=lambda: datetime(2026, 12, 4, 7, 30, tzinfo=timezone.utc),
        once=True))
    assert delays == [1800.0]
    assert len(sent) == 1 and sent[0][1] == "http://127.0.0.1:8001/waiting"

    delays.clear()
    asyncio.run(due_work.run_daily_loop(
        engine, built.settings, state, notify=notify, sleep=sleep,
        now_fn=lambda: datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc),
        once=True))
    assert delays == [23 * 3600.0]


# --- the line on the waiting page ----------------------------------------------------

def test_waiting_page_shows_line_and_prepare(engine, monkeypatch):
    owner = _both_due(engine, monkeypatch)
    built = build_open(engine, owner, due_hour=0)
    approvals_before = _approvals(engine)

    async def scenario():
        return await asgi(built.app, "GET", "/waiting")

    status, payload = asyncio.run(scenario())
    assert status == 200
    page = payload.decode()
    assert "3 recurring invoices and 1 payment reminder are due today." in page
    assert 'action="/api/due-work/prepare"' in page
    assert ">Prepare</button>" in page
    # the page load makes no card
    assert _approvals(engine) == approvals_before


def test_waiting_page_without_due_work_shows_no_button(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    built = build_open(engine, owner, due_hour=0)

    async def scenario():
        return await asgi(built.app, "GET", "/waiting")

    status, payload = asyncio.run(scenario())
    assert status == 200
    page = payload.decode()
    assert "due-work/prepare" not in page
    assert "are due today" not in page and "is due today" not in page


def test_waiting_page_before_the_hour_shows_no_line(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    # the pinned test clock is midnight, before hour 8
    built = build_open(engine, owner, due_hour=8)

    async def scenario():
        return await asgi(built.app, "GET", "/waiting")

    status, payload = asyncio.run(scenario())
    assert status == 200
    page = payload.decode()
    assert "due-work/prepare" not in page
    assert "are due today" not in page and "is due today" not in page


def test_api_waiting_shape_unchanged_with_due_work(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=0)

    async def scenario():
        return await asgi(built.app, "GET", "/api/waiting")

    status, payload = asyncio.run(scenario())
    assert status == 200
    assert set(json.loads(payload.decode())) == {"mine", "others", "done"}


# --- Prepare: the batch cards ----------------------------------------------------

def test_prepare_route_makes_both_cards(engine, monkeypatch):
    from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=0)
    cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
    before = picture(engine)

    async def scenario():
        return await _call(built.app, "POST", "/api/due-work/prepare", body={},
                            cookies=cookies)

    status, _, _, payload = asyncio.run(scenario())
    assert status == 200, payload.decode()
    answer = json.loads(payload.decode())
    assert [entry["action"] for entry in answer["prepared"]] == [
        "make_due_invoices", "send_due_reminders"]
    assert answer["not_prepared"] == []
    for entry in answer["prepared"]:
        assert entry["link"].startswith("/a/") and entry["version"] == 1

    async def cards():
        out = []
        for entry in answer["prepared"]:
            token = entry["link"].rsplit("/a/", 1)[1]
            code, _, _, raw = await _call(built.app, "GET", f"/api/cards/{token}",
                                           cookies=cookies)
            out.append((code, json.loads(raw.decode())))
        return out

    # each link opens its waiting card, and nothing posted
    for code, shown in asyncio.run(cards()):
        assert code == 200
        assert shown["state"] == "waits"
    assert new_ledger_lines(before, picture(engine)) == []
    assert set(changed(before, picture(engine))) <= {"approval", "conversation_fence"}
    assert len(door.own_waiting(engine, owner)) == 2


def test_prepare_same_function_without_page_makes_same_cards(engine, monkeypatch):
    from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    direct = due_work.prepare(engine, owner)
    assert [result["kind"] for result in direct.values()] == ["card", "card"]

    built = build_open(engine, owner, due_hour=0)
    cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}

    async def scenario():
        status, _, _, payload = await _call(
            built.app, "POST", "/api/due-work/prepare", body={}, cookies=cookies)
        assert status == 200, payload.decode()
        answer = json.loads(payload.decode())
        shown = {}
        for entry in answer["prepared"]:
            token = entry["link"].rsplit("/a/", 1)[1]
            code, _, _, raw = await _call(built.app, "GET", f"/api/cards/{token}",
                                           cookies=cookies)
            assert code == 200
            shown[entry["action"]] = json.loads(raw.decode())
        return answer, shown

    answer, shown = asyncio.run(scenario())
    assert [entry["action"] for entry in answer["prepared"]] == [
        "make_due_invoices", "send_due_reminders"]
    # the same cards, content for content
    for action, card in direct.items():
        page_card = shown[action]
        assert page_card["title"] == card["title"]
        assert page_card["rows"] == card["rows"]
        assert page_card["books"] == card["books"]


def test_prepare_second_press_remakes_instead_of_piling_up(engine, monkeypatch):
    from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=0)
    cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
    approvals_before = len(_approvals(engine))

    async def press():
        status, _, _, payload = await _call(
            built.app, "POST", "/api/due-work/prepare", body={}, cookies=cookies)
        assert status == 200, payload.decode()
        return json.loads(payload.decode())

    async def scenario():
        first = await press()
        second = await press()
        return first, second

    first, second = asyncio.run(scenario())
    assert len(first["prepared"]) == 2 and len(second["prepared"]) == 2
    assert [entry["link"] for entry in first["prepared"]] != [
        entry["link"] for entry in second["prepared"]]
    # one waiting card per kind: the second press remade the first
    assert len(door.own_waiting(engine, owner)) == 2
    assert len(_approvals(engine)) == approvals_before + 4
    assert len(_pending(engine)) == 2


def test_prepare_nothing_due(engine, monkeypatch):
    from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    built = build_open(engine, owner, due_hour=0)
    cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}

    async def scenario():
        status, _, _, payload = await _call(
            built.app, "POST", "/api/due-work/prepare", body={}, cookies=cookies)
        assert status == 200, payload.decode()
        return json.loads(payload.decode())

    assert asyncio.run(scenario()) == {"prepared": [], "not_prepared": []}
    assert _pending(engine) == []

    async def browser():
        return await _call(built.app, "POST", "/api/due-work/prepare",
                            form={}, cookies=cookies, accept=BROWSER_ACCEPT)

    status, headers, _, _ = asyncio.run(browser())
    assert status == 303
    assert headers["location"] == ["/waiting"]

    async def landing():
        return await _call(built.app, "GET", "/waiting", cookies=cookies)

    status, _, _, payload = asyncio.run(landing())
    assert status == 200
    page = payload.decode()
    assert "due-work/prepare" not in page
    assert "are due today" not in page and "is due today" not in page


def test_prepare_browser_success_returns_to_waiting(engine, monkeypatch):
    from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=0)
    cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}

    async def scenario():
        return await _call(built.app, "POST", "/api/due-work/prepare",
                            form={}, cookies=cookies, accept=BROWSER_ACCEPT)

    status, headers, _, _ = asyncio.run(scenario())
    assert status == 303
    assert headers["location"] == ["/waiting"]
    assert len(door.own_waiting(engine, owner)) == 2


def test_prepare_needs_sign_in_and_csrf(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, open_page=False)

    async def refused():
        anonymous = await _call(built.app, "POST", "/api/due-work/prepare", body={})
        cookies = await _sign_in(built.app, engine, "owner")
        session = {key: cookies[key] for key in ("erpclaw_session",)}
        no_csrf = await _call(built.app, "POST", "/api/due-work/prepare",
                               body={}, cookies=session)
        return anonymous, no_csrf, cookies

    (st_anon, _, _, _), (st_csrf, _, _, _), cookies = asyncio.run(refused())
    assert st_anon == 401
    assert st_csrf == 403
    assert _pending(engine) == []

    async def signed():
        return await _call(built.app, "POST", "/api/due-work/prepare",
                            body={"csrf": cookies["erpclaw_csrf"]}, cookies=cookies)

    st_ok, _, _, payload = asyncio.run(signed())
    assert st_ok == 200
    answer = json.loads(payload.decode())
    assert [entry["action"] for entry in answer["prepared"]] == [
        "make_due_invoices", "send_due_reminders"]


# --- a skipped day loses nothing ----------------------------------------------------

def test_skipped_day_loses_nothing(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer",
          {"name": "Late Test", "email": "late@test.example"}, monkeypatch, "2026-10-21")
    _play(engine, owner, "create_invoice",
          {"customer": "Late Test",
           "items": [{"item": "Copper Wire", "quantity": "2"}]},
          monkeypatch, "2026-10-21")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7]},
          monkeypatch, "2026-10-21")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Late Test", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "day", "start_date": "2026-12-01"}, monkeypatch, "2026-10-21")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)

    # the invoice is 14 days late: only the highest due step (+7) is due,
    # and each missed daily run keeps its own date
    collected = due_work.collect(engine, date(2026, 12, 4))
    assert due_work.page_line(collected) == \
        "4 recurring invoices and 1 payment reminder are due today."
    results = due_work.prepare(engine, owner)
    assert set(results) == {"make_due_invoices", "send_due_reminders"}
    make, send = results["make_due_invoices"], results["send_due_reminders"]
    assert make["kind"] == "card" and send["kind"] == "card"
    dated = [row["value"] for row in make["rows"] if row["label"] == "Invoice"]
    assert len(dated) == 4
    for day in ("01 Dec 2026", "02 Dec 2026", "03 Dec 2026", "04 Dec 2026"):
        assert any(day in value for value in dated), dated
    summaries = [row["value"] for row in send["rows"] if row["label"] == "Reminder"]
    assert len(summaries) == 1 and "14 days late" in summaries[0]

    # approving posts each missed run with its own date
    posted = door.approve(engine, make["card_id"], make["digest"], owner)
    assert posted["kind"] == "posted"
    from erpclaw_sales import tables as sales_tables
    from sqlalchemy import select

    with engine.connect() as conn:
        made = [dict(r) for r in conn.execute(select(sales_tables.invoice).where(
            sales_tables.invoice.c.recurring_run_id.is_not(None))).mappings()]
    assert sorted(row["posting_date"].isoformat() for row in made) == [
        "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    out = door.act(engine, "list_due_invoices", {}, owner)
    assert out["data"]["count"] == 0


def test_more_than_twenty_make_a_second_card(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer",
          {"name": "Daily Test", "email": "daily@test.example"}, monkeypatch, "2026-11-01")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Daily Test", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "day", "start_date": "2026-11-14"}, monkeypatch, "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)

    collected = due_work.collect(engine, date(2026, 12, 4))
    assert due_work.page_line(collected) == "21 recurring invoices are due today."
    # the reminder plan is off: Prepare stays silent about reminders
    first = due_work.prepare(engine, owner)
    assert set(first) == {"make_due_invoices"}
    card_a = first["make_due_invoices"]
    assert card_a["kind"] == "card"
    invoices = [row for row in card_a["rows"] if row["label"] == "Invoice"]
    assert len(invoices) == 20
    assert "1 more invoice due: approve this card, then make the next." in \
        card_a["warnings"]
    posted_a = door.approve(engine, card_a["card_id"], card_a["digest"], owner)
    assert posted_a["kind"] == "posted"

    second = due_work.prepare(engine, owner, conversation_id="due-work-test-second")
    assert set(second) == {"make_due_invoices"}
    card_b = second["make_due_invoices"]
    assert card_b["kind"] == "card"
    assert len([row for row in card_b["rows"] if row["label"] == "Invoice"]) == 1
    assert [w for w in card_b["warnings"] if "more invoice" in w] == []
    posted_b = door.approve(engine, card_b["card_id"], card_b["digest"], owner)
    assert posted_b["kind"] == "posted"
    out = door.act(engine, "list_due_invoices", {}, owner)
    assert out["data"]["count"] == 0


def test_check_prints_due_hour(engine, monkeypatch, capsys):
    import os

    from erpclaw_books_server.app import main

    monkeypatch.delenv("ERPCLAW_BOOKS_DUE_HOUR", raising=False)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    assert main(["--check"]) == 0
    assert "due_hour=8" in capsys.readouterr().out

