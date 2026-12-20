"""stock.receipt_warehouse: where a receipt that names no warehouse puts an item's goods —
the item's own default, else the company's — and an answer, never a refusal, when neither
names one."""
from __future__ import annotations

from decimal import Decimal

from conftest import file_books

from erpclaw_core import masters
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from erpclaw_stock import receipt_warehouse as rw
from erpclaw_stock import service as stock

MAIN = "Main Warehouse"
EAST = "East Store"


def _company(engine):
    engine = file_books(engine)
    return create_company(engine, f"Receipt Warehouse Co {new_id()[:8]}")


def _item(ctx, name, rate="10.00", method="moving_average", default=None, kept=True):
    iid = masters.create_item(ctx, name, Decimal(rate))
    if kept:
        stock.make_stock_item(ctx, iid, method, default)
    return iid


def _ask(engine, company, item):
    with engine.connect() as conn:
        return rw.receipt_warehouse_fn(
            company_ctx(conn, company_id=company), rw.ReceiptWarehouseIn(item=item))


def test_the_service_is_offered_as_a_read():
    assert REGISTRY.services["stock.receipt_warehouse"].effect == "read"


def test_the_item_default_wins_over_the_company_default(engine):
    company = _company(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=company)
        main = stock.create_warehouse(ctx, MAIN, default=True)
        east = stock.create_warehouse(ctx, EAST)
        bolt = _item(ctx, "Bolt", default=east)
        wire = _item(ctx, "Copper Wire")
    assert _ask(engine, company, bolt) == {
        "item": bolt, "warehouse": east, "name": EAST, "why": "item_default",
        "warehouses": [MAIN, EAST]}
    assert _ask(engine, company, wire) == {
        "item": wire, "warehouse": main, "name": MAIN, "why": "company_default",
        "warehouses": [MAIN, EAST]}


def test_neither_default_answers_none_with_both_names(engine):
    company = _company(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=company)
        stock.create_warehouse(ctx, MAIN)
        stock.create_warehouse(ctx, EAST)
        wire = _item(ctx, "Copper Wire")
    assert _ask(engine, company, wire) == {
        "item": wire, "warehouse": None, "name": None, "why": "none",
        "warehouses": [MAIN, EAST]}


def test_no_warehouse_answers_none_with_no_names(engine):
    company = _company(engine)
    with engine.begin() as conn:
        wire = _item(company_ctx(conn, company_id=company), "Copper Wire")
    assert _ask(engine, company, wire) == {
        "item": wire, "warehouse": None, "name": None, "why": "none", "warehouses": []}


def test_an_item_stock_does_not_keep_answers_none(engine):
    company = _company(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=company)
        stock.create_warehouse(ctx, MAIN, default=True)
        service = _item(ctx, "Freight", kept=False)
    assert _ask(engine, company, service) == {
        "item": service, "warehouse": None, "name": None, "why": "none", "warehouses": []}

