"""The submit card of a taxed and discounted draft shows the lines' net.

The review's example: 270.00 net, 27.00 discount, 48.60 VAT, stored total 291.60. The submit card works Net
out as the stored total plus the discount (318.60), a formula that holds only without tax; the create card
shows the line sum (270.00). The formula is in `preview_submit` of the sales `__init__.py`, a block outside
the files changed here, so the fault stays open here.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": "Submit Net Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_customer", {"name": "Bright Dental"})
        _play(eng, owner, "add_item", {"name": "Checkup", "price": "90.00", "kind": "service"})
        _play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_the_submit_card_of_a_taxed_discounted_draft_shows_the_lines_net(books):
    eng, owner = books
    create, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "submit": False, "discount_amount": "27.00",
        "items": [{"item": "Checkup", "quantity": "3", "taxes": ["VAT"]}]})
    created = {row["label"]: row["value"] for row in create["rows"]}
    assert created["Net"] == "270.00 USD", create["rows"]
    card = door.act(eng, "submit_invoice", {"invoice": posted["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Total"] == "291.60 USD", card["rows"]
    assert rows["Net"] == "270.00 USD", card["rows"]
