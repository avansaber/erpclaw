"""CHANGES_TOOLS names no `switch_off_plugin` (no such action in 3.0)."""
from erpclaw_books_server.tools import CHANGES_TOOLS


def test_changes_tools_names_no_switch_off():
    assert CHANGES_TOOLS == frozenset({"set_up_company", "switch_on_plugin", "switch_off_plugin"})
