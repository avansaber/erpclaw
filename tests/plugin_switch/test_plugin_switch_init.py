"""Fresh own books record every loaded plugin; sales, stock and the ground plugins are on."""
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import models as m, plugins, setup
from erpclaw_core.plugins import REGISTRY

ON = ("sales", "stock", "sales_quotes", "sales_documents", "purchases", "expenses", "chart", "journal",
      "transfer", "transactions", "year_end", "export", "bank", "tax", "currency", "reports", "move_in")


def test_empty_books_record_every_plugin_with_sales_and_stock_on():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        with eng.connect() as conn:
            rows = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}
        assert set(rows) == set(REGISTRY.order) - {"core"}
        for name in ON:
            assert rows[name]["status"] == "installed", name
        for name, row in rows.items():
            if name not in ON:
                assert row["status"] == "disabled", name
        assert "email" in rows and rows["email"]["status"] == "disabled"  # the real mail sender too
        plugins.check_installed(eng)
    finally:
        drop_everything(eng)
        eng.dispose()
