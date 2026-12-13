"""The ground plugins: all fifteen load with their contracts; after create_company
the fourteen business modules are on and the usa country pack is off."""
from __future__ import annotations

from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.plugins import REGISTRY, load_plugins

ON = ("sales_quotes", "sales_documents", "purchases", "expenses", "chart", "journal", "transfer",
      "transactions", "year_end", "export", "bank", "tax", "currency", "reports")
ALL = (*ON, "usa")
KINDS = {**{n: "business-module" for n in ON}, "usa": "country-pack"}
DEPENDS = {"sales_documents": {"sales": ">=0.0.6", "sales_quotes": ">=0.0.1"}, "usa": {"tax": ">=0.0.1"}}
# year_end and reports use sales and purchases optionally: their hard needs went with the optional-needs change
AFTER = {"bank": "0001"}  # The bank manifest stays pinned to after_core_revision 0001 on purpose


def test_all_fifteen_ground_plugins_load_with_no_contract():
    # Empty contracts were pinned; they have since been filled, and the reports
    # use of sales is now optional, so the manifest must now match the plugin's own contracts.
    load_plugins()
    for name in ALL:
        p = REGISTRY.plugins[name]
        assert p.manifest.contracts == {c.name: c.effect for c in p.contracts}
        assert p.kind == KINDS[name]
        assert p.manifest.version == "0.0.1"
        assert p.manifest.after_core_revision == AFTER.get(name, "0026")
        assert p.manifest.depends == DEPENDS.get(name, {})


def test_new_company_books_hold_fourteen_on_and_usa_off():
    eng = empty_books()
    try:
        setup.create_company(eng, "Ground Co")
        with eng.connect() as conn:
            rows = {r["name"]: r["status"] for r in conn.execute(select(m.plugin_install)).mappings()}
        for name in ON:
            assert rows[name] == "installed", name
        assert rows["usa"] == "disabled"
    finally:
        drop_everything(eng)
        eng.dispose()
