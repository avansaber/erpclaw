"""Fed lines go into the account's open statement: its newest draft statement, whatever its
format. A new feed statement is made only when the account has no draft statement."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service

import caller
from service_plugins import install

NOVEMBER = "date,amount,description,reference\n2026-11-05,270.00,Bright Dental payment,PAY-7\n"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        cid = setup.create_company(eng, "Open Statement Co")
        db.mark_demo(eng)
        caller.ensure_bank_services(monkeypatch)
        install(monkeypatch, eng, caller.plugin())
        yield eng, door.person(eng), cid
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _import_file(engine, owner, name, content, account="1100"):
    return _approve(engine, owner, door.act(engine, "import_statement", {
        "account": account, "file_name": name, "content": content}, owner))


def _take(engine, owner, lines, account="1100"):
    return _approve(engine, owner, door.act(
        engine, "feed_import", {"account": account, "source": "Checking", "lines": lines}, owner))


def _line(line_id, day, amount, description):
    return {"line_id": line_id, "date": day, "amount": amount, "description": description,
            "reference": None}


def _preview(engine, cid, lines, account="1100"):
    with engine.connect() as conn:
        account_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.number == account)).scalar_one()
        ctx = company_ctx(conn, company_id=cid)
        return call_service(ctx, caller.NAME, "bank.preview_fed_lines", {
            "account_id": account_id, "source": "Checking", "card_key": "preview",
            "lines": [{"line_id": ln["line_id"], "date": ln["date"],
                       "amount": {"value": ln["amount"], "currency": "USD"},
                       "description": ln["description"]} for ln in lines]})


def _statements(engine):
    with engine.connect() as conn:
        return {r["name"]: dict(r) for r in conn.execute(select(t.statement)).mappings()}


def _lines(engine, statement_id):
    with engine.connect() as conn:
        return [(r.line_no, r.line_date, r.amount, r.description, r.feed_line_id)
                for r in conn.execute(select(t.statement_line).where(
                    t.statement_line.c.statement_id == statement_id).order_by(
                    t.statement_line.c.line_no))]


def _reconcile(engine, owner, statement, day):
    """Close the statement: each of its lines is booked first, by a transfer with cash, because a statement closes
    only when no bank line up to its day is open."""
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    lines = _lines(engine, _statements(engine)[statement]["id"])
    for _, line_date, amount, _, _ in lines:
        source, destination = ("1110", "1100") if amount > 0 else ("1100", "1110")
        _approve(engine, owner, door.act(engine, "record_transfer", {
            "source": source, "destination": destination, "amount": format(abs(amount), "f"),
            "date": line_date.isoformat()}, owner))
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": statement, "statement_date": day,
        "closing_balance": format(sum(amount for _, _, amount, _, _ in lines), "f")}, owner))


def test_fed_lines_after_a_csv_statement_make_one_draft_statement_of_three_lines(books):
    engine, owner, cid = books
    _import_file(engine, owner, "november.csv", NOVEMBER)
    before = _statements(engine)["november.csv"]
    preview = _preview(engine, cid, [_line("TXN-2", "2026-11-06", "-12.00", "Monthly fee")])
    assert (preview["statement"], preview["new_statement"]) == ("november.csv", False)
    first = _take(engine, owner, [_line("TXN-2", "2026-11-06", "-12.00", "Monthly fee")])
    assert first["data"] == {"statement": "november.csv", "added": 1, "skipped": 0}
    second = _take(engine, owner, [_line("TXN-7", "2026-11-05", "270.00", "Bright Dental payment")])
    assert second["data"] == {"statement": "november.csv", "added": 1, "skipped": 0}
    after = _statements(engine)
    assert list(after) == ["november.csv"]
    joined = after["november.csv"]
    assert (joined["id"], joined["format"], joined["status"], joined["file_sha256"],
            joined["operation_key"], joined["start_balance"], joined["end_balance"]) == (
        before["id"], "csv", "draft", before["file_sha256"], before["operation_key"], None, None)
    assert (joined["line_count"], joined["total_amount"], joined["statement_date"]) == (
        3, Decimal("528.00"), date(2026, 11, 6))
    assert _lines(engine, joined["id"]) == [
        (1, date(2026, 11, 5), Decimal("270.00"), "Bright Dental payment", None),
        (2, date(2026, 11, 6), Decimal("-12.00"), "Monthly fee", "TXN-2"),
        (3, date(2026, 11, 5), Decimal("270.00"), "Bright Dental payment", "TXN-7")]


def test_the_statements_list_shows_the_joined_file_statement(books):
    engine, owner, _ = books
    _import_file(engine, owner, "november.csv", NOVEMBER)
    _take(engine, owner, [_line("TXN-2", "2026-11-06", "-12.00", "Monthly fee"),
                          _line("TXN-7", "2026-11-05", "270.00", "Bright Dental payment")])
    answer = door.act(engine, "list_statements", {"account": "1100"}, owner)
    assert answer["kind"] == "read", answer
    assert answer["data"]["statements"] == [
        {"name": "november.csv", "account": "1100 Bank", "format": "csv",
         "statement_date": "2026-11-06", "lines": 3, "total": "528.00", "status": "draft"}]


def test_the_newest_draft_statement_takes_the_lines(books):
    engine, owner, cid = books
    _take(engine, owner, [_line("a1", "2026-11-02", "10.00", "Pay in")])
    _import_file(engine, owner, "november.csv", NOVEMBER)
    assert _preview(engine, cid, [_line("a2", "2026-11-07", "-3.00", "Fee")])["statement"] == \
        "november.csv"
    posted = _take(engine, owner, [_line("a2", "2026-11-07", "-3.00", "Fee")])
    assert posted["data"] == {"statement": "november.csv", "added": 1, "skipped": 0}
    found = _statements(engine)
    assert (found["feed-1100-1"]["line_count"], found["feed-1100-1"]["total_amount"]) == (
        1, Decimal("10.00"))
    assert (found["november.csv"]["line_count"], found["november.csv"]["total_amount"],
            found["november.csv"]["statement_date"]) == (2, Decimal("267.00"), date(2026, 11, 7))


def test_a_reconciled_file_statement_is_never_the_open_one(books):
    engine, owner, cid = books
    _import_file(engine, owner, "november.csv", NOVEMBER)
    _reconcile(engine, owner, "november.csv", "2026-11-10")
    closed = _statements(engine)["november.csv"]
    assert closed["status"] == "reconciled"
    preview = _preview(engine, cid, [_line("b1", "2026-11-04", "-5.00", "Late fee")])
    assert (preview["statement"], preview["new_statement"]) == ("feed-1100-1", True)
    posted = _take(engine, owner, [_line("b1", "2026-11-04", "-5.00", "Late fee")])
    assert posted["data"] == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    found = _statements(engine)
    assert found["november.csv"] == closed
    assert (found["feed-1100-1"]["format"], found["feed-1100-1"]["status"],
            found["feed-1100-1"]["line_count"], found["feed-1100-1"]["statement_date"]) == (
        "feed", "draft", 1, date(2026, 11, 4))
    again = _take(engine, owner, [_line("b2", "2026-11-12", "-1.00", "Card fee")])
    assert again["data"] == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    assert sorted(_statements(engine)) == ["feed-1100-1", "november.csv"]


def test_an_earlier_line_keeps_the_open_statement_date(books):
    engine, owner, _ = books
    _import_file(engine, owner, "november.csv", NOVEMBER)
    _take(engine, owner, [_line("c1", "2026-11-01", "-2.50", "Old fee")])
    joined = _statements(engine)["november.csv"]
    assert (joined["line_count"], joined["total_amount"], joined["statement_date"]) == (
        2, Decimal("267.50"), date(2026, 11, 5))


def test_lines_all_stored_name_the_open_statement_and_change_nothing(books):
    engine, owner, _ = books
    _import_file(engine, owner, "november.csv", NOVEMBER)
    _take(engine, owner, [_line("d1", "2026-11-06", "-12.00", "Monthly fee")])
    before = _statements(engine)
    posted = _take(engine, owner, [_line("d1", "2026-11-06", "-12.00", "Monthly fee")])
    assert posted["data"] == {"statement": "november.csv", "added": 0, "skipped": 1}
    assert _statements(engine) == before


def test_a_draft_statement_of_another_account_is_not_the_open_one(books):
    engine, owner, _ = books
    added = _approve(engine, owner, door.act(engine, "add_bank_account",
                                             {"name": "Savings ··4421", "account_no": "··4421"}, owner))
    assert added["text"] == "Added 1110 Savings ··4421."
    _import_file(engine, owner, "savings.csv", NOVEMBER, account="1110")
    posted = _take(engine, owner, [_line("e1", "2026-11-06", "-12.00", "Monthly fee")])
    assert posted["data"] == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    found = _statements(engine)
    assert (found["savings.csv"]["line_count"], found["savings.csv"]["total_amount"]) == (
        1, Decimal("270.00"))
    assert (found["feed-1100-1"]["line_count"], found["feed-1100-1"]["total_amount"]) == (
        1, Decimal("-12.00"))


def test_a_statement_closed_after_the_plan_refuses_and_saves_nothing(books, monkeypatch):
    """The open statement as read before a reconciliation closed it: the join writes only to a
    statement still in draft, so the take refuses and stores no line."""
    from erpclaw_bank import feed_lines

    engine, owner, _ = books
    _import_file(engine, owner, "november.csv", NOVEMBER)
    as_read = _statements(engine)["november.csv"]
    _reconcile(engine, owner, "november.csv", "2026-11-10")
    closed = _statements(engine)["november.csv"]
    monkeypatch.setattr(feed_lines, "_open_statement", lambda ctx, account_id: dict(as_read))
    card = door.act(engine, "feed_import", {"account": "1100", "source": "Checking",
                                            "lines": [_line("g1", "2026-11-06", "-12.00", "Fee")]},
                    owner)
    assert card["kind"] == "card", card
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert (out["kind"], out.get("code")) == ("refusal", "conflict"), out
    assert _statements(engine) == {"november.csv": closed}
    assert len(_lines(engine, closed["id"])) == 1
