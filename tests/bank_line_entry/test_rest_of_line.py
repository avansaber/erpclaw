"""The entry from a bank line books what is left of the line, a pair of the engine gives way to it, and a line that
no closing counts can be booked, also in a closed file. Fresh made-up books, through the door."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import new_id


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-30")
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def journal_out(engine, owner, day, amount):
    """A payment out of the bank account 1100 in the books: the books line that a bank line may pair with."""
    return approve(engine, owner, door.act(engine, "record_journal", {"date": day, "lines": [
        {"account": "6200", "debit": amount}, {"account": "1100", "credit": amount}]}, owner))


def import_file(engine, owner, name, rows):
    content = "date,amount,description,reference\n" + "".join(f"{d},{a},{text},{ref}\n" for d, a, text, ref in rows)
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": name, "content": content}, owner))


def bank_books_line(engine, number):
    """(posting id, books line number) of the bank line of the journal with this number."""
    with engine.connect() as conn:
        bank = conn.execute(select(m.account.c.id).where(m.account.c.number == "1100")).scalar_one()
        posting = conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "journal", m.posting.c.voucher_id == number)).scalar_one()
        line_no = conn.execute(select(m.ledger_entry.c.line_no).where(
            m.ledger_entry.c.posting_id == posting, m.ledger_entry.c.account_id == bank)).scalar_one()
    return posting, line_no


def pair(engine, line_no, posting_id, books_line_no, amount, kind):
    with engine.begin() as conn:
        line_id = conn.execute(select(t.statement_line.c.id).where(
            t.statement_line.c.line_no == line_no)).scalar_one()
        conn.execute(t.link.insert().values(
            id=new_id(), company_id=conn.execute(select(m.company.c.id)).scalar_one(), statement_line_id=line_id,
            currency="USD", posting_id=posting_id, books_line_no=books_line_no,
            allocated_amount=Decimal(amount), clearance_date=None, pair_kind=kind))


def links_of(engine, line_no):
    with engine.connect() as conn:
        rows = conn.execute(select(t.link).join(
            t.statement_line, t.statement_line.c.id == t.link.c.statement_line_id).where(
            t.statement_line.c.line_no == line_no).order_by(t.link.c.id)).mappings().all()
        status = conn.execute(select(t.statement_line.c.status).where(
            t.statement_line.c.line_no == line_no)).scalar_one()
    return [dict(r) for r in rows], status


def expense(engine, owner, line_no, name="november.csv"):
    return door.act(engine, "post_line_entry", {
        "account": "1100", "statement": name, "line_no": line_no,
        "entry_kind": "expense", "to_account": "6300"}, owner)


def test_part_of_500_then_the_entry_books_the_12_that_is_left(books):
    engine, owner = books
    number = journal_out(engine, owner, "2026-11-05", "500.00")["data"]["number"]
    import_file(engine, owner, "november.csv", [("2026-11-05", "-512.00", "Rent and fee", "R-1")])
    posting, no = bank_books_line(engine, number)
    pair(engine, 1, posting, no, "-500.00", "part")
    card = expense(engine, owner, 1)
    assert card["kind"] == "card", card
    assert any("12.00" in w["text"] if isinstance(w, dict) else "12.00" in w for w in card["warnings"]), card
    posted = approve(engine, owner, card)
    assert "12.00" in posted["text"] and "512.00" not in posted["text"], posted
    pairs, status = links_of(engine, 1)
    assert sorted((p["pair_kind"], Decimal(p["allocated_amount"])) for p in pairs) == [
        ("entry", Decimal("-12.00")), ("part", Decimal("-500.00"))]
    assert status == "matched"
    with engine.connect() as conn:
        spent = conn.execute(select(m.ledger_entry.c.debit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "6300")).scalars().all()
    assert [Decimal(x) for x in spent] == [Decimal("12.00")]


def test_a_fee_holds_check_101_the_entry_for_the_fee_then_the_check_pairs(books):
    engine, owner = books
    check = journal_out(engine, owner, "2026-11-05", "15.00")["data"]["number"]
    import_file(engine, owner, "november.csv", [
        ("2026-11-05", "-15.00", "SERVICE FEE", "FEE-1"), ("2026-11-06", "-15.00", "CHECK 101", "101")])
    posting, no = bank_books_line(engine, check)
    pair(engine, 1, posting, no, "-15.00", "equal")           # the engine paired the fee with check 101
    with engine.begin() as conn:
        conn.execute(t.statement_line.update().where(t.statement_line.c.line_no == 1).values(status="matched"))
    approve(engine, owner, expense(engine, owner, 1))
    fee_pairs, status = links_of(engine, 1)
    assert status == "matched"
    assert [(p["pair_kind"], Decimal(p["allocated_amount"])) for p in fee_pairs] == [("entry", Decimal("-15.00"))]
    assert fee_pairs[0]["posting_id"] != posting       # the fee has its own entry, not check 101
    # now check 101 is free for its own bank line
    approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv", "statement_date": "2026-11-30",
        "closing_balance": "-30.00"}, owner))
    check_pairs, status = links_of(engine, 2)
    assert status == "matched"
    assert [(p["posting_id"], p["books_line_no"]) for p in check_pairs] == [(posting, no)]


def test_a_line_after_the_day_of_a_closing_can_be_booked_in_the_closed_file(books):
    engine, owner = books
    import_file(engine, owner, "november.csv", [
        ("2026-11-07", "-12.00", "Monthly fee", "FEE-NOV"), ("2026-11-20", "-5.00", "Extra", "EX-1")])
    approve(engine, owner, expense(engine, owner, 1))
    approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv", "statement_date": "2026-11-15",
        "closing_balance": "-12.00"}, owner))
    with engine.connect() as conn:
        assert conn.execute(select(t.statement.c.status)).scalar_one() == "reconciled"
    posted = approve(engine, owner, expense(engine, owner, 2))
    assert "5.00" in posted["text"]
    pairs, status = links_of(engine, 2)
    assert status == "matched" and [p["pair_kind"] for p in pairs] == ["entry"]
    with engine.connect() as conn:
        assert conn.execute(select(t.statement.c.status)).scalar_one() == "reconciled"


def test_a_closing_that_counts_the_line_refuses_the_entry_until_it_is_open_again(books):
    engine, owner = books
    import_file(engine, owner, "november.csv", [
        ("2026-11-07", "-12.00", "Monthly fee", "FEE-NOV"), ("2026-11-10", "-5.00", "Extra", "EX-1")])
    approve(engine, owner, expense(engine, owner, 1))
    journal_out(engine, owner, "2026-11-10", "5.00")   # line 2 pairs with it, so nothing up to the day is open
    approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv", "statement_date": "2026-11-30",
        "closing_balance": "-17.00"}, owner))
    refused = expense(engine, owner, 2)
    assert (refused["kind"], refused["code"]) == ("refusal", "line_counted"), refused
    assert "30 Nov 2026" in refused["text"] and "reopen_statement" in refused["text"]
    # a closing that came before this line did not count it: the pair of the engine gives way to the entry
    with engine.begin() as conn:
        conn.execute(t.run.update().values(lines_to=conn.execute(
            select(t.statement.c.created_at)).scalar_one().replace(year=2000)))
    approve(engine, owner, expense(engine, owner, 2))


def test_a_line_paired_in_part_still_warns_that_it_may_repeat_a_line_of_another_file(books):
    engine, owner = books
    number = journal_out(engine, owner, "2026-11-05", "500.00")["data"]["number"]
    import_file(engine, owner, "november.csv", [("2026-11-05", "-512.00", "Rent and fee", "R-1")])
    import_file(engine, owner, "again.csv", [("2026-11-05", "-512.00", "Rent and fee", "R-2")])
    posting, no = bank_books_line(engine, number)
    with engine.connect() as conn:
        line_id = conn.execute(select(t.statement_line.c.id).join(
            t.statement, t.statement.c.id == t.statement_line.c.statement_id).where(
            t.statement.c.name == "november.csv")).scalar_one()
    with engine.begin() as conn:
        conn.execute(t.link.insert().values(
            id=new_id(), company_id=conn.execute(select(m.company.c.id)).scalar_one(), statement_line_id=line_id,
            currency="USD", posting_id=posting, books_line_no=no, allocated_amount=Decimal("-500.00"),
            clearance_date=None, pair_kind="part"))
    card = expense(engine, owner, 1)
    assert card["kind"] == "card", card
    texts = [w["text"] if isinstance(w, dict) else w for w in card["warnings"]]
    assert any("may repeat again.csv line 1" in x for x in texts), texts
    assert any("books the rest" in x and "12.00" in x for x in texts), texts


def test_a_closing_of_the_earlier_rule_counts_every_line_up_to_its_day_and_refuses_the_entry(books):
    engine, owner = books
    import_file(engine, owner, "november.csv", [
        ("2026-11-07", "-12.00", "Monthly fee", "FEE-NOV"), ("2026-11-10", "-5.00", "Extra", "EX-1")])
    approve(engine, owner, expense(engine, owner, 1))
    journal_out(engine, owner, "2026-11-10", "5.00")
    approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv", "statement_date": "2026-11-30",
        "closing_balance": "-17.00"}, owner))
    with engine.begin() as conn:
        conn.execute(t.run.update().values(lines_to=None))      # a closing made by the earlier rule
    refused = expense(engine, owner, 2)
    assert (refused["kind"], refused["code"]) == ("refusal", "line_counted"), refused
    assert "30 Nov 2026" in refused["text"] and "reopen_statement" in refused["text"]
    assert "2026-11-30" not in refused["text"]
    with engine.connect() as conn:       # the closed sum stays
        assert Decimal(conn.execute(select(t.run.c.closing_balance)).scalar_one()) == Decimal("-17.00")


def test_the_refusal_names_the_closing_that_counts_the_line(books):
    engine, owner = books
    import_file(engine, owner, "november.csv", [
        ("2026-11-07", "-12.00", "Monthly fee", "FEE-NOV"), ("2026-11-10", "-5.00", "Extra", "EX-1")])
    import_file(engine, owner, "early.csv", [("2026-11-01", "-1.00", "Early", "E-1")])
    approve(engine, owner, expense(engine, owner, 1))
    journal_out(engine, owner, "2026-11-10", "5.00")
    journal_out(engine, owner, "2026-11-01", "1.00")
    approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv", "statement_date": "2026-11-30",
        "closing_balance": "-18.00"}, owner))
    # an earlier closing, of 20 Nov, that was made before line 2 came in: it does not count it
    with engine.begin() as conn:
        row = dict(conn.execute(select(t.run)).mappings().one())
        early = conn.execute(select(t.statement).where(t.statement.c.name == "early.csv")).mappings().one()
        row.update(id=new_id(), statement_id=early["id"], operation_key=None, statement_date=dt.date(2026, 11, 20),
                   lines_to=early["created_at"].replace(year=2000))
        conn.execute(t.run.insert().values(**row))
    refused = expense(engine, owner, 2)
    assert refused["code"] == "line_counted", refused
    assert "30 Nov 2026" in refused["text"] and "20 Nov 2026" not in refused["text"], refused
