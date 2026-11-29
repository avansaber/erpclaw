"""Read back what the renderer wrote, with the standard library only: the
content streams (Flate-decoded), the ToUnicode maps, the text-show
operators, the page count and the page boxes. This module holds no tests."""
from __future__ import annotations

import re
import zlib


def _streams(data: bytes) -> list[tuple[bytes, bytes]]:
    out = []
    for m in re.finditer(rb"<<(.*?)>>\s*stream\r?\n(.*?)endstream", data, re.S):
        head, body = m.group(1), m.group(2).rstrip(b"\r\n")
        if b"/FlateDecode" in head:
            try:
                body = zlib.decompress(body)
            except zlib.error:
                continue
        out.append((head, body))
    return out


def _unescape(raw: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(raw):
        c = raw[i:i + 1]
        if c != b"\\":
            out += c
            i += 1
            continue
        n = raw[i + 1:i + 2]
        if n in b"nrtbf":
            out += {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\x0c"}[n]
            i += 2
        elif n == b"\n":
            i += 2
        elif n == b"\r":
            i += 3 if raw[i + 2:i + 3] == b"\n" else 2
        elif n.isdigit():
            digits = raw[i + 1:i + 4]
            take = 3 if digits[2:3].isdigit() else (2 if digits[1:2].isdigit() else 1)
            out.append(int(digits[:take], 8) & 0xFF)
            i += 1 + take
        else:
            out += n
            i += 2
    return bytes(out)


def text_of(data: bytes) -> str:
    """Every shown string decoded through the file's own ToUnicode maps, one
    per line. A wrapped cell shows as several lines; join with spaces to
    compare against a sentence."""
    streams = _streams(data)
    cidmap: dict[int, str] = {}
    for _, body in streams:
        text = body.decode("latin-1")
        for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
            for a, b in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
                cidmap[int(a, 16)] = bytes.fromhex(b).decode("utf-16-be", errors="replace")
        for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
            for lo, hi, base in re.findall(
                    r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
                for k in range(int(lo, 16), int(hi, 16) + 1):
                    cidmap[k] = chr(int(base, 16) + (k - int(lo, 16)))
    out = []
    for _, body in streams:
        text = body.decode("latin-1")
        if "beginbfchar" in text or "beginbfrange" in text:
            continue
        for m in re.finditer(r"\((?:[^()\\]|\\.)*\)\s*Tj|\[(?:[^\[\]]*?)\]\s*TJ", text, re.S):
            op = m.group(0)
            for lit in re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", op):
                raw = _unescape(lit.encode("latin-1"))
                out.append("".join(cidmap.get(int.from_bytes(raw[i:i + 2], "big"), "?")
                                   for i in range(0, len(raw) - 1, 2)))
            for hx in re.findall(r"<([0-9A-Fa-f]+)>", op):
                raw = bytes.fromhex(hx)
                out.append("".join(cidmap.get(int.from_bytes(raw[i:i + 2], "big"), "?")
                                   for i in range(0, len(raw) - 1, 2)))
    return "\n".join(out)


def flat(data: bytes) -> str:
    """The text with wrapping rejoined, for sentence comparisons."""
    return re.sub(r"\s+", " ", text_of(data)).strip()


def page_count(data: bytes) -> int:
    """How many page objects the file holds."""
    found = re.findall(rb"/Type\s*/Page\b", data)
    assert found, "no pages in the PDF"
    return len(found)


def media_boxes(data: bytes) -> list[str]:
    """Each page's MediaBox, in file order."""
    return [m.group(0).decode("latin-1")
            for m in re.finditer(rb"/MediaBox\s*\[[^\]]+\]", data)]
