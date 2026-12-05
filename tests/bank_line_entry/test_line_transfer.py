"""A transfer from a bank line, through the door on fresh books."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_bank import tables as t
from erpclaw_core import door
from erpclaw_core import models as m

import pytest
from conftest import drop_everything, empty_books
from service_doubles import plant_services

from erpclaw_core import db, setup

def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def rows_by_label(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).extend(row["amounts"])
    return out


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    plant_services(monkeypatch)
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


CSV = "date,amount,description,reference\n2026-11-05,-500.00,Transfer to savings,MOVE-1\n"


def _statement(engine, name):
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement).where(
            t.statement.c.name == name)).mappings().one())


def _posting_lines(engine, voucher_type, voucher_id):
    le, p, a = m.ledger_entry, m.posting, m.account
    with engine.connect() as conn:
        posting = dict(conn.execute(select(p).where(
            p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)).mappings().one())
        rows = conn.execute(select(
            a.c.number, le.c.functional_debit, le.c.functional_credit).join(
            a, a.c.id == le.c.account_id).where(
            le.c.posting_id == posting["id"]).order_by(le.c.line_no)).mappings().all()
        return [dict(r) for r in rows]


def test_transfer_posts_and_matches(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_account", {
        "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "transfer", "to_account": "1110"}, owner)
    assert card["kind"] == "card", card
    figures = rows_by_label(card)
    assert figures["Line amount"] == ["-500.00"]
    assert figures["Posted"] == ["500.00"]
    assert [b["amount"] for b in card["books"]] == ["500.00", "500.00"]
    posted = approve(engine, owner, card)
    assert posted["data"] == {"number": "TR-2026-00001"}
    lines = _posting_lines(engine, "transfer", "TR-2026-00001")
    assert [(r["number"], r["functional_debit"], r["functional_credit"]) for r in lines] == [
        ("1110", Decimal("500.00"), Decimal("0.00")),
        ("1100", Decimal("0.00"), Decimal("500.00"))]
    with engine.connect() as conn:
        line = dict(conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == _statement(engine, "november.csv")["id"],
            t.statement_line.c.line_no == 1)).mappings().one())
        assert line["status"] == "matched"
        links = list(conn.execute(select(t.link)).mappings())
        assert len(links) == 1


def test_deposit_transfer_comes_in(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_account", {
        "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-05,200.00,Transfer in,MOVE-2\n"},
        owner))
    posted = approve(engine, owner, door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "transfer", "to_account": "1110"}, owner))
    assert posted["data"] == {"number": "TR-2026-00001"}
    lines = _posting_lines(engine, "transfer", "TR-2026-00001")
    assert [(r["number"], r["functional_debit"], r["functional_credit"]) for r in lines] == [
        ("1100", Decimal("200.00"), Decimal("0.00")),
        ("1110", Decimal("0.00"), Decimal("200.00"))]


def test_same_account_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "transfer", "to_account": "1100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "same_account"), refused
