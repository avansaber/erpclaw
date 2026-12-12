"""A statement file after a fed line: the file card flags the possible repeat.

Each test first stores one fed line on 1100, which becomes feed-1100-1 line
1, then imports a file holding the same bank line. The card names the line
it may repeat and still imports it, unless the owner leaves it out by skip.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import setup

import caller
from service_plugins import install

NOVEMBER = ("date,amount,description,reference\n"
            "2026-11-05,270.00,Bright Dental payment,PAY-7\n"
            "2026-11-07,-12.00,Monthly fee,FEE-NOV\n")

MARCH = ("date,amount,description,reference\n"
         "2026-01-05,270.00,Bright Dental payment,PAY-7\n"
         "2026-02-01,50.00,New line,NEW-1\n"
         "2026-01-12,-250.00,City Power bill,SPAY-1\n")

JANUARY = ("date,amount,description,reference\n"
           "2026-01-05,270.00,Bright Dental payment,PAY-7\n"
           "2026-01-12,-250.00,City Power bill,SPAY-1\n"
           "2026-01-31,-12.00,Monthly fee,FEE-JAN\n")


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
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


def _store_fed_line(engine, owner):
    posted = _approve(engine, owner, door.act(
        engine, "feed_import",
        {"account": "1100", "source": "Checking",
         "lines": [{"line_id": "f1", "date": "2026-11-05", "amount": "270.00",
                    "description": "Bright Dental payment", "reference": None}]},
        owner))
    assert posted["data"] == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    return posted


def _rows_by_label(card):
    out: dict[str, list] = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row)
    return out


def _statements(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(t.statement).order_by(t.statement.c.name)).mappings()]


def _lines(engine, statement_id):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement_id).order_by(
            t.statement_line.c.line_no)).mappings()]


def _amounts(engine, value):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement_line).where(
            t.statement_line.c.amount == value)).mappings()]


def test_file_line_after_fed_line_is_flagged_and_imports(fresh):
    engine, owner, _ = fresh
    _store_fed_line(engine, owner)
    card = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": NOVEMBER}, owner)
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert rows["Total"][0]["value"] == "258.00 USD"
    assert rows["Skipped"][0]["value"] == "0 already imported"
    assert [row["value"] for row in rows["Possible repeat"]] == [
        "Line 1 2026-11-05 270.00 Bright Dental payment "
        "may repeat feed-1100-1 line 1: it will be imported."]
    assert rows["Possible repeat"][0]["amounts"] == ["270.00"]
    assert card["warnings"] == [
        "Line 1 2026-11-05 270.00 Bright Dental payment "
        "may repeat feed-1100-1 line 1 and will import."]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"name": "november.csv", "lines": 2, "total": "258.00"}


def test_skip_leaves_the_repeat_out(fresh):
    engine, owner, _ = fresh
    _store_fed_line(engine, owner)
    card = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": NOVEMBER,
        "skip": [{"date": "2026-11-05", "amount": "270.00",
                  "description": "bright  dental PAYMENT"}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert rows["Lines"][0]["value"] == "1 line, 2026-11-07 to 2026-11-07"
    assert rows["Total"][0]["value"] == "-12.00 USD"
    assert [row["value"] for row in rows["Possible repeat"]] == [
        "Line 1 2026-11-05 270.00 Bright Dental payment "
        "may repeat feed-1100-1 line 1: left out."]
    assert [row["value"] for row in rows["Left out"]] == [
        "Line 1 2026-11-05 270.00 Bright Dental payment"]
    assert rows["Left out"][0]["amounts"] == ["270.00"]
    assert card["warnings"] == []
    posted = _approve(engine, owner, card)
    assert posted["data"] == {"name": "november.csv", "lines": 1, "total": "-12.00"}
    by_name = {st["name"]: st for st in _statements(engine)}
    assert [(ln["line_no"], ln["amount"]) for ln in _lines(engine, by_name["november.csv"]["id"])] == [
        (2, Decimal("-12.00"))]
    assert [(ln["line_no"], ln["amount"]) for ln in _amounts(engine, Decimal("270.00"))] == [
        (1, Decimal("270.00"))]
    (kept,) = _amounts(engine, Decimal("270.00"))
    assert kept["statement_id"] == by_name["feed-1100-1"]["id"]


def test_skip_of_no_line_is_refused_but_an_already_imported_match_is_not(fresh):
    engine, owner, _ = fresh
    _store_fed_line(engine, owner)
    refused = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": NOVEMBER,
        "skip": [{"date": "2026-11-05", "amount": "99.00",
                  "description": "Bright Dental payment"}]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "skip_unknown"), refused
    assert refused["text"] == "No line of november.csv is 2026-11-05 99.00 Bright Dental payment."
    assert refused["field"] == "skip", refused
    bad = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": NOVEMBER,
        "skip": [{"date": "2026-11-05", "amount": "12.345",
                  "description": "Bright Dental payment"}]}, owner)
    assert (bad["kind"], bad["code"]) == ("refusal", "bad_amount"), bad
    assert bad["text"] == "Skip entry 1 amount '12.345' is not a plain amount in USD."
    assert bad["field"] == "skip", bad
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "january.csv", "content": JANUARY}, owner))
    card = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "march.csv", "content": MARCH,
        "skip": [{"date": "2026-01-05", "amount": "270.00",
                  "description": "Bright Dental payment"}]}, owner)
    assert card["kind"] == "card", card


def test_file_of_only_a_left_out_line_refuses_nothing_new(fresh):
    engine, owner, _ = fresh
    _store_fed_line(engine, owner)
    content = ("date,amount,description,reference\n"
               "2026-11-05,270.00,Bright Dental payment,PAY-7\n")
    refused = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": content,
        "skip": [{"date": "2026-11-05", "amount": "270.00",
                  "description": "Bright Dental payment"}]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_nothing_new"), refused
    assert refused["text"] == "Every line of november.csv is already imported or left out."


def test_a_line_four_days_away_or_with_other_text_is_not_flagged(fresh):
    engine, owner, _ = fresh
    _store_fed_line(engine, owner)
    far = ("date,amount,description,reference\n"
           "2026-11-09,270.00,Bright Dental payment,PAY-9\n")
    card = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "far.csv", "content": far}, owner)
    assert card["kind"] == "card", card
    assert "Possible repeat" not in _rows_by_label(card)
    assert card["warnings"] == []
    other = ("date,amount,description,reference\n"
             "2026-11-05,270.00,Other text,PAY-8\n")
    card = door.act(engine, "import_statement", {
        "account": "1100", "file_name": "other.csv", "content": other}, owner)
    assert card["kind"] == "card", card
    assert "Possible repeat" not in _rows_by_label(card)
    assert card["warnings"] == []
