"""Provider lines into statements: the open draft statement or a new feed statement, skips and repeats."""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service

import caller
from service_plugins import install


@pytest.fixture
def fresh(monkeypatch):
    eng = empty_books()
    try:
        cid = setup.create_company(eng, "Fresh Co")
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


def _account_id(engine, number):
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.id).where(
            m.account.c.number == number)).scalar_one()


def _preview(engine, cid, account_id, lines, source="Checking", card_key="k1"):
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        return call_service(ctx, caller.NAME, "bank.preview_fed_lines",
                            {"account_id": account_id, "source": source,
                             "card_key": card_key, "lines": lines})


def _fed(line_id, day, amount, description="", reference=None):
    return {"line_id": line_id, "date": day,
            "amount": {"value": amount, "currency": "USD"},
            "description": description, "reference": reference}


def _take(engine, owner, account, source, lines):
    card = door.act(engine, "feed_import",
                    {"account": account, "source": source, "lines": lines}, owner)
    assert card["kind"] == "card", card
    with engine.connect() as conn:
        key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted, key


def _statements(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(t.statement).order_by(t.statement.c.name)).mappings()]


def _lines(engine, statement_id):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement_id).order_by(
            t.statement_line.c.line_no)).mappings()]


def _audits(engine, action):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == action)).mappings()]


def test_preview_names_first_feed_statement(fresh):
    engine, _, cid = fresh
    account_id = _account_id(engine, "1100")
    out = _preview(engine, cid, account_id,
                   [_fed("a1", "2026-10-05", "10.00", "Pay in")])
    assert out["statement"] == "feed-1100-1"
    assert out["new_statement"] is True
    assert out["lines"] == [{"line_id": "a1", "repeat_of": None, "skipped": False}]
    assert ["company", cid] in out["read_set"]
    assert ["account", account_id] in out["read_set"]


def test_preview_names_the_open_file_statement(fresh):
    engine, owner, cid = fresh
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-10-05,270.00,Bright Dental payment,PAY-7\n"},
        owner))
    account_id = _account_id(engine, "1100")
    out = _preview(engine, cid, account_id,
                   [_fed("b1", "2026-10-06", "-12.00", "Monthly fee")])
    assert out["statement"] == "november.csv"
    assert out["new_statement"] is False
    assert out["lines"][0]["skipped"] is False


def test_preview_flags_repeat_within_three_days_only(fresh):
    engine, owner, cid = fresh
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-10-05,270.00,Bright Dental payment,PAY-7\n"},
        owner))
    account_id = _account_id(engine, "1100")
    out = _preview(engine, cid, account_id, [
        _fed("r1", "2026-10-05", "270.00", "Bright Dental payment"),
        _fed("r2", "2026-10-09", "270.00", "Bright Dental payment"),
        _fed("r3", "2026-10-05", "270.00", "Other text"),
        _fed("r4", "2026-10-06", "270.00", "  BRIGHT   Dental PAYMENT "),
    ])
    by_id = {ln["line_id"]: ln for ln in out["lines"]}
    assert by_id["r1"]["repeat_of"] == "november.csv line 1"
    assert by_id["r2"]["repeat_of"] is None
    assert by_id["r3"]["repeat_of"] is None
    assert by_id["r4"]["repeat_of"] == "november.csv line 1"


def test_preview_marks_earlier_line_of_same_call(fresh):
    engine, _, cid = fresh
    account_id = _account_id(engine, "1100")
    out = _preview(engine, cid, account_id, [
        _fed("s1", "2026-10-05", "20.00", "Shop"),
        _fed("s2", "2026-10-06", "20.00", "shop"),
    ])
    assert out["lines"][0]["repeat_of"] is None
    assert out["lines"][1]["repeat_of"] == "line 1"


def test_first_take_makes_feed_statement(fresh):
    engine, owner, _ = fresh
    posted, key = _take(engine, owner, "1100", "Checking", [
        {"line_id": "p1", "date": "2026-10-05", "amount": "1200.00",
         "description": "Opening transfer", "reference": "T1"},
        {"line_id": "p2", "date": "2026-10-06", "amount": "-45.50",
         "description": "Office supplies", "reference": None},
        {"line_id": "p3", "date": "2026-10-07", "amount": "-12.00",
         "description": "Monthly fee", "reference": ""},
    ])
    assert posted["data"] == {"statement": "feed-1100-1", "added": 3, "skipped": 0}
    (st,) = _statements(engine)
    assert st["name"] == "feed-1100-1"
    assert st["format"] == "feed"
    assert st["file_sha256"] == hashlib.sha256(key.encode("utf-8")).hexdigest()
    assert st["operation_key"] == key
    assert st["status"] == "draft"
    assert st["start_balance"] is None and st["end_balance"] is None
    assert st["line_count"] == 3
    assert st["total_amount"] == Decimal("1142.50")
    assert st["statement_date"] == date(2026, 10, 7)
    lines = _lines(engine, st["id"])
    assert [(ln["line_no"], ln["feed_line_id"], ln["line_date"], ln["amount"],
             ln["description"], ln["reference"], ln["status"], ln["party_id"])
            for ln in lines] == [
        (1, "p1", date(2026, 10, 5), Decimal("1200.00"), "Opening transfer", "T1",
         "unmatched", None),
        (2, "p2", date(2026, 10, 6), Decimal("-45.50"), "Office supplies", None,
         "unmatched", None),
        (3, "p3", date(2026, 10, 7), Decimal("-12.00"), "Monthly fee", None,
         "unmatched", None)]
    audits = _audits(engine, "take_fed_lines")
    assert len(audits) == 1
    assert audits[0]["document_id"] == st["id"]
    assert "Checking" in (audits[0]["detail"] or "")


def test_second_take_joins_the_open_feed_statement(fresh):
    engine, owner, _ = fresh
    _take(engine, owner, "1100", "Checking", [
        {"line_id": "j1", "date": "2026-10-05", "amount": "100.00",
         "description": "One", "reference": None},
        {"line_id": "j2", "date": "2026-10-06", "amount": "50.00",
         "description": "Two", "reference": None},
    ])
    (first,) = _statements(engine)
    first_lines = _lines(engine, first["id"])
    posted, _ = _take(engine, owner, "1100", "Checking", [
        {"line_id": "j3", "date": "2026-10-07", "amount": "-20.00",
         "description": "Three", "reference": None},
    ])
    assert posted["data"] == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    (joined,) = _statements(engine)
    assert joined["id"] == first["id"]
    assert (joined["format"], joined["status"], joined["file_sha256"], joined["operation_key"]) == (
        first["format"], first["status"], first["file_sha256"], first["operation_key"])
    assert joined["line_count"] == 3
    assert joined["total_amount"] == Decimal("130.00")
    assert joined["statement_date"] == date(2026, 10, 7)
    lines = _lines(engine, first["id"])
    assert lines[:2] == first_lines
    assert [(ln["line_no"], ln["feed_line_id"]) for ln in lines] == [
        (1, "j1"), (2, "j2"), (3, "j3")]


def test_each_statement_holds_the_sum_and_count_of_its_own_lines(fresh):
    engine, owner, _ = fresh
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-10-05,270.00,Bright Dental payment,PAY-7\n"
                   "2026-10-04,270.00,Bright Dental payment,PAY-8\n"},
        owner))
    _take(engine, owner, "1100", "Checking", [
        {"line_id": "e1", "date": "2026-10-06", "amount": "-12.00",
         "description": "Monthly fee", "reference": None},
        {"line_id": "e2", "date": "2026-10-08", "amount": "0.40",
         "description": "Interest", "reference": None},
    ])
    _take(engine, owner, "1100", "Checking", [
        {"line_id": "e2", "date": "2026-10-08", "amount": "0.40",
         "description": "Interest", "reference": None},
        {"line_id": "e3", "date": "2026-10-09", "amount": "-7.25",
         "description": "Card", "reference": None},
        {"line_id": "e4", "date": "2026-10-03", "amount": "7.25",
         "description": "Refund", "reference": None},
    ])
    statements = _statements(engine)
    assert [st["name"] for st in statements] == ["november.csv"]
    for st in statements:
        lines = _lines(engine, st["id"])
        assert st["line_count"] == len(lines), st["name"]
        assert st["total_amount"] == sum((ln["amount"] for ln in lines), Decimal(0)), st["name"]
        assert st["statement_date"] == max(ln["line_date"] for ln in lines), st["name"]
    by_name = {st["name"]: st for st in statements}
    assert (by_name["november.csv"]["line_count"], by_name["november.csv"]["total_amount"]) == (
        6, Decimal("528.40"))
    assert by_name["november.csv"]["statement_date"] == date(2026, 10, 9)


def test_after_reconcile_next_take_makes_second_statement(fresh):
    engine, owner, _ = fresh
    _take(engine, owner, "1100", "Checking", [
        {"line_id": "c1", "date": "2026-10-12", "amount": "-9.99",
         "description": "Late fee", "reference": None},
    ])
    # the fee is booked first: a statement closes only when no bank line up to its day is open
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    _approve(engine, owner, door.act(engine, "record_transfer", {
        "source": "1100", "destination": "1110", "amount": "9.99", "date": "2026-10-12"}, owner))
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "feed-1100-1",
        "statement_date": "2026-10-15", "closing_balance": "-9.99"}, owner))
    before = {st["name"]: st for st in _statements(engine)}
    assert before["feed-1100-1"]["status"] == "reconciled"
    posted, _ = _take(engine, owner, "1100", "Checking", [
        {"line_id": "c2", "date": "2026-10-11", "amount": "-5.00",
         "description": "Late posting fee", "reference": None},
    ])
    assert posted["data"] == {"statement": "feed-1100-2", "added": 1, "skipped": 0}
    after = {st["name"]: st for st in _statements(engine)}
    assert after["feed-1100-1"] == before["feed-1100-1"]
    assert after["feed-1100-2"]["status"] == "draft"
    assert after["feed-1100-2"]["line_count"] == 1
    assert after["feed-1100-2"]["total_amount"] == Decimal("-5.00")
    assert after["feed-1100-2"]["statement_date"] == date(2026, 10, 11)


def test_fed_lines_join_an_open_file_statement(fresh):
    engine, owner, _ = fresh
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-10-05,270.00,Bright Dental payment,PAY-7\n"},
        owner))
    (file_statement,) = _statements(engine)
    posted, _ = _take(engine, owner, "1100", "Checking", [
        {"line_id": "f1", "date": "2026-10-06", "amount": "-12.00",
         "description": "Monthly fee", "reference": None},
    ])
    assert posted["data"] == {"statement": "november.csv", "added": 1, "skipped": 0}
    posted, _ = _take(engine, owner, "1100", "Checking", [
        {"line_id": "f2", "date": "2026-10-05", "amount": "270.00",
         "description": "Bright Dental payment", "reference": None},
    ])
    assert posted["data"] == {"statement": "november.csv", "added": 1, "skipped": 0}
    (joined,) = _statements(engine)
    assert joined["id"] == file_statement["id"]
    assert (joined["format"], joined["file_sha256"], joined["operation_key"]) == (
        "csv", file_statement["file_sha256"], file_statement["operation_key"])
    assert [(ln["line_no"], ln["feed_line_id"]) for ln in _lines(engine, joined["id"])] == [
        (1, None), (2, "f1"), (3, "f2")]
    assert joined["line_count"] == 3
    assert joined["total_amount"] == Decimal("528.00")
    assert joined["statement_date"] == date(2026, 10, 6)


def test_line_id_taken_twice_is_skipped(fresh):
    engine, owner, _ = fresh
    _take(engine, owner, "1100", "Checking", [
        {"line_id": "dup1", "date": "2026-10-05", "amount": "30.00",
         "description": "Shop", "reference": None},
    ])
    posted, _ = _take(engine, owner, "1100", "Checking", [
        {"line_id": "dup1", "date": "2026-10-05", "amount": "30.00",
         "description": "Shop", "reference": None},
        {"line_id": "new1", "date": "2026-10-06", "amount": "40.00",
         "description": "Other", "reference": None},
    ])
    assert posted["data"] == {"statement": "feed-1100-1", "added": 1, "skipped": 1}
    by_name = {st["name"]: st for st in _statements(engine)}
    assert [ln["feed_line_id"] for ln in _lines(engine, by_name["feed-1100-1"]["id"])] == [
        "dup1", "new1"]
    assert by_name["feed-1100-1"]["line_count"] == 2
    assert by_name["feed-1100-1"]["total_amount"] == Decimal("70.00")
    audits_before = len(_audits(engine, "take_fed_lines"))
    posted, _ = _take(engine, owner, "1100", "Checking", [
        {"line_id": "dup1", "date": "2026-10-05", "amount": "30.00",
         "description": "Shop", "reference": None},
    ])
    assert posted["data"] == {"statement": "feed-1100-1", "added": 0, "skipped": 1}
    assert _statements(engine) == [by_name["feed-1100-1"]]
    assert len(_audits(engine, "take_fed_lines")) == audits_before


def test_write_outside_commit_refuses(fresh):
    engine, _, cid = fresh
    account_id = _account_id(engine, "1100")
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        try:
            call_service(ctx, caller.NAME, "bank.take_fed_lines",
                         {"account_id": account_id, "source": "Checking",
                          "card_key": "k9",
                          "lines": [_fed("z1", "2026-10-05", "1.00", "Z")]})
        except Refusal as err:
            assert err.code == "service_outside_commit"
        else:
            raise AssertionError("take outside a commit was not refused")


def test_input_unknown_field_refuses(fresh):
    engine, _, cid = fresh
    account_id = _account_id(engine, "1100")
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        try:
            call_service(ctx, caller.NAME, "bank.preview_fed_lines",
                         {"account_id": account_id, "source": "Checking",
                          "card_key": "k9", "extra": "no",
                          "lines": [_fed("z1", "2026-10-05", "1.00", "Z")]})
        except Refusal as err:
            assert err.code == "service_input"
        else:
            raise AssertionError("an unknown field was not refused")
