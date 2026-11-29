"""Tool blurbs stay short, and long read results are cut to size."""
from __future__ import annotations

import copy
import json

from erpclaw_books_server.limits import (
    MAX_DESCRIPTION,
    MAX_RESULT,
    MAX_SCHEMA,
    check_tool_list,
    cut_read,
)
from erpclaw_core import door


def _size(value) -> int:
    return len(json.dumps(value, sort_keys=True).encode("utf-8"))


def _pad_text(result: dict, target: int) -> dict:
    """Grow `result["text"]` with one filler line so the dump is exactly `target` bytes."""
    pad = target - _size(result)
    assert pad > 8, pad
    result["text"] += "\n" + "pad:" + "x" * (pad - 6)
    assert _size(result) == target
    return result


def _row(i: int) -> dict:
    return {"name": f"Customer {i:03d}", "value": f"{1000 + i}.00"}


def _big_read() -> dict:
    """A read with 400 rows that dumps to exactly 61,220 bytes."""
    rows = [_row(i) for i in range(400)]
    lines = ["Owed to us as of 26 Oct 2026:"] + [
        f"{row['name']}: {row['value']} USD" for row in rows]
    amounts = [{"what": "row", "of": row["name"], "value": row["value"], "currency": "USD"}
               for row in rows[::10]]
    amounts.append({"what": "total", "of": None, "value": "99999999.99", "currency": "USD"})
    return _pad_text(
        {"kind": "read", "action": "get_metric", "fields": {"metric": "receivables"},
         "text": "\n".join(lines), "data": {"metric": "receivables", "rows": rows},
         "amounts": amounts, "source": None},
        61220)


def _flat_read() -> dict:
    """A 55,000-byte read whose data holds no rows list."""
    lines = ["Owed to us as of 26 Oct 2026: 585.00 USD"] + [
        f"detail line {i:04d} about the balance." for i in range(600)]
    return _pad_text(
        {"kind": "read", "action": "get_metric", "fields": {"metric": "receivables"},
         "text": "\n".join(lines),
         "data": {"metric": "receivables", "value": "585.00", "unit": "money"},
         "amounts": [{"what": "value", "of": None, "value": "585.00", "currency": "USD"}],
         "source": None},
        55000)


def _expected_kept(result: dict) -> int:
    """Recompute the kept row count from the same data, following the same steps."""
    total = len(result["data"]["rows"])
    trial = copy.deepcopy(result)
    while len(trial["data"]["rows"]) > 1 and _size(trial) > MAX_RESULT:
        trial["data"]["rows"].pop()
    kept = len(trial["data"]["rows"])
    base_text = trial["text"]
    trial["text"] = base_text + "\n" + (
        f"(The result was cut: showing {kept} of {total} rows. Narrow the request.)")
    trial["data"]["cut"] = {"kept": kept, "total": total}
    trial["amounts"] = [a for a in trial["amounts"] if a["value"] in trial["text"]]
    while _size(trial) > MAX_RESULT and kept > 1:
        kept -= 1
        trial["data"]["rows"].pop()
        trial["text"] = base_text + "\n" + (
            f"(The result was cut: showing {kept} of {total} rows. Narrow the request.)")
        trial["data"]["cut"] = {"kept": kept, "total": total}
        trial["amounts"] = [a for a in trial["amounts"] if a["value"] in trial["text"]]
    return kept


def _entry(name: str, description: str, parameters: dict) -> dict:
    return {"type": "function",
            "function": {"name": name, "description": description, "parameters": parameters}}


SMALL_PARAMETERS = {"type": "object", "properties": {}, "required": []}


def test_tool_list_on_made_up_books_fits(engine):
    owner = door.person(engine)
    assert door.books_marked(engine)
    assert check_tool_list(door.tools(engine, owner)) == []


def test_long_description_is_reported(engine):
    assert door.books_marked(engine)
    assert check_tool_list([_entry("fake_invoice", "x" * MAX_DESCRIPTION, SMALL_PARAMETERS)]) == []
    lines = check_tool_list([_entry("fake_invoice", "x" * (MAX_DESCRIPTION + 1), SMALL_PARAMETERS)])
    assert len(lines) == 1
    assert "fake_invoice" in lines[0] and "1000" in lines[0]


def test_description_is_measured_in_bytes(engine):
    assert door.books_marked(engine)
    assert check_tool_list([_entry("fake_bytes", "é" * 500, SMALL_PARAMETERS)]) == []
    lines = check_tool_list([_entry("fake_bytes", "é" * 501, SMALL_PARAMETERS)])
    assert len(lines) == 1
    assert "fake_bytes" in lines[0] and "1000" in lines[0]


def test_big_schema_is_reported(engine):
    assert door.books_marked(engine)
    parameters = {"type": "object", "properties": {"note": {"description": ""}}, "required": []}
    parameters["properties"]["note"]["description"] = "y" * (MAX_SCHEMA - _size(parameters))
    assert _size(parameters) == 5000
    assert check_tool_list([_entry("fake_schema", "short", parameters)]) == []
    parameters["properties"]["note"]["description"] += "y"
    assert _size(parameters) == 5001
    lines = check_tool_list([_entry("fake_schema", "short", parameters)])
    assert len(lines) == 1
    assert "fake_schema" in lines[0] and "5000" in lines[0]


def test_long_read_with_rows_is_cut_at_a_row_boundary(engine):
    assert door.books_marked(engine)
    result = _big_read()
    assert _size(result) == 61220
    assert len(result["data"]["rows"]) == 400
    cut = cut_read(result)
    assert _size(cut) <= MAX_RESULT
    assert len(result["data"]["rows"]) == 400
    total = 400
    kept = _expected_kept(result)
    assert cut["data"]["cut"] == {"kept": kept, "total": total}
    assert cut["data"]["rows"] == result["data"]["rows"][:kept]
    assert len(cut["data"]["rows"]) == kept < total
    assert cut["text"].splitlines()[-1] == (
        f"(The result was cut: showing {kept} of {total} rows. Narrow the request.)")
    if kept < total:
        trial = copy.deepcopy(result)
        trial["data"]["rows"] = result["data"]["rows"][:kept + 1]
        trial["text"] = result["text"] + "\n" + (
            f"(The result was cut: showing {kept + 1} of {total} rows. Narrow the request.)")
        trial["data"]["cut"] = {"kept": kept + 1, "total": total}
        trial["amounts"] = [a for a in result["amounts"] if a["value"] in trial["text"]]
        assert _size(trial) > MAX_RESULT


def test_small_read_comes_back_unchanged(engine):
    assert door.books_marked(engine)
    result = _pad_text(
        {"kind": "read", "action": "get_metric", "fields": {"metric": "receivables"},
         "text": "Owed to us as of 26 Oct 2026: 585.00 USD",
         "data": {"metric": "receivables", "value": "585.00",
                  "rows": [{"name": "Hooli", "value": "135.00"}]},
         "amounts": [{"what": "value", "of": None, "value": "585.00", "currency": "USD"}],
         "source": None},
        30000)
    cut = cut_read(copy.deepcopy(result))
    assert cut == result
    assert "cut" not in cut["data"]


def test_refusal_is_never_cut(engine):
    assert door.books_marked(engine)
    result = _pad_text(
        {"kind": "refusal", "action": "create_invoice", "code": "insufficient_stock",
         "field": "items.0.quantity", "text": "Only 12 Motor Housing Unit are in stock.",
         "choices": [], "next_action": None},
        60000)
    cut = cut_read(copy.deepcopy(result))
    assert cut == result


def test_long_read_without_rows_is_cut_at_a_line_boundary(engine):
    assert door.books_marked(engine)
    result = _flat_read()
    assert _size(result) == 55000
    cut = cut_read(result)
    assert _size(cut) <= MAX_RESULT
    cut_lines = cut["text"].splitlines()
    assert cut_lines[-1] == "(The result was cut. Narrow the request.)"
    assert cut["data"]["cut"] == {"kept": None, "total": None}
    original_lines = result["text"].splitlines()
    assert cut_lines[:-1] == original_lines[:len(cut_lines) - 1]


def test_every_kept_amount_appears_in_the_cut_text(engine):
    assert door.books_marked(engine)
    cut = cut_read(_big_read())
    for entry in cut["amounts"]:
        assert entry["value"] in cut["text"]
    assert [a["value"] for a in cut["amounts"]].count("99999999.99") == 0
    flat_cut = cut_read(_flat_read())
    for entry in flat_cut["amounts"]:
        assert entry["value"] in flat_cut["text"]
