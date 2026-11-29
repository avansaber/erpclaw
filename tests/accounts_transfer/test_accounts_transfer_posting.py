"""record_transfer posts a two-line transfer journal between bank accounts.

Fresh made-up books with the test mark, driven through the door
(``door.act``, ``door.approve``). The 1110 cash account is inserted directly
into the ``account`` table with role ``bank``; the opening bank balance is a
plain opening posting.
"""
from __future__ import annotations

import os
import sys
from datetime import date
from decimal import Decimal

sys.path.insert(0, "tests")

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Transfer Co")
        db.mark_demo(eng, db.EVAL_MARK)
        _add_cash(eng)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _add_cash(eng) -> None:
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        parent = ledger.account_by_number(ctx, "1000")
        conn.execute(m.account.insert().values(
            id=new_id(), company_id=ctx.company_id, number="1110", name="Cash on Hand",
            root_type="asset", account_type="bank", is_group=False,
            parent_id=parent["id"], frozen=False, normal_side="debit"))


def _seed_bank(eng, amount: str = "5020.00") -> None:
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        bank = ledger.account_by_number(ctx, "1100")
        equity = ledger.account_by_type(ctx, "opening_balance")
        ledger.post(ctx, date(2025, 1, 1), "opening", "seed-open-1",
                    [ledger.Line(bank["id"], debit=Decimal(amount)),
                     ledger.Line(equity["id"], credit=Decimal(amount))])


def _balance(eng, number: str) -> Decimal:
    with eng.connect() as conn:
        rows = conn.execute(
            select(m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit)
            .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
            .where(m.account.c.number == number)).all()
    return sum((d - c for d, c in rows), Decimal("0"))


def _lines(posted) -> list[tuple[str, str, str]]:
    return [(ln["account"], ln["side"], ln["amount"])
            for posting in posted["ledger"] for ln in posting["lines"]]


def _transfer(eng, owner, fields) -> tuple[dict, dict]:
    card = door.act(eng, "record_transfer", dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def test_transfer_moves_1000_from_bank_to_cash(books):
    _seed_bank(books)
    owner = door.person(books)
    fields = {"source": "1100", "destination": "1110", "amount": "1000.00", "date": "2026-01-12"}
    before = snapshot(books)
    card = door.act(books, "record_transfer", fields, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Record a transfer"
    assert card["currency"] == "USD"
    assert [(r["label"], r["value"]) for r in card["rows"]] == [
        ("Company", "Transfer Co"),
        ("From", "1100 Bank"),
        ("To", "1110 Cash on Hand"),
        ("Date", "12 Jan 2026"),
        ("Amount", "1,000.00 USD")]
    assert [r["amounts"] for r in card["rows"]] == [[], [], [], [], ["1000.00"]]
    assert card["books"] == [
        {"text": "1110 Cash on Hand: debit 1,000.00 USD", "amount": "1000.00"},
        {"text": "1100 Bank: credit 1,000.00 USD", "amount": "1000.00"}]
    assert card["filled_in"] == []
    assert card["business_date"] == os.environ["ERPCLAW_TODAY"]
    diff = changes(before, snapshot(books))
    assert set(diff) == {"approval"}, diff
    assert len(diff["approval"]["added"]) == 1

    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "TR-2026-00001", "amount": "1000.00"}
    assert posted["text"] == ("Moved 1,000.00 USD from 1100 Bank to 1110 Cash on Hand "
                              "on 12 Jan 2026 (TR-2026-00001).")
    assert posted["amounts"] == [{"what": "amount", "of": "TR-2026-00001",
                                  "value": "1000.00", "currency": "USD"}]
    assert len(posted["ledger"]) == 1
    assert posted["ledger"][0]["voucher_type"] == "transfer"
    assert posted["ledger"][0]["date"] == "2026-01-12"
    assert _lines(posted) == [("1110", "debit", "1000.00"), ("1100", "credit", "1000.00")]
    with books.connect() as conn:
        row = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == "transfer")).mappings().one()
        assert row["voucher_id"] == "TR-2026-00001"
        assert row["operation_key"] is not None
    assert str(_balance(books, "1100")) == "4020.00"
    assert str(_balance(books, "1110")) == "1000.00"


def test_transfer_100_by_name_posts_debit_cash_credit_bank(books):
    """The ERPNext vector: 100 from bank to cash, named in the owner's words."""
    owner = door.person(books)
    _, posted = _transfer(books, owner, {"source": "bank", "destination": "cash",
                                         "amount": "100.00", "date": "2026-01-12"})
    assert _lines(posted) == [("1110", "debit", "100.00"), ("1100", "credit", "100.00")]
    assert posted["data"] == {"number": "TR-2026-00001", "amount": "100.00"}


def test_second_transfer_takes_the_next_number(books):
    owner = door.person(books)
    _, first = _transfer(books, owner, {"source": "1100", "destination": "1110",
                                        "amount": "100.00", "date": "2026-01-12"})
    assert first["data"]["number"] == "TR-2026-00001"
    _, second = _transfer(books, owner, {"source": "1100", "destination": "1110",
                                         "amount": "50.00", "date": "2026-01-12"})
    assert second["data"] == {"number": "TR-2026-00002", "amount": "50.00"}
    assert _lines(second) == [("1110", "debit", "50.00"), ("1100", "credit", "50.00")]


def test_missing_date_defaults_to_today(books):
    owner = door.person(books)
    today = date.fromisoformat(os.environ["ERPCLAW_TODAY"])
    card = door.act(books, "record_transfer",
                    {"source": "1100", "destination": "1110", "amount": "10.00"}, owner)
    assert card["kind"] == "card", card
    rows = {r["label"]: r for r in card["rows"]}
    assert rows["Date"]["value"] == f"{today:%d %b %Y}"
    assert [(e["field"], e["value"]) for e in card["filled_in"]] == [("date", today.isoformat())]
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["ledger"][0]["date"] == today.isoformat()


def test_repeated_approve_posts_once_and_reads_back(books):
    owner = door.person(books)
    card = door.act(books, "record_transfer",
                    {"source": "1100", "destination": "1110", "amount": "25.00",
                     "date": "2026-01-12"}, owner)
    assert card["kind"] == "card", card
    first = door.approve(books, card["card_id"], card["digest"], owner)
    assert first["kind"] == "posted", first
    again = door.approve(books, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted", again
    assert again["data"] == first["data"] == {"number": "TR-2026-00001", "amount": "25.00"}
    with books.connect() as conn:
        count = conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "transfer")).all()
        assert len(count) == 1
        key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
        found = REGISTRY.contracts["record_transfer"].find_by_operation_key(
            company_ctx(conn), key)
        assert found is not None
        assert (found.text, found.data) == (first["text"], first["data"])
        assert REGISTRY.contracts["record_transfer"].find_by_operation_key(
            company_ctx(conn), "00000000-0000-0000-0000-000000000000") is None
