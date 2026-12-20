"""An `engine` fixture for tests that update books: on file books, the test's own copy of them."""
from __future__ import annotations

import sqlite3

import pytest

from erpclaw_core import dialect
from erpclaw_core.db import make_engine


@pytest.fixture
def engine(engine, tmp_path):
    """File books: a copy in this test's own folder, so an update keeps its .prev file and backup there."""
    if not dialect.is_sqlite(engine):
        yield engine
        return
    own = tmp_path / "books.db"
    source, copy = sqlite3.connect(engine.url.database), sqlite3.connect(own)
    try:
        source.backup(copy)
    finally:
        source.close()
        copy.close()
    books = make_engine("sqlite:///" + str(own))
    yield books
    books.dispose()
