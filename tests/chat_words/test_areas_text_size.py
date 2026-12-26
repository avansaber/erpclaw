"""The list of areas that the loader shows is at most 4,000 characters with all apps on, and the tools of an
area come with its load."""
from __future__ import annotations

from erpclaw_books_server import areas
from erpclaw_core.plugins import REGISTRY, load_plugins


def _all_lines() -> list[str]:
    load_plugins()
    names = [name for name in REGISTRY.contracts if areas._offerable(name)]
    return [areas.index_line(area, tools) for area, tools in areas.group(names).items()]


def test_the_index_of_all_areas_is_at_most_4000_characters_and_names_each_area():
    lines = _all_lines()
    text = areas.loader_description(lines)
    assert len(text) <= 4000
    for line in lines:
        assert line.rsplit(": ", 1)[0] in text.splitlines()
    assert "The answer names the tools of the area" in text


def test_a_short_index_keeps_the_tool_names_in_each_line():
    lines = ["invoices (x): create_invoice", "bank (y): add_bank_account"]
    text = areas.loader_description(lines)
    assert text == "\n".join([areas.INTRO, *lines])
