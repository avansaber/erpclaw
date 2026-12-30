"""Demo books say so on their cards and in their text; other books do not.

Books made as demo books put DEMO: before the company name at the set-up, the
card that switches on an app that is not signed says so, and the text for the
model ends with a sentence that the figures are not real. Books that carry
only the plain demo mark get none of the three, and a bundled app keeps its
line on both.
"""

from __future__ import annotations

import secrets
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from erpclaw_books_server import app as server_app, text
from erpclaw_core import approvals, models as m, plugins
from erpclaw_core.db import make_engine, mark_demo
from erpclaw_core.setup import create_own_books
from conftest import IS_SQLITE_RUN, PG_URL, _sqlite_other_database
from test_plugins import plug

DEMO_SENTENCE = "These are demo books for trying an app, not the books of a business."
UNSIGNED_LINE = "Example Author 1.0.0, not signed, not reviewed by AvanSaber"
NAME = "Maple Test"
NOT_SET_UP = "The company is not set up yet. The only tool is set_up_company."


@contextmanager
def _second_database():
    """A second, new, empty database beside the fixture's; yields its URL; removed afterwards."""
    if IS_SQLITE_RUN:
        with _sqlite_other_database() as url:
            yield url
        return
    name = f"erpclaw_words_{secrets.token_hex(4)}_test"
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        yield make_url(PG_URL).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


@contextmanager
def _books(url: str, *, demo: bool, marked: bool = True):
    """One new set of books: demo books, books with the plain demo mark, or (marked=False) real books; the
    company waits for its set-up."""
    books = make_engine(url)
    try:
        create_own_books(books, demo=demo)
        if marked and not demo:
            mark_demo(books)
        yield books
    finally:
        books.dispose()


def _set_up(books, name):
    contract = plugins.REGISTRY.contracts["set_up_company"]
    card = approvals.propose(books, contract, {"name": name, "currency": "USD", "country": "US"})
    assert card.status == "card", (card.status, card.text)
    shown = dict(card.card["lines"])["Company"]
    approved = approvals.approve(books, card.approval_id, card.digest)
    assert approved.status == "committed", (approved.status, approved.text)
    with books.connect() as conn:
        stored = conn.execute(select(m.company.c.name)).scalar_one()
    return shown, stored


def _switch_on_cards(books, monkeypatch):
    """The From line of the cards that switch on an unsigned outside app, a signed outside app and the first
    bundled app that is off."""
    apps = {}
    for key, name in (("outside", "outside_out"), ("signed", "signed_out")):
        app = plug(name, publisher="Example Author", distribution=f"example-{name}")
        app.artifact_digest = "a" * 64
        app.title = name.replace("_", " ").capitalize()
        monkeypatch.setitem(plugins.REGISTRY.plugins, name, app)
        monkeypatch.setattr(plugins.REGISTRY, "order", plugins.REGISTRY.order + [name])
        apps[key] = name
    monkeypatch.setitem(plugins._makers, "signed_out", "Signed Maker")
    with books.begin() as conn:
        for name in apps.values():
            plugins.record_disabled(conn, plugins.REGISTRY.plugins[name])
        off = {r["name"]: r["status"] for r in conn.execute(select(m.plugin_install)).mappings()}
    apps["bundled"] = next(n for n in plugins.REGISTRY.order if n not in ("core", *apps.values())
                           and off.get(n) != "installed"
                           and plugins.REGISTRY.plugins[n].manifest.publisher == "AvanSaber Inc")
    cards = {}
    for key, name in apps.items():
        card = approvals.propose(books, plugins.REGISTRY.contracts["switch_on_plugin"], {"plugin": name})
        assert card.status == "card", (card.status, card.text)
        cards[key] = dict(card.card["lines"])["From"]
    cards["bundled_expected"] = f"AvanSaber Inc {plugins.REGISTRY.plugins[apps['bundled']].version}"
    return cards


def _words(books, name, monkeypatch):
    before = text.build(books)
    shown, stored = _set_up(books, name)
    cards = _switch_on_cards(books, monkeypatch)
    return before, shown, stored, cards, text.build(books)


def test_demo_books_say_so_and_books_with_the_plain_mark_do_not(monkeypatch):
    typed = f"DEMO: {NAME}"
    with ExitStack() as stack:
        def books(demo, marked=True):
            url = stack.enter_context(_second_database())
            return stack.enter_context(_books(url, demo=demo, marked=marked))

        demo, demo_typed, plain, plain_typed, real = (
            books(True), books(True), books(False), books(False), books(False, marked=False))

        # Demo books: the prefix always, the owner's own "DEMO: " is not looked at; the text says so before the
        # set-up and after it.
        before, shown, stored, cards, told = _words(demo, NAME, monkeypatch)
        assert shown == stored == f"DEMO: {NAME}"
        assert cards["outside"] == UNSIGNED_LINE
        assert cards["signed"] == "Signed Maker 1.0.0, reviewed by AvanSaber"
        assert cards["bundled"] == cards["bundled_expected"]
        assert before == NOT_SET_UP + " " + DEMO_SENTENCE
        assert told.startswith(f"Books of DEMO: {NAME}.") and told.endswith(" " + DEMO_SENTENCE)
        assert text.build(demo, loader=True).endswith(" " + DEMO_SENTENCE)

        _before, shown, stored, _cards, _told = _words(demo_typed, typed, monkeypatch)
        assert shown == stored == f"DEMO: DEMO: {NAME}"

        # Books with only the plain mark, and real books: none of the words, and the text as it was.
        for books_of_kind in (plain, real):
            if books_of_kind is real:
                monkeypatch.delenv("ERPCLAW_TODAY", raising=False)  # real books run on the real date
            before, shown, stored, cards, told = _words(books_of_kind, NAME, monkeypatch)
            assert before == NOT_SET_UP
            assert shown == stored == NAME
            assert cards["outside"] == "Example Author 1.0.0"
            assert cards["signed"] == "Signed Maker 1.0.0, reviewed by AvanSaber"
            assert cards["bundled"] == cards["bundled_expected"]
            assert DEMO_SENTENCE not in told and "DEMO" not in told
        assert text.build(plain).startswith(f"Books of {NAME}.")
        assert text.build(real).startswith(text.TOOLS)

        _before, shown, stored, _cards, _told = _words(plain_typed, typed, monkeypatch)
        assert shown == stored == typed


def _books_server_main(monkeypatch, capsys, books, argv):
    """What main() prints for these arguments on these books, with the start checks and the web server stubbed."""
    settings = SimpleNamespace(open_page=False, host="127.0.0.1", port=1, public_url="http://localhost:1")
    built = SimpleNamespace(settings=settings, engine=books, app=None)
    ran = []
    monkeypatch.setattr(server_app, "prepare", lambda **kwargs: built)
    monkeypatch.setattr(server_app, "print_check", lambda _built: print("settings"))
    monkeypatch.setattr(server_app.uvicorn, "run", lambda *args, **kwargs: ran.append(1))
    assert server_app.main(argv) == 0
    return capsys.readouterr().out, bool(ran)


def test_the_start_line_of_demo_books_names_each_unsigned_app(monkeypatch, capsys):
    with ExitStack() as stack:
        def books(demo, marked=True):
            url = stack.enter_context(_second_database())
            return stack.enter_context(_books(url, demo=demo, marked=marked))

        demo, plain, real = books(True), books(False), books(False, marked=False)
        assert server_app.demo_start_line(demo) == "DEMO BOOKS."
        assert _books_server_main(monkeypatch, capsys, demo, []) == ("DEMO BOOKS.\n", True)
        for name, title, version in (("tip_jar_out", "Tip jar", "1.0.0"), ("till_check_out", "Till check", "1.2.0")):
            outside = plug(name, publisher="Example Author", distribution=f"example-{name}", version=version)
            outside.title = title
            monkeypatch.setitem(plugins.REGISTRY.plugins, name, outside)
            monkeypatch.setattr(plugins.REGISTRY, "order", plugins.REGISTRY.order + [name])
            monkeypatch.setitem(plugins._verified_signatures, name, "")
            expected = ("DEMO BOOKS. Unsigned app: Tip jar 1.0.0." if name == "tip_jar_out"
                        else "DEMO BOOKS. Unsigned apps: Tip jar 1.0.0, Till check 1.2.0.")
            assert server_app.demo_start_line(demo) == expected
            assert _books_server_main(monkeypatch, capsys, demo, []) == (expected + "\n", True)
        # A check prints the settings and no line; other books print no line at a real start.
        assert _books_server_main(monkeypatch, capsys, demo, ["--check"]) == ("settings\n", False)
        for other in (plain, real):
            assert server_app.demo_start_line(other) is None
            assert _books_server_main(monkeypatch, capsys, other, []) == ("", True)
