"""The switch-on card names a declared set-up action; a plugin that declares none shows today's card."""
from __future__ import annotations

import pytest

import service_plugins as sp  # tests/ is on the path (pytest rootdir)
from erpclaw_core import plugin_switch
from erpclaw_core import plugins as plugins_mod
from erpclaw_core.common import company_ctx
from erpclaw_core.plugin_switch import SwitchOnPlugin, preview_switch_on
from erpclaw_core.plugins import REGISTRY, Plugin, Registry, record_disabled


@pytest.fixture
def planted_registry(engine, monkeypatch):
    """The loaded set plus a planted plugin with a set-up action, as the switch-on card sees it."""
    planted = Plugin(manifest=sp.manifest(sp.CONSUMER, contracts={c.name: c.effect for c in sp.CONSUMER_CONTRACTS},
                                          setup_action="svc_post"),
                     kind="business-module", contracts=list(sp.CONSUMER_CONTRACTS), artifact_digest="0" * 64)
    r = Registry()
    r.fill([REGISTRY.plugins[n] for n in REGISTRY.order] + [planted])
    monkeypatch.setattr(plugin_switch, "REGISTRY", r)
    monkeypatch.setattr(plugins_mod, "REGISTRY", r)
    return planted


def test_the_card_names_a_declared_setup_action(engine, planted_registry):
    with engine.begin() as conn:
        record_disabled(conn, planted_registry)
    with engine.connect() as conn:
        preview = preview_switch_on(company_ctx(conn), SwitchOnPlugin(plugin=sp.CONSUMER))
    assert ("Set-up", "svc_post") in preview.card.lines


def test_a_plugin_with_no_setup_action_shows_todays_card(engine):
    with engine.connect() as conn:
        preview = preview_switch_on(company_ctx(conn), SwitchOnPlugin(plugin="usa"))
    assert preview.card.title == "Switch on the United States plugin"
    assert [label for label, _ in preview.card.lines] == ["Adds", "Connects to", "What is sent", "From",
                                                          "Your books"]
