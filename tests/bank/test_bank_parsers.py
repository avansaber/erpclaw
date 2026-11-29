"""Statement file parsers: CSV and OFX/QBO return one identical shape.

No books needed: the parsers are pure functions of the file content.
"""
from pathlib import Path

import pytest

from erpclaw_bank.parsers import StatementParseError, parse_csv, parse_ofx

FIXTURES = Path(__file__).parent / "fixtures"


def test_worked_csv():
    content = (FIXTURES / "sample.csv").read_text()
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert parsed.format == "csv"
    assert parsed.count == 3
    assert [line.amount for line in parsed.lines] == ["270.00", "-250.00", "-12.00"]
    assert parsed.total == "8.00"
    assert [line.reference for line in parsed.lines] == ["PAY-7", "SPAY-1", "FEE-JAN"]
    assert [line.date for line in parsed.lines] == ["2026-01-05", "2026-01-12", "2026-01-31"]
    assert [line.description for line in parsed.lines] == [
        "Bright Dental payment", "City Power bill", "Monthly fee"]
    assert [line.number for line in parsed.lines] == [None, None, None]
    assert [line.info for line in parsed.lines] == [{}, {}, {}]
    assert parsed.first_date == "2026-01-05"
    assert parsed.last_date == "2026-01-31"
    assert parsed.end_date is None
    assert parsed.start_balance is None
    assert parsed.end_balance is None


def test_comma_decimal_csv():
    content = 'date,amount\n01/01/2026,"1.000,50"\n01/01/2026,-20\n'
    parsed = parse_csv(content, date_format="%d/%m/%Y", delimiter=",", decimal_point=",")
    assert [line.amount for line in parsed.lines] == ["1000.50", "-20"]
    assert [line.date for line in parsed.lines] == ["2026-01-01", "2026-01-01"]
    assert parsed.total == "980.50"
    assert parsed.count == 2


def test_deposit_withdrawal_pair():
    content = "Date,Deposit,Withdrawal\n2026-01-05,100.00,30.00\n"
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert [line.amount for line in parsed.lines] == ["70.00"]
    assert parsed.total == "70.00"


def test_pair_empty_side_counts_as_zero():
    content = "date,deposit,withdrawal\n2026-01-05,50.00,\n2026-01-06,,10.00\n"
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert [line.amount for line in parsed.lines] == ["50.00", "-10.00"]
    assert parsed.total == "40.00"


def test_pair_both_empty_raises_no_amount():
    content = "date,deposit,withdrawal\n2026-01-05,,\n"
    with pytest.raises(StatementParseError) as caught:
        parse_csv(content, date_format="%Y-%m-%d")
    assert caught.value.reason == "no amount"
    assert caught.value.row_no == 2


def test_amount_column_wins_over_pair():
    content = "date,amount,deposit,withdrawal\n2026-01-05,5.00,100.00,30.00\n"
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert [line.amount for line in parsed.lines] == ["5.00"]


def test_alternate_headers_accepted():
    content = "Posting Date,Amount,Memo\n2026-01-05,270.00,Bright Dental payment\n"
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert parsed.count == 1
    assert parsed.lines[0].date == "2026-01-05"
    assert parsed.lines[0].amount == "270.00"
    assert parsed.lines[0].description == "Bright Dental payment"


def test_unknown_headers_ignored():
    content = "date,amount,bogus column\n2026-01-05,10.00,whatever\n"
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert [line.amount for line in parsed.lines] == ["10.00"]


def test_number_and_reference_columns():
    content = "date,amount,Transaction ID,Reference\n2026-01-05,10.00,ABC-1,REF-9\n"
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert parsed.lines[0].number == "ABC-1"
    assert parsed.lines[0].reference == "REF-9"


def test_empty_number_and_reference_become_none():
    content = "date,amount,number,reference\n2026-01-05,10.00,,\n"
    parsed = parse_csv(content, date_format="%Y-%m-%d")
    assert parsed.lines[0].number is None
    assert parsed.lines[0].reference is None
    assert parsed.lines[0].description == ""


def test_missing_date_column():
    with pytest.raises(StatementParseError) as caught:
        parse_csv("Amount\n1.00\n", date_format="%Y-%m-%d")
    assert caught.value.reason == "missing column: date"
    assert caught.value.row_no is None


def test_missing_amount_column():
    with pytest.raises(StatementParseError) as caught:
        parse_csv("Date\n2026-01-05\n", date_format="%Y-%m-%d")
    assert caught.value.reason == "missing column: amount"
    assert caught.value.row_no is None


def test_incomplete_pair_never_named():
    with pytest.raises(StatementParseError) as caught:
        parse_csv("Date,Deposit\n2026-01-05,10.00\n", date_format="%Y-%m-%d")
    assert caught.value.reason == "missing column: amount"
    assert caught.value.row_no is None


def test_bad_date_on_second_data_row():
    content = "date,amount\n2026-01-05,10.00\nnot a date,20.00\n"
    with pytest.raises(StatementParseError) as caught:
        parse_csv(content, date_format="%Y-%m-%d")
    assert caught.value.reason == "bad date"
    assert caught.value.row_no == 3


def test_empty_date_is_bad_date():
    content = "date,amount\n,10.00\n"
    with pytest.raises(StatementParseError) as caught:
        parse_csv(content, date_format="%Y-%m-%d")
    assert caught.value.reason == "bad date"
    assert caught.value.row_no == 2


def test_empty_amount_is_no_amount():
    content = "date,amount\n2026-01-05,\n"
    with pytest.raises(StatementParseError) as caught:
        parse_csv(content, date_format="%Y-%m-%d")
    assert caught.value.reason == "no amount"
    assert caught.value.row_no == 2


def test_fully_empty_rows_skipped_with_physical_numbering():
    content = "date,amount\n2026-01-05,10.00\n\n   \n2026-01-07,bad!!\n"
    with pytest.raises(StatementParseError) as caught:
        parse_csv(content, date_format="%Y-%m-%d")
    assert caught.value.reason == "bad amount"
    assert caught.value.row_no == 5


def test_header_only_csv_raises():
    with pytest.raises(StatementParseError) as caught:
        parse_csv("date,amount\n", date_format="%Y-%m-%d")
    assert caught.value.reason == "no lines"
    assert caught.value.row_no is None


def test_only_empty_rows_raises_no_lines():
    with pytest.raises(StatementParseError) as caught:
        parse_csv("date,amount\n\n   \n", date_format="%Y-%m-%d")
    assert caught.value.reason == "no lines"
    assert caught.value.row_no is None


def test_double_dotted_amount_raises_naming_row():
    content = "date,amount\n2026-01-05,12.34.56\n"
    with pytest.raises(StatementParseError) as caught:
        parse_csv(content, date_format="%Y-%m-%d")
    assert caught.value.reason == "bad amount"
    assert caught.value.row_no == 2


def test_ofx_fixture():
    content = (FIXTURES / "statement.ofx").read_text()
    parsed = parse_ofx(content)
    assert parsed.format == "ofx"
    assert parsed.count == 1
    (line,) = parsed.lines
    assert line.number == "0001"
    assert line.date == "2018-02-21"
    assert line.amount == "100.00"
    assert line.description == "COMMUNICATION"
    assert line.reference is None
    assert line.info == {"ofx_type": "credit"}
    assert parsed.total == "100.00"
    assert parsed.first_date == "2018-02-21"
    assert parsed.last_date == "2018-02-21"
    assert parsed.end_date == "2018-02-22"
    assert parsed.start_balance == "400.00"
    assert parsed.end_balance == "500.00"


def test_qbo_matches_ofx():
    expected = parse_ofx((FIXTURES / "statement.ofx").read_text())
    parsed = parse_ofx((FIXTURES / "statement.qbo").read_text(), format="qbo")
    assert parsed.format == "qbo"
    assert parsed.lines == expected.lines
    assert parsed.total == expected.total
    assert parsed.count == expected.count
    assert parsed.first_date == expected.first_date
    assert parsed.last_date == expected.last_date
    assert parsed.end_date == expected.end_date
    assert parsed.start_balance == expected.start_balance
    assert parsed.end_balance == expected.end_balance


def test_ofx_with_two_accounts_raises():
    text = (FIXTURES / "statement.ofx").read_text()
    block = text[text.index("<STMTRS>"):text.index("</STMTRS>") + len("</STMTRS>")]
    two = text.replace("</STMTRS>", "</STMTRS>\n" + block, 1)
    with pytest.raises(StatementParseError) as caught:
        parse_ofx(two)
    assert caught.value.reason == "more than one account"
    assert caught.value.row_no is None


def test_ofx_with_no_accounts_raises_no_lines():
    text = (FIXTURES / "statement.ofx").read_text()
    block = text[text.index("<STMTRS>"):text.index("</STMTRS>") + len("</STMTRS>")]
    with pytest.raises(StatementParseError) as caught:
        parse_ofx(text.replace(block, ""))
    assert caught.value.reason == "no lines"
    assert caught.value.row_no is None


def test_unreadable_ofx_raises_no_lines():
    with pytest.raises(StatementParseError) as caught:
        parse_ofx("this is not a statement file\n")
    assert caught.value.reason == "no lines"
    assert caught.value.row_no is None
