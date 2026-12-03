"""The frame's shared names, as the file kinds import them: the held file,
the CSV parse, the map check, the typed rows and the batch record."""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal, company_ctx

from erpclaw_move_in import batches, column_map, csv_file
from erpclaw_move_in.column_map import Field, TypedRow, check_map, typed_rows
from erpclaw_move_in.csv_file import CsvFile, CsvRow, parse_csv
from erpclaw_move_in.held import HeldFile, held_file

from move_in_frame_helpers import hold_csv, movein_tables

PERSON = "owner"

CHART_HEADER = ("number", "name", "root", "role", "group", "parent", "frozen")
CHART_TEXT = ("number,name,root,role,group,parent,frozen\n"
              "1000,Assets,asset,,true,,false\n"
              "1500,Equipment,asset,,false,1000,false\n")


def _chart_vocabulary():
    return {
        "number": Field(name="number", kind="text", required=True, length=20),
        "name": Field(name="name", kind="text", required=True, length=200),
        "root": Field(name="root", kind="word", required=True,
                      words=("asset", "liability", "equity", "income", "expense")),
        "role": Field(name="role", kind="text", required=False, length=200),
        "group": Field(name="group", kind="word", required=True, words=("true", "false")),
        "parent": Field(name="parent", kind="text", required=False, length=20),
        "frozen": Field(name="frozen", kind="word", required=True, words=("true", "false")),
    }


def _made(name="chart.csv", text=CHART_TEXT):
    data = text.encode()
    return HeldFile(name=name, upload_id="00000000-0000-0000-0000-000000000001",
                    sha256=hashlib.sha256(data).hexdigest(), data=data,
                    content_type="text/csv")


def _identity():
    return {name: name for name in CHART_HEADER}


def test_held_file_answers_the_upload_with_its_bytes(engine):
    hold_csv(engine, PERSON, "chart.csv", CHART_TEXT.encode())
    with engine.connect() as conn:
        got = held_file(company_ctx(conn), "chart.csv")
    assert isinstance(got, HeldFile)
    assert got.name == "chart.csv"
    assert got.data == CHART_TEXT.encode()
    assert got.sha256 == hashlib.sha256(CHART_TEXT.encode()).hexdigest()
    assert got.content_type == "text/csv"
    assert got.upload_id


def test_parse_csv_numbers_rows_by_their_file_line():
    parsed = parse_csv(_made())
    assert isinstance(parsed, CsvFile)
    assert parsed.header == CHART_HEADER
    assert parsed.delimiter == ","
    assert [(row.number, row.cells["number"], row.cells["name"]) for row in parsed.rows] == [
        (2, "1000", "Assets"), (3, "1500", "Equipment")]
    assert isinstance(parsed.rows[0], CsvRow)


def test_parse_csv_keeps_raw_cells_for_the_typed_step():
    parsed = parse_csv(_made(text="number,name,root,role,group,parent,frozen\n"
                                  "1510, Gear ,asset,,false,1000,true\n"))
    assert parsed.rows[0].cells["name"] == " Gear "


def test_parse_csv_refusals_in_order():
    with pytest.raises(Refusal) as caught:
        parse_csv(_made(text="number\n"))
    assert caught.value.code == "import_blank_file"
    assert str(caught.value) == "The file holds no rows."
    data = b"x" * 200_001
    big = HeldFile(name="big.csv", upload_id="u", sha256="s", data=data, content_type="text/csv")
    with pytest.raises(Refusal) as caught:
        parse_csv(big)
    assert caught.value.code == "import_too_large"
    rows = [f"15{i:02d},Gear {i},asset,,false,1000,false" for i in range(501)]
    text = "number,name,root,role,group,parent,frozen\n" + "\n".join(rows) + "\n"
    with pytest.raises(Refusal) as caught:
        parse_csv(_made(text=text))
    assert caught.value.code == "import_too_many"
    with pytest.raises(Refusal) as caught:
        parse_csv(_made(text="number,number\n1,2\n"))
    assert caught.value.code == "import_map_unknown"
    bad = HeldFile(name="bad.csv", upload_id="u", sha256="s", data=b"\xff\xfe",
                   content_type="text/csv")
    with pytest.raises(Refusal) as caught:
        parse_csv(bad)
    assert caught.value.code == "import_format_unknown"


def test_check_map_with_a_plain_vocabulary():
    assert check_map(_chart_vocabulary(), CHART_HEADER, _identity()) is None
    with pytest.raises(Refusal) as caught:
        check_map(_chart_vocabulary(), CHART_HEADER, {"Nope": "number"})
    assert caught.value.code == "import_map_unknown"
    with pytest.raises(Refusal) as caught:
        check_map(_chart_vocabulary(), CHART_HEADER, {"number": "bogus"})
    assert caught.value.code == "import_map_unknown"
    with pytest.raises(Refusal) as caught:
        check_map(_chart_vocabulary(), CHART_HEADER, {"number": "name", "name": "name"})
    assert caught.value.code == "import_map_unknown"
    short = {name: name for name in CHART_HEADER if name != "number"}
    with pytest.raises(Refusal) as caught:
        check_map(_chart_vocabulary(), CHART_HEADER, short)
    assert caught.value.code == "import_map_unknown"


def test_typed_rows_type_each_kind():
    vocabulary = _chart_vocabulary()
    parsed = parse_csv(_made())
    check_map(vocabulary, parsed.header, _identity())
    typed = typed_rows(None, parsed, vocabulary, _identity())
    assert typed.date_format is None
    assert [row.number for row in typed.rows] == [2, 3]
    first = typed.rows[0].values
    assert (first["number"], first["name"], first["root"]) == ("1000", "Assets", "asset")
    assert (first["group"], first["frozen"]) == ("true", "false")
    assert (first["role"], first["parent"]) == (None, None)


def test_typed_rows_strip_and_short_rows_refuse():
    vocabulary = _chart_vocabulary()
    parsed = parse_csv(_made(text="number,name,root,role,group,parent,frozen\n"
                                  "1510, Gear ,asset,,false,1000,true\n"))
    typed = typed_rows(None, parsed, vocabulary, _identity())
    assert typed.rows[0].values["name"] == "Gear"
    short = parse_csv(_made(text="number,name,root,role,group,parent,frozen\n"
                                 "1500,Equipment,asset,,false,1000\n"))
    with pytest.raises(Refusal) as caught:
        typed_rows(None, short, vocabulary, _identity())
    assert caught.value.code == "import_row"
    assert str(caught.value).startswith("Row 2")
    bad = parse_csv(_made(text="number,name,root,role,group,parent,frozen\n"
                               "1500,Equipment,asset,,maybe,1000,false\n"))
    with pytest.raises(Refusal) as caught:
        typed_rows(None, bad, vocabulary, _identity())
    assert caught.value.code == "import_row"
    assert str(caught.value).startswith("Row 2")


def test_typed_rows_read_decimals_dates_wholes_and_words(engine):
    vocabulary = {
        "customer": Field(name="customer", kind="text", required=True, length=200),
        "open_amount": Field(name="open_amount", kind="decimal", required=True),
        "original_date": Field(name="original_date", kind="date", required=True),
        "payment_days": Field(name="payment_days", kind="whole", required=False),
        "kind": Field(name="kind", kind="word", required=False, words=("stock", "service")),
    }
    mapping = {"Customer": "customer", "Amount": "open_amount", "Date": "original_date",
               "Days": "payment_days", "Kind": "kind"}
    text = ("Customer,Amount,Date,Days,Kind\n"
            "Acme,\"1,200.00\",2025-12-18,30,Stock\n"
            "Hooli,800.50,2025-12-19,,\n")
    parsed = parse_csv(_made(name="open.csv", text=text))
    check_map(vocabulary, parsed.header, mapping)
    with engine.connect() as conn:
        typed = typed_rows(company_ctx(conn), parsed, vocabulary, mapping)
    assert typed.date_format == "%Y-%m-%d"
    first, second = (row.values for row in typed.rows)
    assert first["open_amount"] == Decimal("1200.00")
    assert first["original_date"] == date(2025, 12, 18)
    assert (first["payment_days"], first["kind"]) == (30, "stock")
    assert (second["payment_days"], second["kind"]) == (None, None)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            typed_rows(ctx, parsed, vocabulary, mapping, date_format="%d/%m/%Y")
    assert caught.value.code == "import_row"


def test_batch_record_takes_typed_rows(engine):
    movein_tables(engine)
    hold_csv(engine, PERSON, "chart.csv", CHART_TEXT.encode())
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        held = held_file(ctx, "chart.csv")
        batches.check_new_file(ctx, held)
    parsed = parse_csv(held)
    typed = typed_rows(None, parsed, _chart_vocabulary(), _identity())
    rows = [TypedRow(number=row.number, values={
        "row_no": row.number, "local_kind": "account",
        "label": f"{row.values['number']} {row.values['name']}"}) for row in typed.rows]
    with engine.begin() as conn:
        number = batches.record(company_ctx(conn), "chart", held, "spreadsheet",
                                None, rows, mode="add", object_count=2)
    assert number == 1
    with engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            batches.check_new_file(company_ctx(conn), held)
    assert caught.value.code == "file_already_imported"
    assert str(caught.value) == "chart.csv was already imported as batch 1."
    assert column_map.__name__ == "erpclaw_move_in.column_map"
