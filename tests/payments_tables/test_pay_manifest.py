"""The payments manifest: its tables, its needs and its module registration."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from erpclaw_core.manifest import Manifest

TABLES = ("pay_setting", "pay_link", "pay_provider_state", "pay_finding")
STATE = ("pay_link", "pay_provider_state", "pay_finding")


@pytest.fixture(scope="module", autouse=True)
def _tables():
    from pay_support import drop_tables, ensure_tables

    ensure_tables()
    yield
    drop_tables()


def test_manifest_declares_tables_needs_and_hosts():
    import erpclaw_payments

    assert erpclaw_payments.OWNED_TABLES == list(TABLES)
    assert erpclaw_payments.STATE_TABLES == list(STATE)
    manifest = erpclaw_payments.MANIFEST
    assert manifest.owned_tables == list(TABLES)
    assert manifest.depends == {"sales": ">=0.0.1", "chart": ">=0.0.1"}
    assert manifest.after_core_revision == "0040"
    assert manifest.capabilities.network == [
        "api.stripe.com", "api-m.paypal.com", "api-m.sandbox.paypal.com"]
    assert manifest.contracts == {"test_payment_keys": "read", "make_pay_link": "write", "check_payments": "read",
                                  "list_provider_results": "read", "list_pay_links": "read", "set_up_payments": "write",
                                  "post_provider_results": "write", "record_hand_paid_refund": "write",
                                  "close_provider_result": "write", "close_pay_link": "write"}
    assert erpclaw_payments.PLUGIN.kind == "connector"
    assert erpclaw_payments.PLUGIN.title == "Online payments"
    assert "Pay links on invoices" in erpclaw_payments.PLUGIN.adds
    assert "invoice number" in erpclaw_payments.PLUGIN.sends
    if "key_names" in Manifest.model_fields:
        assert manifest.key_names == [
            "stripe_restricted_key", "paypal_client_id", "paypal_client_secret"]
    if "state_tables" in Manifest.model_fields:
        assert manifest.state_tables == list(STATE)
    assert [(a.key, a.place) for a in manifest.areas] == [("payments", 84)]
    assert "pay links on invoices" in manifest.areas[0].words
    assert manifest.tier == "optional"
    assert manifest.plugin_contract == "plugin/6"


def test_loader_accepts_plugin_with_tables_and_branch(monkeypatch):
    import erpclaw_payments
    from erpclaw_core.plugins import REGISTRY, Registry
    from pay_support import versions_dir

    plugin = erpclaw_payments.PLUGIN
    monkeypatch.setattr(plugin, "migrations", versions_dir())
    monkeypatch.setattr(plugin, "artifact_digest", "0" * 64)
    registry = Registry()
    registry.fill([REGISTRY.plugins[name] for name in REGISTRY.order if name != "payments"] + [plugin])


def test_engine_loads_payments_entry_point():
    from importlib import metadata

    entries = [ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "payments"]
    assert len(entries) == 1
    assert entries[0].load().manifest.name == "payments"


def _forget(prefix: str) -> None:
    for name in [n for n in list(sys.modules) if n == prefix or n.startswith(prefix + ".")]:
        del sys.modules[name]


def test_planted_module_is_registered_and_placed_in_the_tool_areas(tmp_path, monkeypatch):
    """The payments package init, run over a package with one more module, registers that module's contract,
    service, slot filler and declarations without a change to the init."""
    import erpclaw_payments

    pkg = tmp_path / "planted_payments"
    pkg.mkdir()
    source = Path(erpclaw_payments.__file__).read_text()
    assert source.count('"erpclaw_payments"') == 1
    (pkg / "__init__.py").write_text(source.replace('"erpclaw_payments"', '"planted_payments"'))
    (pkg / "tables.py").write_text("")
    (pkg / "planted.py").write_text(
        "from pydantic import BaseModel\n"
        "from erpclaw_core.contracts import Contract, Input, Result, Service\n"
        "class _In(Input):\n    pass\n"
        "class _Out(BaseModel):\n    pass\n"
        "CONTRACTS = [Contract('planted_read', 'payments', 'read', 'a planted read', _In,\n"
        "                      run=lambda c, i: Result('ok'))]\n"
        "SERVICES = [Service('planted_state', 'read', BaseModel, _Out, lambda ctx, inp: _Out())]\n"
        "SLOT_FILLERS = [('planted_slot', lambda ctx: None)]\n"
        "DECLARES = {'uses': ['sales.open_invoices'],\n"
        "            'slots': {'planted_slot': {'cardinality': 'one', 'selection': 'the only one'}},\n"
        "            'tool_areas': {'planted_read': {'area': 'payments', 'place': 10}}}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    _forget("planted_payments")
    try:
        import planted_payments
    finally:
        _forget("planted_payments")

    manifest = planted_payments.MANIFEST
    assert manifest.contracts == {"planted_read": "read"}
    assert [c.name for c in planted_payments.PLUGIN.contracts] == ["planted_read"]
    assert [(s.name, s.effect) for s in manifest.services] == [("planted_state", "read")]
    assert set(planted_payments.PLUGIN.slots) == set(manifest.slots) == {"planted_slot"}
    # the planted module's use, then the two budget uses the init adds itself
    assert manifest.uses == ["sales.open_invoices", "budgets.spend_left?", "budgets.check_spend?"]
    assert {k: (v.area, v.place) for k, v in manifest.tool_areas.items()} == {"planted_read": ("payments", 10)}
    assert [a.key for a in manifest.areas] == ["payments"]
    assert manifest.owned_tables == list(TABLES)


def test_join_refuses_a_second_poll_and_a_second_contract(tmp_path, monkeypatch):
    from erpclaw_core.module_registry import join_modules

    pkg = tmp_path / "doubled_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "mod_a.py").write_text("DECLARES = {'poll': {'read': 'a'}}\n")
    (pkg / "mod_b.py").write_text("DECLARES = {'poll': {'read': 'b'}}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ImportError, match="poll"):
        join_modules("doubled_pkg")
    (pkg / "mod_b.py").write_text(
        "from erpclaw_core.contracts import Contract, Input, Result\n"
        "class _In(Input):\n    pass\n"
        "CONTRACTS = [Contract('same', 'doubled_pkg', 'read', 'b', _In, run=lambda c, i: Result('ok'))]\n"
        "DECLARES = {}\n")
    (pkg / "mod_a.py").write_text(
        "from erpclaw_core.contracts import Contract, Input, Result\n"
        "class _In(Input):\n    pass\n"
        "CONTRACTS = [Contract('same', 'doubled_pkg', 'read', 'a', _In, run=lambda c, i: Result('ok'))]\n"
        "DECLARES = {}\n")
    for name in [n for n in list(sys.modules) if n.startswith("doubled_pkg")]:
        del sys.modules[name]
    with pytest.raises(ImportError, match="same"):
        join_modules("doubled_pkg")


def test_payments_manifest_comes_from_join():
    import erpclaw_payments
    from erpclaw_core.module_registry import join_modules

    joined = join_modules("erpclaw_payments", parts=("CONTRACTS", "SERVICES", "SLOT_FILLERS"))
    assert [c.name for c in erpclaw_payments.CONTRACTS] == [c.name for c in joined.contracts]
    assert [s.name for s in erpclaw_payments.SERVICES] == [s.name for s in joined.services]
    assert dict(erpclaw_payments.SLOT_FILLERS) == dict(joined.parts.get("SLOT_FILLERS", {}))
    assert dict(erpclaw_payments.JOINED) == dict(joined.declares)
    text = Path(erpclaw_payments.__file__).read_text()
    assert 'join_modules("erpclaw_payments"' in text
    assert '"SLOT_FILLERS"' in text
