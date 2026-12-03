"""The root packaging seam: four empty plugin packages, two libraries by name, two planned rows."""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DISTS = ("erpclaw-payments", "erpclaw-bank-feeds", "erpclaw-move-in", "erpclaw-warehouse")
PLANNED = {"planned.connector.bank_statements": ["bank_feeds"], "planned.connector.stripe": ["payments"]}


def test_empty_packages_hold_a_pyproject_and_an_empty_package():
    for dist in DISTS:
        folder = ROOT / "plugins" / dist
        project = tomllib.loads((folder / "pyproject.toml").read_text())["project"]
        assert project["name"] == dist
        assert project["version"] == "0.0.1"
        assert (folder / "src" / dist.replace("-", "_") / "__init__.py").is_file()


def test_empty_packages_register_no_entry_point():
    for dist in [d for d in DISTS if d != "erpclaw-move-in"]:
        data = tomllib.loads((ROOT / "plugins" / dist / "pyproject.toml").read_text())
        assert "erpclaw.plugins" not in data.get("project", {}).get("entry-points", {})


def test_root_project_and_lock_name_the_packages_and_libraries():
    root = tomllib.loads((ROOT / "pyproject.toml").read_text())
    deps = root["project"]["dependencies"]
    sources = root["tool"]["uv"]["sources"]
    for dist in DISTS:
        assert dist in deps
        assert sources[dist] == {"workspace": True}
    assert "python-stdnum==2.2" in deps
    assert "pillow==13.0.0" in deps
    lock = {p["name"]: p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
    for dist in DISTS:
        assert lock[dist] == "0.0.1"
    assert lock["python-stdnum"] == "2.2"
    assert lock["pillow"] == "13.0.0"


def test_planned_connector_rows_name_their_plugin():
    planned = json.loads((ROOT / "packages/erpclaw-core/src/erpclaw_core/catalogue/planned.json").read_text())
    rows = {e["id"]: e["installed_as"] for e in planned["entries"]}
    for row, plugins in PLANNED.items():
        assert rows[row] == plugins
