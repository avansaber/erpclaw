"""A mail with files goes out as multipart mail.

Through the SMTP connector (a stand-in server with a test CA) and into the mail folder with its parts; a mail over
10 MB, or with files that are not what they claim, is refused before anything connects."""
from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import Path

from conftest import IS_SQLITE_RUN

from erpclaw_core import files, outbox
from erpclaw_core.common import company_ctx
from erpclaw_core.outbox import Attachment, OutboundAttachment

from test_email_smtp_connector import MSG, call  # noqa: F401  (helpers and the fake server below)
from test_email_smtp_connector import certificates, smtp_server  # noqa: F401  (fixtures, registered by import)
from test_outbox_core import SENDER
from file_samples import PDF, PDF_JS, PNG

DOC = ("sales_invoice", "inv-0001")


def _store(engine, data, media_type, voucher_id="inv-0001"):
    with engine.begin() as conn:
        return files.put(company_ctx(conn), data, media_type, ("sales_invoice", voucher_id))


def _queue(engine, attachments):
    with engine.begin() as conn:
        return outbox.enqueue(company_ctx(conn), "deliver_message", "ar@acme.example", "Invoice INV-1",
                              "Please find it attached.", None, sender=SENDER, attachments=attachments)


def _database_url(engine):
    if IS_SQLITE_RUN:  # file books: the connector opens the same copy the test engine uses
        return engine.url.render_as_string(hide_password=False)
    return os.environ["ERPCLAW_PG_TEST_URL"]


def _parts(raw: bytes):
    return BytesParser(policy=policy.default).parsebytes(raw)


def test_a_mail_with_two_files_goes_out_as_multipart(smtp_server, certificates):
    pdf = OutboundAttachment("contract.pdf", "application/pdf", "0" * 64, PDF)
    png = OutboundAttachment("site.png", "image/png", "1" * 64, PNG)
    with smtp_server() as fake:
        result = call(fake, certificates, msg=replace(MSG, attachments=(pdf, png)))
    assert (result.stage, result.kind) == ("after_data", "accepted")
    assert fake.data_seen and len(fake.messages) == 1
    mail = _parts(fake.messages[0])
    assert mail.is_multipart()
    assert mail.get_body(("plain",)).get_content().split() == MSG.body.split()
    found = [(p.get_filename(), p.get_content_type(), p.get_content()) for p in mail.iter_attachments()]
    assert [(n, t) for n, t, _ in found] == [("contract.pdf", "application/pdf"), ("site.png", "image/png")]
    assert found[0][2] == PDF and found[1][2] == PNG


def test_a_mail_without_files_stays_a_plain_text_mail(smtp_server, certificates):
    with smtp_server() as fake:
        result = call(fake, certificates)
    assert (result.stage, result.kind) == ("after_data", "accepted")
    assert not _parts(fake.messages[0]).is_multipart()


def test_a_mail_over_10_mb_is_refused_before_connecting(smtp_server, certificates):
    big = OutboundAttachment("big.pdf", "application/pdf", "0" * 64, b"%" * (6 * 1024 * 1024))
    assert len(big.data) * 2 > 10 * 1024 * 1024
    with smtp_server() as fake:
        result = call(fake, certificates, msg=replace(MSG, attachments=(big, big)))
        assert (result.stage, result.kind, result.reason) == ("before_data", "permanent", "message_refused")
        assert fake.connections == 0


def test_files_that_are_not_what_they_claim_are_refused_before_connecting(smtp_server, certificates):
    cases = [OutboundAttachment("photo.pdf", "application/pdf", "0" * 64, PNG),  # a PNG named PDF
             OutboundAttachment("evil.pdf", "application/pdf", "0" * 64, PDF_JS)]  # JavaScript
    for attachment in cases:
        with smtp_server() as fake:
            result = call(fake, certificates, msg=replace(MSG, attachments=(attachment,)))
            assert (result.stage, result.kind, result.reason) == ("before_data", "permanent", "message_refused")
            assert fake.connections == 0


def test_a_mail_with_two_files_lands_with_its_parts_in_the_mail_folder(engine, monkeypatch):
    from erpclaw_core import plugins

    with engine.connect() as conn:
        assert "email_folder" in plugins.enabled_plugins(conn)
    pdf, png = _store(engine, PDF, "application/pdf"), _store(engine, PNG, "image/png")
    oid = _queue(engine, (Attachment(pdf, "contract.pdf", hashlib.sha256(PDF).hexdigest()),
                          Attachment(png, "site.png", hashlib.sha256(PNG).hexdigest())))
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", _database_url(engine))
    assert outbox.deliver_pending(engine)[0]["status"] == "accepted"
    raw = Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes()
    mail = _parts(raw)
    assert mail.is_multipart()
    found = [(p.get_filename(), p.get_content_type(), p.get_content()) for p in mail.iter_attachments()]
    assert [(n, t) for n, t, _ in found] == [("contract.pdf", "application/pdf"), ("site.png", "image/png")]
    assert found[0][2] == PDF and found[1][2] == PNG


def test_a_mail_without_files_lands_as_text_alone(engine, monkeypatch):
    oid = _queue(engine, ())
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", _database_url(engine))
    assert outbox.deliver_pending(engine)[0]["status"] == "accepted"
    mail = _parts(Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes())
    assert not mail.is_multipart() and mail.get_content().strip() == "Please find it attached."


def test_the_folder_connector_writes_named_parts_for_a_direct_call(tmp_path, monkeypatch):
    from erpclaw_email_folder import deliver_message

    monkeypatch.setenv("ERPCLAW_MAIL_DIR", str(tmp_path / "mail"))
    monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)
    path = deliver_message({"id": "direct-1", "recipient": "a@b.example", "subject": "Hi", "body": "See it."},
                           (OutboundAttachment("a.pdf", "application/pdf", "0" * 64, PDF),))
    found = [(p.get_filename(), p.get_content()) for p in _parts(Path(path).read_bytes()).iter_attachments()]
    assert found == [("a.pdf", PDF)]
