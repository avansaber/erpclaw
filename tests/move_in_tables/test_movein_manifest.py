"""The move-in manifest, its entry point and its registration by module."""
from __future__ import annotations

import importlib
import shutil
import sys
from importlib import metadata as import_metadata

import pytest

import erpclaw_move_in
from erpclaw_core.plugins import REGISTRY, Registry, load_plugins

# The plugin's own reads: the files held, the header read of a held file and the status of the imports.
READS = {"movein_files": "read", "movein_file_header": "read", "movein_status": "read"}


@pytest.fixture(autouse=True)
def _loaded():
    load_plugins()


def _planted_source(contract, declares, service):
    """A module that the core join picks up: one contract, its tool place, one declared use, one service."""
    lines = [
        "from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel",
        "from erpclaw_core.declarations import ToolPlace",
        "",
        f"DECLARES = {declares!r}",
        "",
        "",
        "class _In(Input):",
        "    pass",
        "",
        "",
        "def _run(ctx, inp):",
        '    return Result(text="planted")',
        "",
        "",
        "CONTRACTS = [",
        f'    Contract("{contract}", "move_in", "read", "A planted read for the join test.", _In, run=_run),',
        "]",
    ]
    if service:
        lines += [
            "",
            "",
            "class _SIn(ServiceModel):",
            "    pass",
            "",
            "",
            "class _SOut(ServiceModel):",
            "    found: bool = False",
            "",
            "",
            "def _fn(ctx, inp):",
            "    return _SOut()",
            "",
            "",
            "SERVICES = [",
            '    Service(name="zz_lookup", effect="read", input_model=_SIn, output_model=_SOut, fn=_fn),',
            "]",
        ]
    else:
        lines += ["", "", "SERVICES = []"]
    return "\n".join(lines) + "\n"


def _with_planted_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(erpclaw_move_in, "__path__", [str(tmp_path), *erpclaw_move_in.__path__])
    importlib.invalidate_caches()


def test_the_entry_point_registers_the_plugin():
    entries = [ep for ep in import_metadata.entry_points(group="erpclaw.plugins") if ep.name == "move_in"]
    assert len(entries) == 1
    assert entries[0].load().manifest.name == "move_in"


def test_the_manifest_declares_the_tables_and_no_voucher_type():
    manifest = erpclaw_move_in.MANIFEST
    assert manifest.name == "move_in"
    assert manifest.distribution == "erpclaw-move-in"
    assert manifest.owned_tables == ["movein_batch", "movein_row", "movein_signoff"]
    assert manifest.voucher_types == []
    # The plugin's two table reads stay among its contracts.
    assert READS.items() <= manifest.contracts.items()
    assert manifest.after_core_revision == "0041"
    assert manifest.tier == "default"
    assert manifest.upload_types == ["text/csv"]
    from erpclaw_core.plugins import PLUGIN_CONTRACT as _contract

    assert manifest.plugin_contract == _contract
    assert len(manifest.areas) == 1
    area = manifest.areas[0]
    assert area.key == "move_in"
    assert area.place == 140
    assert area.words == ("moving in from another system: customers, suppliers, items, open invoices "
                          "and bills, opening stock and opening balances from CSV files")
    plugin = erpclaw_move_in.PLUGIN
    assert plugin.kind == "business-module"
    assert plugin.title == "Move in"
    assert set(READS) <= {c.name for c in plugin.contracts}
    assert "move_in" in REGISTRY.order
    assert REGISTRY.plugins["move_in"] is plugin


def test_a_planted_module_joins_and_its_removal_drops_it(monkeypatch, tmp_path):
    from erpclaw_core.declarations import ToolPlace

    name = "erpclaw_move_in.zz_planted"
    (tmp_path / "zz_planted.py").write_text(_planted_source(
        "zz_planted_read",
        {"tool_areas": {"zz_planted_read": ToolPlace(area="move_in", place=120)},
         "uses": ["sales.open_invoices?"]},
        True))
    # The plugin as it is today, without the planted module: the later move-in modules are in it.
    base, base_plugin = erpclaw_move_in._build()
    _with_planted_dir(monkeypatch, tmp_path)
    try:
        manifest, plugin = erpclaw_move_in._build()
        assert manifest.contracts == {**base.contracts, "zz_planted_read": "read"}
        assert [c.name for c in plugin.contracts] == [*(c.name for c in base_plugin.contracts), "zz_planted_read"]
        assert manifest.tool_areas["zz_planted_read"].area == "move_in"
        assert manifest.uses == [*base.uses, "sales.open_invoices?"]
        assert [(s.name, s.effect) for s in manifest.services] == [
            *((s.name, s.effect) for s in base.services), ("zz_lookup", "read")]
        plugin.migrations = REGISTRY.plugins["move_in"].migrations
        joined = Registry()
        joined.fill([REGISTRY.plugins[n] for n in REGISTRY.order if n != "move_in"] + [plugin])
        assert joined.contracts["zz_planted_read"].plugin == "move_in"
        assert joined.services["move_in.zz_lookup"].name == "zz_lookup"
        (tmp_path / "zz_planted.py").unlink()
        shutil.rmtree(tmp_path / "__pycache__", ignore_errors=True)
        sys.modules.pop(name, None)
        importlib.invalidate_caches()
        manifest, plugin = erpclaw_move_in._build()
        assert manifest.contracts == base.contracts
        assert [c.name for c in plugin.contracts] == [c.name for c in base_plugin.contracts]
        assert manifest.uses == base.uses
        assert list(manifest.tool_areas) == list(base.tool_areas)
    finally:
        sys.modules.pop(name, None)


def test_a_contract_named_twice_is_an_import_error(monkeypatch, tmp_path):
    (tmp_path / "zz_planted.py").write_text(_planted_source(
        "zz_planted_read", {"uses": ["sales.open_invoices?"]}, True))
    (tmp_path / "zz_second.py").write_text(_planted_source("zz_planted_read", {}, False))
    _with_planted_dir(monkeypatch, tmp_path)
    try:
        with pytest.raises(ImportError):
            erpclaw_move_in._build()
    finally:
        sys.modules.pop("erpclaw_move_in.zz_planted", None)
        sys.modules.pop("erpclaw_move_in.zz_second", None)
