"""Check 1: the manifest is valid, the names carry the prefix, the contract fits."""
from __future__ import annotations

NUMBER = 1
TITLE = "The manifest is valid; names carry the plugin's prefix; the contract version is one that the engine has"

# The first contract version written for other authors: their plugins need it or later.
FIRST_CONTRACT_FOR_OTHERS = 5


def run(target, engine) -> list[str]:
    """The loader's checks passed, the names carry the prefix, the contract fits."""
    if target.load_error:
        return [target.load_error]
    from erpclaw_core.plugins import PLUGIN_CONTRACT

    manifest = target.plugin.manifest
    return _names(manifest) + _contract_version(manifest, PLUGIN_CONTRACT)


def _names(manifest) -> list[str]:
    from erpclaw_core.manifest import PUBLISHER

    if manifest.publisher == PUBLISHER:
        return []  # first-party: one owner, checked by the loader
    pairs: list[tuple[str, str]] = []
    pairs += [("table", t) for t in manifest.owned_tables]
    pairs += [("voucher type", v) for v in manifest.voucher_types]
    pairs += [("contract", c) for c in manifest.contracts]
    pairs += [("metric", m) for m in manifest.metrics]
    pairs += [("area", a.key) for a in manifest.areas]
    pairs += [("account role", r.name) for r in manifest.account_roles]
    pairs += [("document kind", d.kind) for d in manifest.documents]
    pairs += [("report", r) for r in manifest.reports]
    pairs += [("export file", e) for e in manifest.export_files]
    name = manifest.name
    return [f"{kind} {value} is not {name} and does not begin with {name}_"
            for kind, value in pairs if value != name and not value.startswith(name + "_")]


def _number(value) -> int | None:
    """The N of a `plugin/N` contract version, else None."""
    if not isinstance(value, str):
        return None
    head, sep, tail = value.partition("/")
    if head != "plugin" or not sep or not tail.isdigit():
        return None
    return int(tail)


def _contract_version(manifest, current: str) -> list[str]:
    from erpclaw_core.manifest import PUBLISHER

    value = manifest.plugin_contract
    number, top = _number(value), _number(current)
    if number is None:
        return [f"contract version {value} is not a plugin/N version"]
    if manifest.publisher != PUBLISHER and number < FIRST_CONTRACT_FOR_OTHERS:
        return [f"contract version {value} is older than plugin/5, "
                "the first contract for other publishers"]
    if number < 1 or top is None or number > top:
        return [f"needs plugin contract {value}, which is newer than this engine offers"]
    return []
