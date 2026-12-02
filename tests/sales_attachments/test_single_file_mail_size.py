"""One owner file plus the mail PDF over 10 MB names the file alone.

A single file reads "the file is ...", and a total with the PDF over the
limit never reads "10 MB": then the size shows in MB to 7 places. Two or
more files, and mails without the PDF, keep today's text byte for byte.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_sales.attachments import MAX_MAIL_BYTES, check_mail_size

from file_samples import PDF

MI = 1024 * 1024
WHERE = "Invoice INV-9"
PDF_NAME = "Invoice-INV-9.pdf"


def _refused_text(files, pdf):
    with pytest.raises(Refusal) as caught:
        check_mail_size(files, WHERE, pdf)
    assert caught.value.code == "attachments_too_large"
    return str(caught.value)


def test_one_file_with_the_pdf_names_the_file():
    text = _refused_text([{"name": "big.pdf", "size": 9 * MI + MI // 2}],
                         {"name": PDF_NAME, "size": MI})
    assert text == ("Invoice INV-9: the file is 9.5 MB, 10.5 MB with the PDF, over the 10 MB a mail holds: "
                    "big.pdf (9.5 MB), Invoice-INV-9.pdf (1 MB). Send without the file, or remove it first; "
                    "nothing was changed.")


def test_a_total_that_rounds_to_10_mb_shows_7_places():
    text = _refused_text([{"name": "big.pdf", "size": MAX_MAIL_BYTES + 30 - 1000}],
                         {"name": PDF_NAME, "size": 1000})
    assert text == ("Invoice INV-9: the file is 9.99907 MB, 10.0000286 MB with the PDF, over the 10 MB a mail "
                    "holds: big.pdf (9.99907 MB), Invoice-INV-9.pdf (1000 bytes). Send without the file, or "
                    "remove it first; nothing was changed.")


def test_two_files_keep_todays_text():
    text = _refused_text([{"name": "a.pdf", "size": 6 * MI}, {"name": "b.png", "size": 5 * MI}],
                         {"name": PDF_NAME, "size": MI})
    assert text == ("Invoice INV-9: the 2 files are 11 MB together, 12 MB with the PDF, over the 10 MB a mail "
                    "holds: a.pdf (6 MB), b.png (5 MB), Invoice-INV-9.pdf (1 MB). Send without the files, or "
                    "remove one first; nothing was changed.")


def test_without_the_pdf_keeps_todays_text():
    text = _refused_text([{"name": "a.pdf", "size": 6 * MI}, {"name": "b.png", "size": 5 * MI}], None)
    assert text == ("Invoice INV-9: the 2 files are 11 MB together, over the 10 MB a mail holds: a.pdf (6 MB), "
                    "b.png (5 MB). Send without the files, or remove one first; nothing was changed.")


def _play(eng, owner, action, fields):
    """One approved card; the tests fail otherwise."""
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _invoice(eng):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.status.in_(("submitted", "partly_paid", "paid"))).order_by(
            t.invoice.c.number).limit(1)).mappings().one())


def _render(eng, number):
    from erpclaw_core.plugins import call_service

    with eng.connect() as conn:
        return call_service(company_ctx(conn), "sales", "sales_documents.render_pdf", {"number": number})


def test_email_with_one_file_over_10_mb_names_the_file(engine):
    owner, number = door.person(engine), _invoice(engine)["number"]
    pdf = _render(engine, number)
    size = MAX_MAIL_BYTES - pdf["size"] // 2
    assert size < MAX_MAIL_BYTES < size + pdf["size"]
    with engine.begin() as conn:
        core_uploads.hold(company_ctx(conn), "owner", "report.pdf", PDF + b"\0" * (size - len(PDF)))
    _play(engine, owner, "attach_files", {"document": number})
    refused = door.act(engine, "email_invoice", {"invoice": number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "attachments_too_large"
    assert refused["text"].startswith(f"Invoice {number}: the file is ")
    assert "Send without the file, or remove it first; nothing was changed." in refused["text"]
