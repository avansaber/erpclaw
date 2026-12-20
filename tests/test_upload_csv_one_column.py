"""The upload check holds a one-column CSV by its `.csv` name, and refuses an empty file plainly.

A file whose first bytes name no PDF, PNG or JPEG is held as `text/csv` while a plugin enabled in the books reads
CSV: when its first line holds a comma or a tab, whatever its name, as before; and when its name ends in `.csv` and
its bytes are UTF-8 text (no NUL character), though no line holds a comma. A file of no bytes is refused with
`file_empty`, "The file is empty.", and so is a `.csv` file of blank space only. Every other type rule stays: the
first bytes still decide a PDF, PNG or JPEG, other text under another name is refused, and so is any text while
no plugin reads CSV."""
from __future__ import annotations

import asyncio
import json
import secrets

import pytest
from sqlalchemy import func, select

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import credentials, door, files
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import disable_plugin

from file_samples import HTML, PDF, PNG

ONE_COLUMN = b"Customer\nAcme Corporation\nHooli\nacme corporation\n"
EMPTY_TEXT = "The file is empty."


def _refused(data, **kw) -> Refusal:
    with pytest.raises(Refusal) as caught:
        files.prepare_file(data, **kw)
    return caught.value


@pytest.mark.parametrize("name, data", [
    ("customers.csv", ONE_COLUMN),
    ("customers.csv", b"\xef\xbb\xbfCustomer\nAcme\n"),  # a byte-order mark first
    ("customers.csv", b"Customer\r\nAcme\r\n"),  # Windows line ends
    ("customers.csv", b"Customer"),  # one line, no line break: a header alone
    ("customers.csv", "Kunde\nMüller GmbH\n".encode("utf-8")),  # letters beyond ASCII
    ("customers.csv", b"Customer\n\"Acme, Inc\"\n"),  # a quoted comma in a later row
    ("CUSTOMERS.CSV", ONE_COLUMN),  # the name's case does not matter
    ("old list.v2.csv", ONE_COLUMN),
])
def test_a_one_column_csv_is_held_by_its_name(name, data):
    assert not files.is_csv(data)  # no comma or tab in the first line: the name decides
    assert files.prepare_file(data, csv=True, name=name) == ("text/csv", data)
    assert files.prepare_file(bytearray(data), csv=True, name=name) == ("text/csv", data)


@pytest.mark.parametrize("name", ["customers.txt", "customers", "customers.csv.txt", "csv", ".csvx", None])
def test_one_column_text_under_another_name_is_refused_as_before(name):
    refused = _refused(ONE_COLUMN, csv=True, name=name)
    assert refused.code == "file_type_refused"
    assert str(refused) == files.CSV_REFUSED_TEXT


@pytest.mark.parametrize("data", [
    b"\xff\xfeC\x00u\x00s\x00t\x00",  # UTF-16 with its byte-order mark: not UTF-8
    "Customer\nAcme\n".encode("utf-16-le"),  # UTF-16 without a mark: UTF-8 only by its NUL characters
    b"Customer\x00\nAcme\n",  # a NUL character: not text
    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",  # an old spreadsheet's binary head
    b"PK\x03\x04\x14\x00\x06\x00\x08\x00\x00\x00!\x00\xff",  # a zipped spreadsheet's head
])
def test_a_csv_name_on_bytes_that_are_not_utf8_text_is_refused(data):
    refused = _refused(data, csv=True, name="customers.csv")
    assert refused.code == "file_type_refused"
    assert str(refused) == files.CSV_REFUSED_TEXT


@pytest.mark.parametrize("csv", [True, False])
@pytest.mark.parametrize("name", ["customers.csv", "scan.pdf", None])
def test_a_file_of_no_bytes_is_refused_as_empty(csv, name):
    for data in (b"", bytearray()):
        refused = _refused(data, csv=csv, name=name)
        assert refused.code == "file_empty"
        assert str(refused) == EMPTY_TEXT


@pytest.mark.parametrize("data", [b"\n", b" ", b"  \r\n\r\n", b"\xef\xbb\xbf", b"\xef\xbb\xbf\n\n"])
def test_a_csv_name_on_blank_space_only_is_refused_as_empty(data):
    refused = _refused(data, csv=True, name="customers.csv")
    assert refused.code == "file_empty"
    assert str(refused) == EMPTY_TEXT


@pytest.mark.parametrize("data", [b"\n", b"\xef\xbb\xbf"])
def test_blank_space_under_another_name_is_refused_as_before(data):
    refused = _refused(data, csv=True, name="notes.txt")
    assert refused.code == "file_type_refused"
    assert str(refused) == files.CSV_REFUSED_TEXT


def test_the_other_type_rules_stay():
    # the first bytes decide a document type, whatever the name says
    assert files.prepare_file(PDF, csv=True, name="lines.csv") == ("application/pdf", PDF)
    assert files.prepare_file(PNG, csv=True, name="lines.csv") == ("image/png", PNG)
    # a comma or a tab in the first line is a CSV under any name
    assert files.prepare_file(b"name,amount\nacme,1\n", csv=True, name="lines.txt")[0] == "text/csv"
    assert files.prepare_file(b"name\tamount\nacme\t1\n", csv=True, name=None)[0] == "text/csv"
    # other text under another name is refused naming all four types
    refused = _refused(HTML, csv=True, name="page.html")
    assert (refused.code, str(refused)) == ("file_type_refused", files.CSV_REFUSED_TEXT)
    # while no plugin reads CSV, a one-column `.csv` file is refused naming the three document types
    refused = _refused(ONE_COLUMN, name="customers.csv")
    assert (refused.code, str(refused)) == ("file_type_refused", files.TYPE_REFUSED_TEXT)
    # the size cap stays, for a one-column `.csv` file too
    big = b"Customer\n" + b"x" * files.MAX_SIZE
    refused = _refused(big, csv=True, name="customers.csv")
    assert refused.code == "file_size_refused"
    # the content rule alone still wants a comma or a tab in the first line
    assert not files.is_csv(ONE_COLUMN)


def test_the_csv_name_reads_any_case():
    assert files.is_csv_name("a.csv") and files.is_csv_name("a.CSV") and files.is_csv_name("a.Csv")
    assert not files.is_csv_name("a.csv ") and not files.is_csv_name("acsv") and not files.is_csv_name(None)
    assert files.csv_name_text(b"\xef\xbb\xbfCustomer\n") == "Customer\n"
    assert files.csv_name_text(b"Customer\x00") is None
    assert files.csv_name_text(b"\xff") is None


def _uploads(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.upload)).scalar()


def test_the_hold_keeps_a_one_column_csv_while_a_plugin_reads_csv(engine):
    with engine.begin() as conn:  # new books have the move-in plugin on, and it reads CSV
        row = core_uploads.hold(company_ctx(conn), "owner", "customers.csv", ONE_COLUMN)
    assert row["media_type"] == "text/csv" and row["size"] == len(ONE_COLUMN)
    with engine.connect() as conn:
        back, raw = core_uploads.read(company_ctx(conn), row["id"])
    assert back["media_type"] == "text/csv" and raw == ONE_COLUMN


def test_the_hold_refuses_an_empty_file_and_keeps_nothing(engine):
    for name in ("customers.csv", "scan.pdf"):
        with engine.begin() as conn, pytest.raises(Refusal) as caught:
            core_uploads.hold(company_ctx(conn), "owner", name, b"")
        assert caught.value.code == "file_empty" and str(caught.value) == EMPTY_TEXT
    assert _uploads(engine) == 0


def test_without_a_csv_reader_the_hold_refuses_one_column_and_still_names_empty(engine):
    with engine.begin() as conn:
        disable_plugin(conn, "move_in")  # the plugin of new books that reads CSV
    with engine.begin() as conn, pytest.raises(Refusal) as caught:
        core_uploads.hold(company_ctx(conn), "owner", "customers.csv", ONE_COLUMN)
    assert caught.value.code == "file_type_refused" and str(caught.value) == files.TYPE_REFUSED_TEXT
    with engine.begin() as conn, pytest.raises(Refusal) as caught:
        core_uploads.hold(company_ctx(conn), "owner", "customers.csv", b"")
    assert caught.value.code == "file_empty"
    assert _uploads(engine) == 0


def _post_upload(app, token: str, name: str, body: bytes) -> tuple[int, dict]:
    """One `POST /upload?name=...` in the open mode; returns the status and the answer."""
    messages: list = []
    scope = {"type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/upload",
             "raw_path": b"/upload", "query_string": f"name={name}".encode(),
             "headers": [(b"content-type", b"application/octet-stream"),
                         (b"content-length", str(len(body)).encode()),
                         (b"cookie", f"erpclaw_open={token}".encode())],
             "client": ("testclient", 50000), "server": ("testserver", 80)}
    pending = [body]

    async def receive():
        if pending:
            return {"type": "http.request", "body": pending.pop(), "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    return status, json.loads(payload.decode())


def test_the_upload_route_holds_a_one_column_csv_and_names_an_empty_file(engine, monkeypatch):
    token = "open"
    settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001, public_url="http://127.0.0.1:8001",
                        tools=None, link_request="auto", open_page=True, open_token=token)
    app = build_app(engine, settings=settings, person_resolver=lambda ctx: door.person(engine)).app
    status, answer = _post_upload(app, token, "customers.csv", ONE_COLUMN)
    assert status == 200, answer
    assert (answer["name"], answer["media_type"], answer["size"]) == ("customers.csv", "text/csv", len(ONE_COLUMN))
    status, answer = _post_upload(app, token, "customers.csv", b"")
    assert (status, answer) == (400, {"error": "file_empty"})
    status, answer = _post_upload(app, token, "customers.txt", ONE_COLUMN)
    assert (status, answer) == (400, {"error": "file_type_refused"})
    assert _uploads(engine) == 1

    key = "sk_live_" + secrets.token_hex(12)
    writes = []
    # Record a write attempt in memory so even a failed check cannot put the sample on disk.
    monkeypatch.setattr(files, "_write_durably", lambda path, data: writes.append(path))
    for name, text in [("customers.csv", "Customer\n"), ("list.txt", "Customer,Account\nAcme,")]:
        status, answer = _post_upload(app, token, name, (text + key + "\n").encode())
        assert writes == []
        assert (status, answer) == (400, {"error": "credential_refused", "text": credentials.CREDENTIAL_REFUSED})
        assert _uploads(engine) == 1
