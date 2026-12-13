"""The first-party distribution list: the approvals distribution is on it, and the loader admits it."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from erpclaw_core import plugins
from erpclaw_core.manifest import (FIRST_PARTY_DISTRIBUTIONS, PUBLISHER, Capabilities, Events, Manifest,
                                   Source)
from erpclaw_core.plugins import Plugin, PluginRefused, Registry

ROOT = Path(__file__).resolve().parents[1]

THE_25 = (
    "erpclaw-sales", "erpclaw-email-folder", "erpclaw-stock", "erpclaw-email", "erpclaw-manufacturing",
    "erpclaw-exchange-rates", "erpclaw-sales-quotes", "erpclaw-sales-documents", "erpclaw-purchases",
    "erpclaw-expenses", "erpclaw-chart", "erpclaw-journal", "erpclaw-transfer", "erpclaw-transactions",
    "erpclaw-year-end", "erpclaw-export", "erpclaw-bank", "erpclaw-tax", "erpclaw-usa", "erpclaw-currency",
    "erpclaw-reports", "erpclaw-payments", "erpclaw-bank-feeds", "erpclaw-move-in", "erpclaw-warehouse",
)


def _manifest() -> Manifest:
    return Manifest(name="approvals", version="1.0.0", publisher=PUBLISHER,
                    distribution="erpclaw-approvals", licence="GPL-3.0-only",
                    source=Source(repository="workspace", commit="workspace"), engine=">=0.0.1",
                    after_core_revision="0001", depends={}, conflicts=[], owned_tables=[], contracts={},
                    calls=[], events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
                    capabilities=Capabilities(network=[], files=[]), metrics=[])


def _planted() -> Plugin:
    return Plugin(manifest=_manifest(), kind="business-module", contracts=[], metrics=[], slots={},
                  artifact_digest="0" * 64, migrations=None)


def _ep(dist: str, planted: Plugin):
    return SimpleNamespace(name="approvals", dist=SimpleNamespace(name=dist), module="erpclaw_approvals",
                           load=lambda: planted)


@pytest.fixture(autouse=True)
def _loaded():
    plugins.load_plugins()


def test_the_approvals_distribution_is_on_the_list():
    assert "erpclaw-approvals" in FIRST_PARTY_DISTRIBUTIONS
    for name in THE_25:
        assert name in FIRST_PARTY_DISTRIBUTIONS


def test_the_loader_admits_an_approvals_entry_point():
    planted = _planted()
    loaded = plugins._load_entry_point(_ep("erpclaw-approvals", planted))
    assert loaded is planted
    assert re.fullmatch(r"[0-9a-f]{64}", loaded.artifact_digest)
    assert loaded.migrations is None


def test_the_installed_apps_and_an_approvals_entry_point_load_together(monkeypatch):
    from importlib.metadata import entry_points as real_entry_points

    real = list(real_entry_points(group="erpclaw.plugins"))
    planted_ep = _ep("erpclaw-approvals", _planted())
    registry = Registry()
    monkeypatch.setattr(plugins, "REGISTRY", registry)
    monkeypatch.setattr(plugins, "_loaded", False)
    monkeypatch.setattr(plugins, "entry_points", lambda group: real + [planted_ep])
    plugins.load_plugins()
    assert registry.order[0] == "core"
    assert set(registry.order) == {"core", "approvals"} | {ep.name for ep in real}
    assert len(real) == 25
    for ep in real:
        assert registry.plugins[ep.name].manifest.distribution in FIRST_PARTY_DISTRIBUTIONS


def test_a_distribution_off_the_list_is_refused_in_the_same_words():
    with pytest.raises(PluginRefused) as exc:
        plugins._load_entry_point(_ep("erpclaw-approval", _planted()))
    assert str(exc.value) == ("entry point approvals comes from erpclaw-approval, which is not a "
                              "first-party distribution; only first-party plugins run, so uninstall it")
    planted = _planted()
    planted.manifest = planted.manifest.model_copy(update={"publisher": "someone-else"})
    with pytest.raises(PluginRefused) as exc:
        plugins._load_entry_point(_ep("erpclaw-approvals", planted))
    assert str(exc.value) == (f"plugin approvals: publisher 'someone-else' is not {PUBLISHER!r}. "
                              "Only first-party plugins run: fix the manifest's publisher.")


def test_every_name_on_the_list_is_a_workspace_package():
    root = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = root["project"]["dependencies"]
    sources = root["tool"]["uv"]["sources"]
    for name in sorted(FIRST_PARTY_DISTRIBUTIONS):
        project = tomllib.loads((ROOT / "plugins" / name / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        assert project["name"] == name
        assert name in dependencies
        assert sources[name] == {"workspace": True}
