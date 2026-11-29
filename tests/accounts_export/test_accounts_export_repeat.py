"""A second export never overwrites the first."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Export Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_second_export_in_same_second_keeps_both(books, monkeypatch):
    import zipfile

    eng, owner = books
    monkeypatch.setattr("erpclaw_export.export._utc_stamp", lambda: "120455")
    first = door.act(eng, "export_books", {}, owner)
    second = door.act(eng, "export_books", {}, owner)
    assert first["kind"] == "read" and second["kind"] == "read", (first, second)
    assert first["data"]["path"] == "books-2025-01-01-to-2026-11-15-120455.zip"
    assert second["data"]["path"] == "books-2025-01-01-to-2026-11-15-120455-2.zip"
    directory = db.data_root() / "exports"

    def contents(name):
        with zipfile.ZipFile(directory / name) as zf:
            names = zf.namelist()
            return names, {entry: zf.read(entry) for entry in names}

    # The same CSV files, not the same zip bytes: writestr stamps each
    # entry with the time of day in 2-second steps, so two exports
    # across a step differ although their files are equal.
    assert contents(second["data"]["path"]) == contents(first["data"]["path"])
    third = door.act(eng, "export_books", {}, owner)
    assert third["data"]["path"] == "books-2025-01-01-to-2026-11-15-120455-3.zip"
    assert (directory / third["data"]["path"]).is_file()


def test_back_to_back_exports_have_distinct_names(books):
    eng, owner = books
    first = door.act(eng, "export_books", {}, owner)
    second = door.act(eng, "export_books", {}, owner)
    assert first["kind"] == "read" and second["kind"] == "read", (first, second)
    assert first["data"]["path"] != second["data"]["path"]
    directory = db.data_root() / "exports"
    assert (directory / first["data"]["path"]).is_file()
    assert (directory / second["data"]["path"]).is_file()
