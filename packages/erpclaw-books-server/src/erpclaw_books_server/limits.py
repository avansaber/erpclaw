"""Size rules for the books server.

Three rules in one place. Tool blurbs stay short (at most 1,000 bytes of
description and 5,000 bytes of input schema per tool) so the model prompt
stays small. A result for the model is at most 50,000 bytes: a longer read
result is cut at a row boundary, and the cut result says so.
"""
from __future__ import annotations

import copy
import json

MAX_DESCRIPTION = 1000
MAX_SCHEMA = 5000
MAX_RESULT = 50000

_ROWS_MARKER = "(The result was cut: showing {kept} of {total} rows. Narrow the request.)"
_FLAT_MARKER = "(The result was cut. Narrow the request.)"
_UNBROKEN_TEXT_BYTES = 48000


def _dump_size(value) -> int:
    return len(json.dumps(value, sort_keys=True).encode("utf-8"))


def check_tool_list(entries) -> list[str]:
    """One line per tool blurb that breaks a size rule; empty when all fit.

    `entries` is the list `door.tools` returns: each entry is
    `{"type": "function", "function": {"name", "description", "parameters"}}`.
    Sizes are bytes after the JSON dump. This function raises nothing.
    """
    out: list[str] = []
    for entry in entries or []:
        try:
            function = entry["function"]
            name = function["name"]
            desc_size = len(function["description"].encode("utf-8"))
            schema_size = len(json.dumps(function["parameters"], sort_keys=True).encode("utf-8"))
        except Exception:
            continue
        if desc_size > MAX_DESCRIPTION:
            out.append(f"{name}: description is {desc_size} bytes, over {MAX_DESCRIPTION}")
        if schema_size > MAX_SCHEMA:
            out.append(f"{name}: schema is {schema_size} bytes, over {MAX_SCHEMA}")
    return out


def _unbroken_cut(text: str) -> str:
    """A text with no line break, cut at 48,000 bytes without splitting a character."""
    return text.encode("utf-8")[:_UNBROKEN_TEXT_BYTES].decode("utf-8", errors="ignore")


def _shrink_text(work: dict) -> None:
    """Cut `work["text"]` at line boundaries until the dump fits or one line is left."""
    text = work.get("text")
    if not isinstance(text, str) or not text:
        return
    if "\n" not in text:
        work["text"] = _unbroken_cut(text)
        return
    while "\n" in work["text"] and _dump_size(work) > MAX_RESULT:
        work["text"] = work["text"].rsplit("\n", 1)[0]


def _filter_amounts(work: dict) -> None:
    """Keep only amounts whose value still appears in the cut text (a substring check)."""
    amounts = work.get("amounts")
    text = work.get("text")
    if not isinstance(amounts, list) or not isinstance(text, str):
        return
    kept = []
    for entry in amounts:
        if isinstance(entry, dict):
            value = entry.get("value")
            if isinstance(value, str) and value in text:
                kept.append(entry)
        else:
            kept.append(entry)
    work["amounts"] = kept


def _mark_rows(work: dict, base_text: str, kept: int, total: int) -> None:
    marker = _ROWS_MARKER.format(kept=kept, total=total)
    work["text"] = f"{base_text}\n{marker}" if base_text else marker
    work["data"]["cut"] = {"kept": kept, "total": total}
    _filter_amounts(work)


def _shrink_marked_text(work: dict, base_text: str) -> None:
    """Last resort, past one kept row: drop content lines above the marker until it fits."""
    if not isinstance(base_text, str) or not base_text:
        return
    marker = work["text"].rsplit("\n", 1)[-1]
    lines = base_text.split("\n")
    while _dump_size(work) > MAX_RESULT and len(lines) > 1:
        lines.pop()
        work["text"] = "\n".join(lines) + "\n" + marker
        _filter_amounts(work)
    if _dump_size(work) > MAX_RESULT and len(lines) == 1:
        work["text"] = _unbroken_cut(lines[0]) + "\n" + marker
        _filter_amounts(work)


def _cut_with_rows(work: dict) -> dict:
    data = work["data"]
    total = len(data["rows"])
    while len(data["rows"]) > 1 and _dump_size(work) > MAX_RESULT:
        data["rows"].pop()
    if _dump_size(work) > MAX_RESULT:
        _shrink_text(work)
    base_text = work.get("text")
    if not isinstance(base_text, str):
        base_text = ""
        work["text"] = ""
    kept = len(data["rows"])
    _mark_rows(work, base_text, kept, total)
    while _dump_size(work) > MAX_RESULT and len(data["rows"]) > 1:
        data["rows"].pop()
        kept = len(data["rows"])
        _mark_rows(work, base_text, kept, total)
    if _dump_size(work) > MAX_RESULT:
        _shrink_marked_text(work, base_text)
    return work


def _cut_without_rows(work: dict) -> dict:
    data = work.get("data")
    if not isinstance(data, dict):
        data = {}
        work["data"] = data
    if _dump_size(work) > MAX_RESULT:
        _shrink_text(work)
    base = work.get("text")
    if not isinstance(base, str) or not base:
        base = ""
        work["text"] = _FLAT_MARKER
    else:
        work["text"] = base + "\n" + _FLAT_MARKER
    data["cut"] = {"kept": None, "total": None}
    if _dump_size(work) > MAX_RESULT and base:
        lines = base.split("\n")
        while _dump_size(work) > MAX_RESULT and len(lines) > 1:
            lines.pop()
            work["text"] = "\n".join(lines) + "\n" + _FLAT_MARKER
        if _dump_size(work) > MAX_RESULT and len(lines) == 1:
            work["text"] = _unbroken_cut(lines[0]) + "\n" + _FLAT_MARKER
    return work


def cut_read(result) -> dict:
    """Cut an over-long read result at a row boundary; anything else comes back unchanged.

    `result` is a door result with `kind == "read"`. Rows are kept whole or not
    at all, and kept rows and kept amounts are byte-identical to the door result.
    """
    if not isinstance(result, dict) or result.get("kind") != "read":
        return result
    if _dump_size(result) <= MAX_RESULT:
        return result
    work = copy.deepcopy(result)
    data = work.get("data")
    rows = data.get("rows") if isinstance(data, dict) else None
    if isinstance(rows, list) and len(rows) >= 1:
        return _cut_with_rows(work)
    return _cut_without_rows(work)
