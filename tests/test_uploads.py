"""Held uploads and document attachments in the core.

A person holds bytes for 24 hours outside the books; an approved card's commit attaches them to its document and
lists or removes them. Nothing here reaches the door: the sales actions call these functions with their own Ctx.
"""
from __future__ import annotations

import datetime as dt
import hashlib

import pytest
from sqlalchemy import select

from erpclaw_core import attachments, files, models as m, uploads
from erpclaw_core.common import Refusal, company_ctx

from file_samples import HTML, JPG_EXIF, PDF, PDF_JS, PNG

DOC = ("sales_invoice", "inv-0001")
OTHER = ("sales_invoice", "inv-0002")
PERSON = "owner"


def _ctx(conn):
    return company_ctx(conn)


def _hold(engine, data=PDF, name="contract.pdf", person=PERSON):
    with engine.begin() as conn:
        return uploads.hold(_ctx(conn), person, name, data)


def _row(engine, uid):
    with engine.connect() as conn:
        return conn.execute(select(m.upload).where(m.upload.c.id == uid)).mappings().first()


def _expire(engine, uid):
    with engine.begin() as conn:
        at = dt.datetime.now(dt.timezone.utc)
        conn.execute(m.upload.update().where(m.upload.c.id == uid).values(
            created_at=at - dt.timedelta(hours=25), expires_at=at - dt.timedelta(hours=1)))


def test_hold_keeps_bytes_outside_the_books_for_24_hours(engine):
    row = _hold(engine)
    assert (row["name"], row["media_type"], row["size"]) == ("contract.pdf", "application/pdf", len(PDF))
    assert row["expires_at"] - row["created_at"] == dt.timedelta(hours=24)
    assert row["sha256"] == hashlib.sha256(PDF).hexdigest()
    with engine.connect() as conn:
        assert conn.execute(select(m.file_object.c.id)).first() is None  # not in the books yet
        path = uploads.holding_path(files.root_dir(conn), _ctx(conn).company_id, row["id"])
    assert path.read_bytes() == PDF and "uploads" in path.parts


def test_a_png_named_pdf_is_stored_as_png_with_its_name_kept(engine):
    row = _hold(engine, PNG, "photo.pdf")
    assert (row["name"], row["media_type"]) == ("photo.pdf", "image/png")


def test_an_html_file_named_pdf_is_refused(engine):
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        uploads.hold(_ctx(conn), PERSON, "a.pdf", HTML)
    assert e.value.code == "file_type_refused"


def test_a_pdf_with_javascript_is_refused_at_hold(engine):
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        uploads.hold(_ctx(conn), PERSON, "x.pdf", PDF_JS)
    assert e.value.code == "pdf_active_content"


def test_exif_is_gone_from_a_held_jpeg(engine):
    row = _hold(engine, JPG_EXIF, "site.jpg")
    assert row["media_type"] == "image/jpeg"
    with engine.connect() as conn:
        path = uploads.holding_path(files.root_dir(conn), _ctx(conn).company_id, row["id"])
    assert b"GPS-SECRET" not in path.read_bytes()


@pytest.mark.parametrize("name", ["", "a/b.pdf", "a\\b.pdf", "x" * 201, "a\0b.pdf"])
def test_a_bad_name_is_refused(engine, name):
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        uploads.hold(_ctx(conn), PERSON, name, PDF)
    assert e.value.code == "attachment_name"


def test_an_upload_over_10_mb_is_refused(engine):
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        uploads.hold(_ctx(conn), PERSON, "big.pdf", b"%" * (files.MAX_SIZE + 1))
    assert e.value.code == "file_size_refused"


def test_held_lists_a_persons_uploads_not_expired(engine):
    mine = _hold(engine, PDF, "a.pdf")
    _hold(engine, PNG, "b.png", person="clerk")
    _expire(engine, _hold(engine, PDF, "old.pdf")["id"])
    with engine.connect() as conn:
        assert [r["name"] for r in uploads.held(_ctx(conn), PERSON)] == ["a.pdf"]
        assert [r["id"] for r in uploads.held(_ctx(conn), PERSON)] == [mine["id"]]
        assert [r["name"] for r in uploads.held(_ctx(conn), "clerk")] == ["b.png"]


def test_resolve_picks_by_name_and_refuses_an_unknown_name_with_choices(engine):
    _hold(engine, PDF, "contract.pdf")
    _hold(engine, PNG, "site.png")
    with engine.connect() as conn:
        ctx = _ctx(conn)
        assert [r["name"] for r in uploads.resolve(ctx, PERSON, ["site.png", "contract.pdf"])] == [
            "site.png", "contract.pdf"]
        assert len(uploads.resolve(ctx, PERSON, [])) == 2
        with pytest.raises(Refusal) as e:
            uploads.resolve(ctx, PERSON, ["missing.pdf"])
    assert e.value.code == "upload_unknown"
    assert e.value.options == ["contract.pdf", "site.png"]


def test_an_upload_expires_after_24_hours(engine):
    uid = _hold(engine)["id"]
    _expire(engine, uid)
    with engine.connect() as conn:
        assert uploads.held(_ctx(conn), PERSON) == []
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        uploads.read(_ctx(conn), uid)
    assert e.value.code == "upload_expired"
    assert _row(engine, uid) is not None  # a read deletes nothing; the next hold prunes, row and bytes
    with engine.connect() as conn:
        path = uploads.holding_path(files.root_dir(conn), _ctx(conn).company_id, uid)
    assert path.exists()
    _hold(engine, PNG, "later.png")
    assert _row(engine, uid) is None
    assert not path.exists()


@pytest.mark.postgres_only("more than one company in one books file")
def test_read_refuses_an_unknown_upload_and_another_companys(engine):
    from erpclaw_core.setup import create_company

    uid = _hold(engine)["id"]
    create_company(engine, "Beta Traders")
    with engine.connect() as conn:
        mine = company_ctx(conn, company_name="Stark Manufacturing")
        with pytest.raises(Refusal) as e:
            uploads.read(mine, "00000000-0000-0000-0000-000000000000")
        assert e.value.code == "upload_unknown"
        beta = company_ctx(conn, company_name="Beta Traders")
        with pytest.raises(Refusal) as e:
            uploads.read(beta, uid)
        assert e.value.code == "upload_unknown"


def test_hold_prunes_expired_uploads(engine):
    uid = _hold(engine)["id"]
    _expire(engine, uid)
    _hold(engine, PNG, "fresh.png")
    assert _row(engine, uid) is None


def _attach(engine, names=("contract.pdf",), doc=DOC, **kw):
    with engine.begin() as conn:
        ctx = _ctx(conn)
        held = uploads.held(ctx, PERSON)
        by_name = {r["name"]: r["id"] for r in held}
        return attachments.attach(ctx, person=PERSON, voucher_type=doc[0], voucher_id=doc[1],
                                  upload_ids=[by_name[n] for n in names], operation_key="op-1", **kw)


def test_attach_stores_the_bytes_with_the_document_and_consumes_the_upload(engine):
    uid = _hold(engine)["id"]
    with engine.begin() as conn:
        fresh = attachments.attach(_ctx(conn), person=PERSON, voucher_type=DOC[0], voucher_id=DOC[1],
                                   upload_ids=[uid], operation_key="op-1")
    assert [(f["name"], f["media_type"], f["size"]) for f in fresh] == [("contract.pdf", "application/pdf", len(PDF))]
    assert _row(engine, uid) is None  # consumed: no longer held
    with engine.connect() as conn:
        ctx = _ctx(conn)
        assert [(f["name"], f["added_by"]) for f in attachments.files_for(ctx, *DOC)] == [("contract.pdf", PERSON)]
        assert files.get(ctx, fresh[0]["file_id"]) == PDF
        key = conn.execute(select(m.attachment.c.operation_key)).scalar_one()
        assert key == "op-1"


def test_attach_refuses_an_unknown_and_an_expired_upload(engine):
    _hold(engine)
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        attachments.attach(_ctx(conn), person=PERSON, voucher_type=DOC[0], voucher_id=DOC[1],
                           upload_ids=["00000000-0000-0000-0000-000000000000"])
    assert e.value.code == "upload_unknown"
    uid = _hold(engine, PNG, "b.png")["id"]
    _expire(engine, uid)
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        attachments.attach(_ctx(conn), person=PERSON, voucher_type=DOC[0], voucher_id=DOC[1], upload_ids=[uid])
    assert e.value.code == "upload_expired"


def test_the_same_file_twice_says_already_attached(engine):
    _hold(engine)
    _attach(engine)
    _hold(engine, PDF, "contract-again.pdf")
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        _attach(engine, names=("contract-again.pdf",))
    assert e.value.code == "already_attached"


def test_an_11th_file_is_refused(engine):
    for i in range(10):
        _hold(engine, PDF + bytes((i,)), f"f{i}.pdf")
    with engine.begin() as conn:
        ctx = _ctx(conn)
        ids = [r["id"] for r in uploads.held(ctx, PERSON)]
        assert len(attachments.attach(ctx, person=PERSON, voucher_type=DOC[0], voucher_id=DOC[1],
                                      upload_ids=ids)) == 10
        assert attachments.count_for(ctx, *DOC) == 10
    _hold(engine, PNG, "extra.png")
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        _attach(engine, names=("extra.png",))
    assert e.value.code == "too_many_files"


def test_the_same_pdf_on_two_documents_is_two_rows_over_one_copy(engine):
    _hold(engine)
    _attach(engine)
    _hold(engine, PDF, "contract.pdf")
    _attach(engine, doc=OTHER)
    with engine.connect() as conn:
        assert attachments.count_for(_ctx(conn), *DOC) == 1
        assert attachments.count_for(_ctx(conn), *OTHER) == 1
        assert conn.execute(select(m.file_object.c.id)).all() is not None
        copies = {r["sha256"] for r in conn.execute(select(m.file_object)).mappings()}
        assert len(copies) == 1  # one copy of the bytes on disk
        first = attachments.files_for(_ctx(conn), *DOC)[0]
        second = attachments.files_for(_ctx(conn), *OTHER)[0]
        assert first["file_id"] != second["file_id"] and first["sha256"] == second["sha256"]


def test_remove_hides_the_file_and_a_removed_file_may_be_attached_again(engine):
    _hold(engine)
    _attach(engine)
    with engine.begin() as conn:
        gone = attachments.remove(_ctx(conn), person=PERSON, voucher_type=DOC[0], voucher_id=DOC[1],
                                  name="contract.pdf")
    assert gone["removed_by"] == PERSON and gone["removed_at"] is not None
    with engine.connect() as conn:
        assert attachments.files_for(_ctx(conn), *DOC) == []
    _hold(engine, PDF, "contract.pdf")
    _attach(engine)  # attaching again after removal works
    with engine.connect() as conn:
        assert len(attachments.files_for(_ctx(conn), *DOC)) == 1


def test_remove_refuses_an_unknown_file_with_choices(engine):
    _hold(engine)
    _attach(engine)
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        attachments.remove(_ctx(conn), person=PERSON, voucher_type=DOC[0], voucher_id=DOC[1], name="nope.pdf")
    assert e.value.code == "attachment_unknown"
    assert e.value.options == ["contract.pdf"]


def test_remove_keeps_the_bytes_for_mails_already_sent(engine):
    from erpclaw_core import outbox

    _hold(engine)
    fresh = _attach(engine)
    with engine.begin() as conn:
        ctx = _ctx(conn)
        outbox.enqueue(ctx, "send_message", "ar@acme.example", "Hi", "Body.", None,
                       attachments=(outbox.Attachment(fresh[0]["file_id"], "contract.pdf", fresh[0]["sha256"]),))
        attachments.remove(ctx, person=PERSON, voucher_type=DOC[0], voucher_id=DOC[1], name="contract.pdf")
        assert files.get(ctx, fresh[0]["file_id"]) == PDF  # the sent mail keeps its copy
