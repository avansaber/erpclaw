"""Shared file bytes for the attachment tests. This module holds no tests."""
from __future__ import annotations

PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R/OpenAction [3 0 R /Fit]>>endobj\n"
       b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 100 100]>>endobj\n"
       b"trailer<</Root 1 0 R>>\n%%EOF\n")

PDF_JS = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R/OpenAction<</S/JavaScript/JS(app.alert(1))>>>>endobj\n"
          b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")

PNG = (bytes((0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))
       + b"\x00\x00\x00\x0DIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
       + b"\x00\x00\x00\x0CIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N"
       + b"\x00\x00\x00\x00IEND\xaeB\x60\x82")

HTML = b"<!DOCTYPE html><html><body>not a document</body></html>\n"


def _seg(marker: int, payload: bytes) -> bytes:
    return b"\xFF" + bytes((marker,)) + (len(payload) + 2).to_bytes(2, "big") + payload


JPG_EXIF = (b"\xFF\xD8" + _seg(0xE1, b"Exif\x00\x00GPS-SECRET-PLACE-12.34,56.78")
            + _seg(0xE0, b"JFIF\x00kept-thumbnail")
            + _seg(0xDA, b"\x01\x02\x03\x04") + b"\x11\x22\xFF\x00\x33scan-bytes" + b"\xFF\xD9")

JPG_PLAIN = b"\xFF\xD8" + _seg(0xE0, b"JFIF\x00kept") + _seg(0xDA, b"\x01\x02") + b"\x44\x55" + b"\xFF\xD9"

JPG_TRUNCATED = b"\xFF\xD8" + _seg(0xDA, b"\x01\x02") + b"\x44\x55no-end-here"
