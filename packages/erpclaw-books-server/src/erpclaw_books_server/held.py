"""The release's hold lists: the tools and the input fields this release keeps back.

A part of the work that is not whole when a release is cut stays in the
code, and its tools are named in ``held_tools.txt`` beside this module. The
books server neither offers a held tool nor calls it. The file holds one
tool name a line; ``#`` starts a comment. A name that is no tool is ignored.

A single setting of a tool that ships is named in ``held_fields.txt`` beside
this module: one ``<tool>.<field>`` a line, then the setting in plain words
(none: the field's name with spaces for underscores); ``#`` starts a
comment. Only a top-level input field of a tool is held; any other line is
ignored. The books server leaves a held field out of the tool's offered
input and refuses a call that names it.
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
HELD_LINE = "That tool is not part of this release."
#: The held fields shipped with the release, at their own path.
SHIPPED_FIELDS_FILE = Path(__file__).with_name("held_fields.txt")
#: The held-fields list the books server reads: the one in HELD_DIR, else the shipped one.
HELD_FIELDS_FILE = HELD_DIR / "held_fields.txt" if HELD_DIR else SHIPPED_FIELDS_FILE
#: The one line a call that names a held field gets.
HELD_FIELD_LINE = "The setting {words} is not part of this release."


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
    order, read once. A line that is not ``<tool>.<field>`` is skipped; a
    field listed twice keeps its first line."""
    found: dict[tuple[str, str], str] = {}
    for raw in _text(path).splitlines():
        parts = raw.split("#", 1)[0].split(None, 1)
        if not parts:
            continue
        tool, dot, field = parts[0].partition(".")
        if not (tool and dot and field) or "." in field or (tool, field) in found:
            continue
        words = " ".join(parts[1].split()) if len(parts) > 1 else ""
        found[(tool, field)] = words or field.replace("_", " ")
    return tuple((tool, field, words) for (tool, field), words in found.items())


def _input_fields(tool: str) -> frozenset[str]:
    """The top-level input fields the tool offers; none when it is no tool."""
    contract = REGISTRY.contracts.get(tool)
    if contract is None:
        return frozenset()
    parameters = contract.tool_schema()["function"].get("parameters") or {}
    return frozenset(parameters.get("properties") or {})


def held_fields() -> dict[str, dict[str, str]]:
    """The held fields: tool name to its held fields, each with its words,
    in the list's order. A line whose tool is no tool, or whose field is
    not a top-level input field of that tool, is ignored."""
    out: dict[str, dict[str, str]] = {}
    known: dict[str, frozenset[str]] = {}
    for tool, field, words in fields_listed(HELD_FIELDS_FILE):
        if tool not in known:
            known[tool] = _input_fields(tool)
        if field in known[tool]:
            out.setdefault(tool, {})[field] = words
    return out
