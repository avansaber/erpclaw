"""`movein_files`: the files held for this person, and the first 20 rows of one. Never another person's."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import files, models as m, uploads
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import check_answer
from erpclaw_core.db import read_only
from erpclaw_move_in import reads
from erpclaw_move_in.reads import MoveinFiles

from move_in_frame_helpers import hold_csv, hold_pdf

PERSON = "owner"


def _files(engine, person=PERSON, **fields):
    with engine.connect() as conn:
        return reads.run_movein_files(company_ctx(conn, actor=person), MoveinFiles(**fields))


def _csv(rows: int) -> str:
    return "Item,Price\n" + "".join(f"Part {n},{n}.00\n" for n in range(1, rows + 1))


def test_the_list_gives_name_day_and_rows(engine):
    hold_csv(engine, PERSON, "items.csv", _csv(3).encode())
    hold_pdf(engine, PERSON, "scan.pdf")
    out = _files(engine)
    assert [(f["name"], f["rows"]) for f in out.data["files"]] == [("items.csv", 3), ("scan.pdf", None)]
    assert all(len(f["day"]) == 10 for f in out.data["files"])
    assert "items.csv: " in out.text and ", 3 rows" in out.text
    assert "first_rows" not in out.data["files"][0]


def test_one_file_shows_its_first_twenty_rows(engine):
    hold_csv(engine, PERSON, "items.csv", _csv(25).encode())
    out = _files(engine, file="items.csv")
    (one,) = out.data["files"]
    assert one["rows"] == 25 and one["header"] == ["Item", "Price"]
    assert len(one["first_rows"]) == 20
    assert one["first_rows"][0] == ["Part 1", "1.00"] and one["first_rows"][19] == ["Part 20", "20.00"]
    assert out.text.splitlines()[0].endswith("25 rows. The first 20:")


def test_another_persons_file_is_never_given(engine):
    hold_csv(engine, "someone else", "theirs.csv", _csv(2).encode())
    assert _files(engine).data == {"files": []}
    with pytest.raises(Refusal) as hit:
        _files(engine, file="theirs.csv")
    assert hit.value.code == "upload_unknown" and hit.value.options == []


def test_a_file_that_holds_a_key_shows_no_row(engine):
    hold_csv(engine, PERSON, "keys.csv", b"Item,Password\nPart,hunter2\n")
    out = _files(engine, file="keys.csv")
    assert out.data["files"][0]["rows"] is None and out.data["files"][0]["first_rows"] == []
    assert "hunter2" not in out.text and "hunter2" not in str(out.data)


def test_the_day_is_the_day_on_the_companys_clock():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    stamp = datetime(2026, 3, 1, 23, 30, tzinfo=timezone.utc)
    assert reads._day(SimpleNamespace(extra={"time_zone": "Pacific/Auckland"}), stamp) == "2026-03-02"
    assert reads._day(SimpleNamespace(extra={"time_zone": "America/Los_Angeles"}), stamp) == "2026-03-01"
    assert reads._day(SimpleNamespace(extra={}), stamp.replace(tzinfo=None)) == "2026-03-01"


def _read_only_files(engine, **fields):
    """The read as the door runs it: a transaction that can only read, and the answer through its contract."""
    with read_only(engine) as conn:
        out = reads.run_movein_files(company_ctx(conn, actor=PERSON), MoveinFiles(**fields))
    check_answer(reads.MOVEIN_FILES_CONTRACT, out)
    return out


def _lose_the_bytes(engine, name):
    with engine.connect() as conn:
        ctx = company_ctx(conn, actor=PERSON)
        row = next(r for r in uploads.held(ctx, PERSON) if r["name"] == name)
        uploads.holding_path(files.root_dir(conn), ctx.company_id, row["id"]).unlink()
    return row["id"]


def test_a_file_whose_bytes_are_gone_is_one_line_and_the_read_deletes_nothing(engine):
    hold_csv(engine, PERSON, "items.csv", _csv(3).encode())
    hold_csv(engine, PERSON, "november.csv", _csv(2).encode())
    lost = _lose_the_bytes(engine, "november.csv")
    out = _read_only_files(engine)
    assert [(f["name"], f["rows"]) for f in out.data["files"]] == [("items.csv", 3), ("november.csv", None)]
    assert out.data["files"][1]["note"] == ("The file november.csv can't be read any more. Upload it again; "
                                            "nothing was changed.")
    assert "november.csv: " in out.text and "can't be read any more" in out.text
    with engine.connect() as conn:
        assert conn.execute(select(m.upload.c.id).where(m.upload.c.id == lost)).first() is not None
    again = _read_only_files(engine, file="november.csv")
    assert again.data["files"][0]["rows"] is None
    assert again.text.endswith("Upload it again; nothing was changed.")


def test_the_read_of_a_lost_file_refuses_with_the_code_that_a_reader_knows(engine):
    uploaded = hold_csv(engine, PERSON, "november.csv", _csv(2).encode())
    _lose_the_bytes(engine, "november.csv")
    with read_only(engine) as conn, pytest.raises(Refusal) as caught:
        uploads.read(company_ctx(conn, actor=PERSON), uploaded["id"])
    assert caught.value.code == "upload_expired"
    assert caught.value.message == ("The file november.csv can't be read any more. Upload it again; "
                                    "nothing was changed.")


def test_the_next_page_of_a_file_gives_rows_21_to_33_of_33(engine):
    hold_csv(engine, PERSON, "items.csv", _csv(33).encode())
    out = _read_only_files(engine, file="items.csv", page=2)
    (one,) = out.data["files"]
    assert one["rows"] == 33 and one["page"] == 2 and (one["from_row"], one["to_row"]) == (21, 33)
    assert [row[0] for row in one["first_rows"]] == [f"Part {n}" for n in range(21, 34)]
    lines = out.text.splitlines()
    assert "Rows 21 to 33 of 33." in lines[0]
    assert lines[1] == "Item, Price" and lines[2] == "Part 21, 21.00" and lines[-1] == "Part 33, 33.00"


def test_page_one_is_the_first_20_rows_and_says_where_the_next_page_is(engine):
    hold_csv(engine, PERSON, "items.csv", _csv(33).encode())
    out = _read_only_files(engine, file="items.csv")
    (one,) = out.data["files"]
    assert len(one["first_rows"]) == 20 and (one["from_row"], one["to_row"]) == (1, 20)
    assert out.text.splitlines()[0].endswith("33 rows. The first 20:")
    assert out.text.splitlines()[-1] == "Rows 1 to 20 of 33. Send page 2 for the next 20."


def test_a_page_past_the_end_says_so_and_a_pay_file_pages_like_any_file(engine):
    hold_csv(engine, PERSON, "pay.csv", b"Code,Debit,Credit\n" + b"".join(
        f"W{n},{n}.00,0.00\n".encode() for n in range(1, 24)))
    out = _read_only_files(engine, file="pay.csv", page=2)
    (one,) = out.data["files"]
    assert (one["from_row"], one["to_row"], len(one["first_rows"])) == (21, 23, 3)
    assert "Rows 21 to 23 of 23." in out.text.splitlines()[0]
    last = _read_only_files(engine, file="pay.csv", page=3)
    assert last.data["files"][0]["first_rows"] == [] and last.data["files"][0]["to_row"] is None
    assert "no rows on page 3" in last.text and "row 23" in last.text


def test_the_descriptions_name_the_pages_and_the_pay_file():
    assert "page" in reads.MoveinFiles.model_fields
    assert "a pay file too" in reads.MOVEIN_FILES_CONTRACT.description
    from erpclaw_payroll_import.contracts.run import ImportPayRun

    assert "movein_files shows the columns and rows of a held file" in ImportPayRun.model_fields["file"].description
