"""The folder connector writes a mail's files from the parts core already read.

Core's delivery reads and checks the parts and hands them to the connector, so the `.eml` holds its files even
when no database is configured, or another books is named; a mail with no files stays text alone, and a file that
cannot be read still ends unavailable with nothing written."""
from __future__ import annotations

import hashlib
import os
from email import policy
from email.parser import BytesParser
from pathlib import Path

from erpclaw_core import files, outbox
from erpclaw_core.common import company_ctx
from erpclaw_core.outbox import Attachment

from test_outbox_core import SENDER
from file_samples import PDF, PNG


def _store(engine, data, media_type, voucher_id="inv-0001"):
    with engine.begin() as conn:
        return files.put(company_ctx(conn), data, media_type, ("sales_invoice", voucher_id))


def _queue(engine, attachments):
    with engine.begin() as conn:
        return outbox.enqueue(company_ctx(conn), "deliver_message", "ar@acme.example", "Invoice INV-1",
                              "Please find it attached.", None, sender=SENDER, attachments=attachments)


def _parts(raw: bytes):
    return BytesParser(policy=policy.default).parsebytes(raw)


def _queue_two(engine):
    pdf, png = _store(engine, PDF, "application/pdf"), _store(engine, PNG, "image/png")
    return _queue(engine, (Attachment(pdf, "contract.pdf", hashlib.sha256(PDF).hexdigest()),
                           Attachment(png, "site.png", hashlib.sha256(PNG).hexdigest())))


def _assert_both_parts(oid):
    mail = _parts(Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes())
    assert mail.is_multipart()
    found = [(p.get_filename(), p.get_content_type(), p.get_content()) for p in mail.iter_attachments()]
    assert [(n, t) for n, t, _ in found] == [("contract.pdf", "application/pdf"), ("site.png", "image/png")]
    assert found[0][2] == PDF and found[1][2] == PNG


def test_parts_land_in_the_eml_with_no_database_url(engine, monkeypatch):
    oid = _queue_two(engine)
    monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)
    assert "ERPCLAW_DATABASE_URL" not in os.environ
    assert outbox.deliver_pending(engine)[0]["status"] == "accepted"
    _assert_both_parts(oid)


def test_parts_land_in_the_eml_with_other_books_named(engine, monkeypatch, other_database):
    oid = _queue_two(engine)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", other_database)
    assert outbox.deliver_pending(engine)[0]["status"] == "accepted"
    _assert_both_parts(oid)


def test_a_mail_without_files_is_written_as_the_text_alone(engine, monkeypatch):
    oid = _queue(engine, ())
    monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)
    assert outbox.deliver_pending(engine)[0]["status"] == "accepted"
    mail = _parts(Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes())
    assert not mail.is_multipart() and mail.get_content().strip() == "Please find it attached."


def test_an_unreadable_file_ends_unavailable_with_no_eml_written(engine, monkeypatch):
    fid = _store(engine, PDF, "application/pdf")
    oid = _queue(engine, (Attachment(fid, "contract.pdf", hashlib.sha256(PDF).hexdigest()),))
    with engine.connect() as conn:
        path = files.file_path(files.root_dir(conn), company_ctx(conn).company_id, hashlib.sha256(PDF).hexdigest())
    path.unlink()
    monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)
    [result] = outbox.deliver_pending(engine)
    assert (result["status"], result["detail"]) == ("failed", outbox.REASONS["attachment_unavailable"])
    assert not Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").exists()
