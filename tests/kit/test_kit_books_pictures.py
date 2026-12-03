"""The kit's books helpers and table pictures.

Owner: core. Levels: 0 (the static units) and 3 (the contract kit).
"""
from __future__ import annotations

import pytest

from erpclaw_plugin_kit import books, pictures


def test_database_url_prefers_the_flag(monkeypatch):
    monkeypatch.setenv("ERPCLAW_PG_TEST_URL", "postgresql://host/from_env_test")
    assert books.database_url("postgresql://host/from_flag_test") == "postgresql://host/from_flag_test"
    assert books.database_url(None) == "postgresql://host/from_env_test"
    monkeypatch.delenv("ERPCLAW_PG_TEST_URL")
    with pytest.raises(ValueError, match="no database"):
        books.database_url(None)


@pytest.mark.parametrize("url", [
    "postgresql://host/books_test",
    "postgresql://user:pass@host:5432/my_books_test?sslmode=require",
])
def test_test_database_names_pass(url):
    books.check_test_database(url)


@pytest.mark.parametrize("url", [
    "postgresql://host/books",
    "postgresql://host/books_test_backup",
    "postgresql://host/",
    "not a url",
    "postgresql://host/books_test?port=5433",
    "postgresql://host/books_test?dbname=other",
])
def test_other_database_names_refuse(url):
    with pytest.raises(ValueError, match="_test"):
        books.check_test_database(url)


def test_fresh_books_make_one_demo_company(other_database):
    engine = books.fresh_books(other_database)
    try:
        with engine.connect() as conn:
            companies = conn.exec_driver_sql("SELECT count(*) FROM company").scalar()
            marks = {r[0] for r in conn.exec_driver_sql("SELECT mark FROM erpclaw_books")}
    finally:
        engine.dispose()
    assert companies == 1
    assert "erpclaw-demo-books" in marks


def test_fresh_books_refuse_before_anything_is_dropped():
    with pytest.raises(ValueError, match="_test"):
        books.fresh_books("postgresql://host/books")


def test_open_books_opens_existing_books_unchanged(other_database):
    made = books.fresh_books(other_database)
    made.dispose()
    engine = books.open_books(other_database)
    try:
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM company").scalar() == 1
    finally:
        engine.dispose()
    with pytest.raises(ValueError, match="_test"):
        books.open_books("postgresql://host/books")


def test_picture_holds_sorted_row_texts_of_every_books_table(engine):
    shot = pictures.picture(engine)
    assert "posting" in shot and "company" in shot
    assert shot["posting"] == sorted(shot["posting"])
    assert all(isinstance(line, str) for line in shot["posting"])


def test_changed_names_only_the_tables_that_differ(engine):
    shot = pictures.picture(engine)
    assert pictures.changed(shot, shot) == []
    assert pictures.changed(shot, {}) == sorted(shot)
    assert pictures.changed({}, shot) == sorted(shot)
    later = dict(shot)
    later["posting"] = [*shot["posting"], '{"extra": true}']
    assert pictures.changed(shot, later) == ["posting"]
