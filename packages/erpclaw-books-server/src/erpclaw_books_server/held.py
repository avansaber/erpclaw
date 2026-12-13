"""The release's hold lists: the tools and the input fields this release keeps back.

A part of the work that is not whole when a release is cut stays in the
code, and its tools are named in ``held_tools.txt`` beside this module. The
books server neither offers a held tool nor calls it. The file holds one
tool name a line; ``#`` starts a comment. A name that is no tool is ignored.

A single setting of a tool that ships is named in ``held_fields.txt`` beside
this module: one ``<tool>.<field>`` or ``<tool>.<list>.<field>`` a line,
then the setting in plain words (none: the field's name with spaces for
underscores); ``#`` starts a comment. ``<tool>.<field>`` holds a top-level
input field of the tool. ``<tool>.<list>.<field>`` holds one field of each
line of a top-level input that is a list of objects (an array of objects,
or such an array or null). Any other line is ignored. The books server
leaves a held field out of the tool's offered input (out of each line for a
line field) and refuses a call that names it (in any line for a line
field), whatever its value.
"""
from __future__ import annotations

import functools
import os
from pathlib import Path

from erpclaw_core.plugins import REGISTRY

#: The hold list shipped with the release, at its own path.
SHIPPED_FILE = Path(__file__).with_name("held_tools.txt")
# ERPCLAW_HELD_DIR names a folder of other hold lists: tests and test runs
# check the code with nothing held; a release reads the shipped lists.
HELD_DIR = Path(os.environ["ERPCLAW_HELD_DIR"]) if os.environ.get("ERPCLAW_HELD_DIR") else None
#: The hold list the books server reads: the one in HELD_DIR, else the shipped one.
HELD_FILE = HELD_DIR / "held_tools.txt" if HELD_DIR else SHIPPED_FILE
#: The one line a call of a held tool gets.
HELD_LINE = "That tool is not offered here; nothing was done."
#: The held fields shipped with the release, at their own path.
SHIPPED_FIELDS_FILE = Path(__file__).with_name("held_fields.txt")
#: The held-fields list the books server reads: the one in HELD_DIR, else the shipped one.
HELD_FIELDS_FILE = HELD_DIR / "held_fields.txt" if HELD_DIR else SHIPPED_FIELDS_FILE
#: The one line a call that names a held field gets.
HELD_FIELD_LINE = "The setting {words} is not offered here; leave it out."


def _text(path: Path) -> str:
    """One hold list's text. A list missing from HELD_DIR holds nothing; a
    shipped list is always read."""
    if HELD_DIR is not None and path.parent == HELD_DIR and not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


@functools.cache
def listed(path: Path) -> tuple[str, ...]:
    """The names in one hold list, in its order, read once."""
    names: list[str] = []
    for raw in _text(path).splitlines():
        name = raw.split("#", 1)[0].strip()
        if name and name not in names:
            names.append(name)
    return tuple(names)


def held_tools() -> frozenset[str]:
    """The held tools: each name in the hold list that is a tool."""
    return frozenset(name for name in listed(HELD_FILE) if name in REGISTRY.contracts)


@functools.cache
def fields_listed(path: Path) -> tuple[tuple[str, str, str], ...]:
    """The lines of one held-fields list as (tool, field, words), in its
    order, read once. The field is ``<field>`` or ``<list>.<field>``. A line
    that is neither ``<tool>.<field>`` nor ``<tool>.<list>.<field>`` is
    skipped; a field listed twice keeps its first line."""
    found: dict[tuple[str, str], str] = {}
    for raw in _text(path).splitlines():
        parts = raw.split("#", 1)[0].split(None, 1)
        if not parts:
            continue
        tool, dot, field = parts[0].partition(".")
        names = field.split(".")
        if not (tool and dot) or len(names) > 2 or not all(names) or (tool, field) in found:
            continue
        words = " ".join(parts[1].split()) if len(parts) > 1 else ""
        found[(tool, field)] = words or names[-1].replace("_", " ")
    return tuple((tool, field, words) for (tool, field), words in found.items())


def _object_list(schema) -> bool:
    """Whether a schema is an array whose items are objects with properties."""
    return (isinstance(schema, dict) and schema.get("type") == "array"
            and isinstance(schema.get("items"), dict)
            and isinstance(schema["items"].get("properties"), dict))


def _line_of(list_schema) -> dict | None:
    """The object schema of one line of a list input: its ``items`` when it
    is an array of objects, else the ``items`` of the array branch of its
    ``anyOf``; None when it is no list of objects."""
    if not isinstance(list_schema, dict):
        return None
    for branch in (list_schema, *(list_schema.get("anyOf") or ())):
        if _object_list(branch):
            return branch["items"]
    return None


def _input_fields(tool: str) -> frozenset[str]:
    """The input fields the tool offers, top-level ones by name and the
    fields of each line of a list input as ``<list>.<field>``; none when it
    is no tool."""
    contract = REGISTRY.contracts.get(tool)
    if contract is None:
        return frozenset()
    parameters = contract.tool_schema()["function"].get("parameters") or {}
    properties = parameters.get("properties") or {}
    fields = set(properties)
    for name, schema in properties.items():
        line = _line_of(schema)
        if line is not None:
            fields.update(f"{name}.{field}" for field in line["properties"])
    return frozenset(fields)


def held_fields() -> dict[str, dict[str, str]]:
    """The held fields: tool name to its held fields, each with its words,
    in the list's order. A top-level field is keyed by its name, a line
    field by ``<list>.<field>``. A line whose tool is no tool, or whose
    field is not an input field of that tool, is ignored."""
    out: dict[str, dict[str, str]] = {}
    known: dict[str, frozenset[str]] = {}
    for tool, field, words in fields_listed(HELD_FIELDS_FILE):
        if tool not in known:
            known[tool] = _input_fields(tool)
        if field in known[tool]:
            out.setdefault(tool, {})[field] = words
    return out


def held_field_named(name: str, arguments) -> str | None:
    """The words of the first held field of the tool that the call's
    arguments name, in the list's order; None when it names none. A line
    field is named when any object in the list names it, whatever its
    value; a list that is no list, or a line that is no object, names
    nothing here (the door refuses it)."""
    fields = held_fields().get(name)
    if not fields or not isinstance(arguments, dict):
        return None
    for field, words in fields.items():
        list_name, dot, line_field = field.partition(".")
        if not dot:
            if field in arguments:
                return words
            continue
        lines = arguments.get(list_name)
        if isinstance(lines, list) and any(
                isinstance(line, dict) and line_field in line for line in lines):
            return words
    return None


def _less(schema: dict, names) -> dict:
    """A copy of an object schema whose ``properties`` and ``required``
    leave out ``names``; a ``required`` that becomes empty is removed. The
    schema given is not changed."""
    out = dict(schema)
    out["properties"] = {key: value for key, value in (schema.get("properties") or {}).items()
                         if key not in names}
    if "required" in out:
        required = [key for key in out["required"] if key not in names]
        if required:
            out["required"] = required
        else:
            del out["required"]
    return out


def _list_less(list_schema: dict, names) -> dict:
    """A copy of a list input's schema whose line leaves out ``names``: the
    ``items`` of the array, or of each array branch of its ``anyOf``. Every
    level not changed is the same object."""
    if _object_list(list_schema):
        return {**list_schema, "items": _less(list_schema["items"], names)}
    return {**list_schema, "anyOf": [
        {**branch, "items": _less(branch["items"], names)} if _object_list(branch) else branch
        for branch in list_schema["anyOf"]]}


def without_fields(entry: dict, fields) -> dict:
    """A copy of a door's tool entry whose input offers none of ``fields``
    (each a top-level field or ``<list>.<field>``); the entry itself when
    there is none to leave out. The door's entry is never changed: each
    level that changes is copied, every other is the same object."""
    if not fields:
        return entry
    top = {field for field in fields if "." not in field}
    lines: dict[str, set[str]] = {}
    for field in fields:
        list_name, dot, line_field = field.partition(".")
        if dot:
            lines.setdefault(list_name, set()).add(line_field)
    function = entry["function"]
    parameters = _less(function.get("parameters") or {}, top)
    properties = parameters["properties"]
    for list_name, names in lines.items():
        if _line_of(properties.get(list_name)) is not None:
            properties[list_name] = _list_less(properties[list_name], names)
    return {**entry, "function": {**function, "parameters": parameters}}
