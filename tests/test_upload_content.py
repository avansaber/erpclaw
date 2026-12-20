"""The first bytes decide the type; a PDF with JavaScript is refused; EXIF leaves a JPEG.

PDF, PNG and JPEG pass the content check however they are named; anything else is refused whatever its name says.
The store keeps PDF, PNG and JPEG now."""
from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import select

from erpclaw_core import files, models as m
from erpclaw_core.common import Refusal, company_ctx

from file_samples import HTML, JPG_EXIF, JPG_PLAIN, JPG_TRUNCATED, PDF, PDF_JS, PNG

DOC = ("sales_invoice", "inv-0001")


def test_each_supported_type_passes_the_content_check():
    assert files.sniff_media_type(PDF) == "application/pdf"
    assert files.sniff_media_type(PNG) == "image/png"
    assert files.sniff_media_type(JPG_PLAIN) == "image/jpeg"


@pytest.mark.parametrize("data", [HTML, b"GIF89a pixels", b"PK\x03\x04 zip", b"", b"%PD", b"\xFF\xD8 rest"])
def test_anything_else_is_refused_whatever_its_name_says(data):
    with pytest.raises(Refusal) as e:
        files.sniff_media_type(data)
    assert e.value.code == "file_type_refused"


def test_a_pdf_with_javascript_is_refused():
    files.check_pdf(PDF)  # a plain jump on open is not active content
    with pytest.raises(Refusal) as e:
        files.check_pdf(PDF_JS)
    assert e.value.code == "pdf_active_content"


@pytest.mark.parametrize("token", [b"/JavaScript ", b"/JS>>", b"/AA<<", b"/Launch(", b"/XFA\n",
                                   b"/EmbeddedFiles<", b"/RichMedia/"])
def test_each_active_token_is_refused(token):
    with pytest.raises(Refusal) as e:
        files.check_pdf(PDF + b"\n" + token)
    assert e.value.code == "pdf_active_content"


def test_lookalikes_are_not_active_content():
    files.check_pdf(PDF + b"\n/JSON /Javascript /AAx prose about JS without a slash name")


def test_exif_is_gone_from_a_stored_jpeg_but_nothing_else():
    clean = files.strip_jpeg_metadata(JPG_EXIF)
    assert b"Exif" not in clean and b"GPS-SECRET" not in clean
    assert b"JFIF" in clean and b"scan-bytes" in clean
    assert clean[:2] == b"\xFF\xD8" and clean.endswith(b"\xFF\xD9")


def test_a_jpeg_whose_markers_cannot_be_read_is_refused():
    for bad in (JPG_TRUNCATED, b"\xFF\xD8", b"\xFF\xD8\xFF\xD9", JPG_PLAIN[:-2]):
        with pytest.raises(Refusal) as e:
            files.strip_jpeg_metadata(bad)
        assert e.value.code == "file_type_refused"


def test_a_png_loses_its_text_and_exif_chunks():
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return len(payload).to_bytes(4, "big") + kind + payload + b"\x00\x00\x00\x00"

    with_hidden = (PNG[:33] + chunk(b"eXIf", b"GPS-SECRET-PLACE")
                   + chunk(b"tEXt", b"Comment\x00hidden place") + PNG[33:])
    assert files.strip_png_metadata(with_hidden) == PNG
    assert files.prepare_file(with_hidden) == ("image/png", PNG)
    assert files.strip_png_metadata(PNG + b"\x00\x00") == PNG + b"\x00\x00"
    assert files.strip_png_metadata(b"not a png") == b"not a png"


def test_prepare_file_checks_size_type_and_content():
    media, clean = files.prepare_file(JPG_EXIF)
    assert media == "image/jpeg" and b"GPS-SECRET" not in clean
    assert files.prepare_file(PDF) == ("application/pdf", PDF)
    assert files.prepare_file(PNG) == ("image/png", PNG)
    with pytest.raises(Refusal) as e:
        files.prepare_file(PDF_JS)
    assert e.value.code == "pdf_active_content"
    with pytest.raises(Refusal) as e:
        files.prepare_file(HTML)
    assert e.value.code == "file_type_refused"
    with pytest.raises(Refusal) as e:
        files.prepare_file(b"")
    assert e.value.code == "file_empty"
    with pytest.raises(Refusal) as e:
        files.prepare_file(b"x" * (files.MAX_SIZE + 1))
    assert e.value.code == "file_size_refused"


def test_the_store_keeps_png_and_jpeg_beside_pdf(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        png = files.put(ctx, PNG, "image/png", DOC)
        jpg = files.put(ctx, JPG_PLAIN, "image/jpeg", DOC)
        pdf = files.put(ctx, PDF, "application/pdf", DOC)
    with engine.connect() as conn:
        rows = {r["media_type"]: r for r in conn.execute(select(m.file_object)).mappings()}
    assert set(rows) == {"application/pdf", "image/png", "image/jpeg"}
    assert rows["image/png"]["sha256"] == hashlib.sha256(PNG).hexdigest()
    with engine.connect() as conn:
        assert files.get(company_ctx(conn), png) == PNG
        assert files.get(company_ctx(conn), jpg) == JPG_PLAIN
        assert files.get(company_ctx(conn), pdf) == PDF


def test_a_type_outside_pdf_png_and_jpeg_is_still_refused(engine):
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        files.put(company_ctx(conn), PDF, "text/html", DOC)
    assert e.value.code == "file_type_refused"
