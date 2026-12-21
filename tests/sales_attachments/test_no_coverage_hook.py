"""The apps' source holds no hook for the coverage runner."""
from __future__ import annotations

from pathlib import Path


def test_sales_plugin_names_no_coverage():
    root = Path(__file__).resolve().parents[2]
    plugins = root / "plugins"
    offenders = []
    for path in sorted(plugins.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "coverage" in text.lower():
            offenders.append(str(path.relative_to(root)))
    assert offenders == []
