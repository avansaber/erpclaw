"""The submit card of a taxed draft with a discount shows the lines' net.

`preview_submit` worked Net out as the stored total plus the discount, which holds
only without tax (a taxed draft's stored total holds its tax). Now Net is the
sum of the draft's line amounts, the same figure the create card shows.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _posting_lines(eng, voucher_type, voucher_id):
    """(account number, side, amount, party name) of a posting, in line order."""
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(a.c.number, le.c.debit, le.c.credit, party.c.name)
                            .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
                            .outerjoin(party, party.c.id == le.c.party_id)
                            .where(p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)
                            .order_by(le.c.line_no)).all()
    return [(r.number, "debit" if r.debit else "credit", r.debit or r.credit, r.name) for r in rows]


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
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


def test_taxed_draft_with_a_percent_discount_shows_the_lines_net(books):
    eng, owner = books
    _, draft = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "submit": False, "discount_percent": 10,
        "items": [{"item": "Checkup", "quantity": "3", "taxes": ["VAT"]}]})
    card = door.act(eng, "submit_invoice", {"invoice": draft["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Net"] == "270.00 USD", card["rows"]
    assert rows["Discount"] == "27.00 USD (10%)", card["rows"]
    assert rows["Total"] == "291.60 USD", card["rows"]
    assert rows["Untaxed"] == "243.00 USD", card["rows"]
    assert rows["Tax"] == "VAT on 243.00 = 48.60", card["rows"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    from erpclaw_sales import tables as t
    with eng.connect() as conn:
        inv = dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == draft["data"]["number"])).mappings().one())
    assert _posting_lines(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", Decimal("291.60"), "Bright Dental"),
        ("4100", "credit", Decimal("243.00"), None),
        ("2210", "credit", Decimal("48.60"), None)]


def test_untaxed_draft_with_a_discount_shows_net_as_today(books):
    eng, owner = books
    _, draft = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "submit": False, "discount_amount": "27.00",
        "items": [{"item": "Checkup", "quantity": "3"}]})
    card = door.act(eng, "submit_invoice", {"invoice": draft["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Net"] == "270.00 USD", card["rows"]
    assert rows["Discount"] == "27.00 USD", card["rows"]
    assert rows["Total"] == "243.00 USD", card["rows"]


def test_foreign_taxed_draft_with_a_discount_shows_net_in_both_moneys(books):
    eng, owner = books
    _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "2", "date": TODAY})
    _, draft = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "submit": False, "discount_percent": 10,
        "currency": "EUR",
        "items": [{"item": "Checkup", "quantity": "3", "rate": "90.00", "taxes": ["VAT"]}]})
    card = door.act(eng, "submit_invoice", {"invoice": draft["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Net"] == "270.00 EUR = 540.00 USD", card["rows"]
    assert rows["Discount"] == "27.00 EUR = 54.00 USD (10%)", card["rows"]
    assert rows["Total"] == "291.60 EUR = 583.20 USD", card["rows"]
    assert rows["Untaxed"] == "243.00 EUR = 486.00 USD", card["rows"]


def test_draft_without_a_discount_shows_no_net_row(books):
    eng, owner = books
    _, draft = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "submit": False,
        "items": [{"item": "Checkup", "quantity": "3", "taxes": ["VAT"]}]})
    card = door.act(eng, "submit_invoice", {"invoice": draft["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert "Net" not in rows, card["rows"]
    assert rows["Total"] == "324.00 USD", card["rows"]
