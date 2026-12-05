"""The stand-in check's expected tool list is the books server's list.

The books server leaves out each tool named in its hold list; the
expected list leaves out the same tools, read the same way. With an
empty hold list the expected list is every action the door offers the
owner plus the status tool.
"""
from __future__ import annotations

from erpclaw_books_server import held
from erpclaw_core import door
from tests.support.chatcheck import _expected_books_tools

STATUS = "books_get_approval_status"
HELD = "add_customer"


def _hold(monkeypatch, tmp_path, text: str) -> None:
    """The books server's hold list, as a file of this test."""
    path = tmp_path / "held_tools.txt"
    path.write_text(text, encoding="utf-8")
    held.listed.cache_clear()
    monkeypatch.setattr(held, "HELD_FILE", path)


def _door_list(engine) -> list[str]:
    owner = door.person(engine, "owner")
    return ["books_" + entry["function"]["name"] for entry in door.tools(engine, owner)]


def test_a_held_tool_is_not_expected(engine, monkeypatch, tmp_path):
    offered = _door_list(engine)
    assert "books_" + HELD in offered
    _hold(monkeypatch, tmp_path, f"{HELD}  # held here\n")
    assert held.held_tools() == frozenset({HELD})

    expected = _expected_books_tools(engine)

    assert "books_" + HELD not in expected
    assert expected == sorted([name for name in offered if name != "books_" + HELD] + [STATUS])


def test_with_nothing_held_the_door_list_and_the_status_tool_are_expected(
        engine, monkeypatch, tmp_path):
    _hold(monkeypatch, tmp_path, "")
    assert held.held_tools() == frozenset()

    expected = _expected_books_tools(engine)

    assert expected == sorted(_door_list(engine) + [STATUS])
    assert "books_" + HELD in expected
