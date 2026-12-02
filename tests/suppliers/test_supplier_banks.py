"""Supplier bank accounts and the supplier read, through the door."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_purchases import tables as t

TODAY = "2026-11-15"
IBAN = "DE75512108001245126199"
BIC = "BFSWDE33"
GROUPED = "DE75 5121 0800 1245 1261 99"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bank Test Co", "currency": "USD",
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


def _banks(eng, supplier_name):
    with eng.connect() as conn:
        sid = conn.execute(select(m.party.c.id).where(
            m.party.c.name == supplier_name)).scalar_one()
        return [dict(r) for r in conn.execute(select(t.supplier_bank).where(
            t.supplier_bank.c.supplier_id == sid)).mappings()]


def test_set_new_bank_card_result_and_stored_row(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    card = door.act(eng, "set_supplier_bank", {
        "supplier": "Acme", "label": "main", "account_name": "Acme Ltd",
        "account_number": "1245126199", "iban": IBAN, "bic": BIC}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Set a supplier bank account"
    rows = _rows(card)
    assert rows["Supplier"]["value"] == "Acme"
    assert rows["Bank"]["value"] == "main (new)"
    assert rows["Account name"]["value"] == "Acme Ltd"
    assert rows["Account number"]["value"] == "1245126199"
    assert rows["IBAN"]["value"] == GROUPED
    assert rows["BIC"]["value"] == BIC
    assert len(card["books"]) == 1
    assert card["books"][0]["text"] == "Nothing is posted."
    assert card["books"][0]["amount"] is None
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Set bank account main of Acme."
    assert posted["data"] == {"supplier": "Acme", "label": "main"}
    stored = _banks(eng, "Acme")
    assert len(stored) == 1
    assert (stored[0]["label"], stored[0]["account_name"], stored[0]["number"],
            stored[0]["iban"], stored[0]["bic"]) == ("main", "Acme Ltd", "1245126199", IBAN, BIC)


def test_existing_label_is_replaced_old_to_new(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    _play(eng, owner, "set_supplier_bank",
          {"supplier": "Acme", "label": "main", "iban": IBAN, "bic": BIC})
    card = door.act(eng, "set_supplier_bank",
                    {"supplier": "Acme", "label": "MAIN", "account_number": "999",
                     "bic": "DEUTDEFF"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Bank"]["value"] == "main"
    assert rows["Account number"]["value"] == "none → 999"
    assert rows["IBAN"]["value"] == f"{GROUPED} → none"
    assert rows["BIC"]["value"] == f"{BIC} → DEUTDEFF"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    stored = _banks(eng, "Acme")
    assert len(stored) == 1
    assert (stored[0]["label"], stored[0]["number"], stored[0]["iban"],
            stored[0]["bic"]) == ("main", "999", None, "DEUTDEFF")


def test_bank_details_iban_and_bic_checks(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    out = door.act(eng, "set_supplier_bank",
                   {"supplier": "Acme", "label": "main", "account_name": "Acme Ltd"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bank_details_missing"
    assert out["text"] == "A bank account needs an account number, an IBAN or a BIC."
    swapped = "DE75512108001245216199"
    assert swapped != IBAN
    out = door.act(eng, "set_supplier_bank",
                   {"supplier": "Acme", "label": "main", "iban": swapped}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bank_iban_invalid"
    assert out["text"] == "That IBAN does not check out."
    out = door.act(eng, "set_supplier_bank",
                   {"supplier": "Acme", "label": "main", "bic": "NOTABIC99"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bank_bic_invalid"
    assert out["text"] == "That BIC does not check out."
    out = door.act(eng, "set_supplier_bank",
                   {"supplier": "Unknown Supplier", "label": "main", "bic": BIC}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "supplier_unknown"


def test_sixth_bank_refuses(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    for num in range(1, 6):
        _play(eng, owner, "set_supplier_bank",
              {"supplier": "Acme", "label": f"acc{num}", "account_number": str(num)})
    out = door.act(eng, "set_supplier_bank",
                   {"supplier": "Acme", "label": "extra", "account_number": "6"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "too_many_banks"
    assert out["text"] == "Acme has 5 bank accounts, the most a supplier can have."


def test_get_supplier_shows_record_hold_and_banks(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {
        "name": "Acme", "code": "SUP-0007", "email": "buy@acme.example",
        "phone": "0113 496 0000", "city": "Leeds", "tax_number": "DE-123",
        "currency": "EUR", "payment_days": 30})
    _play(eng, owner, "change_supplier",
          {"supplier": "Acme", "on_hold": True, "hold_until": "2026-12-15"})
    _play(eng, owner, "set_supplier_bank",
          {"supplier": "Acme", "label": "main", "iban": IBAN, "bic": BIC})
    with eng.begin() as conn:
        sid = conn.execute(select(m.party.c.id).where(
            m.party.c.name == "Acme")).scalar_one()
        cid = conn.execute(select(m.party.c.company_id).where(
            m.party.c.id == sid)).scalar_one()
        conn.execute(t.supplier_profile.insert().values(
            id="profile-acme", company_id=cid, supplier_id=sid,
            type="goods", note="Prefers delivery on Fridays."))
    out = door.act(eng, "get_supplier", {"supplier": "Acme"}, owner)
    assert out["kind"] == "read", out
    assert out["text"].splitlines() == [
        "Acme (SUP-0007)",
        "Email: buy@acme.example",
        "Phone: 0113 496 0000",
        "City: Leeds",
        "Tax number: DE-123",
        "Currency: EUR",
        "Payment days: 30",
        "On hold: yes, until 15 Dec 2026",
        "Type: goods",
        "Note: Prefers delivery on Fridays.",
        f"Bank main: IBAN {GROUPED}, BIC {BIC}"]
    assert out["data"] == {
        "name": "Acme", "code": "SUP-0007", "email": "buy@acme.example",
        "phone": "0113 496 0000", "city": "Leeds", "tax_number": "DE-123",
        "currency": "EUR", "payment_days": 30, "on_hold": True,
        "hold_until": "2026-12-15", "type": "goods",
        "note": "Prefers delivery on Fridays.",
        "banks": [{"label": "main", "account_name": None, "account_number": None,
                   "iban": GROUPED, "bic": BIC}]}


def test_get_supplier_empty_fields_and_standard_days(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    out = door.act(eng, "get_supplier", {"supplier": "Acme"}, owner)
    assert out["kind"] == "read", out
    assert out["text"].splitlines() == [
        "Acme (SUP-0001)",
        "Email: none",
        "Phone: none",
        "City: none",
        "Tax number: none",
        "Currency: none",
        "Payment days: 30 (standard)",
        "On hold: no"]
    assert out["data"]["banks"] == []
    assert out["data"]["hold_until"] is None
    out = door.act(eng, "get_supplier", {"supplier": "Unknown Supplier"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "supplier_unknown"
