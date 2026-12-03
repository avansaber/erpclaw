"""The column map and the typed cells: the four refusals in order, each type and
its text with the file's line, and the filled-in date format."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import update

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx

from erpclaw_move_in.column_map import (CHOICE, DATE, DECIMAL, INTEGER, TEXT, FieldSpec, Vocabulary,
                                        check_map, parse_cell, parse_row, resolve_date_format,
                                        unused_columns)
from erpclaw_move_in.csv_file import Row, parse

VOCABULARY = Vocabulary("customers", {
    "customer": FieldSpec(True, TEXT, length=200, label="the customer name"),
    "email": FieldSpec(False, TEXT, length=200, label="the email"),
    "city": FieldSpec(False, TEXT, length=100, label="the city"),
    "payment_days": FieldSpec(False, INTEGER),
    "old_id": FieldSpec(False, TEXT, length=200, label="the old id"),
})
HEADER = ("Customer", "Email")


def _ctx(engine):
    with engine.connect() as conn:
        return company_ctx(conn)


def test_valid_map_returns_as_approved():
    assert check_map(VOCABULARY, HEADER, {"Customer": "customer"}) == {"Customer": "customer"}


def test_key_the_file_lacks_refuses_first():
    with pytest.raises(Refusal) as caught:
        check_map(VOCABULARY, HEADER, {"Customer": "customer", "Nope": "bogus"})
    assert caught.value.code == "import_map_unknown"
    assert str(caught.value) == "Row 1 has no column Nope; the map names columns that the file lacks."


def test_value_that_is_no_field_refuses_second():
    with pytest.raises(Refusal) as caught:
        check_map(VOCABULARY, HEADER, {"Customer": "bogus"})
    assert caught.value.code == "import_map_unknown"
    assert str(caught.value) == ("bogus is not a field of a customers file. The fields are: customer, email, "
                                 "city, payment_days, old_id.")


def test_field_mapped_twice_refuses_third():
    with pytest.raises(Refusal) as caught:
        check_map(VOCABULARY, HEADER, {"Customer": "customer", "Email": "customer"})
    assert caught.value.code == "import_map_unknown"
    assert str(caught.value) == "Two columns map to customer: Customer and Email."


def test_required_field_not_mapped_refuses_last():
    with pytest.raises(Refusal) as caught:
        check_map(VOCABULARY, HEADER, {"Email": "email"})
    assert caught.value.code == "import_map_unknown"
    assert str(caught.value) == "The map names no column for customer; a customers file needs it."


def test_keys_match_exactly_as_written():
    with pytest.raises(Refusal) as caught:
        check_map(VOCABULARY, HEADER, {"customer": "customer"})
    assert caught.value.code == "import_map_unknown"


def test_unused_columns_come_back_in_file_order():
    assert unused_columns(("Customer", "Email", "City"), {"Customer": "customer"}) == ["Email", "City"]
    assert unused_columns(HEADER, {"Customer": "customer", "Email": "email"}) == []


def test_text_strips_and_refuses_past_its_length(engine):
    ctx = _ctx(engine)
    assert parse_cell(VOCABULARY.fields["customer"], "customer", 7, "  Acme  ",
                      ctx=ctx, date_format=None) == "Acme"
    with pytest.raises(Refusal) as caught:
        parse_cell(VOCABULARY.fields["customer"], "customer", 7, "x" * 201,
                   ctx=ctx, date_format=None)
    assert caught.value.code == "import_row"
    assert str(caught.value) == "Row 7: the customer name is over 200 characters."


def test_decimal_takes_commas_spaces_and_the_books_scale(engine):
    ctx = _ctx(engine)
    assert ctx.currency == "USD"
    spec = FieldSpec(True, DECIMAL)
    assert parse_cell(spec, "open_amount", 2, "1,200.00", ctx=ctx, date_format=None) == Decimal("1200.00")
    assert parse_cell(spec, "open_amount", 2, " 800.50 ", ctx=ctx, date_format=None) == Decimal("800.50")
    assert parse_cell(spec, "open_amount", 2, "12", ctx=ctx, date_format=None) == Decimal("12.00")


def test_decimal_minus_refuses_with_the_default_words(engine):
    ctx = _ctx(engine)
    with pytest.raises(Refusal) as caught:
        parse_cell(FieldSpec(True, DECIMAL), "open_amount", 7, "-120.00", ctx=ctx, date_format=None)
    assert caught.value.code == "import_row"
    assert str(caught.value) == ("Row 7: -120.00 is negative. A negative open amount is a credit; "
                                 "enter it by hand.")


def test_decimal_minus_takes_a_kind_words(engine):
    ctx = _ctx(engine)
    spec = FieldSpec(True, DECIMAL, negative="; put it in the other column.")
    with pytest.raises(Refusal) as caught:
        parse_cell(spec, "debit", 4, "-50.00", ctx=ctx, date_format=None)
    assert str(caught.value) == "Row 4: -50.00 is negative; put it in the other column."


def test_decimal_that_is_no_number_refuses_with_the_cell(engine):
    ctx = _ctx(engine)
    for cell in ("12,0O", "12.345", "abc", "1E3"):
        with pytest.raises(Refusal) as caught:
            parse_cell(FieldSpec(True, DECIMAL), "open_amount", 7, cell, ctx=ctx, date_format=None)
        assert caught.value.code == "import_row"
        assert str(caught.value) == f"Row 7: {cell} is not an amount."


def test_integer_takes_digits_only(engine):
    ctx = _ctx(engine)
    spec = FieldSpec(False, INTEGER)
    assert parse_cell(spec, "payment_days", 2, "30", ctx=ctx, date_format=None) == 30
    for cell in ("3.0", "1,000", "soon", "+30", "3_0"):
        with pytest.raises(Refusal) as caught:
            parse_cell(spec, "payment_days", 7, cell, ctx=ctx, date_format=None)
        assert str(caught.value) == f"Row 7: {cell} is not a whole number."


def test_choice_compares_without_case_and_returns_the_listed_word(engine):
    ctx = _ctx(engine)
    spec = FieldSpec(False, CHOICE, words=("stock", "service"))
    assert parse_cell(spec, "kind", 2, "Stock", ctx=ctx, date_format=None) == "stock"
    with pytest.raises(Refusal) as caught:
        parse_cell(spec, "kind", 7, "digital", ctx=ctx, date_format=None)
    assert str(caught.value) == "Row 7: digital is not one of: stock, service."


def test_empty_cell_parses_as_nothing_for_every_type(engine):
    ctx = _ctx(engine)
    assert parse_cell(FieldSpec(True, TEXT, length=5), "customer", 2, "   ",
                      ctx=ctx, date_format=None) is None
    assert parse_cell(FieldSpec(True, DECIMAL), "open_amount", 2, "", ctx=ctx, date_format=None) is None
    assert parse_cell(FieldSpec(False, INTEGER), "payment_days", 2, "", ctx=ctx, date_format=None) is None
    assert parse_cell(FieldSpec(False, CHOICE, words=("a",)), "kind", 2, "",
                      ctx=ctx, date_format=None) is None
    assert parse_cell(FieldSpec(True, DATE), "original_date", 2, "", ctx=ctx,
                      date_format="%Y-%m-%d") is None


def test_date_parses_with_the_sent_format(engine):
    ctx = _ctx(engine)
    value = parse_cell(FieldSpec(True, DATE), "original_date", 2, "18/12/2025",
                       ctx=ctx, date_format="%d/%m/%Y")
    assert value == date(2025, 12, 18)
    with pytest.raises(Refusal) as caught:
        parse_cell(FieldSpec(True, DATE), "original_date", 7, "18/13/2025",
                   ctx=ctx, date_format="%d/%m/%Y")
    assert str(caught.value) == "Row 7: 18/13/2025 is not a date."


def _dated_vocabulary():
    return Vocabulary("open_invoices", {
        "customer": FieldSpec(True, TEXT, length=200, label="the customer name"),
        "original_date": FieldSpec(True, DATE),
        "due_date": FieldSpec(False, DATE),
        "open_amount": FieldSpec(True, DECIMAL),
    })


def test_iso_first_date_fills_iso(engine):
    ctx = _ctx(engine)
    vocabulary = _dated_vocabulary()
    parsed = parse(b"Cust,Orig,Due,Amt\nAcme,2025-12-18,2026-01-17,1200.00\n")
    mapping = {"Cust": "customer", "Orig": "original_date", "Due": "due_date", "Amt": "open_amount"}
    fmt, filled = resolve_date_format(ctx, vocabulary, parsed.header, mapping, parsed.rows, None)
    assert fmt == "%Y-%m-%d"
    assert (filled.value, filled.why) == ("%Y-%m-%d", "read_from_file")
    assert "2025-12-18 is YYYY-MM-DD" in filled.text


def test_other_first_date_fills_the_books_order(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(update(m.company).where(m.company.c.id == ctx.company_id).values(date_order="MDY"))
    with engine.connect() as conn:
        ctx = company_ctx(conn)
    assert ctx.date_order == "MDY"
    vocabulary = _dated_vocabulary()
    parsed = parse(b"Cust,Orig,Due,Amt\nAcme,12/18/2025,01/17/2026,1200.00\n")
    mapping = {"Cust": "customer", "Orig": "original_date", "Due": "due_date", "Amt": "open_amount"}
    fmt, filled = resolve_date_format(ctx, vocabulary, parsed.header, mapping, parsed.rows, None)
    assert fmt == "%m/%d/%Y"
    assert (filled.value, filled.why) == ("%m/%d/%Y", "books_date_order")
    assert "books' date order is used" in filled.text
    values = parse_row(vocabulary, parsed.header, mapping, 2, parsed.rows[0].cells,
                       ctx=ctx, date_format=fmt)
    assert values["original_date"] == date(2025, 12, 18)


def test_sent_format_is_used_as_sent_with_no_filled_pair(engine):
    ctx = _ctx(engine)
    vocabulary = _dated_vocabulary()
    parsed = parse(b"Cust,Orig\nAcme,2025-12-18\n")
    fmt, filled = resolve_date_format(ctx, vocabulary, parsed.header, {"Cust": "customer", "Orig": "original_date"},
                                      parsed.rows, "%Y-%m-%d")
    assert (fmt, filled) == ("%Y-%m-%d", None)


def test_file_with_no_mapped_date_field_fills_nothing(engine):
    ctx = _ctx(engine)
    parsed = parse(b"Customer,Email\nAcme,a@x\n")
    fmt, filled = resolve_date_format(ctx, VOCABULARY, parsed.header, {"Customer": "customer", "Email": "email"},
                                      parsed.rows, None)
    assert (fmt, filled) == (None, None)


def test_row_numbers_follow_the_file_past_a_blank_line(engine):
    ctx = _ctx(engine)
    vocabulary = Vocabulary("open_invoices", {
        "customer": FieldSpec(True, TEXT, length=200, label="the customer name"),
        "open_amount": FieldSpec(True, DECIMAL)})
    parsed = parse(b"Customer,Amt\n\nAcme,\"12,0O\"\n")
    assert [row.number for row in parsed.rows] == [3]
    row = parsed.rows[0]
    with pytest.raises(Refusal) as caught:
        parse_row(vocabulary, parsed.header, {"Customer": "customer", "Amt": "open_amount"}, row.number,
                  row.cells, ctx=ctx, date_format=None)
    assert str(caught.value) == "Row 3: 12,0O is not an amount."
