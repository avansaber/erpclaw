"""Areas and tool places come from the manifests' declarations.

A planted plugin's area and tools appear in the index at their places; a tool
placed between two others sorts between them; a tool with no place goes to
its plugin's area; the first-party lines stay as they are.
"""
from __future__ import annotations

import service_plugins as sp
from erpclaw_books_server import areas
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.door import NOT_OFFERED
from erpclaw_core.plugins import REGISTRY, Plugin, load_plugins


class _In(Input):
    pass


def _run(ctx, inp):
    return Result("planted", {}, [], [])


def _read(name: str, plugin: str) -> Contract:
    return Contract(name, plugin, "read", f"Planted read {name}.", _In, run=_run)


def _orchard() -> Plugin:
    contracts = [_read("tend_trees", "orchard"), _read("pick_fruit", "orchard")]
    return Plugin(
        manifest=sp.manifest(
            "orchard", contracts={c.name: c.effect for c in contracts},
            areas=[AreaDecl(key="orchard", words="fruit trees and harvests", place=5)],
            tool_areas={"tend_trees": ToolPlace(area="orchard", place=10),
                        "pick_fruit": ToolPlace(area="orchard", place=30)}),
        kind="business-module", contracts=contracts, title="Orchard",
        adds="Fruit trees and their harvests.", artifact_digest="0" * 64)


def _cidery() -> Plugin:
    contracts = [_read("press_cider", "cidery")]
    return Plugin(
        manifest=sp.manifest(
            "cidery", contracts={c.name: c.effect for c in contracts},
            tool_areas={"press_cider": ToolPlace(area="orchard", place=20)}),
        kind="business-module", contracts=contracts, title="Cidery",
        adds="Cider from the harvest.", artifact_digest="0" * 64)


def _nursery() -> Plugin:
    contracts = [_read("graft_advice", "nursery")]
    return Plugin(
        manifest=sp.manifest(
            "nursery", contracts={c.name: c.effect for c in contracts}),
        kind="business-module", contracts=contracts, title="Nursery",
        adds="Young trees for new rows.", artifact_digest="0" * 64)


def _offerable() -> list[str]:
    return [name for name, contract in REGISTRY.contracts.items()
            if name not in NOT_OFFERED and name not in areas.CORE and not contract.planned]


def test_planted_area_and_tools_appear_in_the_index_at_their_places(monkeypatch):
    load_plugins()
    sp.register(monkeypatch, _orchard())
    assert areas.known_areas()[0] == "orchard"
    assert areas.area_of("tend_trees") == "orchard"
    assert areas.area_of("pick_fruit") == "orchard"
    assert areas.purpose_of("orchard") == "fruit trees and harvests"
    grouped = areas.group(["pick_fruit", "tend_trees"])
    assert grouped == {"orchard": ["tend_trees", "pick_fruit"]}
    view = [row for row in areas.AREAS if row[0] == "orchard"][0]
    assert view == ("orchard", "fruit trees and harvests", ("tend_trees", "pick_fruit"))
    assert areas.index_line("orchard", ["tend_trees", "pick_fruit"]) == (
        "orchard (fruit trees and harvests): tend_trees, pick_fruit")


def test_a_tool_placed_between_two_others_sorts_between_them(monkeypatch):
    load_plugins()
    sp.register(monkeypatch, _orchard(), _cidery())
    grouped = areas.group(["pick_fruit", "press_cider", "tend_trees"])
    assert grouped == {"orchard": ["tend_trees", "press_cider", "pick_fruit"]}
    view = [row for row in areas.AREAS if row[0] == "orchard"][0]
    assert view[2] == ("tend_trees", "press_cider", "pick_fruit")


def test_a_tool_with_no_place_goes_to_its_plugins_area(monkeypatch):
    load_plugins()
    sp.register(monkeypatch, _nursery())
    assert areas.area_of("graft_advice") == "nursery"
    assert areas.purpose_of("nursery") == "Nursery. Young trees for new rows"
    assert areas.group(["graft_advice"]) == {"nursery": ["graft_advice"]}
    assert areas.index_line("nursery", ["graft_advice"]) == (
        "nursery (Nursery. Young trees for new rows): graft_advice")
    assert "nursery" in areas.known_areas()
    assert [row for row in areas.AREAS if row[0] == "nursery"] == []


def test_planted_tools_leave_the_first_party_lines_unchanged(monkeypatch):
    load_plugins()
    before = {area: tools for area, tools in areas.group(_offerable()).items()}
    assert before
    sp.register(monkeypatch, _orchard(), _cidery(), _nursery())
    after = areas.group(_offerable())
    for area, tools in before.items():
        assert after[area] == tools
    assert after["orchard"] == ["tend_trees", "press_cider", "pick_fruit"]
    assert after["nursery"] == ["graft_advice"]
