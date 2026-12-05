"""The pay-link slot: no filler is no link, a filler's link comes back, and a bad answer is a fault."""
from __future__ import annotations

import dataclasses

import pytest

from erpclaw_core.common import company_ctx
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, SlotDecl, Source
from erpclaw_core.payment_link import link_for
from erpclaw_core.plugins import REGISTRY, Plugin

from service_plugins import install, register

LINK = {"provider": "stripe", "url": "https://pay.example.com/invoice/inv-1", "state": "open"}
SEEN: list[str] = []


def filler_plugin(answer) -> Plugin:
    def fill(ctx, invoice_id):
        SEEN.append(invoice_id)
        return answer

    manifest = Manifest(name="linkmaker", version="1.0.0", publisher=PUBLISHER,
                        distribution="erpclaw-linkmaker", licence="GPL-3.0-only",
                        source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={}, conflicts=[],
                        owned_tables=[], contracts={}, calls=[], events=Events(emits=[], consumes=[]),
                        slots={"payment_link": SlotDecl(cardinality="one",
                                                        selection="the invoice pay-link provider")},
                        voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[])
    return Plugin(manifest=manifest, kind="business-module", slots={"payment_link": fill},
                  artifact_digest="0" * 64)


@pytest.fixture(autouse=True)
def loaded_fillers_leave_the_slot(engine, monkeypatch):
    """Each loaded plugin that fills the pay-link slot leaves it for one test, so a planted filler is the only one:
    a copy of that plugin without the slot takes its place in the registry, with its tables and all else it
    declares, and monkeypatch puts the plugin back after the test. The test books are made first, so they and
    the templates they come from record the loaded plugin, never the copy."""
    for name in list(REGISTRY.slots.get("payment_link", {})):
        loaded = REGISTRY.plugins[name]
        slots = {k: v for k, v in loaded.manifest.slots.items() if k != "payment_link"}
        monkeypatch.setitem(REGISTRY.plugins, name, dataclasses.replace(
            loaded, manifest=loaded.manifest.model_copy(update={"slots": slots}),
            slots={k: fn for k, fn in loaded.slots.items() if k != "payment_link"}))
        monkeypatch.delitem(REGISTRY.slots["payment_link"], name)


def install_filler(monkeypatch, engine, plugin: Plugin) -> None:
    """Register and install the filler, and seat its slot callback for the test."""
    install(monkeypatch, engine, plugin)
    for slot, fn in plugin.slots.items():
        monkeypatch.setitem(REGISTRY.slots, slot,
                            {**REGISTRY.slots.get(slot, {}), plugin.name: fn})


def test_no_filler_is_no_link(engine):
    with engine.connect() as conn:
        assert link_for(company_ctx(conn), "inv-1") is None


def test_a_fillers_link_comes_back(engine, monkeypatch):
    SEEN.clear()
    install_filler(monkeypatch, engine, filler_plugin(dict(LINK)))
    with engine.connect() as conn:
        assert link_for(company_ctx(conn), "inv-1") == LINK
    assert SEEN == ["inv-1"]


def test_a_filler_with_no_link_for_the_invoice_is_no_link(engine, monkeypatch):
    install_filler(monkeypatch, engine, filler_plugin(None))
    with engine.connect() as conn:
        assert link_for(company_ctx(conn), "inv-9") is None


def test_a_filler_that_is_not_switched_on_is_no_link(engine, monkeypatch):
    register(monkeypatch, filler_plugin(dict(LINK)))
    with engine.connect() as conn:
        assert link_for(company_ctx(conn), "inv-1") is None


LONG_URL = "https://pay.example.com/" + "x" * 2030


@pytest.mark.parametrize("answer", [
    ["https://pay.example.com/invoice/inv-1"],
    "https://pay.example.com/invoice/inv-1",
    {"provider": "stripe", "url": "https://pay.example.com/invoice/inv-1"},
    {"provider": "stripe", "url": "https://pay.example.com/invoice/inv-1", "state": "open", "extra": 1},
    {"provider": "Stripe", "url": "https://pay.example.com/invoice/inv-1", "state": "open"},
    {"provider": "x", "url": "https://pay.example.com/invoice/inv-1", "state": "open"},
    {"provider": "stripe", "url": "http://pay.example.com/invoice/inv-1", "state": "open"},
    {"provider": "stripe", "url": "https://user@pay.example.com/invoice/inv-1", "state": "open"},
    {"provider": "stripe", "url": "https://user:pw@pay.example.com/invoice/inv-1", "state": "open"},
    {"provider": "stripe", "url": LONG_URL, "state": "open"},
    {"provider": "stripe", "url": "https://pay.example.com/invoice/inv-1", "state": "x" * 21},
    {"provider": "stripe", "url": "https://pay.example.com/invoice/inv-1", "state": 3},
    {"provider": "stripe", "url": None, "state": "open"},
])
def test_a_bad_answer_is_a_fault(engine, monkeypatch, answer):
    install_filler(monkeypatch, engine, filler_plugin(answer))
    with engine.connect() as conn:
        with pytest.raises(ValueError):
            link_for(company_ctx(conn), "inv-1")
