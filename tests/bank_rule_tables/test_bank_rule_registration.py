"""Registration by module: a module that defines DECLARES joins the manifest,
the tool areas and the registry; removing it removes it all.

The planted modules go in a folder of the test's own, which the test puts on
the bank package's __path__ beside its source folder. Nothing is written into
the source folder: other tests read every file there while this one runs.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

import erpclaw_bank
from erpclaw_core.plugins import REGISTRY, Registry, load_plugins

_PLANTED = '''"""A planted action, for the registration test only."""
from erpclaw_core.contracts import Contract, Input, Result


class _In(Input):
    pass


def _run(ctx, inp):
    return Result("planted")


PLANTED = Contract("zz_planted_read", "bank", "read", "A planted read.", _In, run=_run)

CONTRACTS = [PLANTED]
SERVICES = []
DECLARES = {"tool_areas": {"zz_planted_read": {"area": "bank", "place": 999}},
            "uses": ["stock.list_warehouses?"],
            "approval_amounts": [],
            "rights": {}}
'''

_REGISTERED_CONTRACT = '''"""A planted action repeating a registered name."""
from erpclaw_bank.statements import IMPORT_STATEMENT_CONTRACT

CONTRACTS = [IMPORT_STATEMENT_CONTRACT]
SERVICES = []
DECLARES = {}
'''

_DUP_A = '''"""A planted action, the first of a repeated pair."""
from erpclaw_core.contracts import Contract, Input, Result


class _In(Input):
    pass


def _run(ctx, inp):
    return Result("planted")


DUP = Contract("zz_dup_read", "bank", "read", "A twice-named read.", _In, run=_run)

CONTRACTS = [DUP]
SERVICES = []
DECLARES = {}
'''

_DUP_B = '''"""A planted action, the second of a repeated pair."""
from erpclaw_core.contracts import Contract, Input, Result


class _In(Input):
    pass


def _run(ctx, inp):
    return Result("planted")


DUP = Contract("zz_dup_read", "bank", "read", "A twice-named read.", _In, run=_run)

CONTRACTS = [DUP]
SERVICES = []
DECLARES = {}
'''

_TWICE_TOOL_AREA = '''"""A planted action repeating a tool area entry."""
from erpclaw_core.contracts import Contract, Input, Result


class _In(Input):
    pass


def _run(ctx, inp):
    return Result("planted")


_MINE = Contract("zz_second_read", "bank", "read", "A second planted read.", _In, run=_run)

CONTRACTS = [_MINE]
SERVICES = []
DECLARES = {"tool_areas": {"zz_planted_read": {"area": "bank", "place": 998}}}
'''


_PLACES_A_PLACED_CONTRACT = '''"""A planted module placing a contract the package init places."""
CONTRACTS = []
SERVICES = []
DECLARES = {"tool_areas": {"import_statement": {"area": "bank", "place": 997}}}
'''

_UNKNOWN_KEY = '''"""A planted module with a declaration key the bank does not join."""
CONTRACTS = []
SERVICES = []
DECLARES = {"slots": {}}
'''


@pytest.fixture
def plant_folder(tmp_path, monkeypatch):
    """This test's own folder on the bank package's __path__, after its source folder."""
    folder = tmp_path / "planted"
    folder.mkdir()
    monkeypatch.setattr(erpclaw_bank, "__path__", [*erpclaw_bank.__path__, str(folder)])
    yield folder
    sys.path_importer_cache.pop(str(folder), None)


def _write(folder: Path, name: str, body: str) -> Path:
    path = folder / f"{name}.py"
    assert not path.exists(), path
    path.write_text(body, encoding="utf-8")
    importlib.invalidate_caches()
    return path


def _drop(names: list[str]) -> None:
    """Forget the planted modules."""
    for name in names:
        sys.modules.pop(f"erpclaw_bank.{name}", None)


def _rerun():
    """Run the bank package's init again in its own module, over the folders on its __path__.

    This is importlib.reload without its first step, which sets __path__ back
    to the source folder alone and so would miss the planted folder.
    """
    erpclaw_bank.__spec__.loader.exec_module(erpclaw_bank)
    return erpclaw_bank


@pytest.fixture
def planted(plant_folder):
    """A planted module in the bank package, run in, removed after."""
    before = [s.name for s in erpclaw_bank.SERVICES]
    path = _write(plant_folder, "zz_planted", _PLANTED)
    try:
        reloaded = _rerun()
        reloaded.PLANTED_BEFORE_SERVICES = before
        yield reloaded
    finally:
        path.unlink(missing_ok=True)
        _drop(["zz_planted"])
        _rerun()
        del erpclaw_bank.PLANTED_BEFORE_SERVICES


def _filled_with(bank_plugin) -> Registry:
    """A fresh registry over the loaded set with this bank plugin in it."""
    load_plugins()
    bank_plugin.migrations = REGISTRY.plugins["bank"].migrations
    bank_plugin.artifact_digest = REGISTRY.plugins["bank"].artifact_digest
    found = [REGISTRY.plugins[n] for n in REGISTRY.order]
    found = [bank_plugin if p.name == "bank" else p for p in found]
    fresh = Registry()
    fresh.fill(found)
    return fresh


def test_a_planted_module_joins_the_manifest_and_the_plugin(planted):
    assert planted.MANIFEST.contracts["zz_planted_read"] == "read"
    assert "stock.list_warehouses?" in planted.MANIFEST.uses
    assert [c.name for c in planted.PLUGIN.contracts].count("zz_planted_read") == 1
    assert [c.name for c in planted.PLUGIN.contracts][:5] == [
        "add_bank_account", "import_statement", "list_statements", "reconcile_account",
        "explain_difference"]
    assert [s.name for s in planted.SERVICES] == planted.PLANTED_BEFORE_SERVICES
    assert planted.PLANTED_BEFORE_SERVICES[:2] == ["default_account", "unlink_voucher"]


def test_a_planted_module_joins_the_registry(planted):
    fresh = _filled_with(planted.PLUGIN)
    assert fresh.contracts["zz_planted_read"].plugin == "bank"
    assert fresh.contract_plugin["zz_planted_read"] == "bank"


def test_a_planted_module_joins_the_tool_areas(planted):
    from erpclaw_books_server.areas import area_of

    saved = (REGISTRY.plugins, REGISTRY.order, REGISTRY.contracts, REGISTRY.metrics,
             REGISTRY.slots, REGISTRY.contract_plugin, REGISTRY.metric_plugin, REGISTRY.services)
    try:
        fresh = _filled_with(planted.PLUGIN)
        (REGISTRY.plugins, REGISTRY.order, REGISTRY.contracts, REGISTRY.metrics,
         REGISTRY.slots, REGISTRY.contract_plugin, REGISTRY.metric_plugin, REGISTRY.services) = (
            fresh.plugins, fresh.order, fresh.contracts, fresh.metrics, fresh.slots,
            fresh.contract_plugin, fresh.metric_plugin, fresh.services)
        assert area_of("zz_planted_read") == "bank"
    finally:
        (REGISTRY.plugins, REGISTRY.order, REGISTRY.contracts, REGISTRY.metrics,
         REGISTRY.slots, REGISTRY.contract_plugin, REGISTRY.metric_plugin, REGISTRY.services) = saved
    assert "zz_planted_read" not in REGISTRY.contracts


def test_removing_the_module_removes_it(plant_folder):
    path = _write(plant_folder, "zz_planted", _PLANTED)
    try:
        reloaded = _rerun()
        assert "zz_planted_read" in reloaded.MANIFEST.contracts
    finally:
        path.unlink(missing_ok=True)
        _drop(["zz_planted"])
        _rerun()
    assert "zz_planted_read" not in erpclaw_bank.MANIFEST.contracts
    assert "zz_planted_read" not in {c.name for c in erpclaw_bank.PLUGIN.contracts}


def test_a_module_repeating_a_registered_name_is_left_out(plant_folder):
    path = _write(plant_folder, "zz_twice", _REGISTERED_CONTRACT)
    try:
        reloaded = _rerun()
        assert [c.name for c in reloaded.PLUGIN.contracts].count("import_statement") == 1
        assert "import_statement" in reloaded.MANIFEST.contracts
    finally:
        path.unlink(missing_ok=True)
        _drop(["zz_twice"])
        _rerun()
    assert "import_statement" in erpclaw_bank.MANIFEST.contracts


def test_two_modules_naming_one_contract_is_an_import_error(plant_folder):
    first = _write(plant_folder, "zz_dup_a", _DUP_A)
    second = _write(plant_folder, "zz_dup_b", _DUP_B)
    try:
        with pytest.raises(ImportError, match="zz_dup"):
            _rerun()
    finally:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)
        _drop(["zz_dup_a", "zz_dup_b"])
        _rerun()


def test_two_modules_naming_one_tool_area_entry_is_an_import_error(plant_folder):
    first = _write(plant_folder, "zz_planted", _PLANTED)
    second = _write(plant_folder, "zz_second", _TWICE_TOOL_AREA)
    try:
        with pytest.raises(ImportError, match="zz_planted"):
            _rerun()
    finally:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)
        _drop(["zz_planted", "zz_second"])
        _rerun()


@pytest.mark.parametrize("body, words", [
    (_PLACES_A_PLACED_CONTRACT, "tool_areas entry 'import_statement' is given twice"),
    (_UNKNOWN_KEY, "unknown key 'slots'"),
])
def test_a_module_repeating_a_placed_contract_or_an_unknown_key_is_an_import_error(
        plant_folder, body, words):
    path = _write(plant_folder, "zz_planted", body)
    try:
        with pytest.raises(ImportError, match=words):
            _rerun()
    finally:
        path.unlink(missing_ok=True)
        _drop(["zz_planted"])
        _rerun()
    assert erpclaw_bank.MANIFEST.tool_areas["import_statement"].place == 30


def test_a_service_two_modules_use_is_listed_once(plant_folder):
    first = _write(plant_folder, "zz_planted", _PLANTED)
    second = _write(plant_folder, "zz_uses", '''"""A planted module using the same service."""
DECLARES = {"uses": ["stock.list_warehouses?"]}
''')
    try:
        reloaded = _rerun()
        assert reloaded.MANIFEST.uses.count("stock.list_warehouses?") == 1
    finally:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)
        _drop(["zz_planted", "zz_uses"])
        _rerun()
    assert "stock.list_warehouses?" not in erpclaw_bank.MANIFEST.uses
