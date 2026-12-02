"""The supplier record through the door, on fresh made-up books."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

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
            "name": "Record Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _party(eng, name):
    with eng.connect() as conn:
        return dict(conn.execute(select(m.party).where(
            m.party.c.name == name)).mappings().one())


def test_add_supplier_card_shows_every_sent_field(books):
    eng, owner = books
    card = door.act(eng, "add_supplier", {
        "name": "Acme", "email": "buy@acme.example", "city": "Leeds",
        "code": "SUP-0007", "phone": "0113 496 0000", "tax_number": "DE-123",
        "currency": "EUR", "payment_days": 30}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Name"]["value"] == "Acme"
    assert rows["Email"]["value"] == "buy@acme.example"
    assert rows["City"]["value"] == "Leeds"
    assert rows["Code"]["value"] == "SUP-0007"
    assert rows["Phone"]["value"] == "0113 496 0000"
    assert rows["Tax number"]["value"] == "DE-123"
    assert rows["Currency"]["value"] == "EUR"
    assert rows["Payment days"]["value"] == "30"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added Acme as a supplier, code SUP-0007."
    stored = _party(eng, "Acme")
    assert (stored["code"], stored["phone"], stored["tax_number"], stored["currency"],
            stored["payment_days"]) == ("SUP-0007", "0113 496 0000", "DE-123", "EUR", 30)
    assert stored["on_hold"] is False and stored["hold_until"] is None


def test_first_supplier_without_code_gets_first_code(books):
    eng, owner = books
    card = door.act(eng, "add_supplier", {"name": "Beta"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Code"]["value"] == "SUP-0001 (the next supplier code)"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["text"] == "Added Beta as a supplier, code SUP-0001."
    assert _party(eng, "Beta")["code"] == "SUP-0001"


def test_counter_skips_a_hand_typed_code(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Typed", "code": "SUP-0007"})
    for num in range(1, 7):
        _card, posted = _play(eng, owner, "add_supplier", {"name": f"Auto {num}"})
        assert posted["data"]["code"] == f"SUP-{num:04d}"
    _card, posted = _play(eng, owner, "add_supplier", {"name": "Auto 7"})
    assert posted["data"]["code"] == "SUP-0008"


def test_duplicate_code_refuses_without_regard_to_case(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme", "code": "SUP-0007"})
    out = door.act(eng, "add_supplier", {"name": "Beta", "code": "sup-0007"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "code_exists"
    assert out["text"] == "sup-0007 is already a supplier code."
    _play(eng, owner, "add_supplier", {"name": "Beta"})
    out = door.act(eng, "change_supplier", {"supplier": "Beta", "code": "SUP-0007"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "code_exists"
    assert out["text"] == "SUP-0007 is already a supplier code."


def test_unknown_currency_and_bad_days_refuse(books):
    eng, owner = books
    out = door.act(eng, "add_supplier", {"name": "Acme", "currency": "ZZZ"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "unknown_currency"
    for days in (-1, 366):
        out = door.act(eng, "add_supplier", {"name": "Acme", "payment_days": days}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "bad_payment_days"
        assert out["text"] == "Payment days are 0 to 365."
    out = door.act(eng, "add_customer", {"name": "Hooli", "payment_days": 400}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_payment_days"
    assert out["text"] == "Payment days are 0 to 365."


def test_add_customer_card_gains_payment_days(books):
    eng, owner = books
    card = door.act(eng, "add_customer", {"name": "Hooli", "payment_days": 14}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Payment days"]["value"] == "14"
    assert card.get("filled_in") in (None, []), card.get("filled_in")
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _party(eng, "Hooli")["payment_days"] == 14


def test_change_customer_payment_days_card(books):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Hooli"})
    card = door.act(eng, "change_customer", {"customer": "Hooli", "payment_days": 14}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Customer"]["value"] == "Hooli"
    assert rows["Payment days"]["value"] == "none → 14"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert _party(eng, "Hooli")["payment_days"] == 14
    out = door.act(eng, "change_customer", {"customer": "Hooli", "payment_days": 999}, owner)
    assert out["kind"] == "refusal" and out["code"] == "bad_payment_days", out


def test_change_supplier_record_lines_and_zero_days(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    card = door.act(eng, "change_supplier", {
        "supplier": "Acme", "payment_days": 0, "code": "SUP-0007", "phone": "0113 496 0000",
        "tax_number": "DE-123", "currency": "EUR"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Payment days"]["value"] == "none → 0"
    assert rows["Code"]["value"] == "SUP-0001 → SUP-0007"
    assert rows["Phone"]["value"] == "none → 0113 496 0000"
    assert rows["Tax number"]["value"] == "none → DE-123"
    assert rows["Currency"]["value"] == "none → EUR"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    stored = _party(eng, "Acme")
    assert (stored["payment_days"], stored["code"], stored["phone"], stored["tax_number"],
            stored["currency"]) == (0, "SUP-0007", "0113 496 0000", "DE-123", "EUR")
    card = door.act(eng, "change_supplier", {"supplier": "Acme", "payment_days": 14}, owner)
    assert _rows(card)["Payment days"]["value"] == "0 → 14"


def test_supplier_hold_card_and_audit(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    card = door.act(eng, "change_supplier",
                    {"supplier": "Acme", "on_hold": True, "hold_until": "2026-12-15"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["On hold"]["value"] == "no → yes"
    assert rows["Hold until"]["value"] == "none → 15 Dec 2026"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    stored = _party(eng, "Acme")
    assert stored["on_hold"] is True and stored["hold_until"] == date(2026, 12, 15)
    with eng.connect() as conn:
        detail = conn.execute(select(m.audit_log.c.detail).where(
            m.audit_log.c.action == "change_supplier").order_by(
            m.audit_log.c.id.desc())).scalars().first()
    import json

    assert json.loads(detail) == {"on_hold": {"old": False, "new": True},
                                  "hold_until": {"old": None, "new": "2026-12-15"}}


def test_hold_date_needs_a_hold_and_a_future_day(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    out = door.act(eng, "change_supplier", {"supplier": "Acme", "hold_until": "2026-12-15"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_hold_date"
    assert out["text"] == "A hold date needs a hold."
    out = door.act(eng, "change_supplier",
                   {"supplier": "Acme", "on_hold": True, "hold_until": "2026-11-15"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_hold_date"
    assert out["text"] == "A hold date must be after today."
    out = door.act(eng, "change_supplier",
                   {"supplier": "Acme", "on_hold": False, "hold_until": "2026-12-15"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_hold_date"
    assert out["text"] == "A hold date needs a hold."


def test_lifting_the_hold_clears_its_date(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    _play(eng, owner, "change_supplier",
          {"supplier": "Acme", "on_hold": True, "hold_until": "2026-12-15"})
    card = door.act(eng, "change_supplier", {"supplier": "Acme", "on_hold": False}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["On hold"]["value"] == "yes → no"
    assert rows["Hold until"]["value"] == "15 Dec 2026 → none"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    stored = _party(eng, "Acme")
    assert stored["on_hold"] is False and stored["hold_until"] is None
