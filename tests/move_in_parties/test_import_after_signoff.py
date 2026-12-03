"""Customers and suppliers still import after the move is signed off.

The sign-off stops the imports that post (open items, stock, balances): the
frame's sign-off check refuses them. Masters post nothing and mix freely with
the move at any time, so a customers or suppliers file still imports; the
frame's batch find reads the batch it leaves.
"""

from __future__ import annotations

import hashlib
from datetime import date

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, models as m, setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_move_in.batches import find_batch, refuse_if_signed_off

CUSTOMERS_CSV = (
    "Customer,Email,City,Old ID\n"
    "Acme Corporation,ap@acme.example,Austin,C-001\n"
    "Hooli,hello@hooli.example,,C-002\n"
)

SUPPLIERS_CSV = (
    "Supplier,Email,City,Old ID\n"
    "Initech Supply,billing@initech.example,Denver,V-001\n"
)


@pytest.fixture
def books():
    load_plugins()
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _sign_off(eng):
    from move_in_support import plant_signoff

    plant_signoff(eng, date(2026, 2, 15), moved="-2869.75", number="JE-2026-00001")
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            refuse_if_signed_off(company_ctx(conn))
    assert caught.value.code == "movein_signed_off"


def _import(eng, action, name, text, column_map):
    from move_in_support import hold_csv

    data = text.encode("utf-8")
    hold_csv(eng, "owner", name, data)
    card = approvals.propose(eng, REGISTRY.contracts[action],
                             {"file": name, "source": "spreadsheet", "column_map": column_map})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(eng, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return card, out, hashlib.sha256(data).hexdigest()


def _names(eng, kind):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return sorted(conn.execute(select(m.party.c.name).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == kind)).scalars())


def test_customers_file_imports_after_the_signoff(books):
    _sign_off(books)
    card, out, sha = _import(books, "import_movein_customers", "late-customers.csv", CUSTOMERS_CSV,
                             {"Customer": "customer", "Email": "email", "City": "city",
                              "Old ID": "old_id"})
    assert out.text == "Imported 2 customers from late-customers.csv as batch 1."
    assert out.data == {"batch": 1, "count": 2}
    assert _names(books, "customer") == ["Acme Corporation", "Hooli"]
    with books.connect() as conn:
        batch = find_batch(company_ctx(conn), "customers")
    assert batch is not None
    assert batch["number"] == 1
    assert batch["file_name"] == "late-customers.csv"
    assert batch["file_sha256"] == sha
    assert batch["source"] == "spreadsheet"
    assert batch["row_count"] == 2
    assert batch["state"] == "committed"
    assert batch["operation_key"] == card.operation_key


def test_suppliers_file_imports_after_the_signoff(books):
    _sign_off(books)
    card, out, sha = _import(books, "import_movein_suppliers", "late-suppliers.csv", SUPPLIERS_CSV,
                             {"Supplier": "supplier", "Email": "email", "City": "city",
                              "Old ID": "old_id"})
    assert out.text == "Imported 1 supplier from late-suppliers.csv as batch 1."
    assert out.data == {"batch": 1, "count": 1}
    assert _names(books, "supplier") == ["Initech Supply"]
    with books.connect() as conn:
        ctx = company_ctx(conn)
        assert find_batch(ctx, "customers") is None
        batch = find_batch(ctx, "suppliers")
    assert batch is not None
    assert batch["number"] == 1
    assert batch["file_name"] == "late-suppliers.csv"
    assert batch["file_sha256"] == sha
    assert batch["row_count"] == 1
    assert batch["operation_key"] == card.operation_key
