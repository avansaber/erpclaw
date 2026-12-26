"""The tool areas of the loader: the core, and the index lines.

With the loader on (``ERPCLAW_BOOKS_LOADER=on``), the tool list holds the
core, the areas a person has loaded, the status tool, and the loader
``load_tools``. The loader's description is the index: one line for each
area that has offered tools that are not loaded. The model loads one area
by its name. The model chooses the area; the server reads only the area
name, the tool name of a call, and code fields of the books' answers.

Pure functions over the plugin registry: no database, and no owner words.
Each plugin's manifest declares the areas it owns and, for each of its own
contracts, the area and the place where the contract sits. A tool that no
manifest places gets its plugin's name as its area, and the plugin's title
and ``adds`` sentence as the words of its index line, so no offered tool is
ever invisible.
"""
from __future__ import annotations

from collections.abc import Iterable

from erpclaw_core.door import NOT_OFFERED
from erpclaw_core.plugins import REGISTRY

from . import held

#: Always in the list when the door offers them: the wide read, the read of
#: one figure, and the path "it is not there, a plugin adds it".
CORE = ("get_report", "get_metric", "switch_on_plugin", "switch_off_plugin", "list_plugins")


def _declared_areas() -> dict[str, tuple[str, int]]:
    """Each declared area key as (its words, its place), from the manifests."""
    out: dict[str, tuple[str, int]] = {}
    for plugin in REGISTRY.plugins.values():
        for area in getattr(plugin.manifest, "areas", None) or []:
            out.setdefault(area.key, (area.words, area.place))
    return out


def _tool_places() -> dict[str, tuple[str, int]]:
    """Each placed contract as (its area, its place), from the manifests."""
    out: dict[str, tuple[str, int]] = {}
    for plugin in REGISTRY.plugins.values():
        for tool, place in (getattr(plugin.manifest, "tool_areas", None) or {}).items():
            out.setdefault(tool, (place.area, place.place))
    return out


def _areas_view() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """The declared areas in the index's order, each as (key, words, tools).

    The view ``AREAS`` reads: today's table shape, built from the
    declarations, so a reader of the table keeps working.
    """
    declared = _declared_areas()
    places = _tool_places()
    by_area: dict[str, list[tuple[int, str]]] = {}
    for tool, (area, place) in places.items():
        if area in declared:
            by_area.setdefault(area, []).append((place, tool))
    registry = {name: index for index, name in enumerate(REGISTRY.contracts)}
    out = []
    for key in sorted(declared, key=lambda key: declared[key][1]):
        tools = tuple(tool for _, tool in sorted(
            by_area.get(key, []),
            key=lambda item: (item[0], registry.get(item[1], len(registry)))))
        out.append((key, declared[key][0], tools))
    return tuple(out)


def __getattr__(name: str):
    if name == "AREAS":
        return _areas_view()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: The first lines of the loader's description; the index lines follow.
INTRO = ("Load more books tools. These books have more tools than your tool list shows. "
         "Each line below is one area: its name, what it is for, and its tools. "
         "These tools are in these books and are not loaded. "
         "When a tool below fits what the person asks, call load_tools with the name of "
         "its area. The tools of that area are in your tool list in your next step: then "
         "call the tool that fits. Do not call a tool below before you load its area. "
         "Loading changes nothing in the books and needs no card.")


def area_of(name: object) -> str | None:
    """The area of one action: its declared area, else its plugin's name.

    None for a core tool and for a name that is no action.
    """
    if not isinstance(name, str) or name in CORE:
        return None
    place = _tool_places().get(name)
    if place is not None:
        return place[0]
    return REGISTRY.contract_plugin.get(name)


def purpose_of(area: str) -> str:
    """What an area is for: the words of the area's owner, else the plugin's
    title and its ``adds`` sentence. Empty when the plugin names neither."""
    found = _declared_areas().get(area)
    if found is not None:
        return found[0]
    plugin = REGISTRY.plugins.get(area)
    parts = [part.strip().rstrip(".") for part in
             (getattr(plugin, "title", ""), getattr(plugin, "adds", "")) if part and part.strip()]
    return ". ".join(parts)


def _offerable(name: str) -> bool:
    """An action that some person can be offered: not planned, never held
    back, and not held by this release."""
    contract = REGISTRY.contracts.get(name)
    return (contract is not None and not contract.planned and name not in NOT_OFFERED
            and name not in held.held_tools())


def known_areas() -> list[str]:
    """Every area: the declared areas by place, then each other area of an
    offerable action in the registry's order."""
    declared = _declared_areas()
    out = sorted(declared, key=lambda key: declared[key][1])
    for name in REGISTRY.contracts:
        area = area_of(name)
        if area is not None and area not in out and _offerable(name):
            out.append(area)
    return out


def plugin_areas(plugin: object) -> list[str]:
    """The areas of one plugin's offerable actions (none for core tools)."""
    out: list[str] = []
    for name, owner in REGISTRY.contract_plugin.items():
        area = area_of(name)
        if owner == plugin and area is not None and area not in out and _offerable(name):
            out.append(area)
    return out


def group(names: Iterable[str]) -> dict[str, list[str]]:
    """The offered names that are not core, by area, in the index's order:
    the declared areas by place first, then the other areas in the
    registry's order; inside an area, the placed tools by place (a tie in
    the registry's order), then the tools with no place in the registry's
    order."""
    registry = {name: index for index, name in enumerate(REGISTRY.contracts)}
    declared = _declared_areas()
    places = _tool_places()
    found: dict[str, list[str]] = {}
    for name in names:
        area = area_of(name)
        if area is not None:
            found.setdefault(area, []).append(name)

    def tool_order(name: str) -> tuple[int, int, int]:
        place = places.get(name)
        if place is not None:
            return (0, place[1], registry.get(name, len(registry)))
        return (1, 0, registry.get(name, len(registry)))

    def area_order(area: str) -> tuple[int, int]:
        if area in declared:
            return (0, declared[area][1])
        first = min(registry.get(name, len(registry)) for name in found[area])
        return (1, first)

    return {area: sorted(found[area], key=tool_order) for area in sorted(found, key=area_order)}


def index_line(area: str, tools: Iterable[str]) -> str:
    """One line of the index: the area, what it is for, and its tools."""
    purpose = purpose_of(area)
    head = f"{area} ({purpose})" if purpose else area
    return f"{head}: {', '.join(tools)}"


#: The most characters the loader's description may hold. A client that cuts a tool description at 4,096
#: characters would hide the end of a longer index.
LOADER_LIMIT = 4000
#: The first lines when the full index is longer than the limit: each line names the area and what it is for,
#: and the tools of an area come with its load.
INTRO_SHORT = ("Load more books tools. These books have more tools than your tool list shows. "
               "Each line below is one area: its name and what it is for. "
               "These tools are in these books and are not loaded. "
               "When an area below fits what the person asks, call load_tools with the name of "
               "that area. The answer names the tools of the area, and they are in your tool list in your "
               "next step: then call the tool that fits. Do not call a tool of an area before you load it. "
               "Loading changes nothing in the books and needs no card.")


def loader_description(lines: Iterable[str]) -> str:
    """The loader's description: the first sentences, then the index lines. When the full index is longer than
    ``LOADER_LIMIT`` characters, each line keeps its area and purpose and loses its tool names (a line is
    ``area (purpose): tools``, so the tools follow its last ``: ``)."""
    lines = list(lines)
    full = "\n".join([INTRO, *lines])
    if len(full) <= LOADER_LIMIT:
        return full
    return "\n".join([INTRO_SHORT, *(line.rsplit(": ", 1)[0] for line in lines)])
