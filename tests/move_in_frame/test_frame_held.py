"""The held file by name: the header of a held CSV, the newest of one name,
and each refusal of a held file that is no CSV, unknown or expired."""
from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select

from erpclaw_core import models as m, principals, uploads
from erpclaw_core.common import Refusal, company_ctx

from erpclaw_move_in import held, reads
from erpclaw_move_in.reads import MoveinFileHeader

from move_in_frame_helpers import hold_as_csv, hold_csv, hold_pdf

PERSON = "owner"


def _read(engine, name, **extra):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        ctx.extra.update(extra)
        return reads.run_movein_file_header(ctx, MoveinFileHeader(file=name))


def test_header_of_a_comma_csv(engine):
    hold_csv(engine, PERSON, "buyers.csv", b"Customer,Email,City,Old ID\nAcme,a@x,Austin,C-1\n")
    result = _read(engine, "buyers.csv")
    assert result.data == {"file": "buyers.csv", "header": ["Customer", "Email", "City", "Old ID"],
                           "columns": 4}
    assert result.text == "buyers.csv has 4 columns: Customer, Email, City, Old ID. Name the map from these."
    assert result.amounts == []


def test_header_of_a_tab_csv(engine):
    hold_csv(engine, PERSON, "buyers.csv", b"Customer\tEmail\nAcme\ta@x\n")
    result = _read(engine, "buyers.csv")
    assert result.data == {"file": "buyers.csv", "header": ["Customer", "Email"], "columns": 2}


def test_header_of_a_csv_with_a_byte_order_mark(engine):
    hold_csv(engine, PERSON, "buyers.csv", b"\xef\xbb\xbfCustomer,Email\nAcme,a@x\n")
    result = _read(engine, "buyers.csv")
    assert result.data["header"] == ["Customer", "Email"]


def test_header_with_a_blank_first_data_row(engine):
    hold_csv(engine, PERSON, "buyers.csv", b"Customer,Email\n\nAcme,a@x\n")
    result = _read(engine, "buyers.csv")
    assert result.data == {"file": "buyers.csv", "header": ["Customer", "Email"], "columns": 2}


def test_header_of_one_column_reads_singular(engine):
    hold_as_csv(engine, PERSON, "buyers.csv", b"Customer\nAcme\n")
    result = _read(engine, "buyers.csv")
    assert result.data == {"file": "buyers.csv", "header": ["Customer"], "columns": 1}
    assert result.text == "buyers.csv has 1 column: Customer. Name the map from these."


def test_header_of_a_blank_file_answers_its_header(engine):
    hold_as_csv(engine, PERSON, "blank.csv", b"Customer\n")
    result = _read(engine, "blank.csv")
    assert result.data == {"file": "blank.csv", "header": ["Customer"], "columns": 1}


def test_header_of_a_file_over_200kb_answers_its_header(engine):
    data = b"Customer,Email,City,Old ID\nX," + b"y" * 200_000 + b"\n"
    assert len(data) > 200_000
    hold_csv(engine, PERSON, "huge.csv", data)
    result = _read(engine, "huge.csv")
    assert result.data == {"file": "huge.csv", "header": ["Customer", "Email", "City", "Old ID"],
                           "columns": 4}


def test_held_pdf_refuses_unknown_format(engine):
    hold_pdf(engine, PERSON, "sheet.pdf")
    with pytest.raises(Refusal) as caught:
        _read(engine, "sheet.pdf")
    assert caught.value.code == "import_format_unknown"
    assert str(caught.value) == "ERPClaw imports CSV files. Save the spreadsheet as CSV and drop it again."


def test_unknown_name_refuses_with_the_held_names(engine):
    hold_as_csv(engine, PERSON, "buyers.csv", b"Customer\nAcme\n")
    with pytest.raises(Refusal) as caught:
        _read(engine, "missing.csv")
    assert caught.value.code == "upload_unknown"
    assert caught.value.options == ["buyers.csv"]


def test_two_held_files_of_one_name_read_the_newest(engine):
    hold_as_csv(engine, PERSON, "buyers.csv", b"Customer\nAcme\n")
    hold_csv(engine, PERSON, "buyers.csv", b"Customer,Email\nAcme,a@x\n")
    result = _read(engine, "buyers.csv")
    assert result.data["header"] == ["Customer", "Email"]
    with engine.connect() as conn:
        got = held.held_file(company_ctx(conn), "buyers.csv")
    assert got.data == b"Customer,Email\nAcme,a@x\n"
    assert (got.name, got.content_type) == ("buyers.csv", "text/csv")


def test_read_consumes_nothing(engine):
    hold_as_csv(engine, PERSON, "buyers.csv", b"Customer\nAcme\n")
    _read(engine, "buyers.csv")
    with engine.connect() as conn:
        assert [row["name"] for row in uploads.held(company_ctx(conn), PERSON)] == ["buyers.csv"]


def test_expired_upload_refuses_expired(engine):
    uploaded = hold_as_csv(engine, PERSON, "buyers.csv", b"Customer\nAcme\n")
    with engine.begin() as conn:
        at = dt.datetime.now(dt.timezone.utc)
        conn.execute(m.upload.update().where(m.upload.c.id == uploaded["id"]).values(
            created_at=at - dt.timedelta(hours=25), expires_at=at - dt.timedelta(hours=1)))
    with pytest.raises(Refusal) as caught:
        _read(engine, "buyers.csv")
    assert caught.value.code == "upload_expired"


def test_second_person_reads_the_preparer_held_file(engine):
    hold_as_csv(engine, PERSON, "buyers.csv", b"Customer\nAcme\n")
    with engine.connect() as conn:
        preparer_id = principals.owner(conn)["id"]
    with engine.connect() as conn:
        ctx = company_ctx(conn, actor="assistant")
        ctx.extra["preparer_id"] = preparer_id
        got = held.held_file(ctx, "buyers.csv")
    assert (got.name, got.data) == ("buyers.csv", b"Customer\nAcme\n")
