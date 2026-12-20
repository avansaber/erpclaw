"""The guards: the export right and the period."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import administration as admin
from erpclaw_core import db, door, principals as pr, setup
from erpclaw_core.common import company_ctx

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


@pytest.mark.postgres_only("roles and grants")
def test_without_export_refuses_forbidden(books):
    eng, owner = books
    with eng.begin() as conn:
        cid = company_ctx(conn).company_id
        viewer = pr.authenticate(conn, admin.add_principal(conn, "Viewer", ["view"], [cid]))
    read = door.act(eng, "export_books", {}, viewer)
    assert read["kind"] == "refusal", read
    assert read["code"] == "forbidden"
    assert read["text"] == "You may not export this company's data."


def test_end_before_start_refuses_bad_period(books):
    eng, owner = books
    read = door.act(eng, "export_books", {"from_date": "2026-02-01", "to_date": "2026-01-01"}, owner)
    assert read["kind"] == "refusal", read
    assert read["code"] == "bad_period"
    assert read["text"] == "The end date is before the start date."


def test_malformed_dates_refuse_bad_period(books):
    eng, owner = books
    for fields in ({"from_date": "15 Nov 2026"}, {"to_date": "2026-13-40"}, {"from_date": "2026-1-1"},
                   {"from_date": "2026-11-15", "to_date": "tomorrow"}):
        read = door.act(eng, "export_books", fields, owner)
        assert read["kind"] == "refusal", (fields, read)
        assert read["code"] == "bad_period", (fields, read)
        assert read["text"] == "Give from_date and to_date as YYYY-MM-DD dates.", (fields, read)
