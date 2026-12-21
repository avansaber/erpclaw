"""Manufacturing names only core's published helpers, the core tables and its own tables."""
from __future__ import annotations

from pathlib import Path

from erpclaw_core import plugins
from erpclaw_plugin_kit import check_imports
from erpclaw_plugin_kit.target import Target

PACKAGE = (Path(__file__).resolve().parents[2] / "plugins" / "erpclaw-manufacturing" / "src"
           / "erpclaw_manufacturing")


def _findings() -> list[str]:
    plugins.load_plugins()
    return check_imports.run(Target(plugins.REGISTRY.plugins["manufacturing"], package=PACKAGE), None)


def test_the_bill_of_materials_uses_published_core_names():
    assert [line for line in _findings() if line.startswith("contracts/bom.py:")] == []


def test_the_whole_app_passes_the_import_check():
    assert _findings() == []
