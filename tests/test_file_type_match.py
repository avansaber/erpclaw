"""Put refuses a declared type that the file's bytes do not have.

The first bytes decide the type: PDF bytes declared as PNG, and PNG bytes declared as PDF, are refused with
file_type_refused, leaving no row and no file. A declaration that matches the bytes stores as before."""
from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import text

from erpclaw_core import files
from erpclaw_core.common import Refusal, company_ctx

from file_samples import JPG_PLAIN, PDF, PNG

DOC = ("sales_invoice", "inv-0001")
MATCHED = [(PDF, "application/pdf"), (PNG, "image/png"), (JPG_PLAIN, "image/jpeg")]
SWAPPED = [(PDF, "image/png"), (PNG, "application/pdf")]


def _rows(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM file_object")).scalar()


def _stored_path(engine, company_id, data):
    with engine.connect() as conn:
        root = files.root_dir(conn)
    return files.file_path(root, company_id, hashlib.sha256(data).hexdigest())


@pytest.mark.parametrize("data,media_type", SWAPPED)
def test_a_declared_type_the_bytes_do_not_have_is_refused_with_no_row_and_no_file(engine, data, media_type):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        cid = ctx.company_id
        with pytest.raises(Refusal) as e:
            files.put(ctx, data, media_type, DOC)
    assert e.value.code == "file_type_refused"
    assert str(e.value) == files.TYPE_REFUSED_TEXT
    assert _rows(engine) == 0
    assert not _stored_path(engine, cid, data).exists()


@pytest.mark.parametrize("data,media_type", MATCHED)
def test_a_matching_declaration_is_stored(engine, data, media_type):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        cid = ctx.company_id
        fid = files.put(ctx, data, media_type, DOC)
    with engine.connect() as conn:
        row = files.row(company_ctx(conn), fid)
    assert (row["media_type"], row["sha256"], row["size"]) == (media_type, hashlib.sha256(data).hexdigest(),
                                                              len(data))
    with engine.connect() as conn:
        assert files.get(company_ctx(conn), fid) == data
    assert _stored_path(engine, cid, data).is_file()
