"""The connector list: the exact document, planted connectors and load refusals."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from erpclaw_books_server import app as app_mod
from erpclaw_core import connector_keys, plugins
from erpclaw_core.manifest import Capabilities
from erpclaw_core.plugins import PluginRefused, Registry

from keys_support import bank_feeds_connector, make_plugin, payments_connector, plant_connectors

EXPECTED = ('{"version": "connector-manifest-v1", "connectors": ['
            '{"connectorId": "bank_feeds", "displayName": "Bank feeds", '
            '"keyNames": ["simplefin_access_url"], '
            '"networkHosts": ["bridge.simplefin.org", "beta-bridge.simplefin.org"]}, '
            '{"connectorId": "payments", "displayName": "Online payments", '
            '"keyNames": ["stripe_restricted_key", "paypal_client_id", "paypal_client_secret"], '
            '"networkHosts": ["api.stripe.com", "api-m.paypal.com", "api-m.sandbox.paypal.com"]}]}')


@pytest.fixture(autouse=True)
def _loaded():
    plugins.load_plugins()


def _entry_point(name, plugin, dist="erpclaw-payments"):
    return SimpleNamespace(name=name, dist=SimpleNamespace(name=dist), module=dist.replace("-", "_"),
                           load=lambda: plugin)


def _load_with(monkeypatch, *fake):
    from importlib.metadata import entry_points as real_entry_points

    real = list(real_entry_points(group="erpclaw.plugins"))
    monkeypatch.setattr(plugins, "REGISTRY", Registry())
    monkeypatch.setattr(plugins, "_loaded", False)
    monkeypatch.setattr(plugins, "entry_points", lambda group: real + list(fake))
    return plugins.load_plugins()


def _no_books_no_settings(monkeypatch):
    monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)

    def _bomb(*args, **kwargs):
        raise AssertionError("the connector list opens no books and reads no settings")

    monkeypatch.setattr(app_mod.db, "make_engine", _bomb)
    monkeypatch.setattr(app_mod.settings_mod, "load", _bomb)


def test_print_connectors_prints_the_exact_document_with_no_database(monkeypatch, capsys):
    plant_connectors(monkeypatch)
    _no_books_no_settings(monkeypatch)
    assert app_mod.main(["--print-connectors"]) == 0
    out = capsys.readouterr()
    assert out.out == EXPECTED + "\n"
    assert out.err == ""
    assert connector_keys.connector_list() == json.loads(EXPECTED)


def test_the_loaded_set_lists_each_connector_that_declares_key_names(monkeypatch, capsys):
    _no_books_no_settings(monkeypatch)
    assert app_mod.main(["--print-connectors"]) == 0
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out.endswith("\n") and "\n" not in out.out[:-1]
    document = json.loads(out.out)
    assert set(document) == {"version", "connectors"}
    assert document["version"] == "connector-manifest-v1"
    keyed = sorted(name for name, p in plugins.REGISTRY.plugins.items()
                   if p.kind == "connector" and p.manifest.key_names)
    assert [c["connectorId"] for c in document["connectors"]] == keyed


def test_planted_connector_is_listed_in_its_sorted_place(monkeypatch, capsys):
    planted = make_plugin("aaa_first", "connector", distribution="erpclaw-payments",
                          key_names=["aaa_key"], capabilities=Capabilities(network=["aaa.example.com"],
                                                                          files=[]))
    planted.title = "Aaa First"
    _load_with(monkeypatch, _entry_point("aaa_first", planted),
               _entry_point("payments", payments_connector()),
               _entry_point("bank_feeds", bank_feeds_connector(), "erpclaw-bank-feeds"))
    assert app_mod.main(["--print-connectors"]) == 0
    out = capsys.readouterr()
    assert out.err == ""
    document = json.loads(out.out)
    assert document["version"] == "connector-manifest-v1"
    assert [c["connectorId"] for c in document["connectors"]] == ["aaa_first", "bank_feeds", "payments"]
    assert document["connectors"][0] == {"connectorId": "aaa_first", "displayName": "Aaa First",
                                         "keyNames": ["aaa_key"], "networkHosts": ["aaa.example.com"]}


def test_connector_without_key_names_is_not_listed(monkeypatch, capsys):
    assert "exchange_rates" in plugins.REGISTRY.plugins
    assert app_mod.main(["--print-connectors"]) == 0
    out = capsys.readouterr()
    assert "exchange_rates" not in out.out


def test_business_module_with_key_names_is_refused_at_load(monkeypatch):
    planted = make_plugin("extra", "business-module", distribution="erpclaw-payments",
                          key_names=["one_key"], capabilities=Capabilities(network=["example.com"],
                                                                          files=[]))
    monkeypatch.setattr(plugins, "REGISTRY", Registry())
    monkeypatch.setattr(plugins, "_loaded", False)
    monkeypatch.setattr(plugins, "entry_points", lambda group: [_entry_point("extra", planted)])
    with pytest.raises(PluginRefused, match="not a connector"):
        plugins.load_plugins()


def test_business_module_with_key_names_gives_exit_2(monkeypatch, capsys):
    planted = make_plugin("extra", "business-module", distribution="erpclaw-payments",
                          key_names=["one_key"], capabilities=Capabilities(network=["example.com"],
                                                                          files=[]))
    monkeypatch.setattr(plugins, "REGISTRY", Registry())
    monkeypatch.setattr(plugins, "_loaded", False)
    monkeypatch.setattr(plugins, "entry_points", lambda group: [_entry_point("extra", planted)])
    assert app_mod.main(["--print-connectors"]) == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err != "" and out.err.endswith("\n") and "\n" not in out.err.strip("\n")


def test_plugin_that_fails_to_load_gives_exit_2_one_line_and_empty_stdout(monkeypatch, capsys):
    broken = SimpleNamespace(name="broken", dist=SimpleNamespace(name="erpclaw-sales"),
                             module="erpclaw_sales", load=_fail_to_load)
    monkeypatch.setattr(plugins, "REGISTRY", Registry())
    monkeypatch.setattr(plugins, "_loaded", False)
    monkeypatch.setattr(plugins, "entry_points", lambda group: [broken])
    assert app_mod.main(["--print-connectors"]) == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err != "" and out.err.endswith("\n") and "\n" not in out.err.strip("\n")


def _fail_to_load():
    raise RuntimeError("the athenaeum is closed")
