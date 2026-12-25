"""The card of a goods receipt owed to a supplier says what is owed in the money of the books: an
open bill in another money counts at its books figure, not at its own figure."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import insert, select, text

import receipt_books as books
from erpclaw_core.models import party
from erpclaw_core.payable_tables import supplier_payable

D = Decimal


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _open_foreign_bill(eng):
    """An open bill of the supplier: 148,000.00 MXN, booked at 8,066.00 USD."""
    with eng.begin() as conn:
        supplier = conn.execute(select(party.c.id, party.c.company_id).where(
            party.c.name == books.SUPPLIER)).mappings().one()
        conn.execute(insert(supplier_payable).values(
            id="foreign-bill-1", company_id=supplier["company_id"], supplier_id=supplier["id"],
            source_type="bill", source_id="foreign-bill-1", source_number="BILL-2026-00001",
            posting_date=date(2026, 11, 1), currency="MXN", amount=D("148000.00"),
            outstanding=D("148000.00"), status="open", created_at=datetime.now(timezone.utc),
            rate=D("0.05450000"), functional_currency="USD", functional_amount=D("8066.00"),
            functional_outstanding=D("8066.00")))


def test_total_owed_counts_a_foreign_bill_at_its_books_figure(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Steel Bar", price="10.00", method="fifo")
    _open_foreign_bill(eng)
    card, _posted = books.play(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"item": "Steel Bar", "quantity": "2937", "rate": "10.00"}]})
    found = books.rows(card)
    assert found["Total"]["amounts"] == ["29370.00"]
    assert found["Total owed"]["amounts"] == ["37436.00"]
    assert found["Total owed"]["value"] == "Elm Bearing Foundry will be owed 37,436.00 USD in total."
