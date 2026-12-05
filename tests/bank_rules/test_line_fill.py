"""A rule fills the line entry card, through the entry path on fresh books."""
from __future__ import annotations

from decimal import Decimal

import pytest
from conftest import drop_everything, empty_books
from sqlalchemy import select

from erpclaw_core import db, door, models as m, setup


def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


CSV = "date,amount,description,reference\n2026-11-07,-12.00,Monthly fee,FEE-NOV\n"


def test_rule_fills_card_and_posts(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Monthly fee", "text": "Monthly fee",
        "entry_kind": "expense", "account": "6300"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1}, owner)
    assert card["kind"] == "card", card
    filled = {(e["field"], e["value"]) for e in card["filled_in"]}
    assert ("entry_kind", "expense") in filled
    assert ("to_account", "6300 Office Supplies") in filled
    assert ("rule", "Monthly fee") in filled
    posted = approve(engine, owner, card)
    assert posted["data"] == {"number": "JE-2026-00001"}
    with engine.connect() as conn:
        posting = dict(conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == "journal",
            m.posting.c.voucher_id == "JE-2026-00001")).mappings().one())
        rows = list(conn.execute(select(
            m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit,
            m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings())
    assert [(r["number"], r["functional_debit"], r["functional_credit"]) for r in rows] == [
        ("6300", Decimal("12.00"), Decimal("0.00")),
        ("1100", Decimal("0.00"), Decimal("12.00"))]
