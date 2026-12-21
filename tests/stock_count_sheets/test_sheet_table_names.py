"""The stock app reads its own tables by names the kit's import check can read."""
from pathlib import Path

import erpclaw_stock
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_plugin_kit import check_imports
from erpclaw_plugin_kit.target import Target


def test_the_stock_app_passes_the_import_and_table_name_check():
    load_plugins()
    target = Target(REGISTRY.plugins["stock"], package=Path(erpclaw_stock.__file__).parent)
    assert check_imports.run(target, None) == []
