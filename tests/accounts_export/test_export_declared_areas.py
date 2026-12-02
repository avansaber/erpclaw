"""The export's areas and files come from the plugins' declarations.

The 9 areas and the 11 files, in today's order, are what the four plugins declare; no file of the
export package reads a table of sales, purchases or stock.
"""
from __future__ import annotations

import re
from pathlib import Path

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_export.areas import AREAS, AREA_FILES

ENGINE_SRC = Path(__file__).resolve().parents[2]

AREAS_IN_ORDER = ("accounts", "journal", "customers", "suppliers", "items", "invoices", "payments", "bills",
                  "stock")

FILES_IN_ORDER = (("accounts", "chart.csv"), ("journal", "journal.csv"), ("customers", "customers.csv"),
                   ("suppliers", "suppliers.csv"), ("items", "items.csv"), ("invoices", "invoices.csv"),
                   ("invoices", "invoice_lines.csv"), ("payments", "payments.csv"),
                   ("payments", "allocations.csv"), ("bills", "bills.csv"), ("stock", "stock.csv"))

OWNERS = {
    "chart.csv": ("export", "accounts", 10),
    "journal.csv": ("export", "journal", 20),
    "customers.csv": ("export", "customers", 30),
    "suppliers.csv": ("export", "suppliers", 40),
    "items.csv": ("export", "items", 50),
    "invoices.csv": ("sales", "invoices", 60),
    "invoice_lines.csv": ("sales", "invoices", 61),
    "payments.csv": ("sales", "payments", 70),
    "allocations.csv": ("sales", "payments", 71),
    "bills.csv": ("purchases", "bills", 80),
    "stock.csv": ("stock", "stock", 90),
}


def test_the_nine_areas_come_from_the_declarations_in_order():
    load_plugins()
    assert list(AREAS) == list(AREAS_IN_ORDER)


def test_the_eleven_files_come_from_the_declarations_in_order():
    load_plugins()
    assert [(area, name) for area in AREAS for name in AREA_FILES[area]] == list(FILES_IN_ORDER)


def test_each_file_has_its_owner_area_and_place():
    load_plugins()
    seen = {}
    for name in REGISTRY.order:
        for ex in REGISTRY.plugins[name].exports:
            seen[ex.file] = (name, ex.area, ex.place)
    assert seen == OWNERS


def test_each_manifest_lists_its_files():
    load_plugins()
    for name in ("export", "sales", "purchases", "stock"):
        plugin = REGISTRY.plugins[name]
        assert plugin.manifest.export_files == [ex.file for ex in plugin.exports]


def test_export_reads_no_sales_purchases_or_stock_table():
    package = ENGINE_SRC / "plugins" / "erpclaw-export" / "src" / "erpclaw_export"
    hits = []
    for path in sorted(package.rglob("*.py")):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r'_table\("|erpclaw_(sales|purchases|stock)|sales_|purchase_|stock_', line):
                hits.append(f"{path.name}:{number}")
    assert hits == []
