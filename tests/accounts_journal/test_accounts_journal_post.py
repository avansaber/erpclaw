"""Manual journal entries through the door, on made-up books with the test mark."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id

ACCOUNTS = [  # number, name, root, parent group; inserted directly
    ("1390", "Accumulated Depreciation", "asset", "1000"),
    ("1110", "Cash", "asset", "1000"),
    ("6020", "Travel", "expense", "6000"),
    ("6030", "Meals", "expense", "6000"),
    ("6040", "Depreciation", "expense", "6000"),
    ("6050", "Postage", "expense", "6000"),
]


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Journal Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        with eng.begin() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
            groups = dict(conn.execute(select(m.account.c.number, m.account.c.id).where(
                m.account.c.company_id == cid, m.account.c.number.in_(["1000", "6000"]))).all())
            for number, name, root, parent in ACCOUNTS:
                conn.execute(m.account.insert().values(
                    id=new_id(), company_id=cid, number=number, name=name, root_type=root,
                    account_type=None, is_group=False, parent_id=groups[parent], frozen=False))
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _balances(eng):
    """Per account number: (debit total, credit total) over the ledger."""
    out = {}
    with eng.connect() as conn:
        rows = conn.execute(select(m.account.c.number, m.ledger_entry.c.functional_debit,
                                   m.ledger_entry.c.functional_credit).join(
            m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id)).all()
    for number, debit, credit in rows:
        debit_total, credit_total = out.get(number, (Decimal("0"), Decimal("0")))
        out[number] = (debit_total + debit, credit_total + credit)
    return out


def _postings(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.posting).order_by(m.posting.c.seq)).mappings()]


def test_two_line_journal_card_and_posting(books):
    eng, owner = books
    assert door.books_marked(eng) is True
    before = snapshot(eng)
    card = door.act(eng, "record_journal", {
        "date": "2026-01-31", "memo": "January depreciation",
        "lines": [{"account": "6040", "debit": "300.00", "credit": None},
                  {"account": "1390", "debit": None, "credit": "300.00"}]}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Record a journal entry"
    assert "JE-" not in str(card["rows"]) + str(card["books"]), "the card shows no number"
    rows = _rows(card)
    assert rows["Date"]["value"] == "31 Jan 2026"
    assert rows["Memo"]["value"] == "January depreciation"
    journal_lines = [row for row in card["rows"] if row["label"] == "Line"]
    assert [row["value"] for row in journal_lines] == [
        "Debit 300.00 on 6040 Depreciation", "Credit 300.00 on 1390 Accumulated Depreciation"]
    assert journal_lines[0]["amounts"] == ["300.00"]
    assert journal_lines[1]["amounts"] == ["300.00"]
    assert rows["Total debit"]["value"] == "300.00 USD"
    assert rows["Total debit"]["amounts"] == ["300.00"]
    assert rows["Total credit"]["value"] == "300.00 USD"
    assert rows["Total credit"]["amounts"] == ["300.00"]
    assert card["books"] == [
        {"text": "Depreciation (6040) +300.00", "amount": "300.00"},
        {"text": "Accumulated Depreciation (1390) -300.00", "amount": "300.00"}]
    assert card.get("filled_in", []) == []
    diff = changes(before, snapshot(eng))
    assert set(diff) == {"approval"}, diff
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "JE-2026-00001", "total": "300.00"}
    assert posted["text"] == "Posted journal JE-2026-00001: 300.00 USD on 2026-01-31."
    assert posted["amounts"] == [{"what": "total", "of": "JE-2026-00001", "value": "300.00", "currency": "USD"}]
    assert len(posted["ledger"]) == 1
    entry = posted["ledger"][0]
    assert entry["voucher_type"] == "journal"
    assert entry["date"] == "2026-01-31"
    assert entry["lines"] == [
        {"account": "6040", "name": "Depreciation", "side": "debit", "amount": "300.00", "party": None},
        {"account": "1390", "name": "Accumulated Depreciation", "side": "credit", "amount": "300.00", "party": None}]
    assert _balances(eng)["6040"] == (Decimal("300.00"), Decimal("0"))
    assert _balances(eng)["1390"] == (Decimal("0"), Decimal("300.00"))
    with eng.connect() as conn:
        audits = conn.execute(select(m.audit_log).where(m.audit_log.c.action == "record_journal")).mappings().all()
    assert len(audits) == 1
    assert "JE-2026-00001" in (audits[0]["detail"] or "")
    again = door.approve(eng, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted", again
    assert again["data"] == {"number": "JE-2026-00001", "total": "300.00"}
    assert len(_postings(eng)) == 1, "a repeated approve never posts twice"


def test_cash_bank_vector_posts(books):
    eng, owner = books
    card = door.act(eng, "record_journal", {
        "date": "2026-02-10", "memo": "Cash to bank",
        "lines": [{"account": "1100", "debit": "100.00", "credit": None},
                  {"account": "1110", "debit": None, "credit": "100.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "JE-2026-00001", "total": "100.00"}
    assert [(line["account"], line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]] == [
        ("1100", "debit", "100.00"), ("1110", "credit", "100.00")]


def test_four_line_vector_posts_with_matching_totals(books):
    eng, owner = books
    card = door.act(eng, "record_journal", {
        "date": "2026-03-15", "memo": "March expenses",
        "lines": [{"account": "6020", "debit": "500.00", "credit": None},
                  {"account": "6030", "debit": "1000.00", "credit": None},
                  {"account": "6050", "debit": "150.00", "credit": None},
                  {"account": "1100", "debit": None, "credit": "1650.00"}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Total debit"]["amounts"] == ["1650.00"]
    assert rows["Total credit"]["amounts"] == ["1650.00"]
    assert [book["amount"] for book in card["books"]] == ["500.00", "1000.00", "150.00", "1650.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "JE-2026-00001", "total": "1650.00"}
    assert [(line["account"], line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]] == [
        ("6020", "debit", "500.00"), ("6030", "debit", "1000.00"),
        ("6050", "debit", "150.00"), ("1100", "credit", "1650.00")]


def test_missing_date_defaults_to_today(books):
    eng, owner = books
    today = door.books(eng)["today"]
    card = door.act(eng, "record_journal", {
        "memo": "No date sent",
        "lines": [{"account": "6040", "debit": "10.00", "credit": None},
                  {"account": "1100", "debit": None, "credit": "10.00"}]}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{"field": "date", "value": today, "why": "today",
                                  "text": f"{today}: you did not send date, so today is used."}]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["ledger"][0]["date"] == today


def test_second_journal_takes_next_gapless_number(books):
    eng, owner = books
    for memo in ("First", "Second"):
        card = door.act(eng, "record_journal", {
            "date": "2026-04-01", "memo": memo,
            "lines": [{"account": "6040", "debit": "5.00", "credit": None},
                      {"account": "1100", "debit": None, "credit": "5.00"}]}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
    assert [p["voucher_id"] for p in _postings(eng)] == ["JE-2026-00001", "JE-2026-00002"]
