"""A planted export file joins its area at its place; a new area joins the offered list.

One planted plugin carries both: a file for an area the export has, and a file for an area it does not.
"""
from __future__ import annotations

from datetime import date

from erpclaw_core.declarations import ExportFile
from erpclaw_core.plugins import REGISTRY, Plugin, load_plugins
from erpclaw_export.areas import AREAS, AREA_FILES, build_area

from service_plugins import manifest, register  # tests/ is on the path


def _credit_lines(ctx, lo, hi):
    return (("number", "amount"), [])


def _grants(ctx, lo, hi):
    return (("name",), [{"name": "Harbour grant"}])


def _planted() -> Plugin:
    return Plugin(manifest=manifest("extra_exports", export_files=["credit_lines.csv", "grants.csv"]),
                  kind="business-module", artifact_digest="0" * 64,
                  exports=[ExportFile("invoices", "credit_lines.csv", 59, _credit_lines),
                           ExportFile("grants", "grants.csv", 95, _grants)])


def _register(monkeypatch) -> None:
    load_plugins()
    register(monkeypatch, _planted())
    monkeypatch.setattr(REGISTRY, "order", REGISTRY.order + ["extra_exports"])


def test_a_planted_file_joins_its_area_at_its_place(monkeypatch):
    _register(monkeypatch)
    assert AREA_FILES["invoices"] == ("credit_lines.csv", "invoices.csv", "invoice_lines.csv")
    assert list(AREAS) == ["accounts", "journal", "customers", "suppliers", "items", "invoices", "payments",
                            "bills", "stock", "grants"]


def test_a_new_area_appears_in_the_offered_enum(monkeypatch):
    _register(monkeypatch)
    params = REGISTRY.contracts["export_books"].tool_schema()["function"]["parameters"]
    assert params["properties"]["areas"]["items"]["enum"] == list(AREAS)
    assert params["properties"]["areas"]["items"]["enum"][-1] == "grants"


def test_a_new_area_builds_its_file(monkeypatch):
    _register(monkeypatch)
    assert build_area(None, "grants", date(2026, 1, 1), date(2026, 12, 31)) == [
        ("grants.csv", ("name",), [{"name": "Harbour grant"}])]
