"""Stock's barcode lookup as a read service for other plugins.

The service answers as the item barcode lookup does for an item code, and refuses as it does for a
code no row holds. It is joined by its module, with the base services untouched. The item readers
keep working for item rows: the lookup and the scan line.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import empty_books


TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock"))

import stock_fixtures as sf
from erpclaw_core import masters
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.manifest import Capabilities, Manifest, PUBLISHER, Source
from erpclaw_core.plugins import Plugin, call_service
from erpclaw_stock import barcodes, barcode_service, tables as t

from service_plugins import install  # tests/ is on the path

DAY = date(2026, 5, 4)
AT = datetime(2026, 5, 4, 12, 0, tzinfo=timezone.utc)
CODE = "WIDGET-1"

CASE = {"name": "bin barcode service", "books": {
    "currency": "USD",
    "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"}},
    "items": {"@item:wire": {"method": "moving_average"}, "@item:bolt": {"method": "fifo"}},
    "default_warehouse": "@wh:main",
}, "before": []}

NAME = "binbarcodeuser"


def consumer() -> Plugin:
    """A planted caller that declares only the barcode lookup, as a plugin would."""
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={"stock": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={}, calls=[], slots={}, voucher_types=[],
                        capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=["stock.resolve_barcode"])
    return Plugin(manifest=manifest, kind="business-module", contracts=[], artifact_digest="0" * 64)


@pytest.fixture
def barcode_caller(engine, monkeypatch):
    install(monkeypatch, engine, consumer())


def _seeded(books):
    with books.engine.begin() as conn:
        conn.execute(t.barcode.insert().values(
            id=new_id(), company_id=books.company, code=CODE, kind="plain",
            item_id=books.sym("@item:wire"), created_at=AT))


def _plain(value):
    """The value as it crosses a service: exact decimals as text, the rest untouched."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def test_service_answers_as_the_lookup_for_an_item_code(engine, barcode_caller):
    books = sf.Books(engine, CASE)
    _seeded(books)
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        direct = barcodes.resolve_barcode(ctx, CODE)
        assert direct["item"]["name"] == "Wire" and direct["unit"] is None
        assert direct["kind"] == "plain"
        out = call_service(ctx, NAME, "stock.resolve_barcode", {"text": f"  {CODE}\n"})
        assert out == _plain(direct)


def test_service_refuses_as_the_lookup_for_an_unknown_code(engine, barcode_caller):
    books = sf.Books(engine, CASE)
    _seeded(books)
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        with pytest.raises(Refusal) as direct:
            barcodes.resolve_barcode(ctx, "NOPE-1")
        with pytest.raises(Refusal) as exc:
            call_service(ctx, NAME, "stock.resolve_barcode", {"text": "NOPE-1"})
        assert exc.value.code == direct.value.code == "scan_unknown"
        assert exc.value.message == direct.value.message == "No barcode NOPE-1 is in these books."


def test_item_scan_lines_keep_working(engine):
    books = sf.Books(engine, CASE)
    _seeded(books)
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        wire = masters.find_item(ctx, "Wire")
        bolt = masters.find_item(ctx, "Bolt")
        out = barcodes.scan_line(ctx, CODE, None, None, "lines.0.scan")
        assert out["item"]["name"] == "Wire" and out["unit"] is None
        out = barcodes.scan_line(ctx, CODE, wire, "unit", "lines.0.scan")
        assert out["item"]["id"] == wire["id"] and out["unit"] == "unit"
        with pytest.raises(Refusal) as exc:
            barcodes.scan_line(ctx, CODE, bolt, None, "lines.0.item")
        assert exc.value.code == "scan_mismatch"
        assert exc.value.message == f"Scan {CODE} is Wire, not Bolt."
        assert exc.value.data.get("field") == "lines.0.item"


def test_service_is_declared_read_and_joined_by_its_module():
    import erpclaw_stock as stock

    assert "resolve_barcode" in [s.name for s in stock.SERVICES]
    found = next(s for s in stock.SERVICES if s.name == "resolve_barcode")
    assert found.effect == "read" and found.fn is barcode_service.answer
    assert ("resolve_barcode", "read") in [(d.name, d.effect) for d in stock.MANIFEST.services]
    assert "resolve_barcode" not in [s.name for s in stock._BASE_SERVICES]
    assert barcode_service.SERVICES == [barcode_service.SERVICE]
    assert barcode_service.SERVICE.input_model is barcode_service.ResolveBarcodeIn
