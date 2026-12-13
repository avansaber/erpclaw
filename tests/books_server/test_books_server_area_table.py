"""The area table, the core, the index words, and the loader's input.

The loader's tests of the table,
and the index words.
"""
from __future__ import annotations

from erpclaw_books_server import areas
from erpclaw_books_server.tools import LOADER_TOOL, loader_tool_def
from erpclaw_core.door import NOT_OFFERED
from erpclaw_core.plugins import REGISTRY, load_plugins

#: The loader's description, with all 13 lines.
DESIGN_INDEX: str  # built from the manifests' declarations, below

#: The most tool tokens one loaded area may add to a request, estimated at
#: three characters of tool schema a token: about one and a half times the
#: largest area. A later tool fits without touching this file; an area past
#: it splits.
AREA_TOKEN_LIMIT = 7000

load_plugins()


def _declared() -> tuple[dict, dict]:
    """The declarations: each declared area key as (words, place, owner) and
    each placed tool as (area, place)."""
    found_areas = {}
    for name, plugin in REGISTRY.plugins.items():
        for area in plugin.manifest.areas:
            found_areas.setdefault(area.key, (area.words, area.place, name))
    found_tools = {}
    for name, plugin in REGISTRY.plugins.items():
        for tool, place in plugin.manifest.tool_areas.items():
            found_tools.setdefault(tool, (place.area, place.place))
    return found_areas, found_tools


def _placed() -> list[str]:
    return [tool for _key, _purpose, tools in areas.AREAS for tool in tools]


def _expected_lines() -> list[str]:
    """The index lines of every declared area that places a tool, built from
    the declarations in the index's order. An area with no tool yet has no
    line: the index lists only tools to load."""
    found_areas, found_tools = _declared()
    by_area: dict[str, list] = {}
    for tool, (area, place) in found_tools.items():
        if area in found_areas:
            by_area.setdefault(area, []).append((place, tool))
    order = {name: index for index, name in enumerate(REGISTRY.contracts)}
    lines = []
    for key in sorted(found_areas, key=lambda key: found_areas[key][1]):
        tools = [tool for _, tool in sorted(
            by_area.get(key, []),
            key=lambda item: (item[0], order.get(item[1], len(order))))]
        if tools:
            # No line for a declared area with no placed tools yet: the index holds one line for each
            # area that has offered tools.
            lines.append(areas.index_line(key, tools))
    return lines


DESIGN_INDEX = areas.loader_description(_expected_lines())

#: The offerable actions no manifest places, each in its plugin's area.
OUTSIDE_THE_TABLE = {
    name: areas.area_of(name)
    for name in REGISTRY.contracts
    if name not in NOT_OFFERED and name not in areas.CORE and name not in set(_placed())
}


def test_table_has_the_designs_areas_and_tools():
    import json

    load_plugins()
    found_areas, _found_tools = _declared()
    assert found_areas, "no manifest declares an area"
    seen: dict[str, str] = {}
    for plugin in REGISTRY.plugins.values():
        for tool, place in plugin.manifest.tool_areas.items():
            assert place.area in found_areas, f"{tool} has no declared area"
            assert tool in REGISTRY.contracts, f"{tool} is placed but is no contract"
            assert tool not in seen, f"{tool} is in two areas"
            seen[tool] = place.area
    assert seen, "no manifest places a tool"
    placed = _placed()
    assert sorted(placed) == sorted(seen)
    for key, words, tools in areas.AREAS:
        assert words == found_areas[key][0], key
        size = sum(len(json.dumps(REGISTRY.contracts[tool].tool_schema())) for tool in tools) // 3
        assert size <= AREA_TOKEN_LIMIT, (key, size)
    assert areas.CORE == ("get_report", "get_metric", "switch_on_plugin", "switch_off_plugin", "list_plugins")
    assert not set(placed) & set(areas.CORE)
    unknown = [name for name in [*placed, *areas.CORE] if name not in REGISTRY.contracts]
    assert unknown == [], unknown


def test_each_offerable_contract_has_an_area_or_is_core():
    """Each contract the door can offer has an area or is in the
    core; a contract with no place in the table gets its plugin's area."""
    load_plugins()
    placed = set(_placed())
    outside = {}
    for name in REGISTRY.contracts:
        if name in NOT_OFFERED:
            continue
        if name in areas.CORE:
            assert areas.area_of(name) is None, name
            continue
        area = areas.area_of(name)
        assert area is not None, name
        if name not in placed:
            outside[name] = area
            assert area == REGISTRY.contract_plugin[name], name
    assert outside == OUTSIDE_THE_TABLE
    assert areas.area_of("run_payroll") is None
    assert areas.area_of(None) is None


def test_a_plugin_area_uses_the_plugins_title_and_adds():
    load_plugins()
    plugin = REGISTRY.plugins["email"]
    assert areas.purpose_of("email") == f"{plugin.title}. {plugin.adds.rstrip('.')}"
    assert areas.index_line("email", ["update_email_sender"]) == (
        f"email ({plugin.title}. {plugin.adds.rstrip('.')}): update_email_sender")
    assert "email" in areas.known_areas()
    assert set(areas.known_areas()) >= {key for key, _purpose, _tools in areas.AREAS}
    assert "email" in areas.group(["update_email_sender"])


def test_index_words_are_the_designs():
    """All 100 tools offered and none loaded: the description holds the index words."""
    load_plugins()
    grouped = areas.group(reversed(_placed()))
    lines = [areas.index_line(area, tools) for area, tools in grouped.items()]
    assert areas.loader_description(lines) == DESIGN_INDEX
    assert len(areas.INTRO.split(". ")) == 8


def test_group_follows_the_table_and_skips_the_core():
    load_plugins()
    grouped = areas.group(["list_invoices", "get_metric", "create_invoice", "add_item"])
    assert grouped == {"invoices": ["create_invoice", "list_invoices"],
                       "customers_items": ["add_item"]}


def test_load_tools_input_is_one_text_field_with_a_fixed_list():
    """One text field with a fixed list of values and nothing more."""
    tool = loader_tool_def(["invoices (x): create_invoice", "bank (y): add_bank_account"],
                           ["invoices", "bank"])
    assert tool.name == LOADER_TOOL == "load_tools"
    assert tool.title == "Load tools"
    assert tool.input_schema == {
        "type": "object",
        "properties": {"area": {"type": "string", "enum": ["invoices", "bank"],
                                "description": "The name of one area from the list."}},
        "required": ["area"]}
    marks = tool.annotations
    assert (marks.read_only_hint, marks.destructive_hint, marks.idempotent_hint,
            marks.open_world_hint) == (True, False, True, False)
    assert tool.output_schema is None
