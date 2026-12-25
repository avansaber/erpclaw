"""`movein_files`: the files held for this person, and the first 20 rows of one. Never another person's."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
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
