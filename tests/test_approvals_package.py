"""The approvals package: an empty workspace package that registers nothing."""
from __future__ import annotations

import importlib
import importlib.metadata
import tomllib
from pathlib import Path

import pytest

from erpclaw_core import plugins
from erpclaw_core.plugins import REGISTRY

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "plugins" / "erpclaw-approvals"


@pytest.fixture(autouse=True)
def _loaded():
    plugins.load_plugins()


def test_the_approvals_package_is_an_empty_workspace_package():
    project = tomllib.loads((FOLDER / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["name"] == "erpclaw-approvals"
    assert project["version"] == "0.0.1"
    assert project["license"] == "GPL-3.0-only"
    assert project["dependencies"] == ["erpclaw-core"]
    only = FOLDER / "src" / "erpclaw_approvals" / "__init__.py"
    assert only.is_file()
    assert sorted(FOLDER.rglob("*.py")) == [only]


def test_the_approvals_package_registers_no_entry_point():
    data = tomllib.loads((FOLDER / "pyproject.toml").read_text(encoding="utf-8"))
    assert "erpclaw.plugins" not in data.get("project", {}).get("entry-points", {})
    names = {ep.name for ep in importlib.metadata.entry_points(group="erpclaw.plugins")}
    assert "approvals" not in names
    plugins.load_plugins()
    assert "approvals" not in REGISTRY.plugins


def test_the_root_project_and_the_lock_name_the_package():
    root = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "erpclaw-approvals" in root["project"]["dependencies"]
    assert root["tool"]["uv"]["sources"]["erpclaw-approvals"] == {"workspace": True}
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert "erpclaw-approvals" in lock["manifest"]["members"]
    entries = [p for p in lock["package"] if p["name"] == "erpclaw-approvals"]
    assert len(entries) == 1
    assert entries[0]["version"] == "0.0.1"
    assert entries[0]["source"] == {"editable": "plugins/erpclaw-approvals"}


def test_the_approvals_package_is_installed():
    assert importlib.metadata.distribution("erpclaw-approvals").version == "0.0.1"
    assert importlib.import_module("erpclaw_approvals") is not None
