"""How each opening side entered: nothing, by hand or by file."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import opening_caller_plugin as caller_plugin
import pytest
from conftest import drop_everything, empty_books
from sqlalchemy import select

from erpclaw_core import approvals, ledger, masters, models as m, opening_position
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import books_start, create_company


@pytest.fixture
def books(monkeypatch):
    engine = empty_books()
    create_company(engine, "Waystest Co", years=range(2026, 2029))
    caller_plugin.install(monkeypatch, engine)
    yield engine
    drop_everything(engine)
    engine.dispose()


def _commit(engine, contract, args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def _ways(engine):
    with engine.connect() as conn:
        return opening_position.opening_ways(company_ctx(conn))


def test_new_books_have_no_side(books):
    assert _ways(books) == {}


def test_a_hand_position_with_bank_customer_and_supplier_lines(books):
    with books.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", "Supplier A")
    _commit(books, "record_opening_position", {
        "bank_lines": [{"account": "1100", "amount": "4200.00"}],
        "customer_lines": [{"customer": "Customer A", "amount": "600.00"}],
        "supplier_lines": [{"supplier": "Supplier A", "amount": "300.00"}]})
    assert _ways(books) == {"customers": "hand", "suppliers": "hand", "ledger": "hand"}


def test_an_opening_bill_made_through_the_bill_service_is_a_file_side(books):
    with books.begin() as conn:
        supplier = masters.create_party(company_ctx(conn), "supplier", "Supplier A")
    _commit(books, "make_test_opening_bill", {"supplier_id": supplier, "amount": "860.00",
                                              "original_date": "2025-12-15", "old_number": "B-771"})
    assert _ways(books) == {"suppliers": "file"}


def test_an_opening_invoice_posting_is_a_file_side(books):
    with books.begin() as conn:
        ctx = company_ctx(conn)
        customer = masters.create_party(ctx, "customer", "Customer A")
        ledger.post(ctx, books_start(ctx), "sales_invoice", new_id(), [
            ledger.Line(ledger.account_by_type(ctx, "receivable")["id"], debit=Decimal("600.00"), party_id=customer),
            ledger.Line(ledger.account_by_type(ctx, "opening_clearing")["id"], credit=Decimal("600.00"))])
    assert _ways(books) == {"customers": "file"}


def test_a_plain_invoice_is_not_a_file_side(books):
    with books.begin() as conn:
        ctx = company_ctx(conn)
        customer = masters.create_party(ctx, "customer", "Customer A")
        ledger.post(ctx, books_start(ctx), "sales_invoice", new_id(), [
            ledger.Line(ledger.account_by_type(ctx, "receivable")["id"], debit=Decimal("1200.00"), party_id=customer),
            ledger.Line(ledger.account_by_number(ctx, "4100")["id"], credit=Decimal("1200.00"))])
    assert _ways(books) == {}


def test_the_balances_service_posting_is_a_file_ledger(books):
    _commit(books, "record_test_balances", {"lines": [{"account": "1100", "debit": "5000.00"},
                                                      {"account": "3900", "credit": "5000.00"}]})
    assert _ways(books) == {"ledger": "file"}
    with books.connect() as conn:
        rows = conn.execute(select(m.posting).where(m.posting.c.voucher_type == "opening")).mappings().all()
    assert len(rows) == 1 and rows[0]["operation_key"] is None
    assert rows[0]["posting_date"] == date(2026, 1, 1)


def test_a_hand_position_with_stock_only_leaves_the_ledger_free(engine):
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        item = conn.execute(select(m.item).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).mappings().one()
        name = "Warehouse " + item["id"][:8]
        stock.create_warehouse(ctx, name)
        try:
            stock.make_stock_item(ctx, item["id"], "moving_average")
        except Refusal as exc:
            if exc.code not in ("already_stock_item", "valuation_method_fixed"):
                raise
    with engine.connect() as conn:
        assert opening_position.opening_ways(company_ctx(conn)) == {}
    _commit(engine, "record_opening_position", {"stock_lines": [{"item": "Copper Wire", "warehouse": name,
                                                                 "quantity": "10", "rate": "28.00"}]})
    with engine.connect() as conn:
        assert opening_position.opening_ways(company_ctx(conn)) == {}
