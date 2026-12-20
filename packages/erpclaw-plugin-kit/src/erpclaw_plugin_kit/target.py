"""The target of a kit run: one plugin, loaded alone with its declared plugins.

`load_alone` takes an installed plugin by name or a plugin from a folder. It fills
the registry through `plugins.load_only` with the target and its transitive
dependencies, and nothing else. A load that refuses gives a `Target` carrying the
refusal instead of raising, so the checks can report it; bad arguments and malformed
scenario files raise.
"""
from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Callable

from erpclaw_core.manifest import Manifest, artifact_digest
from erpclaw_core.plugins import GROUP, Plugin, PluginRefused, _load_entry_point, load_only

Scenario = Callable


@dataclass
class Target:
    """One plugin under test: the plugin, its scenarios by action name, its upgrade
    cases, and whether it was loaded alone. A refused load sets `load_error`; a
    `kit_scenarios` module that does not load sets `scenarios_error`, which fails each
    check that reads the scenarios. `package` points to the app's top package
    directory or its source file for a single-module app."""

    plugin: Plugin | None
    scenarios: dict[str, Scenario] = field(default_factory=dict)
    upgrades: list = field(default_factory=list)
    loaded_alone: bool = False
    load_error: str | None = None
    scenarios_error: str | None = None
    package: Path | None = None


def _text(error: Exception) -> str:
    return str(error) or type(error).__name__


def _installed() -> dict[str, EntryPoint]:
    return {ep.name: ep for ep in entry_points(group=GROUP)}


def _with_dependencies(plugin: Plugin, installed: dict[str, EntryPoint]) -> list[Plugin]:
    """The plugin and each of its dependencies, transitively, each loaded by the core's
    loader from its entry point.

    A dependency with no entry point is left out, so the registry's fill refuses it
    with the loader's own words.
    """
    found: dict[str, Plugin] = {plugin.name: plugin}
    stack = list(plugin.manifest.depends)
    while stack:
        dep = stack.pop()
        if dep in found or dep not in installed:
            continue
        found[dep] = _load_entry_point(installed[dep])
        stack.extend(found[dep].manifest.depends)
    return list(found.values())


def _from_entry_point(name: str) -> tuple[list[Plugin], str]:
    """An installed plugin by its entry-point name, through the core's loader."""
    installed = _installed()
    if name not in installed:
        raise LookupError(f"no installed app called {name}")
    ep = installed[name]
    return _with_dependencies(_load_entry_point(ep), installed), ep.module.split(".")[0]


def _from_folder(path: str, obj: str) -> tuple[list[Plugin], str]:
    """A plugin from a folder, found as an entry point of the plugin group is found.

    The object is read as the value of an entry point (`module:attribute`) and loaded
    by it, as the core's loader loads an installed plugin. The core's loader admits
    only the distributions the build bundled, so the rest of its work is done here: the
    object must be a Plugin with a manifest and must not be called core, and its
    artifact digest and migrations folder are set from its package.
    """
    module, sep, attr = obj.partition(":")
    if not sep or not module or not attr:
        raise ValueError("the object must be MODULE:ATTR")
    folder = str(Path(path).resolve())
    if folder not in sys.path:
        sys.path.insert(0, folder)  # left there: the plugin's later imports resolve too
    ep = EntryPoint(name=module, value=obj, group=GROUP)
    try:
        plugin = ep.load()
    except Exception as e:  # noqa: BLE001 (a plugin that cannot load is refused, as the loader refuses it)
        raise PluginRefused(f"{obj} from {path} failed to load: {type(e).__name__}: {e}") from e
    if not isinstance(plugin, Plugin) or not isinstance(getattr(plugin, "manifest", None), Manifest):
        raise PluginRefused(f"{obj} from {path} is not a Plugin object with a manifest")
    if plugin.name == "core":
        raise PluginRefused("app core: uses the reserved name core. Rename the app.")
    top = ep.module.split(".")[0]
    package = Path(sys.modules[top].__file__).parent
    plugin.artifact_digest = artifact_digest(package)
    versions = package / "migrations" / "versions"
    plugin.migrations = versions if versions.is_dir() else None
    return _with_dependencies(plugin, _installed()), top


def _read_scenarios(values: dict, where: str) -> tuple[dict, list]:
    scenarios = values.get("KIT_SCENARIOS", {})
    upgrades = values.get("KIT_UPGRADES", [])
    if not isinstance(scenarios, dict):
        raise ValueError(f"{where}: KIT_SCENARIOS is not a mapping of action names to functions")
    if not isinstance(upgrades, list):
        raise ValueError(f"{where}: KIT_UPGRADES is not a list")
    return scenarios, upgrades


def _module_scenarios(top: str) -> tuple[dict, list]:
    """The `kit_scenarios` module of the target's package, loaded alone; no such module
    means no scenarios. A module that does not load raises `LookupError` with one line."""
    name = f"{top}.kit_scenarios"
    try:
        mod = importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name:
            return {}, []
        raise LookupError(f"{name} does not load: {type(e).__name__}: {e}") from e
    except Exception as e:  # noqa: BLE001 (an ImportError, or its own code failed while it loaded)
        raise LookupError(f"{name} does not load: {type(e).__name__}: {e}") from e
    try:
        return _read_scenarios(vars(mod), name)
    except ValueError as e:
        raise LookupError(str(e)) from e


def load_scenarios_file(path: str) -> tuple[dict, list]:
    """The scenarios and upgrade cases from a `--scenarios` file."""
    import runpy

    if not Path(path).is_file():
        raise ValueError(f"no scenarios file {path}")
    return _read_scenarios(runpy.run_path(str(path)), str(path))


def load_alone(name: str | None = None, path: str | None = None,
               obj: str | None = None) -> Target:
    """Load one plugin alone: it and its transitive dependencies, nothing else.

    Either an installed plugin by its entry-point name, or a plugin from a folder
    (`path` first on `sys.path`, `obj` as `module:attribute`). The registry is filled
    through `plugins.load_only`, so every load check runs. An optional use of a plugin
    that is not loaded is fine. Bad arguments raise; a refused load is returned.
    """
    if name is not None and (path is not None or obj is not None):
        raise ValueError("pass an app name or a folder with an object, not both")
    if name is None and (path is None or obj is None):
        raise ValueError("pass an app name or a folder with an object")
    try:
        found, top = _from_entry_point(name) if name is not None else _from_folder(path, obj)
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001 (a refused load is returned, never raised)
        return Target(None, load_error=_text(e))
    plugin = found[0]
    module_path = Path(sys.modules[top].__file__).resolve()
    package = module_path.parent if hasattr(sys.modules[top], "__path__") else module_path
    scenarios, upgrades, scenarios_error = {}, [], None
    try:
        scenarios, upgrades = _module_scenarios(top)
    except LookupError as e:
        scenarios_error = str(e)
    try:
        load_only(found)
    except Exception as e:  # noqa: BLE001 (same)
        return Target(plugin, scenarios, upgrades, load_error=_text(e), scenarios_error=scenarios_error, package=package)
    return Target(plugin, scenarios, upgrades, True, scenarios_error=scenarios_error, package=package)
