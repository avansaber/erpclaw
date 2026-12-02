"""One registration by module for every plugin.

A plugin keeps its contracts, services and declarations in small modules, one
subject per module, and its package init joins them with one call, passing the
package's literal name::

    _joined = join_modules("erpclaw_payments", parts=("CONTRACTS", "SERVICES", "SLOT_FILLERS"))

The call imports, in name order, each module of the package whose file name
does not start with an underscore, and joins what those modules hold:

- each name in `parts` is joined as a list, in module order; `Joined.parts`
  holds each list, and `Joined.contracts` and `Joined.services` name the
  first two;
- the `DECLARES` dicts are joined key by key: a list value is joined in
  module order, a dict value is merged, and any other value is taken once.

A name in `registered` is left out of the joined part lists: those the
package registers itself. A module without one of the attributes gives
nothing for it. Sub-packages are left out.

Two modules giving the same part entry name, the same DECLARES map key, the
same single DECLARES value, or two shapes of one DECLARES key is an
`ImportError` that names the key and both modules.
"""
from __future__ import annotations

import importlib
import os
from dataclasses import dataclass


@dataclass
class Joined:
    """The joined parts of a plugin's modules, ready for its package init."""

    contracts: list
    services: list
    declares: dict
    parts: dict[str, list]


def _stems(folders: list[str]) -> list[str]:
    """The importable module names of the folders: each `.py` file whose name
    does not start with an underscore, in name order. Folders (sub-packages)
    are left out."""
    found = set()
    for folder in folders:
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.endswith(".py") or name.startswith("_"):
                continue
            if os.path.isfile(os.path.join(folder, name)):
                found.add(name[:-len(".py")])
    return sorted(found)


def join_modules(package_name: str, *, registered: frozenset[str] = frozenset(),
                 parts: tuple[str, ...] = ("CONTRACTS", "SERVICES")) -> Joined:
    """Join the modules' parts and declarations of the named package.

    The modules are found through the imported package's `__path__`, or
    through the folder of its `__init__.py` when `__path__` is not set (an
    `__init__.py` imported as a plain module has none): then the sibling
    modules are imported under the plain module's own package name.
    """
    package = importlib.import_module(package_name)
    search_path = getattr(package, "__path__", None)
    if search_path is None:
        sibling = getattr(package, "__file__", None)
        base = getattr(package, "__package__", "") or package_name.rpartition(".")[0]
        if sibling is None or not base:
            raise ImportError(f"{package_name} is neither a package nor a module beside one")
        folders = [os.path.dirname(os.path.abspath(sibling))]
    else:
        folders = [os.fspath(entry) for entry in search_path]
        base = package_name
    modules = [(stem, importlib.import_module(f"{base}.{stem}")) for stem in _stems(folders)]
    joined_parts: dict[str, list] = {}
    for part in parts:
        items: list = []
        origins: dict[str, str] = {}
        for _, module in modules:
            values = getattr(module, part, None)
            if values is None:
                continue
            if not isinstance(values, (list, tuple)):
                raise ImportError(f"{module.__name__} gives {part} as "
                                  f"{type(values).__name__}, not a list")
            for entry in values:
                name = getattr(entry, "name", None)
                if name is not None and name in registered:
                    continue
                if name is not None and name in origins:
                    if origins[name] == module.__name__:
                        raise ImportError(f"{part} {name!r} is given twice "
                                          f"by {module.__name__}")
                    raise ImportError(f"{part} {name!r} is given by both "
                                      f"{origins[name]} and {module.__name__}")
                if name is not None:
                    origins[name] = module.__name__
                items.append(entry)
        joined_parts[part] = items
    declares: dict = {}
    kinds: dict = {}
    givers: dict = {}
    for _, module in modules:
        found = getattr(module, "DECLARES", None)
        if found is None:
            continue
        if not isinstance(found, dict):
            raise ImportError(f"{module.__name__} gives DECLARES as "
                              f"{type(found).__name__}, not a dict")
        for key, value in found.items():
            if key not in declares:
                if isinstance(value, dict):
                    declares[key], kinds[key] = dict(value), "dict"
                elif isinstance(value, list):
                    declares[key], kinds[key] = list(value), "list"
                else:
                    declares[key], kinds[key] = value, "single"
                givers[key] = module.__name__
                continue
            first, kind = givers[key], kinds[key]
            if isinstance(value, list) and kind == "list":
                declares[key].extend(value)
            elif isinstance(value, dict) and kind == "dict":
                for map_key, map_value in value.items():
                    if map_key in declares[key]:
                        raise ImportError(f"DECLARES {key!r} map key {map_key!r} is given "
                                          f"by both {first} and {module.__name__}")
                    declares[key][map_key] = map_value
            elif not isinstance(value, (list, dict)) and kind == "single":
                raise ImportError(f"DECLARES {key!r} is given by both {first} "
                                  f"and {module.__name__}")
            else:
                other = "dict" if isinstance(value, dict) else (
                    "list" if isinstance(value, list) else "single")
                raise ImportError(f"DECLARES {key!r} is given as {kind} by {first} "
                                  f"and as {other} by {module.__name__}")
    return Joined(contracts=joined_parts.get("CONTRACTS", []),
                  services=joined_parts.get("SERVICES", []),
                  declares=declares, parts=joined_parts)
