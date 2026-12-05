"""The hold takes CSV text while a plugin enabled in the books reads it.

A UTF-8 file with a comma or a tab in its first line is held as `text/csv`,
bytes unchanged; any other text under a name not ending in `.csv` is refused,
naming all four types while CSV is on and the three document types while it
is off. The file store itself never takes CSV.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from erpclaw_core import files
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import Plugin, disable_plugin

import service_plugins
from file_samples import HTML, PDF

COMMA = b"name,amount\nacme,12.50\n"
TAB = b"name\tamount\nacme\t12.50\n"
MARKED = b"\xef\xbb\xbfname,amount\nacme,12.50\n"


def _reader(name="csv_reader", **over):
    base = dict(upload_types=["text/csv"])
    base.update(over)
    return Plugin(manifest=service_plugins.manifest(name, **base), kind="business-module",
                  artifact_digest="0" * 64)


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


@pytest.mark.parametrize("data", [COMMA, TAB, MARKED])
def test_csv_text_is_held_while_a_plugin_reads_it(engine, monkeypatch, data):
    service_plugins.install(monkeypatch, engine, _reader())
    row = _hold(engine, "lines.csv", data)
    assert row["media_type"] == "text/csv"
    with engine.connect() as conn:
        back, raw = core_uploads.read(company_ctx(conn), row["id"])
    assert back["media_type"] == "text/csv"
    assert raw == data


def test_other_text_is_refused_naming_all_four_types(engine, monkeypatch):
    service_plugins.install(monkeypatch, engine, _reader())
    others = [b"just some words\nsecond line, with a comma\n",  # no comma or tab in the first line
              b"\xff\xfe\x00not-utf8",  # not UTF-8
              b"\nname,amount\n",  # an empty first line
              HTML]
    for data in others:
        with engine.begin() as conn:
            with pytest.raises(Refusal) as caught:
                core_uploads.hold(company_ctx(conn), "owner", "lines.txt", data)
        assert caught.value.code == "file_type_refused"
        assert str(caught.value) == files.CSV_REFUSED_TEXT


def test_csv_is_refused_with_todays_text_when_no_plugin_reads_it(engine, monkeypatch):
    with engine.begin() as conn:
        disable_plugin(conn, "move_in")  # new books have the move-in plugin on, and it reads CSV
    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            core_uploads.hold(company_ctx(conn), "owner", "lines.csv", COMMA)
    assert caught.value.code == "file_type_refused"
    assert str(caught.value) == files.TYPE_REFUSED_TEXT
    plain = Plugin(manifest=service_plugins.manifest("plain_reader"), kind="business-module",
                   artifact_digest="0" * 64)
    service_plugins.install(monkeypatch, engine, plain)
    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            core_uploads.hold(company_ctx(conn), "owner", "lines.csv", COMMA)
    assert str(caught.value) == files.TYPE_REFUSED_TEXT


def test_csv_is_refused_with_todays_text_when_its_reader_is_off(engine, monkeypatch):
    service_plugins.install(monkeypatch, engine, _reader())
    with engine.begin() as conn:
        disable_plugin(conn, "move_in")  # new books have the move-in plugin on, and it reads CSV
        disable_plugin(conn, "csv_reader")
    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            core_uploads.hold(company_ctx(conn), "owner", "lines.csv", COMMA)
    assert caught.value.code == "file_type_refused"
    assert str(caught.value) == files.TYPE_REFUSED_TEXT


def test_the_file_store_still_refuses_csv(engine):
    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            files.put(company_ctx(conn), COMMA, "text/csv", ("sales_invoice", "x"))
    assert caught.value.code == "file_type_refused"
    assert str(caught.value) == files.TYPE_REFUSED_TEXT


def test_prepare_file_holds_csv_only_when_asked():
    assert files.prepare_file(COMMA, csv=True) == ("text/csv", COMMA)
    assert files.prepare_file(PDF, csv=True) == ("application/pdf", PDF)
    with pytest.raises(Refusal) as caught:
        files.prepare_file(COMMA)
    assert caught.value.code == "file_type_refused"
    assert str(caught.value) == files.TYPE_REFUSED_TEXT
    with pytest.raises(Refusal) as caught:
        files.prepare_file(HTML, csv=True)
    assert str(caught.value) == files.CSV_REFUSED_TEXT


def test_is_csv_reads_the_first_line():
    assert files.is_csv(COMMA) and files.is_csv(TAB) and files.is_csv(MARKED)
    assert files.is_csv(b"a,b")  # the whole file is the first line
    assert not files.is_csv(b"no separator here\nbut, here\n")
    assert not files.is_csv(b"")
    assert not files.is_csv(b"\xff\xfe")
    assert not files.is_csv(HTML)


def test_only_csv_is_an_allowed_upload_type():
    with pytest.raises(ValidationError):
        service_plugins.manifest("csv_reader", upload_types=["text/html"])
    with pytest.raises(ValidationError):
        service_plugins.manifest("plug_bad", attachment_types=["Bad-Name"])
    with pytest.raises(ValidationError):
        service_plugins.manifest("plug_long", attachment_types=["a" * 41])
    assert service_plugins.manifest("plug_edge", attachment_types=["a" * 40]).attachment_types == ["a" * 40]


def test_csv_text_gives_the_text_and_its_delimiter():
    assert files.csv_text(COMMA) == ("name,amount\nacme,12.50\n", ",")
    assert files.csv_text(TAB) == ("name\tamount\nacme\t12.50\n", "\t")
    assert files.csv_text(MARKED) == ("name,amount\nacme,12.50\n", ",")  # the byte-order mark is taken off
    assert files.csv_text(b"a,b\tc\n")[1] == ","  # a comma wins over a tab
    assert files.csv_text(b"a\tb\r\nc,d\r\n") == ("a\tb\r\nc,d\r\n", "\t")  # only the first line decides
    assert files.csv_text(bytearray(COMMA)) == ("name,amount\nacme,12.50\n", ",")


def test_csv_text_raises_a_decode_error_for_bytes_that_are_not_utf8():
    for data in (b"\xff\xfe\x00not-text", b"name,amount\n\xe9t\xe9,1\n"):
        with pytest.raises(UnicodeDecodeError):
            files.csv_text(data)


def test_one_file_reads_the_same_through_the_bank_parser():
    from erpclaw_bank.parsers import parse_csv

    raw = b"Date,Amount\n2026-01-05,12.50\n2026-01-06,-3.25\n"
    text, delimiter = files.csv_text(raw)
    assert delimiter == ","
    parsed = parse_csv(text, date_format="%Y-%m-%d", delimiter=delimiter)
    assert [(line.date, line.amount) for line in parsed.lines] == [("2026-01-05", "12.50"),
                                                                   ("2026-01-06", "-3.25")]
    assert (parsed.total, parsed.count) == ("9.25", 2)
