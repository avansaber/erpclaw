"""list_plugins lists every recorded plugin with on or off, writes nothing, tracks a switch-on."""
from conftest import drop_everything, empty_books
from erpclaw_core import plugins, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.plugins import REGISTRY


def _run(eng):
    contract = REGISTRY.contracts["list_plugins"]
    with read_only(eng) as conn:
        return contract.run(company_ctx(conn), contract.input_model())


def test_list_plugins_lists_statuses_and_tracks_switch_on():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        first = _run(eng)
        rows = {r["name"]: r for r in first.data["rows"]}
        assert set(rows) == set(REGISTRY.order) - {"core"}
        assert rows["sales"]["status"] == "on" and rows["stock"]["status"] == "on"
        assert rows["manufacturing"]["status"] == "off"
        assert rows["manufacturing"]["adds"] == "Recipes for what each product is made of."
        assert rows["manufacturing"]["connects_to"] == []
        assert first.amounts == []
        makers = [r for r in first.data["rows"] if r["name"] == "email_folder"][0]
        assert makers["connects_to"] == []  # files on this computer are not a connection outside it
        with eng.begin() as conn:
            plugins.enable_plugin(conn, "manufacturing")
        second = _run(eng)
        assert {r["name"]: r for r in second.data["rows"]}["manufacturing"]["status"] == "on"
        assert second.text.startswith("Switched on: ")
        assert "Manufacturing" in second.text.split("Switched off:")[0]
    finally:
        drop_everything(eng)
        eng.dispose()
