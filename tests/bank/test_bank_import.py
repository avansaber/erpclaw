"""Import a statement into a draft, on fresh made-up books through the door."""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup

FIXTURES = Path(__file__).parent / "fixtures"
CSV = (FIXTURES / "sample.csv").read_text()
OFX = (FIXTURES / "statement.ofx").read_text()
QBO = (FIXTURES / "statement.qbo").read_text()


@pytest.fixture
def fresh():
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


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _import(engine, owner, **fields):
    return door.act(engine, "import_statement", fields, owner)


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _statements(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(t.statement).order_by(t.statement.c.name)).mappings()]


def _lines(engine, statement_id=None):
    with engine.connect() as conn:
        query = select(t.statement_line).order_by(
            t.statement_line.c.statement_id, t.statement_line.c.line_no)
        if statement_id is not None:
            query = query.where(t.statement_line.c.statement_id == statement_id)
        return [dict(r) for r in conn.execute(query).mappings()]


def test_worked_csv_card_approve_draft_lines_and_no_posting(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    card = _import(engine, owner, account="1120", file_name="january.csv", content=CSV)
    assert card["kind"] == "card", card
    assert card["title"] == "Import a statement"
    assert "business_date" not in card
    assert card["filled_in"] == [
        {"field": "date_format", "value": "%Y-%m-%d", "why": "read_from_file",
         "text": "%Y-%m-%d: you did not send date_format; the file's first date 2026-01-05 "
                 "is YYYY-MM-DD, so the file is read as ISO."}]
    rows = _rows(card)
    assert rows["Account"]["value"] == "1120 Savings ··4421"
    assert rows["File"]["value"] == "january.csv"
    assert rows["Format"]["value"] == "CSV"
    assert rows["Lines"]["value"] == "3 lines, 2026-01-05 to 2026-01-31"
    assert rows["Total"]["value"] == "8.00 USD"
    assert rows["Total"]["amounts"] == ["8.00"]
    assert rows["Line 1"]["value"] == "2026-01-05 270.00 Bright Dental payment"
    assert rows["Line 1"]["amounts"] == ["270.00"]
    assert rows["Line 2"]["value"] == "2026-01-12 -250.00 City Power bill"
    assert rows["Line 2"]["amounts"] == ["-250.00"]
    assert rows["Line 3"]["value"] == "2026-01-31 -12.00 Monthly fee"
    assert rows["Line 3"]["amounts"] == ["-12.00"]
    assert rows["Skipped"]["value"] == "0 already imported"
    assert "Start balance" not in rows
    assert "End balance" not in rows
    assert "Balance check" not in rows
    assert [r["label"] for r in card["rows"] if r["label"] != "Company"] == [
        "Account", "File", "Format", "Lines", "Total", "Line 1", "Line 2", "Line 3", "Skipped"]
    assert card["books"] == [{"text": "Nothing is posted; this only stores a draft statement.",
                              "amount": None}]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Imported 3 lines from january.csv into 1120 Savings ··4421. Total 8.00."
    assert posted["data"] == {"name": "january.csv", "lines": 3, "total": "8.00"}
    assert posted["ledger"] == []
    statements = _statements(engine)
    assert len(statements) == 1
    st = statements[0]
    assert st["name"] == "january.csv"
    assert st["format"] == "csv"
    assert st["statement_date"] == date(2026, 1, 31)
    assert st["start_balance"] is None and st["end_balance"] is None
    assert st["total_amount"] == Decimal("8.00")
    assert st["line_count"] == 3
    assert st["status"] == "draft"
    assert st["operation_key"]
    assert st["file_sha256"] == hashlib.sha256(CSV.strip().encode("utf-8")).hexdigest()
    lines = _lines(engine, st["id"])
    assert [(ln["line_no"], ln["line_date"], ln["amount"], ln["description"],
             ln["number"], ln["reference"], ln["status"], ln["party_id"], ln["ofx_info"])
            for ln in lines] == [
        (1, date(2026, 1, 5), Decimal("270.00"), "Bright Dental payment", None, "PAY-7",
         "unmatched", None, "{}"),
        (2, date(2026, 1, 12), Decimal("-250.00"), "City Power bill", None, "SPAY-1",
         "unmatched", None, "{}"),
        (3, date(2026, 1, 31), Decimal("-12.00"), "Monthly fee", None, "FEE-JAN",
         "unmatched", None, "{}")]
    with engine.connect() as conn:
        assert conn.execute(select(m.posting.c.id)).first() is None
        audits = list(conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "import_statement")).mappings())
        assert len(audits) == 1
        assert audits[0]["document_type"] == "bank_statement"
        assert audits[0]["document_id"] == st["id"]


def test_same_content_again_refuses_already_imported(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    _approve(engine, owner, _import(engine, owner, account="1120",
                                   file_name="january.csv", content=CSV))
    again = _import(engine, owner, account="1120", file_name="january.csv", content=CSV)
    assert (again["kind"], again["code"]) == ("refusal", "statement_already_imported"), again
    assert again["text"] == "This file was already imported as january.csv."
    renamed = _import(engine, owner, account="1120", file_name="copy.csv", content=CSV)
    assert (renamed["kind"], renamed["code"]) == ("refusal", "statement_already_imported"), renamed
    assert renamed["text"] == "This file was already imported as january.csv."
    assert len(_statements(engine)) == 1


def test_same_lines_under_new_name_refuses_nothing_new(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    _approve(engine, owner, _import(engine, owner, account="1120",
                                   file_name="january.csv", content=CSV))
    rows = CSV.strip().splitlines()
    reordered = "\n".join([rows[0], rows[3], rows[1], rows[2]]) + "\n"
    assert reordered != CSV
    refused = _import(engine, owner, account="1120", file_name="february.csv", content=reordered)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_nothing_new"), refused
    assert refused["text"] == "Every line of february.csv is already imported."
    assert len(_statements(engine)) == 1


def test_ofx_import_balances_and_stores_one_line(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    card = _import(engine, owner, account="1120", file_name="statement.ofx", content=OFX)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Account"]["value"] == "1120 Savings ··4421"
    assert rows["File"]["value"] == "statement.ofx"
    assert rows["Format"]["value"] == "OFX"
    assert rows["Lines"]["value"] == "1 line, 2018-02-21 to 2018-02-21"
    assert rows["Total"]["value"] == "100.00 USD"
    assert rows["Total"]["amounts"] == ["100.00"]
    assert rows["Line 1"]["value"] == "2018-02-21 100.00 COMMUNICATION"
    assert rows["Line 1"]["amounts"] == ["100.00"]
    assert rows["Skipped"]["value"] == "0 already imported"
    assert rows["Start balance"]["value"] == "400.00"
    assert rows["Start balance"]["amounts"] == ["400.00"]
    assert rows["End balance"]["value"] == "500.00"
    assert rows["End balance"]["amounts"] == ["500.00"]
    assert rows["Balance check"]["value"] == "400.00 + 100.00 = 500.00, matches"
    assert rows["Balance check"]["amounts"] == ["400.00", "100.00", "500.00"]
    assert card["books"] == [{"text": "Nothing is posted; this only stores a draft statement.",
                              "amount": None}]
    posted = _approve(engine, owner, card)
    assert posted["text"] == ("Imported 1 line from statement.ofx into 1120 Savings ··4421. "
                              "Total 100.00.")
    assert posted["ledger"] == []
    statements = _statements(engine)
    assert len(statements) == 1
    st = statements[0]
    assert st["format"] == "ofx"
    assert st["statement_date"] == date(2018, 2, 22)
    assert st["start_balance"] == Decimal("400.00")
    assert st["end_balance"] == Decimal("500.00")
    assert st["total_amount"] == Decimal("100.00")
    assert st["line_count"] == 1
    assert st["status"] == "draft"
    (line,) = _lines(engine, st["id"])
    assert line["line_no"] == 1
    assert line["line_date"] == date(2018, 2, 21)
    assert line["amount"] == Decimal("100.00")
    assert line["description"] == "COMMUNICATION"
    assert line["number"] == "0001"
    assert line["reference"] is None
    assert line["status"] == "unmatched"
    assert line["ofx_info"] == '{"ofx_type": "credit"}'
    with engine.connect() as conn:
        assert conn.execute(select(m.posting.c.id)).first() is None


def test_qbo_import_marks_qbo_format(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    card = _import(engine, owner, account="1120", file_name="statement.qbo", content=QBO)
    assert card["kind"] == "card", card
    assert _rows(card)["Format"]["value"] == "QBO"
    posted = _approve(engine, owner, card)
    assert posted["text"] == ("Imported 1 line from statement.qbo into 1120 Savings ··4421. "
                              "Total 100.00.")
    (st,) = _statements(engine)
    assert st["format"] == "qbo"


def test_unknown_extension_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    refused = _import(engine, owner, account="1120", file_name="notes.txt", content="whatever")
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_format_unknown"), refused
    assert refused["text"] == "ERPClaw imports CSV, OFX or QBO files."
    refused = _import(engine, owner, account="1120", file_name="noextension", content="whatever")
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_format_unknown"), refused


def test_bad_date_on_second_data_row_refuses_naming_row(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    content = "date,amount\n2026-01-05,10.00\nnot a date,20.00\n"
    refused = _import(engine, owner, account="1120", file_name="bad.csv", content=content)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unreadable"), refused
    assert refused["text"] == "Row 3 of bad.csv cannot be read: bad date."


def test_future_dated_line_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    content = "date,amount\n2026-01-05,10.00\n2027-01-01,20.00\n"
    refused = _import(engine, owner, account="1120", file_name="future.csv", content=content)
    assert (refused["kind"], refused["code"]) == ("refusal", "future_date"), refused
    assert refused["text"] == "Line 2 is dated 2027-01-01, which is in the future."


def test_bad_scale_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    content = "date,amount\n2026-01-05,10.00\n2026-01-06,12.345\n"
    refused = _import(engine, owner, account="1120", file_name="scale.csv", content=content)
    assert (refused["kind"], refused["code"]) == ("refusal", "bad_amount"), refused
    assert refused["text"] == "Line 2 amount 12.345 is not a plain amount in USD."


def test_too_large_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    content = "x" * 199999 + "é"
    assert len(content) == 200000
    assert len(content.encode("utf-8")) > 200000
    refused = _import(engine, owner, account="1120", file_name="big.csv", content=content)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_too_large"), refused
    assert refused["text"] == "That file is over 2 MB."


def test_unknown_account_refuses_code(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    refused = _import(engine, owner, account="no such account",
                      file_name="january.csv", content=CSV)
    assert (refused["kind"], refused["code"]) == ("refusal", "account_unknown"), refused
    listed = door.act(engine, "list_statements", {"account": "no such account"}, owner)
    assert (listed["kind"], listed["code"]) == ("refusal", "account_unknown"), listed


def test_list_statements_paginates_after_26_imports(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    for day in range(1, 27):
        content = (f"date,amount,description,reference\n2026-01-{day:02d},{day}.00,"
                   f"Line {day},REF-{day}\n")
        _approve(engine, owner, _import(engine, owner, account="1120",
                                       file_name=f"s{day:02d}.csv", content=content))
    first = door.act(engine, "list_statements", {"page": 1}, owner)
    assert first["kind"] == "read", first
    assert first["data"]["page"] == 1
    assert first["data"]["pages"] == 2
    assert len(first["data"]["statements"]) == 25
    assert first["data"]["statements"][0]["name"] == "s26.csv"
    assert first["data"]["statements"][-1]["name"] == "s02.csv"
    assert first["data"]["statements"][0] == {
        "name": "s26.csv", "account": "1120 Savings ··4421", "format": "csv",
        "statement_date": "2026-01-26", "lines": 1, "total": "26.00", "status": "draft"}
    assert first["text"].startswith("26 statements.\n")
    assert "s26.csv on 1120 Savings ··4421: 1 line, total 26.00 USD, draft." in first["text"]
    assert len(first["amounts"]) == 25
    assert first["amounts"][0] == {"what": "value", "of": "s26.csv", "value": "26.00",
                                   "currency": "USD"}
    assert {a["of"]: a["value"] for a in first["amounts"]} == {
        f"s{day:02d}.csv": f"{day}.00" for day in range(2, 27)}
    second = door.act(engine, "list_statements", {"page": 2}, owner)
    assert second["kind"] == "read", second
    assert second["data"]["page"] == 2
    assert second["data"]["pages"] == 2
    assert second["data"]["statements"] == [{
        "name": "s01.csv", "account": "1120 Savings ··4421", "format": "csv",
        "statement_date": "2026-01-01", "lines": 1, "total": "1.00", "status": "draft"}]
    assert second["amounts"] == [{"what": "value", "of": "s01.csv", "value": "1.00",
                                  "currency": "USD"}]
    filtered = door.act(engine, "list_statements", {"account": "1120", "page": 1}, owner)
    assert filtered["kind"] == "read", filtered
    assert filtered["data"]["pages"] == 2
    assert len(filtered["data"]["statements"]) == 25


def test_partial_duplicates_are_skipped_and_counted(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    _approve(engine, owner, _import(engine, owner, account="1120",
                                   file_name="january.csv", content=CSV))
    content = ("date,amount,description,reference\n"
               "2026-01-05,270.00,Bright Dental payment,PAY-7\n"
               "2026-02-01,50.00,New line,NEW-1\n"
               "2026-01-12,-250.00,City Power bill,SPAY-1\n")
    card = _import(engine, owner, account="1120", file_name="march.csv", content=content)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Lines"]["value"] == "1 line, 2026-02-01 to 2026-02-01"
    assert rows["Total"]["value"] == "50.00 USD"
    assert rows["Total"]["amounts"] == ["50.00"]
    assert rows["Line 2"]["value"] == "2026-02-01 50.00 New line"
    assert rows["Line 2"]["amounts"] == ["50.00"]
    assert rows["Skipped"]["value"] == "2 already imported"
    posted = _approve(engine, owner, card)
    assert posted["text"] == ("Imported 1 line from march.csv into 1120 Savings ··4421. "
                              "Total 50.00.")
    (line,) = [ln for ln in _lines(engine) if ln["reference"] == "NEW-1"]
    assert line["line_no"] == 2
    assert line["status"] == "unmatched"


def test_card_shows_first_20_lines_then_more(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    data = "".join(f"2026-03-{day:02d},{day}.00,Line {day},CAP-{day}\n" for day in range(1, 22))
    card = _import(engine, owner, account="1120", file_name="long.csv",
                   content="date,amount,description,reference\n" + data)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Lines"]["value"] == "21 lines, 2026-03-01 to 2026-03-21"
    assert rows["Total"]["value"] == "231.00 USD"
    assert rows["Line 1"]["value"] == "2026-03-01 1.00 Line 1"
    assert rows["Line 20"]["value"] == "2026-03-20 20.00 Line 20"
    assert "Line 21" not in rows
    assert rows["More"]["value"] == "…and 1 more"
    posted = _approve(engine, owner, card)
    assert posted["text"] == ("Imported 21 lines from long.csv into 1120 Savings ··4421. "
                              "Total 231.00.")
    (st,) = _statements(engine)
    assert st["line_count"] == 21
    assert len(_lines(engine, st["id"])) == 21


def test_list_statements_empty_books(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    listed = door.act(engine, "list_statements", {}, owner)
    assert listed["kind"] == "read", listed
    assert listed["text"] == "0 statements."
    assert listed["data"] == {"statements": [], "page": 1, "pages": 0}
    assert listed["amounts"] == []


def test_out_of_balance_ofx_refuses_exact_sentence(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    pre = "date,amount,description,number\n2018-02-21,1.00,Pre import,0002\n"
    _approve(engine, owner, _import(engine, owner, account="1120",
                                   file_name="pre.csv", content=pre))
    second = ("<STMTTRN>\n<TRNTYPE>DEBIT\n<DTPOSTED>20180221\n<TRNAMT>+1.00\n"
              "<FITID>0002\n<MEMO>FEE\n</STMTTRN>\n")
    content = OFX.replace("<BALAMT>500.00", "<BALAMT>501.00").replace(
        "</STMTTRN>", "</STMTTRN>\n" + second, 1)
    refused = _import(engine, owner, account="1120", file_name="off.ofx", content=content)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_out_of_balance"), refused
    assert refused["text"] == ("Start 400.00 plus lines 100.00 is 500.00, "
                               "but the file says 501.00.")
