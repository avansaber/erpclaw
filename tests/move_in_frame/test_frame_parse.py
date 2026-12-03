"""The shared CSV parse: caps, rows, header, check order. No books."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal

from erpclaw_move_in import csv_file

HEADER = b"Customer,Email,City,Old ID\n"


def _rows(count: int, width: int = 10) -> bytes:
    return b"".join(b"C%d,%s,,\n" % (n, b"x" * width) for n in range(count))


def test_comma_file_parses_with_file_lines_as_row_numbers():
    parsed = csv_file.parse(HEADER + b"Acme,a@x,Austin,C-1\nHooli,h@x,,C-2\n")
    assert parsed.header == ("Customer", "Email", "City", "Old ID")
    assert [(row.number, row.cells) for row in parsed.rows] == [
        (2, ("Acme", "a@x", "Austin", "C-1")), (3, ("Hooli", "h@x", "", "C-2"))]
    assert parsed.delimiter == ","


def test_tab_file_without_a_comma_reads_on_tabs():
    parsed = csv_file.parse(b"Customer\tEmail\nAcme\ta@x\n")
    assert parsed.header == ("Customer", "Email")
    assert [(row.number, row.cells) for row in parsed.rows] == [(2, ("Acme", "a@x"))]
    assert parsed.delimiter == "\t"


def test_tab_file_with_a_comma_stays_on_commas():
    parsed = csv_file.parse(b"Customer,Note\nAcme\tx,y\n")
    assert parsed.header == ("Customer", "Note")
    assert [row.cells for row in parsed.rows] == [("Acme\tx", "y")]


def test_byte_order_mark_is_stripped_from_the_header():
    parsed = csv_file.parse(b"\xef\xbb\xbfCustomer,Email\nAcme,a@x\n")
    assert parsed.header == ("Customer", "Email")


def test_header_and_cells_are_stripped():
    parsed = csv_file.parse(b"  Customer , Email \n  Acme  ,  a@x  \n")
    assert parsed.header == ("Customer", "Email")
    assert [row.cells for row in parsed.rows] == [("Acme", "a@x")]


def test_blank_lines_are_skipped_and_keep_later_numbers():
    parsed = csv_file.parse(HEADER + b"\nAcme,a@x,,\n   \nHooli,h@x,,\n")
    assert [row.number for row in parsed.rows] == [3, 5]


def test_file_over_200000_bytes_refuses_too_large():
    data = HEADER + _rows(10, width=25000)
    assert len(data) > 200_000
    with pytest.raises(Refusal) as caught:
        csv_file.parse(data)
    assert caught.value.code == "import_too_large"
    assert str(caught.value) == "That file is over 200 KB. Split it into parts of at most 500 rows."


def test_file_of_exactly_200000_bytes_passes_the_size_cap():
    data = HEADER + _rows(400, width=400)
    padding = 200_000 - len(data)
    assert padding > 0
    extra = padding // 406
    data += b"".join(b"#%d,%s\n" % (n, b"y" * 400) for n in range(extra))
    data += b"#," + b"y" * (200_000 - len(data) - 3) + b"\n"
    assert len(data) == 200_000
    assert len(csv_file.parse(data).rows) == 401 + extra


def test_field_past_the_csv_limit_refuses_unknown_format():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(HEADER + b"C1," + b"z" * 140_000 + b"\n")
    assert caught.value.code == "import_format_unknown"


def test_header_only_file_refuses_blank():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"Customer\n")
    assert caught.value.code == "import_blank_file"
    assert str(caught.value) == "The file holds no rows."


def test_empty_file_refuses_blank():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"")
    assert caught.value.code == "import_blank_file"


def test_header_with_only_blank_lines_after_refuses_blank():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"Customer\n\n   \n")
    assert caught.value.code == "import_blank_file"


def test_501_rows_refuse_too_many_with_the_count():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(HEADER + _rows(501))
    assert caught.value.code == "import_too_many"
    assert str(caught.value) == "That file holds 501 rows. Split it into parts of at most 500 rows."


def test_500_rows_pass_the_row_cap():
    assert len(csv_file.parse(HEADER + _rows(500)).rows) == 500


def test_blank_lines_do_not_count_toward_the_row_cap():
    assert len(csv_file.parse(HEADER + b"\n" + _rows(500)).rows) == 500


def test_twice_held_header_cell_refuses_with_its_name():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"Customer,Amount,Amount\nAcme,1,2\n")
    assert caught.value.code == "import_map_unknown"
    assert str(caught.value) == "Row 1 holds the column Amount twice; rename one and drop the file again."


def test_bytes_that_do_not_decode_refuse_unknown_format():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"Customer\n\xff\xfe\n")
    assert caught.value.code == "import_format_unknown"


def test_size_is_checked_before_decoding():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"\xff\xfe" + b"z" * 200_000)
    assert caught.value.code == "import_too_large"


def test_row_caps_are_checked_before_the_header():
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"Customer,Amount,Amount\n" + _rows(501))
    assert caught.value.code == "import_too_many"
    with pytest.raises(Refusal) as caught:
        csv_file.parse(b"Customer,Amount,Amount\n")
    assert caught.value.code == "import_blank_file"


def test_header_of_answers_without_size_or_row_caps():
    data = HEADER + _rows(10, width=25000)
    assert len(data) > 200_000
    assert csv_file.header_of(data) == ("Customer", "Email", "City", "Old ID")
    assert csv_file.header_of(b"Customer\n") == ("Customer",)
    assert csv_file.header_of(b"\xef\xbb\xbfA\tB\n1\t2\n") == ("A", "B")


def test_header_of_empty_bytes_refuses_blank():
    with pytest.raises(Refusal) as caught:
        csv_file.header_of(b"")
    assert caught.value.code == "import_blank_file"


def test_header_of_undecodable_bytes_refuses_unknown_format():
    with pytest.raises(Refusal) as caught:
        csv_file.header_of(b"\xff\xfe")
    assert caught.value.code == "import_format_unknown"
