"""Key names in the manifest: their shape, their loader checks and their digest."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from erpclaw_core import plugins
from erpclaw_core.manifest import Capabilities, Manifest
from erpclaw_core.plugins import PluginRefused

from keys_support import fill_with, make_manifest, make_plugin


@pytest.fixture(autouse=True)
def _loaded():
    plugins.load_plugins()


def test_key_names_default_to_empty_and_follow_the_name_rule():
    assert make_manifest().key_names == []
    assert make_manifest(key_names=["stripe_restricted_key", "ab"]).key_names == ["stripe_restricted_key", "ab"]


@pytest.mark.parametrize("name", ["Bad-Name", "has space", "9starts_with_a_digit", "x", "with.dot",
                                  "UPPER", "way_too_long_" + "x" * 40])
def test_key_names_refuse_anything_but_the_name_rule(name):
    with pytest.raises(ValidationError):
        make_manifest(key_names=[name])


def test_duplicate_key_name_in_one_manifest_is_refused():
    with pytest.raises(ValidationError, match="declared more than once"):
        make_manifest(key_names=["one_key", "other_key", "one_key"])


@pytest.mark.parametrize("kind", ["business-module", "country-pack", "core"])
def test_key_names_on_anything_but_a_connector_are_refused(kind):
    plugin = make_plugin("extra", kind, key_names=["one_key"],
                         capabilities=Capabilities(network=["example.com"], files=[]))
    with pytest.raises(PluginRefused, match="not a connector"):
        fill_with(plugin)


def test_key_names_with_no_network_host_are_refused():
    plugin = make_plugin("extra", "connector", key_names=["one_key"])
    with pytest.raises(PluginRefused, match="no network host"):
        fill_with(plugin)


def test_connector_with_key_names_loads():
    plugin = make_plugin("extra", "connector", key_names=["one_key"],
                         capabilities=Capabilities(network=["example.com"], files=[]))
    registry = fill_with(plugin)
    assert registry.plugins["extra"].manifest.key_names == ["one_key"]


def test_two_connectors_may_use_one_key_name():
    first = make_plugin("extra", "connector", key_names=["shared_key"],
                        capabilities=Capabilities(network=["first.example.com"], files=[]))
    second = make_plugin("extra2", "connector", key_names=["shared_key"],
                         capabilities=Capabilities(network=["second.example.com"], files=[]))
    registry = fill_with(first, second)
    assert registry.plugins["extra"].manifest.key_names == ["shared_key"]
    assert registry.plugins["extra2"].manifest.key_names == ["shared_key"]


def _digest_before_key_names(manifest: Manifest, monkeypatch) -> str:
    """The digest the manifest had before the field existed: its dump without `key_names`, and the optional list
    without it."""
    from erpclaw_core import manifest as manifest_module

    dump = Manifest.model_dump
    with monkeypatch.context() as patch:
        patch.setattr(manifest_module, "DIGEST_OPTIONAL",
                      tuple(key for key in manifest_module.DIGEST_OPTIONAL if key != "key_names"))
        patch.setattr(Manifest, "model_dump",
                      lambda self, **kw: {k: v for k, v in dump(self, **kw).items() if k != "key_names"})
        return manifest.digest()


def test_digest_of_a_manifest_without_key_names_is_unchanged(monkeypatch):
    """`key_names` stays out of the digest while empty, so books installed before the field still open."""
    manifest = make_manifest()
    assert manifest.digest() == _digest_before_key_names(manifest, monkeypatch)
    for plugin in plugins.REGISTRY.plugins.values():
        if not plugin.manifest.key_names:
            assert plugin.manifest.digest() == _digest_before_key_names(plugin.manifest, monkeypatch)


def test_digest_changes_when_key_names_are_set():
    assert make_manifest(key_names=["one_key"]).digest() != make_manifest().digest()


def test_key_names_round_trip_through_a_dump():
    manifest = make_manifest("extra", key_names=["one_key"],
                             capabilities=Capabilities(network=["example.com"], files=[]))
    assert Manifest(**manifest.model_dump()).digest() == manifest.digest()
