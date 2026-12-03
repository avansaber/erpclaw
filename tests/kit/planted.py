"""Planted plugins for the kit tests: small manifests and plugins in the loader's form.

Owner: core. Level: 3 (the contract kit).
"""
from __future__ import annotations

from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from erpclaw_plugin_kit.target import Target


def manifest(name="extra", **over) -> Manifest:
    base = dict(name=name, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{name}",
                licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                engine=">=0.0.1", after_core_revision="0001", depends={}, conflicts=[], owned_tables=[],
                contracts={}, calls=[], slots={}, voucher_types=[],
                capabilities=Capabilities(network=[], files=[]), metrics=[])
    base.update(over)
    return Manifest(**base)


class _In(Input):
    pass


def contract(name: str, plugin: str, effect: str = "read") -> Contract:
    return Contract(name, plugin, effect, "a planted contract", _In,
                    run=lambda ctx, inp: Result("ok"))


def plug(name="extra", contracts=(), **over) -> Plugin:
    """A plugin whose manifest names its contracts."""
    over.setdefault("contracts", {c.name: c.effect for c in contracts})
    return Plugin(manifest=manifest(name, **over), kind="business-module",
                  contracts=list(contracts), artifact_digest="0" * 64)


def target(plugin: Plugin, scenarios=None, upgrades=None, loaded_alone=True) -> Target:
    return Target(plugin, dict(scenarios or {}), list(upgrades or []), loaded_alone)


def refused_target(plugin: Plugin | None, error: str) -> Target:
    return Target(plugin, load_error=error)
