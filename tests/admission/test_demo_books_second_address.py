"""Books that are not demo books on the server of a second address: the refusal names the setting that points there.

The demo books may be alone on their own database server while a second address of the process (the migration or
the owner address) still names another server, of real books. The look beside the books refuses as before; its
words name the setting that holds that address, never the address itself, and say to load the settings of the
demo books again. A refusal on the server of the first address keeps its words.
"""
from __future__ import annotations

import secrets
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from approved import other_url
from conftest import PG_URL
from erpclaw_core import demo_books
from erpclaw_core.db import make_engine
from erpclaw_core.setup import create_own_books

pytestmark = pytest.mark.postgres_only(reason="created databases")

SECOND = ("The database {name} on the database server that {settings} {points} to holds books that are not demo "
          "books, or ERPClaw cannot look into it. An app that is not signed does not run while {settings} {points} "
          "there. Load the settings of the demo books again.")
NEIGHBOUR = ("The database {name} on this database server holds books that are not demo books, or ERPClaw "
             "cannot look into it. An app that is not signed does not run on the same server. Put the demo books on a "
             "database server of their own.")
ALL_SETTINGS = ("ERPCLAW_DATABASE_URL", "ERPCLAW_MIGRATION_URL", "ERPCLAW_OWNER_DATABASE_URL")


@contextmanager
def _real_books():
    """A new database on the test server with books that were not made as demo books; yields its name and URL."""
    name = f"erpclaw_real_{secrets.token_hex(4)}"
    admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                          poolclass=NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        url = other_url(PG_URL, name)
        books = make_engine(url)
        try:
            create_own_books(books, demo=False)
        finally:
            books.dispose()
        yield name, url
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


def _demo_alone(monkeypatch, demo_url: str) -> None:
    """The server of the first address holds the demo books alone: nothing is beside them there."""
    real = demo_books._neighbours

    def neighbours(address, own):
        if address.render_as_string(hide_password=False) == demo_url:
            return []
        return real(address, own)

    monkeypatch.setattr(demo_books, "_neighbours", neighbours)


@pytest.mark.parametrize("settings", [("ERPCLAW_MIGRATION_URL",), ("ERPCLAW_OWNER_DATABASE_URL",),
                                      ("ERPCLAW_MIGRATION_URL", "ERPCLAW_OWNER_DATABASE_URL")],
                         ids=["migration", "owner", "both"])
def test_the_words_name_the_setting_of_the_second_address(monkeypatch, settings):
    # the demo books on a database server of their own, at another port
    demo_url = make_url(other_url(PG_URL, f"erpclaw_demo_{secrets.token_hex(4)}"))
    demo_url = demo_url.set(port=(demo_url.port or 5432) + 1).render_as_string(hide_password=False)
    _demo_alone(monkeypatch, demo_url)
    for name in ALL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", demo_url)
    with _real_books() as (real_name, real_url):
        for name in settings:
            monkeypatch.setenv(name, real_url)
        with pytest.raises(demo_books.NeighbourRefused) as refused:
            demo_books.refuse_beside_real_books(demo_books.process_addresses())
    words = str(refused.value)
    assert words == SECOND.format(name=real_name, settings=" and ".join(settings),
                                  points="points" if len(settings) == 1 else "point")
    address = make_url(real_url)
    assert real_url not in words and str(address.port) not in words and str(address.host) not in words


def test_the_server_of_the_first_address_keeps_its_words(monkeypatch):
    for name in ALL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    with _real_books() as (real_name, real_url):
        demo_url = other_url(PG_URL, f"erpclaw_demo_{secrets.token_hex(4)}")
        monkeypatch.setenv("ERPCLAW_DATABASE_URL", demo_url)
        monkeypatch.setenv("ERPCLAW_MIGRATION_URL", real_url)
        # the first address opens a database of the same server: the real books are beside it there
        with pytest.raises(demo_books.NeighbourRefused) as refused:
            demo_books.refuse_beside_real_books([(other_url(PG_URL, "postgres"), None)])
    assert str(refused.value) == NEIGHBOUR.format(name=real_name)
