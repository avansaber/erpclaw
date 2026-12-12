"""One file after another: already-imported lines are named, possible repeats flagged.

A file line whose number or reference is already stored stays out and is
named line by line. A file line with the same amount, a close date and the
same text as a stored line, or as an earlier line of the same file, still
imports, with a row and a warning naming the line it may repeat.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import setup

FIXTURES = Path(__file__).parent / "fixtures"
CSV = (FIXTURES / "sample.csv").read_text()
OFX = (FIXTURES / "statement.ofx").read_text()

MARCH = ("date,amount,description,reference\n"
         "2026-01-05,270.00,Bright Dental payment,PAY-7\n"
         "2026-02-01,50.00,New line,NEW-1\n"
         "2026-01-12,-250.00,City Power bill,SPAY-1\n")


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Fresh Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _add_cash(engine, owner):
    card = door.act(engine, "add_cash_account", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _add_bank(engine, owner):
    card = door.act(engine, "add_bank_account",
                    {"name": "Savings ··4421", "account_no": "··4421"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added 1120 Savings ··4421."
    return posted


def _setup(engine, owner):
    _add_cash(engine, owner)
    _add_bank(engine, owner)


def _rows_by_label(card):
    out: dict[str, list] = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row)
    return out


def _import(engine, owner, name, content, **extra):
    return door.act(engine, "import_statement",
                    {"account": "1120", "file_name": name, "content": content, **extra},
                    owner)


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _statements(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(t.statement).order_by(t.statement.c.name)).mappings()]


def _lines(engine, statement_id):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement_id).order_by(
            t.statement_line.c.line_no)).mappings()]


def test_second_file_flags_the_line_it_may_repeat(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    _approve(engine, owner, _import(engine, owner, "a.csv",
                                   "date,amount,description\n"
                                   "2026-11-02,45.00,Hooli payment\n"
                                   "2026-11-03,-9.50,Card fee\n"))
    card = _import(engine, owner, "b.csv",
                   "date,amount,description\n"
                   "2026-11-03,-9.50,Card fee\n"
                   "2026-11-04,20.00,Cash in\n")
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert rows["Total"][0]["value"] == "10.50 USD"
    assert [row["value"] for row in rows["Possible repeat"]] == [
        "Line 1 2026-11-03 -9.50 Card fee may repeat a.csv line 2: it will be imported."]
    assert rows["Possible repeat"][0]["amounts"] == ["-9.50"]
    assert card["warnings"] == [
        "Line 1 2026-11-03 -9.50 Card fee may repeat a.csv line 2 and will import."]
    posted = _approve(engine, owner, card)
    assert posted["data"] == {"name": "b.csv", "lines": 2, "total": "10.50"}


def test_already_imported_lines_are_named_line_by_line(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    _approve(engine, owner, _import(engine, owner, "january.csv", CSV))
    card = _import(engine, owner, "march.csv", MARCH)
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert rows["Skipped"][0]["value"] == "2 already imported"
    assert [row["value"] for row in rows["Already imported"]] == [
        "Line 1 2026-01-05 270.00 Bright Dental payment "
        "is already imported as january.csv line 1.",
        "Line 3 2026-01-12 -250.00 City Power bill "
        "is already imported as january.csv line 2."]
    assert rows["Already imported"][0]["amounts"] == ["270.00"]
    assert rows["Already imported"][1]["amounts"] == ["-250.00"]
    assert "Possible repeat" not in rows


def test_two_like_lines_of_one_file_name_each_other(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    card = _import(engine, owner, "coffee.csv",
                   "date,amount,description\n"
                   "2026-11-05,8.00,Coffee\n"
                   "2026-11-05,8.00,Coffee\n")
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert rows["Total"][0]["value"] == "16.00 USD"
    assert [row["value"] for row in rows["Possible repeat"]] == [
        "Line 2 2026-11-05 8.00 Coffee may repeat line 1 of this file: it will be imported."]
    assert card["warnings"] == [
        "Line 2 2026-11-05 8.00 Coffee may repeat line 1 of this file and will import."]
    posted = _approve(engine, owner, card)
    assert posted["data"] == {"name": "coffee.csv", "lines": 2, "total": "16.00"}
    (statement,) = _statements(engine)
    assert statement["line_count"] == 2
    assert len(_lines(engine, statement["id"])) == 2


def test_ofx_skip_counts_in_the_balance_check(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    _approve(engine, owner, _import(engine, owner, "pre.csv",
                                   "date,amount,description\n"
                                   "2018-02-20,100.00,COMMUNICATION\n"))
    second = ("<STMTTRN>\n<TRNTYPE>DEBIT\n<DTPOSTED>20180221\n<TRNAMT>-10.00\n"
              "<FITID>0002\n<MEMO>FEE\n</STMTTRN>\n")
    content = OFX.replace("<BALAMT>500.00", "<BALAMT>590.00").replace(
        "</STMTTRN>", "</STMTTRN>\n" + second, 1)
    card = _import(engine, owner, "statement.ofx", content, skip=[
        {"date": "2018-02-21", "amount": "100.00", "description": "COMMUNICATION"}])
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert rows["Total"][0]["value"] == "-10.00 USD"
    assert rows["Balance check"][0]["value"] == "500.00 + 90.00 = 590.00, matches"
    assert [row["value"] for row in rows["Left out"]] == [
        "Line 1 2018-02-21 100.00 COMMUNICATION"]
    assert [row["value"] for row in rows["Possible repeat"]] == [
        "Line 1 2018-02-21 100.00 COMMUNICATION may repeat pre.csv line 1: left out."]
    assert card["warnings"] == []
    posted = _approve(engine, owner, card)
    assert posted["data"] == {"name": "statement.ofx", "lines": 1, "total": "-10.00"}
    by_name = {st["name"]: st for st in _statements(engine)}
    stored = by_name["statement.ofx"]
    assert stored["start_balance"] == Decimal("500.00")
    assert stored["end_balance"] == Decimal("590.00")
    assert stored["total_amount"] == Decimal("-10.00")
    assert stored["line_count"] == 1
    (line,) = _lines(engine, stored["id"])
    assert (line["line_no"], line["line_date"], line["amount"]) == (
        2, date(2018, 2, 21), Decimal("-10.00"))


def test_many_repeats_cap_rows_and_warnings(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    data = "".join(f"2026-03-{day:02d},{day}.00,Line {day}\n" for day in range(1, 22))
    _approve(engine, owner, _import(
        engine, owner, "a.csv", "date,amount,description\n" + data))
    # The same 21 lines, spelled with one decimal place, so the bytes differ.
    other = "".join(f"2026-03-{day:02d},{day}.0,Line {day}\n" for day in range(1, 22))
    card = _import(engine, owner, "b.csv", "date,amount,description\n" + other)
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert [row["value"] for row in rows["Possible repeat"]] == [
        f"Line {day} 2026-03-{day:02d} {day}.00 Line {day} "
        f"may repeat a.csv line {day}: it will be imported."
        for day in range(1, 21)] + ["…and 1 more"]
    assert card["warnings"] == [
        f"Line {day} 2026-03-{day:02d} {day}.00 Line {day} "
        f"may repeat a.csv line {day} and will import."
        for day in range(1, 21)] + ["1 more lines may repeat a stored line and will import."]
